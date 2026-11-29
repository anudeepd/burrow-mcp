# burrow-mcp

Read-only MCP server for Burrow. It can run as a local stdio process or as a
remote Streamable HTTP service. The server calls the Burrow HTTP API and uses
the system `curl` binary as the outbound transport.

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

## Configure

`BURROW_BASE_URL` is required. It is the browser-facing Burrow URL, including
any reverse-proxy path prefix.

| Variable | Purpose |
| --- | --- |
| `BURROW_BASE_URL` | Burrow base URL, for example `https://burrow.example.com`. |
| `BURROW_PROXY_URL` | Explicit HTTP or HTTPS proxy URL. |
| `BURROW_PROXY_USERNAME` | Proxy user name. |
| `BURROW_PROXY_AUTH` | `basic`, `none`, `negotiate`, or `ntlm`. Defaults to `basic` when a user name is set, otherwise `none`. Use `negotiate` or `ntlm` only when the proxy uses Windows integrated authentication. |
| `BURROW_PROXY_PASSWORD` | Proxy password. Takes priority over the other password sources. |
| `BURROW_PROXY_PASSWORD_FILE` | Private file containing the proxy password. |
| `BURROW_AUTHORIZATION` | Optional complete site-auth header value, for example `Basic ...`. |
| `BURROW_CA_BUNDLE` | Optional CA bundle passed to curl with `--cacert`. |
| `BURROW_TIMEOUT_SECONDS` | Request timeout. Defaults to 30. |
| `BURROW_MAX_LOG_BYTES` | Maximum log bytes per request. Defaults to 1 MiB. |
| `BURROW_DOWNLOAD_DIR` | Local download directory. Defaults to `~/Downloads/burrow-mcp`. |
| `BURROW_MAX_DOWNLOAD_BYTES` | Maximum download size. Defaults to 500 MiB. |
| `BURROW_DOWNLOAD_TIMEOUT_SECONDS` | Download timeout. Defaults to 300 seconds. |

The proxy password lookup order is environment, password file, native OS store,
then the fallback private config file.

Store the password in the native OS store:

```sh
burrow-mcp credentials set proxy
burrow-mcp credentials status proxy
burrow-mcp credentials clear proxy
```

The credential account is always `proxy`. The proxy user name is still sent to
the proxy from `BURROW_PROXY_USERNAME`; it is not part of the storage key.

The macOS backend uses `/usr/bin/security` generic-password items with service
`burrow-mcp` and account `proxy`.

The Windows backend encrypts the credential with Windows DPAPI and writes
`%APPDATA%\burrow-mcp\credentials.dpapi`. It does not depend on Credential
Manager being enabled or unlocked. Only the same Windows user profile can
decrypt the file.

The Linux backend uses `secret-tool` from libsecret when it is installed and a
Secret Service session is running. Install `libsecret-tools` on Debian/Ubuntu or
the equivalent libsecret package on your distribution. Without a Secret
Service, it falls back to the private file.

When no native store is available, the fallback file is
`$XDG_CONFIG_HOME/burrow-mcp/credentials.json` or
`~/.config/burrow-mcp/credentials.json` on macOS or Linux, and
`%APPDATA%\burrow-mcp\credentials.json` on Windows. The POSIX file must have mode
0600. The CLI creates it with mode 0600 and reports a clear error if the mode is
too open.

## Run

```sh
BURROW_BASE_URL=https://burrow.example.com \
BURROW_PROXY_URL=http://proxy.example.com:8080 \
BURROW_PROXY_USERNAME=you \
BURROW_PROXY_AUTH=basic \
burrow-mcp serve
```

`burrow-mcp` without a subcommand also runs the stdio MCP server.

To host the MCP on a server behind a reverse proxy:

```sh
BURROW_BASE_URL=http://127.0.0.1:8080 \
burrow-mcp serve \
  --http \
  --host 127.0.0.1 \
  --port 8090 \
  --path /burrow-mcp/mcp \
  --public-url https://uat-server.example.com/burrow-mcp
```

`--public-url` is the external base URL used for streamed download links. The
server binds to loopback by default. The reverse proxy should terminate TLS,
require authentication, and route both `/burrow-mcp/mcp` and
`/burrow-mcp/download`. The `/healthz` endpoint is unauthenticated by the
process and should be checked through the reverse proxy.

The RHEL8 host calls Burrow directly, so no corporate proxy settings belong in
the RHEL8 service environment for this deployment.

Check configuration and both API probes:

```sh
burrow-mcp doctor
burrow-mcp doctor --json
```

The doctor command redacts secrets and exits 0 only when both API probes return
valid JSON.

## Gemini CLI

Remote server example:

```json
{
  "mcpServers": {
    "burrow": {
      "httpUrl": "https://uat-server.example.com/burrow-mcp/mcp",
      "timeout": 60000
    }
  }
}
```

The user's machine should reach that URL through the corporate proxy:

```sh
export HTTPS_PROXY=http://beyondcoprpxyuat.dbs.com:8080
gemini
```

The proxy credentials stay in the local proxy configuration or local credential
helper. They are not sent to the RHEL8 service. The reverse proxy must
separately authenticate or allowlist the MCP endpoint.

Local stdio example:

