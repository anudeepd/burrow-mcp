---
name: burrow-cluster-health
description: Use when the user asks about YARN cluster health, queues, nodes, scheduler state, Spark services, or recent errors through Burrow.
---

# Burrow cluster health

Use only the read-only Burrow MCP tools. Report numbers with units and the collection time when the tool provides it.

## Checks

1. Call `burrow_health` and `burrow_system` for Burrow and service status.
2. Call `burrow_meta` for version and runtime details.
3. Call `burrow_yarn_get` with `path="info"` and `path="metrics"` for ResourceManager cluster values.
4. Call `burrow_yarn_get` with `path="nodes"` for node state.
5. Call `burrow_yarn_get` with `path="scheduler"` for queue state.
6. Call `burrow_yarn_get` with `path="apps"` and a narrow `query` for application counts. Example: `{"states":"RUNNING","limit":"20"}`.
7. Call `burrow_rm_get` with `path="jmx"` and `query={"qry":"Hadoop:*"}` for JVM and service values.
8. Call `burrow_events` for a short event snapshot when the user asks about recent activity.

## Report

- Separate cluster-wide values from per-queue or per-node values.
- Name the source tool and path for each number.
- State when a value is missing or the endpoint returned an error.
- Do not infer a cause from one metric. Ask for the time window or compare with a second metric.

## Proxy failures

If a call returns HTTP 407, tell the user to run `gemini extensions config burrow` and update the proxy password. For a standalone install, tell the user to run `burrow-mcp credentials set proxy`.
