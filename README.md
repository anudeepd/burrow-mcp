# burrow-mcp

Read-only MCP server for Burrow. It runs as a local stdio process. It calls the
Burrow HTTP API and uses the system `curl` binary as the outbound transport, so
the corporate proxy behavior matches a normal `curl` command.

The package uses only the Python standard library and Python 3.9 or later. It
does not modify or import the Burrow repository.

## Install

Build the wheel from this directory:

```sh
python3 -m pip wheel --no-deps --no-build-isolation --wheel-dir dist .
```

Install it into a dedicated environment:

```sh
python3 -m venv ~/.venvs/burrow-mcp
~/.venvs/burrow-mcp/bin/pip install dist/burrow_mcp-0.1.0-py3-none-any.whl
~/.venvs/burrow-mcp/bin/burrow-mcp --version
```

The wheel is the only artifact. Setup writes the Gemini CLI entry from the
Python interpreter in this environment. It also installs the Burrow Gemini
extension with skills, commands, hooks, context, and the download policy. No
separate extension install is needed.

## Setup

Run the setup command one time:

```sh
~/.venvs/burrow-mcp/bin/burrow-mcp setup
```

Run the command as the same user account that runs the MCP client. The native
credential stores are bound to that account.

Setup also writes the Burrow MCP server to the user Gemini settings file. It
uses the Python interpreter that runs setup, so the entry points at the same
virtual environment.

```json
{
  "mcpServers": {
    "burrow": {
      "command": "/Users/you/.venvs/burrow-mcp/bin/python",
      "args": ["-m", "burrow_mcp", "serve"]
    }
  }
}
```

The file is `~/.gemini/settings.json`. Set `GEMINI_CLI_HOME` to use a different
Gemini home directory. Setup merges the entry and keeps every other server and
setting. Restart Gemini CLI after setup.

Gemini CLI can disable user-level MCP servers in folders it does not trust. If
`burrow-mcp doctor` reports `folder trust: untrusted`, trust the folder in
Gemini CLI, start it with `--skip-trust`, or set
`GEMINI_CLI_TRUST_WORKSPACE=true` for that session. The doctor check reads the
same trust file and environment variables as Gemini CLI. If you trusted the
folder through the IDE instead, doctor can still report it as untrusted.

Pass `--no-gemini` when you do not use Gemini CLI.

The command asks for these values:

| Prompt | Purpose |
| --- | --- |
| Burrow base URL | Browser-facing Burrow URL, including any path prefix. |
| Proxy URL | HTTP or HTTPS proxy URL. Leave empty when no proxy is needed. |
| Proxy user name | User name for the proxy. Leave empty when the proxy needs no user name. |
| Proxy auth mode | `basic`, `none`, `negotiate`, or `ntlm`. The default is `basic` when a user name is present. |
| Proxy password | Asked only for `basic` or `ntlm`. The password is not echoed. |

The command writes the non-secret settings to a configuration file. The file
has mode 0600 on macOS and Linux. The file contains no password.

The configuration file is:

- `$XDG_CONFIG_HOME/burrow-mcp/config.json` or `~/.config/burrow-mcp/config.json`
  on macOS and Linux.
- `%APPDATA%\burrow-mcp\config.json` on Windows.

The proxy password goes to the native credential store:

- macOS Keychain.
- Windows DPAPI, bound to the current user profile.
- Linux Secret Service through `secret-tool` from libsecret.

If no native store is available, setup stops and prints instructions. Use
`--allow-plaintext-fallback` only when you accept a private plaintext file with
mode 0600. You can also use `BURROW_PROXY_PASSWORD_FILE` with a private file.

To change only the password later:

```sh
burrow-mcp credentials set proxy
burrow-mcp credentials status proxy
burrow-mcp credentials clear proxy
```

`credentials set` uses the native store. If no native store is available, it
stops. Pass `--allow-plaintext-fallback` to permit the private plaintext file.

## Environment overrides

Environment variables override values from the configuration file. They are
optional for normal use.

| Variable | Purpose |
| --- | --- |
| `BURROW_BASE_URL` | Burrow base URL. |
| `BURROW_PROXY_URL` | Explicit HTTP or HTTPS proxy URL. |
| `BURROW_PROXY_USERNAME` | Proxy user name. |
| `BURROW_PROXY_AUTH` | `basic`, `none`, `negotiate`, or `ntlm`. |
| `BURROW_PROXY_PASSWORD` | Proxy password. Takes priority over the password file and credential store. |
| `BURROW_PROXY_PASSWORD_FILE` | Private file containing the proxy password. |
| `BURROW_AUTHORIZATION` | Optional complete site-auth header value, for example `Basic ...`. |
| `BURROW_CA_BUNDLE` | Optional CA bundle passed to curl with `--cacert`. |
| `BURROW_TIMEOUT_SECONDS` | Request timeout. Defaults to 30. |
| `BURROW_MAX_LOG_BYTES` | Maximum log bytes per request. Defaults to 1 MiB. |
| `BURROW_DOWNLOAD_DIR` | Local download directory. Defaults to `~/Downloads/burrow-mcp`. |
| `BURROW_MAX_DOWNLOAD_BYTES` | Maximum download size. Defaults to 500 MiB. |
| `BURROW_DOWNLOAD_TIMEOUT_SECONDS` | Download timeout. Defaults to 300 seconds. |

