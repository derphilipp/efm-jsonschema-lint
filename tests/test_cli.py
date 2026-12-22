import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from efm_jsonschema_lint import cli


def run(monkeypatch, capsys, text, *args, output=None):
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO(text))
    calls = []

    def validator(command, **kwargs):
        calls.append((command, kwargs, Path(command[-1]).read_text(encoding="utf-8")))
        return subprocess.CompletedProcess(command, 1, output if output is not None else '{"errors":[]}', "")

    monkeypatch.setattr(cli.subprocess, "run", validator)
    assert cli.main(["reported.json", *args]) == 0
    return capsys.readouterr(), calls


def test_comments_preserve_positions_and_strings():
    text = '{\n  "url": "https://x/*a*/", // comment\n  /* two\n lines */ "key": 1\n}'
    clean = cli.strip_comments(text)
    assert len(clean) == len(text)
    assert [i for i, c in enumerate(clean) if c == "\n"] == [i for i, c in enumerate(text) if c == "\n"]
    assert json.loads(clean) == {"url": "https://x/*a*/", "key": 1}
    with pytest.raises(ValueError):
        cli.strip_comments("/*")


@pytest.mark.parametrize("newline", ["\r", "\r\n"])
def test_carriage_return_line_endings(newline):
    text = newline.join(['{', '  // comment', '  "key": 1', '}'])
    clean = cli.strip_comments(text)
    assert json.loads(clean) == {"key": 1}
    assert cli.locate("$.key", json.loads(clean), cli.positions(clean), clean) == (3, 3)


@pytest.mark.parametrize(
    "path, expected",
    [
        ("$.objects[0].name", (5, 7)),
        ("/objects/0/name", (5, 7)),
        ("#/objects/0/%6Eame", (5, 7)),
        ("$['a.b'][\"quote\\\"key\"]", (8, 11)),
        ("$.objects[0]", (4, 5)),
        ("$.missing", (1, 1)),
        ("$.objects[9]", (1, 1)),
        ("$['broken]", (1, 1)),
    ],
)
def test_positions(path, expected):
    text = '{\n  // comment\n  "objects": [\n    {\n      "name": 3\n    }\n  ],\n  "a.b": {"quote\\"key": 1}\n}'
    clean = cli.strip_comments(text)
    assert cli.locate(path, json.loads(clean), cli.positions(clean), clean) == expected


def test_schema_extraction_and_jsonc_temp(monkeypatch, capsys):
    result, calls = run(monkeypatch, capsys, '{\n "$schema":"schema.json", // note\n "x":1\n}')
    assert result.out == ""
    command, options, content = calls[0]
    assert command[1:5] == ["-v", "-o", "json", "--schemafile"]
    assert command[5] == str(Path("schema.json").absolute())
    assert options["check"] is False and options["capture_output"] is True
    assert json.loads(content)["x"] == 1
    assert not Path(command[-1]).exists()


@pytest.mark.parametrize("text", ['{"x":1}', '{"$schema":', '{"$schema":1}', ""])
def test_no_schema_or_invalid_is_silent(monkeypatch, capsys, text):
    result, calls = run(monkeypatch, capsys, text)
    assert result.out == "" and not calls


def test_override_and_disable_stdin_schema(monkeypatch, capsys):
    result, calls = run(monkeypatch, capsys, '{"$schema":"old"}', "--schema", "new", "--no-stdin-schema-check")
    assert calls[0][0][5] == "new"
    result, calls = run(monkeypatch, capsys, '{"$schema":"old"}', "--no-stdin-schema-check")
    assert not calls and not result.out


def test_unpack_and_deduplicate_nested_errors(monkeypatch, capsys):
    errors = {"errors": [{"path": "$.x", "message": "anyOf", "context": [
        {"message": "integer"}, {"path": "$.x", "message": "integer"},
        {"sub_errors": [{"message": "boolean"}]},
    ]}]}
    result, _ = run(monkeypatch, capsys, '{\n "$schema":"s",\n "x":"bad"\n}', output=json.dumps(errors))
    assert result.out.splitlines() == [
        "reported.json:3:2: anyOf ($.x)",
        "reported.json:3:2: integer ($.x)",
        "reported.json:3:2: boolean ($.x)",
    ]


def test_json_output(monkeypatch, capsys):
    output = '{"errors":[{"path":"$.x","message":"bad\\nvalue"}]}'
    result, _ = run(monkeypatch, capsys, '{"$schema":"s","x":0}', "--format", "json", output=output)
    assert json.loads(result.out) == [{"file": "reported.json", "line": 1, "column": 16, "message": "bad value", "path": "$.x"}]


