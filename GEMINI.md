# Burrow

The Burrow MCP server provides read-only access to Apache YARN, Spark, Burrow, ResourceManager, and NodeManager data.

## Rules

- Use the Burrow MCP tools for Burrow data. Do not guess values.
- Never claim that a write, restart, kill, or configuration change happened. The tools are read-only.
- Start with `burrow_health` when connectivity is unclear.
- Use `burrow_list_apps` to find applications, then `burrow_get_app`, `burrow_list_attempts`, and `burrow_list_containers`.
- Use `burrow_list_log_files` and `burrow_read_log` for container logs.
- Use `burrow_yarn_get`, `burrow_spark_get`, `burrow_rm_get`, `burrow_nm_get`, or `burrow_logs_get` for other read-only endpoints.
- Use `burrow_download` for large or binary files.

## Proxy authentication

If a call fails with HTTP 407, the proxy rejected the user name or password. Tell the user to run `gemini extensions config burrow` and update the proxy password. For a standalone install, tell the user to run `burrow-mcp credentials set proxy`.

## Loaded skills

- `burrow-triage` for failed or stuck applications.
- `burrow-cluster-health` for cluster, queue, node, and scheduler checks.