The proxy password lookup order is environment, password file, native store,
then the fallback private file.

## Run

Check the configuration, the Gemini folder trust and enablement state, the
installed extension and hooks, and both API probes:

```sh
burrow-mcp doctor
burrow-mcp doctor --json
```

The doctor command redacts secrets. It exits 0 only when the Gemini checks pass
and both API probes return valid JSON. The Gemini checks cover the current
folder's trust state, the MCP server and extension enablement, the server
handshake and every tool definition, the installed extension manifest and
assets, and both hooks. They pass when Gemini is not configured. An installed
extension with a missing name, stale version, missing asset, broken hook, or
unreachable interpreter fails.

Check the Gemini registration:

```sh
gemini extensions validate ~/.gemini/extensions/burrow
gemini mcp list
gemini extensions list
```

`gemini mcp list` shows the Burrow server. `gemini extensions list` shows the
Burrow extension and its skills. In an untrusted folder, `gemini mcp list` marks
the server as `Disabled`.

The MCP client starts the server. You can also start it by hand:

```sh
burrow-mcp serve
```

`burrow-mcp` without a subcommand also runs the stdio MCP server.

## Uninstall

Preview the removal:

```sh
burrow-mcp uninstall --dry-run
```

Remove everything the wheel created:

```sh
burrow-mcp uninstall
```

The command removes:

- The Burrow configuration file.
- The proxy credential from the native store.
- The fallback plaintext credential file.
- The `mcpServers.burrow` entry from `~/.gemini/settings.json`.
- The Gemini settings file when it becomes empty.
- The Burrow Gemini extension directory.
- The Burrow entries from Gemini's extension and MCP enablement files.

The command does not remove the virtual environment or downloads. The virtual
environment belongs to you. Uninstall prints the exact command to delete the
running environment. Use it after the command exits if you want a full cleanup.
For example:

```text
To remove the Python environment, run: rm -rf /Users/you/.venvs/burrow-mcp
```

macOS and Linux:

```sh
rm -rf ~/.venvs/burrow-mcp
rm -rf ~/Downloads/burrow-mcp
```

Windows PowerShell:

```powershell
Remove-Item -Recurse -Force "$env:USERPROFILE\.venvs\burrow-mcp"
Remove-Item -Recurse -Force "$env:USERPROFILE\Downloads\burrow-mcp"
```

The installed extension has no Gemini settings. It reads the wheel configuration
and the proxy credential. There are no extension keychain items to clean.

## MCP client configuration

Setup writes this entry to `~/.gemini/settings.json` automatically. Use the same
block for another MCP client.

macOS and Linux:

```json
{
  "mcpServers": {
    "burrow": {
      "command": "/Users/you/.venvs/burrow-mcp/bin/python",
      "args": ["-m", "burrow_mcp", "serve"]
    }
  }
}
```

Windows:

```json
{
  "mcpServers": {
    "burrow": {
      "command": "C:\\Users\\you\\.venvs\\burrow-mcp\\Scripts\\python.exe",
      "args": ["-m", "burrow_mcp", "serve"]
    }
  }
}
```

The file contains no password. The server reads the configuration file and the
proxy password from the local machine.

## Tools

| Tool | Burrow endpoint |
| --- | --- |
| `burrow_health` | `GET /api/healthz` |
| `burrow_system` | `GET /api/system` |
| `burrow_meta` | `GET /api/meta` |
| `burrow_list_apps` | `GET /api/yarn/apps?window=1` |
| `burrow_get_app` | `GET /api/yarn/apps/{app_id}` |
| `burrow_list_attempts` | `GET /api/yarn/apps/{app_id}/appattempts` |
| `burrow_list_containers` | `GET /api/yarn/apps/{app_id}/appattempts/{attempt_id}/containers` (one page) |
| `burrow_list_log_files` | `GET /api/logs/containers/{container_id}` |
| `burrow_read_log` | `GET /api/logs/containers/{container_id}/files/{file}` |
| `burrow_yarn_get` | Any read-only `GET /api/yarn/{path}` |
| `burrow_spark_get` | Any read-only `GET /api/spark/{path}` |
| `burrow_rm_get` | Any read-only `GET /api/rm/{path}` |
| `burrow_nm_get` | Any read-only `GET /api/nm/{path}` |
| `burrow_logs_get` | Any read-only `GET /api/logs/{path}` |
| `burrow_download` | Download a response to the local download directory |
| `burrow_events` | Bounded snapshot from `GET /api/events` |