@pytest.mark.parametrize("output", ["not json", "", " ", "{"])
def test_bad_validator_output_is_silent(monkeypatch, capsys, output):
    result, calls = run(monkeypatch, capsys, '{"$schema":"s"}', output=output)
    assert result.out == "" and result.err == ""
    assert not Path(calls[0][0][-1]).exists()


@pytest.mark.parametrize("exception", [FileNotFoundError("missing"), subprocess.TimeoutExpired("cmd", 1)])
def test_failures_clean_up_temp(monkeypatch, capsys, exception):
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO('{"$schema":"s"}'))
    paths = []

    def validator(command, **kwargs):
        paths.append(Path(command[-1]))
        raise exception

    monkeypatch.setattr(cli.subprocess, "run", validator)
    assert cli.main(["input.json"]) == 0
    assert capsys.readouterr().out == ""
    assert not paths[0].exists()


def test_file_fallback_is_explicit(monkeypatch, capsys, tmp_path):
    path = tmp_path / "input.json"
    path.write_text('{"$schema":"file-schema"}', encoding="utf-8")
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO(""))
    calls = []
    monkeypatch.setattr(cli.subprocess, "run", lambda cmd, **kw: calls.append(cmd) or subprocess.CompletedProcess(cmd, 0, "{}", ""))
    assert cli.main([str(path)]) == 0
    assert not calls
    assert cli.main([str(path), "--file", "--no-stdin-schema-check"]) == 0
    assert calls[0][5] == str(path.parent / "file-schema")
    assert capsys.readouterr().out == ""


def test_find_binary_in_isolated_python_environment(monkeypatch, tmp_path):
    validator = tmp_path / "check-jsonschema"
    validator.write_text("", encoding="utf-8")
    validator.chmod(0o755)
    monkeypatch.setattr(cli.sys, "executable", str(tmp_path / "python"))
    monkeypatch.setenv("PATH", "")
    assert cli.find_binary(None) == str(validator)


def test_installed_cli_with_real_validator(tmp_path):
    executable = Path(sys.executable).parent / "efm-jsonschema-lint"
    validator = Path(sys.executable).parent / "check-jsonschema"
    if not executable.exists() or not validator.exists():
        pytest.skip("installed CLI and check-jsonschema required")
    schema = tmp_path / "schema.json"
    schema.write_text(json.dumps({"properties": {"x": {"anyOf": [
        {"type": "integer"}, {"type": "boolean"}
    ]}}}), encoding="utf-8")
    result = subprocess.run(
        [str(executable), "--schema", str(schema), "editor.jsonc"],
        input='{\n "x": "bad" // comment\n}', capture_output=True, text=True, timeout=30, check=False,
        env={**os.environ, "PATH": ""},
    )
    assert result.returncode == 0 and result.stderr == ""
    lines = result.stdout.splitlines()
    assert len(lines) == 3
    assert all(line.startswith("editor.jsonc:2:2: ") and line.endswith(" ($.x)") for line in lines)
    assert any("not valid under any" in line for line in lines)
    assert any("integer" in line for line in lines)
    assert any("boolean" in line for line in lines)


def test_relative_extracted_schema_uses_document_directory(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO('{"$schema":"schema.json"}'))
    calls = []
    monkeypatch.setattr(cli.subprocess, "run", lambda cmd, **kw: calls.append(cmd) or subprocess.CompletedProcess(cmd, 0, "{}", ""))
    assert cli.main([str(tmp_path / "nested" / "document.json")]) == 0
    assert calls[0][5] == str(tmp_path / "nested" / "schema.json")
    assert capsys.readouterr().out == ""


def test_real_validator_control_characters_in_key(tmp_path):
    executable = Path(sys.executable).parent / "efm-jsonschema-lint"
    validator = Path(sys.executable).parent / "check-jsonschema"
    if not executable.exists() or not validator.exists():
        pytest.skip("installed CLI and check-jsonschema required")
    schema = tmp_path / "schema.json"
    schema.write_text(json.dumps({"properties": {"a\nb": {"type": "integer"}}}), encoding="utf-8")
    result = subprocess.run(
        [str(executable), "--schema", str(schema), "--check-jsonschema-bin", str(validator), "editor.json"],
        input='{\n "a\\nb": "bad"\n}', capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == 0 and result.stderr == ""
    lines = result.stdout.splitlines()
    assert len(lines) == 1
    assert lines[0].startswith("editor.json:2:2: ")
    assert lines[0].endswith(r" ($['a\u000ab'])")