```json
{
  "mcpServers": {
    "burrow": {
      "command": "/Users/you/.venvs/burrow-mcp/bin/burrow-mcp",
      "args": ["serve"],
      "env": {
        "BURROW_BASE_URL": "https://burrow.example.com",
        "BURROW_PROXY_URL": "http://proxy.example.com:8080",
        "BURROW_PROXY_USERNAME": "you",
        "BURROW_PROXY_AUTH": "basic"
      }
    }
  }
}
```

Windows example:

```json
{
  "mcpServers": {
    "burrow": {
      "command": "C:\\Users\\you\\.venvs\\burrow-mcp\\Scripts\\burrow-mcp.exe",
      "args": ["serve"],
      "env": {
        "BURROW_BASE_URL": "https://burrow.example.com",
        "BURROW_PROXY_URL": "http://proxy.example.com:8080",
        "BURROW_PROXY_USERNAME": "you",
        "BURROW_PROXY_AUTH": "basic"
      }
    }
  }
}
```

If Gemini CLI cannot use the corporate proxy for remote HTTP MCP, use the
stdio bridge as a fallback. It still needs the wheel on the user's machine, but
its outbound request is made by `curl`, so it uses the same proxy behavior as a
working command-line test:

```json
{
  "mcpServers": {
    "burrow": {
      "command": "/Users/you/.venvs/burrow-mcp/bin/burrow-mcp",
      "args": [
        "bridge",
        "--url",
        "http://uat-server.example.com:8989/mcp"
      ],
      "env": {
        "BURROW_PROXY_URL": "http://beyondcoprpxyuat.dbs.com:8080",
        "BURROW_PROXY_USERNAME": "you",
        "BURROW_PROXY_AUTH": "basic"
      }
    }
  }
}
```

Store the proxy password with `burrow-mcp credentials set proxy` or provide
`BURROW_PROXY_PASSWORD_FILE`.

Store the proxy password before starting a local stdio Gemini CLI. Leave
`BURROW_PROXY_PASSWORD` out of the MCP configuration unless you accept that the
Gemini CLI config file will hold the secret.

## Tools

| Tool | Burrow endpoint |
| --- | --- |
| `burrow_health` | `GET /api/healthz` |
| `burrow_system` | `GET /api/system` |
| `burrow_meta` | `GET /api/meta` |
| `burrow_list_apps` | `GET /api/yarn/apps?window=1` |
| `burrow_get_app` | `GET /api/yarn/apps/{app_id}` |
| `burrow_list_attempts` | `GET /api/yarn/apps/{app_id}/appattempts` |
| `burrow_list_containers` | `GET /api/yarn/apps/{app_id}/appattempts/{attempt_id}/containers` |
| `burrow_list_log_files` | `GET /api/logs/containers/{container_id}` |
| `burrow_read_log` | `GET /api/logs/containers/{container_id}/files/{file}` |
| `burrow_yarn_get` | Any read-only `GET /api/yarn/{path}` |
| `burrow_spark_get` | Any read-only `GET /api/spark/{path}` |
| `burrow_rm_get` | Any read-only `GET /api/rm/{path}` |
| `burrow_nm_get` | Any read-only `GET /api/nm/{path}` |
| `burrow_logs_get` | Any read-only `GET /api/logs/{path}` |
| `burrow_download` | Return a short-lived streamed download URL |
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
Use `burrow_download` for large artifacts such as Spark event-log ZIPs. In
remote HTTP mode it returns a short-lived URL under `/download`; the URL streams
the response to the user and is protected by the reverse proxy. The server
stages the response in a temporary directory and removes it after the stream
finishes. Local stdio mode retains the original behavior of saving a file on the
machine running the MCP.

Application, attempt, and container IDs must match
`[A-Za-z0-9_:.-]+`. Log file names must be safe single path segments. The
`burrow_list_apps` limit is clamped to 1 through 1000.

`burrow_read_log` defaults to the last 20000 bytes. Pass `tail` alone, or pass
`offset` and `length` together. You cannot combine `tail` with `offset` or
`length`. Requests are capped by `BURROW_MAX_LOG_BYTES`.

The log result includes the decoded `text`, the response `status`, and all
`x-burrow-log-*` response headers. Tool text is capped at 200000 characters and
marked with `truncated: true` when the cap is reached.

## Security

Curl reads request URLs, headers, proxy settings, and credentials from a
temporary config file with mode 0600. Secrets are not placed in curl process
arguments. The proxy password is read for each request and read again on a 407
before one retry. The process writes protocol frames to stdout and diagnostics
to stderr. Errors redact the proxy password and authorization header.

When storing a password in macOS Keychain, the one-time `security
add-generic-password` command receives the password as an argument. The stored
copy is protected by Keychain. The MCP request path never reads that argument
form.

A Windows DPAPI file is machine-local and user-bound. Copying it to another
account or machine will not decrypt. The fallback `credentials.json` file is
plaintext and only used when the OS store is unavailable.

The server exposes no Burrow write operations. In stdio mode, `burrow_download`
writes only to the local download directory. In HTTP mode, it stages the
response in a private temporary directory and removes it after streaming.
Download URLs are HMAC-signed and expire after five minutes. The reverse proxy
must protect both the MCP endpoint and the download endpoint.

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
Python 3.9 and 3.12. The Windows job includes a real DPAPI round-trip test. The
workflow is ready for the repository once it is pushed to GitHub.

