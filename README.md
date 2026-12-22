# efm-jsonschema-lint

A JSON/JSONC Schema linter adapter for efm-langserver. It reads unsaved editor
content from stdin, invokes `check-jsonschema`, and reports diagnostics against
the editor's filename.

## Installation

```sh
pipx install efm-jsonschema-lint
# Or: python -m pip install efm-jsonschema-lint
```

Python 3.11 or newer is required. Install `check-jsonschema` (>=0.40.0,<1)
separately, using whichever method you prefer (pipx, uv, mise, your system
package manager, ...). For development, use
`python -m pip install -e '.[test]'` and `python -m pytest`.

## Usage

```sh
cat example.json | efm-jsonschema-lint example.json
efm-jsonschema-lint --file example.json </dev/null
cat example.jsonc | efm-jsonschema-lint --schema ./schema.json example.jsonc
```

The positional filename is used only for diagnostics unless `--file` is set:
that option reads the file when stdin is empty or a terminal. Without
`--schema`, the top-level `$schema` selects a local file or URL.
An extracted relative schema path is resolved from the reported document's
directory; a relative `--schema` argument is resolved from the working directory.
`--no-stdin-schema-check` disables extracting `$schema` from stdin; pass
`--schema` to validate stdin in that mode. Invalid JSON/JSONC or a missing
schema produces no diagnostics, leaving syntax errors to a JSON language server.
Comments are replaced with spaces before validation so line and column
positions remain unchanged. Trailing commas are not supported.

Other options:

* `--check-jsonschema-bin PATH`: select a validator executable. Otherwise the
  adapter searches PATH, the running Python environment, then configured
  virtualenv, uv and mise locations, and `~/.local/bin`.
* `--timeout SECONDS`: limit the entire validator process, including schema
  downloads (default 30 seconds).
* `--format json`: output a JSON array with `file`, `line`, `column`, `message`
  and `path` fields instead of efm-format lines.
* `--verbose`: log operational details to stderr; `--debug-log PATH` writes
  them to a file instead. Logs may contain schema paths and validator stderr.
* `--version`: print the version.

Validator failures, malformed output, timeouts and missing binaries are silent
unless logging is enabled. Linting exits successfully, including when schema
diagnostics are found. CLI argument errors still return a nonzero exit code.

## efm-langserver

In `~/.config/efm-langserver/config.yaml`:

```yaml
version: 2
root-markers:
  - .git/
tools:
  json-schema: &json-schema
    lint-command: 'efm-jsonschema-lint "${INPUT}"'
    lint-stdin: true
    lint-ignore-exit-code: true
    lint-formats:
      - '%f:%l:%c: %m'
languages:
  json:
    - <<: *json-schema
  jsonc:
    - <<: *json-schema
```

Ensure efm can find the installed command in its PATH. Paths containing a colon
may require editor-specific errorformat configuration.

## Helix

Use the efm configuration above and add to `~/.config/helix/languages.toml`:

```toml
[language-server.efm]
command = "efm-langserver"

[[language]]
name = "json"
language-servers = ["vscode-json-language-server", "efm"]

[[language]]
name = "jsonc"
language-servers = ["vscode-json-language-server", "efm"]
```

The JSON language server is optional but provides syntax diagnostics and other
editor features. `vscode-json-languageserver` and `check-jsonschema` may use
different JSON Schema draft support or schema associations, including Draft
2020-12; this can lead to duplicate or conflicting diagnostics. If necessary,
disable schema validation in the JSON language server while retaining its
syntax support, or use efm alone for schema validation.
