import argparse
import ast
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import __version__

LOG = logging.getLogger("efm_jsonschema_lint")
LINE_END = re.compile(r"[\r\n]")


def strip_comments(text):
    """Replace JSONC comments with spaces, preserving offsets and line breaks."""
    result = list(text)
    i = 0
    in_string = False
    escaped = False
    while i < len(text):
        char = text[i]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            i += 1
        elif char == '"':
            in_string = True
            i += 1
        elif text[i : i + 2] in ("//", "/*"):
            block = text[i + 1] == "*"
            if block:
                end = text.find("*/", i + 2)
            else:
                line_end = LINE_END.search(text, i + 2)
                end = line_end.start() if line_end else -1
            if block and end == -1:
                raise ValueError("Unterminated block comment")
            end = end + 2 if block else (len(text) if end == -1 else end)
            for pos in range(i, end):
                if text[pos] not in "\r\n":
                    result[pos] = " "
            i = end
        else:
            i += 1
    return "".join(result)


def positions(text):
    """Index the location of each value, using its key for object members."""
    decoder = json.JSONDecoder()
    result = {}

    def whitespace(i):
        while i < len(text) and text[i] in " \t\r\n":
            i += 1
        return i

    def visit(i, path, location=None):
        i = whitespace(i)
        result[path] = i if location is None else location
        if text[i] == "{":
            i = whitespace(i + 1)
            while text[i] != "}":
                key_start = i
                key, i = decoder.raw_decode(text, i)
                i = whitespace(i)
                i = visit(i + 1, path + (key,), key_start)
                i = whitespace(i)
                if text[i] != ",":
                    break
                i = whitespace(i + 1)
            return i + 1
        if text[i] == "[":
            i = whitespace(i + 1)
            index = 0
            while text[i] != "]":
                i = visit(i, path + (index,))
                index += 1
                i = whitespace(i)
                if text[i] != ",":
                    break
                i = whitespace(i + 1)
            return i + 1
        return decoder.raw_decode(text, i)[1]

    visit(0, ())
    return result


def parse_path(path):
    if isinstance(path, list):
        return path
    if not isinstance(path, str):
        raise ValueError("Invalid path")
    if path.startswith("#"):
        path = unquote(path[1:])
    if path.startswith("/"):
        return [
            part.replace("~1", "/").replace("~0", "~") for part in path[1:].split("/")
        ]
    if path in ("", "$", "#"):
        return []
    if not path.startswith("$"):
        raise ValueError("Invalid path")
    parts = []
    i = 1
    while i < len(path):
        if path[i] == ".":
            match = re.match(r"\.([^.\[\]]+)", path[i:])
            if not match:
                raise ValueError("Invalid path")
            parts.append(match.group(1))
            i += len(match.group(0))
        elif path[i] == "[":
            i += 1
            if i < len(path) and path[i] in "\"'":
                start = i
                quote = path[i]
                i += 1
                while i < len(path):
                    if path[i] == "\\":
                        i += 2
                    elif path[i] == quote:
                        i += 1
                        break
                    else:
                        i += 1
                try:
                    # jsonschema's paths may contain literal control characters.
                    literal = "".join(
                        f"\\u{ord(char):04x}" if ord(char) < 32 else char
                        for char in path[start:i]
                    )
                    value = ast.literal_eval(literal)
                except (ValueError, SyntaxError):
                    raise ValueError("Invalid quoted key") from None
                if not isinstance(value, str):
                    raise ValueError("Invalid quoted key")
                parts.append(value)
            else:
                match = re.match(r"\d+", path[i:])
                if not match:
                    raise ValueError("Invalid index")
                parts.append(int(match.group(0)))
                i += len(match.group(0))
            if i >= len(path) or path[i] != "]":
                raise ValueError("Invalid path")
            i += 1
        else:
            raise ValueError("Invalid path")
    return parts


def locate(path, document, index, text):
    try:
        current = document
        keys = []
        for part in parse_path(path):
            if isinstance(current, list):
                if isinstance(part, bool) or not str(part).isdigit():
                    raise ValueError("Invalid array index")
                part = int(part)
                current = current[part]
            elif isinstance(current, dict) and isinstance(part, str):
                current = current[part]
            else:
                raise ValueError("Invalid path")
            keys.append(part)
        offset = index[tuple(keys)]
        line = 1
        line_start = 0
        for match in re.finditer(r"\r\n|\r|\n", text[:offset]):
            line += 1
            line_start = match.end()
        return line, offset - line_start + 1
    except (ValueError, KeyError, IndexError, TypeError):
        return 1, 1


def unpack_errors(output):
    def walk(item, inherited_path="$"):
        if isinstance(item, list):
            for child in item:
                yield from walk(child, inherited_path)
        elif isinstance(item, dict):
            path = item.get("path", inherited_path)
            if isinstance(item.get("message"), str):
                yield path, item["message"]
            for key in ("errors", "context", "sub_errors"):
                if key in item:
                    yield from walk(item[key], path)

    yield from walk(output)


