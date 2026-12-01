"""Tool registry and JSON schemas for the Burrow MCP surface."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable, Dict, Mapping, Optional, Tuple

from .client import BurrowClient
from .errors import ValidationError

MAX_TOOL_TEXT = 200000


def _object_schema(
    properties: Dict[str, Dict[str, Any]],
    required: Optional[list] = None,
) -> Dict[str, Any]:
    schema: Dict[str, Any] = {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    if required:
        schema["required"] = required
    return schema


def _string(description: str, pattern: Optional[str] = None) -> Dict[str, Any]:
    value: Dict[str, Any] = {"type": "string", "description": description}
    if pattern:
        value["pattern"] = pattern
    return value


def _integer(
    description: str, minimum: Optional[int] = None, maximum: Optional[int] = None
) -> Dict[str, Any]:
    value: Dict[str, Any] = {"type": "integer", "description": description}
    if minimum is not None:
        value["minimum"] = minimum
    if maximum is not None:
        value["maximum"] = maximum
    return value


def _validate_value(value: Any, schema: Mapping[str, Any], name: str) -> None:
    expected = schema.get("type")
    if expected == "string":
        if not isinstance(value, str):
            raise ValidationError("{0} must be a string".format(name))
    elif expected == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValidationError("{0} must be an integer".format(name))
        minimum = schema.get("minimum")
        maximum = schema.get("maximum")
        if minimum is not None and value < minimum:
            raise ValidationError("{0} must be at least {1}".format(name, minimum))
        if maximum is not None and value > maximum:
            raise ValidationError("{0} must be at most {1}".format(name, maximum))
    elif expected == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValidationError("{0} must be a number".format(name))
    elif expected == "boolean":
        if not isinstance(value, bool):
            raise ValidationError("{0} must be a boolean".format(name))
    elif expected == "object":
        if not isinstance(value, dict):
            raise ValidationError("{0} must be an object".format(name))
    elif expected == "array":
        if not isinstance(value, list):
            raise ValidationError("{0} must be an array".format(name))


def validate_arguments(schema: Mapping[str, Any], arguments: Mapping[str, Any]) -> None:
    if not isinstance(arguments, dict):
        raise ValidationError("arguments must be an object")
    properties = schema.get("properties", {})
    required = schema.get("required", [])
    if schema.get("additionalProperties") is False:
        unknown = sorted(set(arguments) - set(properties))
        if unknown:
            raise ValidationError(
                "Unknown argument{0}: {1}".format(
                    "" if len(unknown) == 1 else "s", ", ".join(unknown)
                )
            )
    for name in required:
        if name not in arguments:
            raise ValidationError("Missing required argument: {0}".format(name))
    for name, value in arguments.items():
        _validate_value(value, properties[name], name)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: Dict[str, Any]
    handler: Callable[[Mapping[str, Any]], Any]

    def call(self, arguments: Mapping[str, Any]) -> Any:
        validate_arguments(self.input_schema, arguments)
        return self.handler(arguments)

    def mcp_definition(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_schema,
        }


class ToolRegistry:
    def __init__(self, tools: Tuple[ToolSpec, ...]) -> None:
        self._tools = {tool.name: tool for tool in tools}

    def list(self) -> Tuple[ToolSpec, ...]:
        return tuple(self._tools.values())

    def call(self, name: str, arguments: Mapping[str, Any]) -> Any:
        tool = self._tools.get(name)
        if tool is None:
            raise ValidationError("Unknown tool: {0}".format(name))
        return tool.call(arguments)


def build_tool_registry(client: BurrowClient) -> ToolRegistry:
    app_id = _string(
        "YARN application ID, for example application_123_456.",
        r"^[A-Za-z0-9_:.-]+$",
    )
    attempt_id = _string(
        "YARN application attempt ID, for example appattempt_123_456_000001.",
        r"^[A-Za-z0-9_:.-]+$",
    )
    container_id = _string(
        "YARN container ID, for example container_123_456_01_000001.",
        r"^[A-Za-z0-9_:.-]+$",
    )
    node = _string("Optional NodeManager hint in host:port form.")
    user = _string("Optional YARN user hint.")
    app_hint = _string("Optional YARN application ID hint.")
    query = {
        "type": "object",
        "description": "Optional query parameters. Values are strings, numbers or booleans.",
        "additionalProperties": {"type": ["string", "number", "boolean"]},
    }
    surface_path = _string(
        "Path relative to the API surface, for example apps/application_1_1 for YARN "
        "or application_1_1/jobs for Spark."
    )
    surface_name = {
        "type": "string",
        "enum": ["yarn", "spark", "rm", "nm", "logs"],
        "description": "Burrow API surface.",
    }

    def surface_tool(name: str, surface: str, description: str) -> ToolSpec:
        return ToolSpec(
            name=name,
            description=description,
            input_schema=_object_schema({"path": surface_path, "query": query}, ["path"]),
            handler=lambda arguments: client.surface_get(
                surface,
                arguments["path"],
                arguments.get("query"),
            ),
        )

    tools = (
        ToolSpec(
            name="burrow_health",
            description="Read Burrow's process liveness response.",
            input_schema=_object_schema({}),
            handler=lambda arguments: client.health(),
        ),
        ToolSpec(
            name="burrow_system",
            description="Read Burrow process, cache, request and memory health.",
            input_schema=_object_schema({}),
            handler=lambda arguments: client.system(),
        ),
        ToolSpec(
            name="burrow_meta",
            description="Read Burrow metadata and feature availability.",
            input_schema=_object_schema({}),
            handler=lambda arguments: client.meta(),
        ),
        ToolSpec(
            name="burrow_list_apps",
            description=(
                "List YARN applications through Burrow's complete-list window. "
                "The limit is clamped to 1..1000."
            ),
            input_schema=_object_schema(
                {
                    "limit": _integer("Page size. Values outside 1..1000 are clamped."),
                    "offset": _integer("Zero-based page offset.", 0),
                    "states": _string(
                        "Optional comma-separated YARN states, for example RUNNING,ACCEPTED."
                    ),
                    "user": _string("Optional YARN user filter."),
                    "queue": _string("Optional YARN queue filter."),
                    "name": _string("Optional application name filter."),
                }
            ),
            handler=lambda arguments: client.list_apps(
                limit=arguments.get("limit", 100),
                offset=arguments.get("offset", 0),
                states=arguments.get("states"),
                user=arguments.get("user"),
                queue=arguments.get("queue"),
                name=arguments.get("name"),
            ),
        ),
        ToolSpec(
            name="burrow_get_app",
            description="Read one YARN application record.",
            input_schema=_object_schema({"app_id": app_id}, ["app_id"]),
            handler=lambda arguments: client.get_app(arguments["app_id"]),
        ),
        ToolSpec(
            name="burrow_list_attempts",
            description="List attempts for one YARN application.",
            input_schema=_object_schema({"app_id": app_id}, ["app_id"]),
            handler=lambda arguments: client.list_attempts(arguments["app_id"]),
        ),
        ToolSpec(
            name="burrow_list_containers",
            description=(
                "List one page of containers for one YARN application attempt. "
                "Use limit and offset. The response includes total and hasMore."
            ),
            input_schema=_object_schema(
                {
                    "app_id": app_id,
                    "attempt_id": attempt_id,
                    "limit": _integer("Page size. Values outside 1..100 are clamped."),
                    "offset": _integer("Zero-based page offset.", 0),
                },
                ["app_id", "attempt_id"],
            ),
            handler=lambda arguments: client.list_containers(
                arguments["app_id"],
                arguments["attempt_id"],
                limit=arguments.get("limit", 50),
                offset=arguments.get("offset", 0),
            ),
        ),
        ToolSpec(
            name="burrow_list_log_files",
            description="List log files for one YARN container.",
            input_schema=_object_schema(
                {
                    "container_id": container_id,
                    "node": node,
                    "user": user,
                    "app": app_hint,
                },
                ["container_id"],
            ),
            handler=lambda arguments: client.list_log_files(
                arguments["container_id"],
                node=arguments.get("node"),
                user=arguments.get("user"),
                app=arguments.get("app"),
            ),
        ),
        ToolSpec(
            name="burrow_read_log",
            description=(
                "Read a byte range from one container log file. Use tail alone, "
                "or offset and length together. The default is the last 20000 bytes."
            ),
            input_schema=_object_schema(
                {
                    "container_id": container_id,
                    "file": _string(
                        "Log file name such as stdout, stderr, or directory.info.",
                        r"^[A-Za-z0-9_.-]+$",
                    ),
                    "node": node,
                    "user": user,
                    "app": app_hint,
                    "tail": _integer("Number of bytes from the end of the file.", 1),
                    "offset": _integer("Zero-based byte offset.", 0),
                    "length": _integer("Number of bytes to read.", 1),
                },
                ["container_id", "file"],
            ),
            handler=_read_log_handler(client),
        ),
        surface_tool(
            "burrow_yarn_get",
            "yarn",
            "Read any allowlisted read-only YARN passthrough endpoint under /api/yarn.",
        ),
        surface_tool(
            "burrow_spark_get",
            "spark",
            "Read any read-only Spark endpoint under /api/spark.",
        ),
        surface_tool(
            "burrow_rm_get",
            "rm",
            "Read a ResourceManager daemon endpoint under /api/rm, including conf, jmx, stacks, metrics and logs.",
        ),
        surface_tool(
            "burrow_nm_get",
            "nm",
            "Read a NodeManager passthrough endpoint under /api/nm.",
        ),
        surface_tool(
            "burrow_logs_get",
            "logs",
            "Read a container-log endpoint under /api/logs.",
        ),
        ToolSpec(
            name="burrow_download",
            description=(
                "Download a read-only Burrow API response to the local download directory. "
                "Use this for Spark event-log ZIPs and other large or binary responses."
            ),
            input_schema=_object_schema(
                {
                    "surface": surface_name,
                    "path": surface_path,
                    "query": query,
                    "filename": _string("Optional local filename. Paths are not accepted."),
                },
                ["surface", "path"],
            ),
            handler=lambda arguments: client.download_surface(
                arguments["surface"],
                arguments["path"],
                arguments.get("query"),
                arguments.get("filename"),
            ),
        ),
        ToolSpec(
            name="burrow_events",
            description=(
                "Collect a bounded snapshot from Burrow's SSE events endpoint. "
                "Topics use the same form as Burrow API paths without /api/, for example yarn/metrics."
            ),
            input_schema=_object_schema(
                {
                    "topics": {
                        "type": "array",
                        "items": {"type": "string"},
                        "minItems": 1,
                        "maxItems": 64,
                        "description": "Burrow event topics.",
                    },
                    "timeout_seconds": {
                        "type": "number",
                        "minimum": 1,
                        "maximum": 30,
                        "description": "Maximum collection time.",
                    },
                    "max_events": _integer("Maximum event frames to return.", 1, 200),
                },
                ["topics"],
            ),
            handler=lambda arguments: client.events(
                arguments["topics"],
                timeout_seconds=arguments.get("timeout_seconds", 10),
                max_events=arguments.get("max_events", 50),
            ),
        ),
    )
    return ToolRegistry(tools)


def _read_log_handler(client: BurrowClient) -> Callable[[Mapping[str, Any]], Any]:
    def handle(arguments: Mapping[str, Any]) -> Any:
        result = client.read_log(
            arguments["container_id"],
            arguments["file"],
            node=arguments.get("node"),
            user=arguments.get("user"),
            app=arguments.get("app"),
            tail=arguments.get("tail"),
            offset=arguments.get("offset"),
            length=arguments.get("length"),
        )
        return {
            "text": result.text,
            "headers": result.headers,
            "status": result.status,
        }

    return handle


def _serialize(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=False)


def _fit_text_result(value: Dict[str, Any], raw_length: int) -> Optional[str]:
    original_text = value.get("text")
    if not isinstance(original_text, str):
        return None
    copy = dict(value)
    copy["truncated"] = True
    copy["textTruncated"] = True
    copy["originalTextCharacters"] = len(original_text)
    copy["originalJsonCharacters"] = raw_length
    low = 0
    high = len(original_text)
    best: Optional[str] = None
    while low <= high:
        middle = (low + high) // 2
        copy["text"] = original_text[:middle]
        candidate = _serialize(copy)
        if len(candidate) <= MAX_TOOL_TEXT:
            best = candidate
            low = middle + 1
        else:
            high = middle - 1
    if best is not None:
        return best
    return None


def cap_tool_text(value: Any) -> str:
    raw = _serialize(value)
    if len(raw) <= MAX_TOOL_TEXT:
        return raw
    if isinstance(value, dict):
        fitted = _fit_text_result(value, len(raw))
        if fitted is not None:
            return fitted
    wrapper = {
        "truncated": True,
        "originalJsonCharacters": len(raw),
        "preview": "",
    }
    low = 0
    high = len(raw)
    best = _serialize(wrapper)
    while low <= high:
        middle = (low + high) // 2
        wrapper["preview"] = raw[:middle]
        candidate = _serialize(wrapper)
        if len(candidate) <= MAX_TOOL_TEXT:
            best = candidate
            low = middle + 1
        else:
            high = middle - 1
    return best
