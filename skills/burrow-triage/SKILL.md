---
name: burrow-triage
description: Use when a YARN or Spark application failed, is stuck, or needs log diagnosis through Burrow. Walks the application, attempts, containers, and logs.
---

# Burrow application triage

Use only the read-only Burrow MCP tools. Do not claim that a job was killed, restarted, or changed.

## Steps

1. Call `burrow_health` when connectivity is unclear.
2. Call `burrow_list_apps` with `states="FAILED"` or `states="KILLED"`. Use `limit=20` and page with `offset` when needed.
3. Call `burrow_get_app` for the selected application. Read `state`, `finalStatus`, and `diagnostics`.
4. Call `burrow_list_attempts` for the application. Identify the latest attempt and any failed attempt.
5. Call `burrow_list_containers` for the selected attempt. Start with `limit=50`. If `hasMore` is true, page with `offset`.
6. Call `burrow_list_log_files` for each relevant container.
7. Call `burrow_read_log` for the file that holds the failure. Start with the default tail. Use `offset` and `length` only when you need earlier bytes.
8. For Spark failures, call `burrow_spark_get` with the application id and the `jobs`, `stages`, or `sql` path.

## Report

- Application id, name, state, and final status.
- The attempt and container that failed.
- The exact log lines that support the cause.
- Whether the cause is confirmed by a log, or still a hypothesis.

## Proxy failures

If a call returns HTTP 407, the proxy rejected the credentials. Tell the user to run `gemini extensions config burrow` and update the proxy password. For a standalone install, tell the user to run `burrow-mcp credentials set proxy`.

Do not retry the same tool call more than once after a 407.