def find_binary(explicit):
    if explicit:
        return explicit
    found = shutil.which("check-jsonschema")
    if found:
        return found
    found = shutil.which("check-jsonschema", path=str(Path(sys.executable).parent))
    if found:
        return found
    candidates = []
    for env in ("VIRTUAL_ENV", "UV_TOOL_BIN_DIR", "MISE_DATA_DIR"):
        if os.environ.get(env):
            base = Path(os.environ[env])
            candidates.append(
                base
                / (
                    "installs/check-jsonschema/latest/bin"
                    if env == "MISE_DATA_DIR"
                    else "bin"
                    if env == "VIRTUAL_ENV"
                    else ""
                )
                / "check-jsonschema"
            )
    candidates.append(Path.home() / ".local/bin/check-jsonschema")
    return next(
        (
            str(path)
            for path in candidates
            if path.is_file() and os.access(path, os.X_OK)
        ),
        "check-jsonschema",
    )


def positive_float(value):
    try:
        result = float(value)
        if not 0 < result < float("inf"):
            raise ValueError
        return result
    except ValueError:
        raise argparse.ArgumentTypeError("must be a positive finite number") from None


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Adapt check-jsonschema diagnostics for efm-langserver"
    )
    parser.add_argument("file_path", help="filename to report in diagnostics")
    parser.add_argument(
        "--file", action="store_true", help="read file_path if stdin is empty or a TTY"
    )
    parser.add_argument("--check-jsonschema-bin", metavar="PATH")
    parser.add_argument("--schema", help="schema URL or path")
    parser.add_argument("--format", choices=("efm", "json"), default="efm")
    parser.add_argument(
        "--no-stdin-schema-check",
        action="store_true",
        help="do not extract $schema from stdin",
    )
    parser.add_argument("--timeout", type=positive_float, default=30)
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--debug-log", metavar="PATH")
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args(argv)
    handler = None
    if args.verbose or args.debug_log:
        try:
            handler = (
                logging.FileHandler(args.debug_log, encoding="utf-8")
                if args.debug_log
                else logging.StreamHandler()
            )
            LOG.addHandler(handler)
            LOG.setLevel(logging.DEBUG)
            LOG.propagate = False
        except OSError as exc:
            print(f"Cannot open debug log: {exc}", file=sys.stderr)
    try:
        try:
            text = "" if sys.stdin.isatty() else sys.stdin.read()
            from_stdin = bool(text)
            if not text and args.file:
                text = Path(args.file_path).read_text(encoding="utf-8")
            clean = strip_comments(text)
            document = json.loads(clean)
            schema = args.schema
            if (
                schema is None
                and not (from_stdin and args.no_stdin_schema_check)
                and isinstance(document, dict)
            ):
                schema = document.get("$schema")
                if (
                    isinstance(schema, str)
                    and schema
                    and schema != "-"
                    and not urlsplit(schema).scheme
                    and not os.path.isabs(schema)
                ):
                    schema = str(Path(args.file_path).absolute().parent / schema)
            if not isinstance(schema, str) or not schema or schema == "-":
                return 0
            index = positions(clean)
        except (OSError, UnicodeError, ValueError, RecursionError) as exc:
            LOG.debug("Cannot read or parse document: %s", exc)
            return 0

        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", suffix=".json", delete=False
            ) as temp:
                temp_path = temp.name
                temp.write(clean)
            command = [
                find_binary(args.check_jsonschema_bin),
                "-v",
                "-o",
                "json",
                "--schemafile",
                schema,
                temp_path,
            ]
            LOG.debug("Running validator: %r", command)
            process = subprocess.run(
                command,
                check=False,
                capture_output=True,
                text=True,
                timeout=args.timeout,
                stdin=subprocess.DEVNULL,
            )
            LOG.debug(
                "Validator exit code: %s; stderr: %s",
                process.returncode,
                process.stderr,
            )
            output = json.loads(process.stdout)
            diagnostics = []
            seen = set()
            for path, message in unpack_errors(output):
                line, column = locate(path, document, index, clean)
                message = " ".join(message.splitlines())
                identity = (line, column, message)
                if identity in seen:
                    continue
                seen.add(identity)
                diagnostics.append(
                    {
                        "file": args.file_path,
                        "line": line,
                        "column": column,
                        "message": message,
                        "path": path,
                    }
                )
            if args.format == "json":
                print(json.dumps(diagnostics, ensure_ascii=False))
            else:
                for diagnostic in diagnostics:
                    path = str(diagnostic["path"])
                    path = "".join(
                        f"\\u{ord(char):04x}" if ord(char) < 32 else char
                        for char in path
                    )
                    print(
                        f"{args.file_path}:{diagnostic['line']}:{diagnostic['column']}: {diagnostic['message']} ({path})"
                    )
        except (
            OSError,
            UnicodeError,
            ValueError,
            subprocess.SubprocessError,
            RecursionError,
        ) as exc:
            LOG.debug("Validator failed: %s", exc)
        finally:
            if temp_path:
                try:
                    os.unlink(temp_path)
                except OSError as exc:
                    LOG.debug("Cannot remove temporary file: %s", exc)
        return 0
    finally:
        if handler:
            LOG.removeHandler(handler)
            handler.close()