The five generic pass-through tools cover every read-only Burrow API surface,
including YARN, Spark, ResourceManager daemon pages and NodeManager pages. Pass
the path relative to the surface and use the `query` object for parameters.

Examples:

```text
burrow_yarn_get path="apps" query={"states":"RUNNING","limit":"20"}
burrow_spark_get path="application_1_1/jobs"
burrow_rm_get path="jmx" query={"qry":"Hadoop:*"}
burrow_nm_get path="node1:8042/containers"
burrow_logs_get path="containers/container_1_1_01_000001/files/stdout"
burrow_download surface="spark" path="application_1_1/logs" filename="event-log.zip"
burrow_events topics=["yarn/metrics"] timeout_seconds=10 max_events=50
```

`burrow_events` is a bounded snapshot, not a permanent streaming connection.
Binary responses up to 100000 bytes are returned as base64 by the read tools.
Use `burrow_download` for large artifacts such as Spark event-log ZIPs. The file
is saved on the machine that runs the MCP server.

Application, attempt, and container IDs must match `[A-Za-z0-9_:.-]+`. Log file
names must be safe single path segments. The `burrow_list_apps` limit is clamped
to 1 through 1000.

`burrow_read_log` defaults to the last 20000 bytes. Pass `tail` alone, or pass
`offset` and `length` together. You cannot combine `tail` with `offset` or
`length`. Requests are capped by `BURROW_MAX_LOG_BYTES`.

## Pagination

| Tool | Page controls | Page metadata |
|---|---|---|
| `burrow_list_apps` | `limit`, `offset` | `window.offset`, `window.limit`, `window.filteredTotal`, `window.total` |
| `burrow_list_containers` | `limit`, `offset` | `offset`, `limit`, `total`, `hasMore` |
| `burrow_read_log` | `tail`, or `offset` plus `length` | Returned `status` and `headers` |
| `burrow_events` | `max_events`, `timeout_seconds` | `truncated` |

`burrow_list_containers` returns 50 containers by default. The limit is clamped
to 1 through 100. Use `hasMore` to decide whether to request another page.

`burrow_list_attempts` and `burrow_list_log_files` return the complete list.
Those lists are small.

The generic `burrow_*_get` tools accept a `query` object. Use the upstream
`offset`, `length`, or `limit` parameters where the endpoint supports them.

The log result includes the decoded `text`, the response `status`, and all
`x-burrow-log-*` response headers. Tool text is capped at 200000 characters and
marked with `truncated: true` when the cap is reached.

## Security

Curl reads request URLs, headers, proxy settings, and credentials from a
temporary config file with mode 0600. Secrets are not placed in curl process
arguments. The proxy password is read for each request and read again on a 407
before one retry. The process writes protocol frames to stdout and diagnostics
to stderr. Errors redact the proxy password and authorization header.

The configuration file contains no password. Setup stores the password in the
native credential store. If the native store is unavailable, setup refuses the
plaintext fallback unless you pass `--allow-plaintext-fallback`.

When storing a password in macOS Keychain, the one-time `security`
`add-generic-password` command receives the password as an argument. The stored
copy is protected by Keychain. The MCP request path never reads that argument
form.

A Windows DPAPI file is machine-local and user-bound. Copying it to another
account or machine will not decrypt. The fallback `credentials.json` file is
plaintext and only used when you permit it.

The server exposes no Burrow write operations. `burrow_download` writes only to
the local download directory.

## Test

```sh
python3 -m pip install -e ".[dev]"
python3 -m ruff check .
python3 -m ruff format --check .
python3 -m unittest discover -s tests -v
```

Tests use loopback HTTP servers and mocks. Native credential tests are opt-in
and use temporary entries. CI runs real macOS Keychain, Linux Secret Service,
and Windows DPAPI round trips.

For a SonarCloud analysis with coverage:

```sh
python3 -m coverage run --source=burrow_mcp -m unittest discover -s tests
python3 -m coverage xml -o coverage/python-coverage.xml
SONAR_TOKEN=... sonar-scanner
```

`.github/workflows/ci.yml` runs the suite on Ubuntu, Windows and macOS for
Python 3.9, 3.12, 3.13 and 3.14. The Windows job includes a real DPAPI
round-trip test. A separate Gemini CLI job installs the wheel into a path with a
space, starts a loopback Burrow server, and runs `scripts/ci_gemini_e2e.py`.
That check validates the extension, the trusted and untrusted folder paths, the
server and extension enablement, both hooks, and a successful `burrow_health`
tool call. `.github/workflows/gemini-latest.yml` runs the same check weekly
against the latest Gemini CLI.
