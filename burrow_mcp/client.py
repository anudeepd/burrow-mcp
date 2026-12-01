"""Typed read-only Burrow HTTP client."""

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Mapping, Optional
from urllib.parse import quote, urlencode

from .credentials import CredentialResolver
from .credentials_model import CredentialTarget
from .errors import (
    PROXY_AUTH_FAILED_MESSAGE,
    CredentialError,
    HttpError,
    InvalidResponseError,
    ValidationError,
)
from .sanitize import sanitize_text
from .settings import Settings
from .transport import CurlTransport, HttpResponse

IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_:.-]+$")
LOG_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
NODE_RE = re.compile(r"^[A-Za-z0-9_.:@\[\]-]+$")
SURFACE_PATH_RE = re.compile(r"^[A-Za-z0-9_./:@\[\]-]+$")
QUERY_KEY_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
DOWNLOAD_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
DEFAULT_LOG_TAIL = 20000
MAX_EVENT_TOPICS = 64
SURFACE_PREFIXES = {
    "yarn": "/api/yarn",
    "spark": "/api/spark",
    "rm": "/api/rm",
    "nm": "/api/nm",
    "logs": "/api/logs",
}


@dataclass(frozen=True)
class LogRead:
    status: int
    headers: Dict[str, str]
    text: str


@dataclass(frozen=True)
class DownloadRequest:
    surface: str
    path: str
    query: Dict[str, str]
    filename: str


def validate_identifier(value: Any, name: str) -> str:
    if not isinstance(value, str) or not IDENTIFIER_RE.fullmatch(value):
        raise ValidationError("{0} must match [A-Za-z0-9_:.-]+".format(name))
    return value


def validate_log_name(value: Any) -> str:
    if (
        not isinstance(value, str)
        or not LOG_NAME_RE.fullmatch(value)
        or value in (".", "..")
        or len(value) > 255
    ):
        raise ValidationError("file must be a safe single path segment using [A-Za-z0-9_.-]+")
    return value


def _validate_hint(value: Optional[str], name: str) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise ValidationError("{0} must be a non-empty string".format(name))
    if any(ord(char) < 32 for char in value) or len(value) > 512:
        raise ValidationError("{0} contains invalid characters".format(name))
    return value


def _validate_node(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str) or not NODE_RE.fullmatch(value):
        raise ValidationError("node must look like host:port")
    return value


def _bounded_int(value: Any, name: str, minimum: int, maximum: Optional[int] = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError("{0} must be an integer".format(name))
    if value < minimum:
        raise ValidationError("{0} must be at least {1}".format(name, minimum))
    if maximum is not None and value > maximum:
        raise ValidationError("{0} must be at most {1}".format(name, maximum))
    return value


def _validate_surface_path(surface: str, path: str) -> str:
    if surface not in SURFACE_PREFIXES:
        raise ValidationError("Unknown Burrow API surface: {0}".format(surface))
    if not isinstance(path, str) or not path:
        raise ValidationError("path must be a non-empty string")
    if len(path) > 2048:
        raise ValidationError("path is too long")
    if path.startswith("/"):
        raise ValidationError("path must be relative to the API surface")
    if path.endswith("/"):
        path = path.rstrip("/")
    if not path:
        raise ValidationError("path must contain a resource")
    if any(part in (".", "..") for part in path.split("/")):
        raise ValidationError("path must not contain dot segments")
    if "//" in path or "\\" in path or "?" in path or "#" in path or "%" in path:
        raise ValidationError("path contains unsupported characters")
    if not SURFACE_PATH_RE.fullmatch(path):
        raise ValidationError(
            "path may use only letters, digits, underscore, dot, slash, colon, at sign, brackets and hyphen"
        )
    return path


def _validate_query(query: Optional[Mapping[str, Any]]) -> Dict[str, str]:
    if query is None:
        return {}
    if not isinstance(query, dict):
        raise ValidationError("query must be an object")
    validated: Dict[str, str] = {}
    for key, value in query.items():
        if not isinstance(key, str) or not QUERY_KEY_RE.fullmatch(key):
            raise ValidationError("query parameter names must match [A-Za-z0-9_.-]+")
        if isinstance(value, bool):
            text = "true" if value else "false"
        elif isinstance(value, (str, int, float)):
            text = str(value)
        else:
            raise ValidationError(
                "query parameter {0} must be a string, number or boolean".format(key)
            )
        if any(ord(char) < 32 for char in text) or len(text) > 1000:
            raise ValidationError("query parameter {0} is invalid".format(key))
        validated[key] = text
    return validated


def _download_name(filename: Optional[str], path: str) -> str:
    if filename is None:
        filename = path.rstrip("/").rsplit("/", 1)[-1] or "burrow-download.bin"
    if (
        not isinstance(filename, str)
        or not DOWNLOAD_NAME_RE.fullmatch(filename)
        or filename in (".", "..")
        or len(filename) > 200
    ):
        raise ValidationError("filename must match [A-Za-z0-9_.-]+ and must not contain a path")
    return filename


def _container_items(payload: Any) -> list:
    if isinstance(payload, list):
        return payload
    if not isinstance(payload, dict):
        return []
    containers = payload.get("containers")
    if isinstance(containers, dict):
        items = containers.get("container")
    elif containers is None:
        items = payload.get("container")
    else:
        items = containers
    return items if isinstance(items, list) else []


def _unique_download_path(directory: Path, filename: str) -> Path:
    candidate = directory / filename
    if not candidate.exists():
        return candidate
    path = Path(filename)
    stem = path.stem
    suffix = path.suffix
    for index in range(1, 10000):
        candidate = directory / "{0}-{1}{2}".format(stem, index, suffix)
        if not candidate.exists():
            return candidate
    raise ValidationError("Could not choose a unique download filename")


class BurrowClient:
    def __init__(
        self,
        settings: Settings,
        transport: Optional[CurlTransport] = None,
        credential_resolver: Optional[CredentialResolver] = None,
        password_provider: Optional[Callable[[], Optional[str]]] = None,
    ) -> None:
        self.settings = settings
        self.transport = transport or CurlTransport()
        self.credential_resolver = credential_resolver or CredentialResolver(
            CredentialTarget(
                service=settings.credential_service,
                account=settings.credential_account,
            )
        )
        self.password_provider = password_provider

    def _resolve_password(self) -> Optional[str]:
        if self.password_provider is not None:
            return self.password_provider()
        return self.credential_resolver.resolve()

    def _proxy_password(self) -> Optional[str]:
        if (
            self.settings.proxy_url
            and self.settings.proxy_auth in ("basic", "ntlm")
            and self.settings.proxy_username
        ):
            password = self._resolve_password()
            if password is None:
                raise CredentialError(
                    "No proxy password found. Set BURROW_PROXY_PASSWORD, "
                    "BURROW_PROXY_PASSWORD_FILE, or run `burrow-mcp setup`."
                )
            return password
        return None

    def _request_url(
        self,
        url: str,
        *,
        max_time: Optional[float] = None,
        allow_timeout_body: bool = False,
        extra_headers: Optional[Mapping[str, str]] = None,
        method: str = "GET",
        body: Optional[bytes] = None,
    ) -> HttpResponse:
        password = self._proxy_password()
        headers = dict(extra_headers or {})
        if self.settings.authorization:
            headers["Authorization"] = self.settings.authorization

        request_kwargs = {
            "headers": headers or None,
            "proxy_password": password,
            "max_time": max_time,
            "allow_timeout_body": allow_timeout_body,
        }
        if method != "GET" or body is not None:
            request_kwargs["method"] = method
            request_kwargs["body"] = body
        response = self.transport.request(
            self.settings,
            url,
            **request_kwargs,
        )
        if (
            response.status == 407
            and self.settings.proxy_url
            and self.settings.proxy_auth != "none"
        ):
            if self.settings.proxy_auth in ("basic", "ntlm"):
                password = self._resolve_password()
                request_kwargs["proxy_password"] = password
            response = self.transport.request(
                self.settings,
                url,
                **request_kwargs,
            )
        if response.status == 407:
            raise HttpError(407, PROXY_AUTH_FAILED_MESSAGE, url)
        if not 200 <= response.status < 300:
            detail = sanitize_text(
                response.body,
                [password, self.settings.authorization],
            )
            if not detail:
                detail = "No response body"
            raise HttpError(response.status, detail, url)
        return response

    def _request(self, path: str, params: Optional[Mapping[str, Any]] = None) -> HttpResponse:
        query = ""
        if params:
            encoded = {name: value for name, value in params.items() if value is not None}
            if encoded:
                query = "?" + urlencode(encoded, doseq=True, quote_via=quote, safe="")
        url = self.settings.url_for(path) + query
        return self._request_url(url)

    def _get_json(self, path: str, params: Optional[Mapping[str, Any]] = None) -> Any:
        response = self._request(path, params)
        try:
            return json.loads(response.body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            detail = sanitize_text(response.body, [self.settings.authorization])
            raise InvalidResponseError(response.status, detail) from exc

    def meta(self) -> Any:
        return self._get_json("/api/meta")

    def list_apps(
        self,
        limit: int = 100,
        offset: int = 0,
        states: Optional[str] = None,
        user: Optional[str] = None,
        queue: Optional[str] = None,
        name: Optional[str] = None,
    ) -> Any:
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise ValidationError("limit must be an integer")
        if isinstance(offset, bool) or not isinstance(offset, int):
            raise ValidationError("offset must be an integer")
        clamped_limit = max(1, min(1000, limit))
        if offset < 0:
            raise ValidationError("offset must be at least 0")
        params: Dict[str, Any] = {
            "window": 1,
            "limit": clamped_limit,
            "offset": offset,
        }
        if states is not None:
            params["states"] = _validate_hint(states, "states")
        if user is not None:
            params["user"] = _validate_hint(user, "user")
        if queue is not None:
            params["queue"] = _validate_hint(queue, "queue")
        if name is not None:
            params["name"] = _validate_hint(name, "name")
        return self._get_json("/api/yarn/apps", params)

    def get_app(self, app_id: str) -> Any:
        app_id = validate_identifier(app_id, "app_id")
        return self._get_json("/api/yarn/apps/{0}".format(app_id))

    def list_attempts(self, app_id: str) -> Any:
        app_id = validate_identifier(app_id, "app_id")
        return self._get_json("/api/yarn/apps/{0}/appattempts".format(app_id))

    def list_containers(
        self,
        app_id: str,
        attempt_id: str,
        limit: int = 50,
        offset: int = 0,
    ) -> Any:
        app_id = validate_identifier(app_id, "app_id")
        attempt_id = validate_identifier(attempt_id, "attempt_id")
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise ValidationError("limit must be an integer")
        if isinstance(offset, bool) or not isinstance(offset, int):
            raise ValidationError("offset must be an integer")
        if offset < 0:
            raise ValidationError("offset must be at least 0")
        page_size = max(1, min(100, limit))
        payload = self._get_json(
            "/api/yarn/apps/{0}/appattempts/{1}/containers".format(app_id, attempt_id)
        )
        items = _container_items(payload)
        return {
            "offset": offset,
            "limit": page_size,
            "total": len(items),
            "hasMore": offset + page_size < len(items),
            "containers": items[offset : offset + page_size],
        }

    def list_log_files(
        self,
        container_id: str,
        node: Optional[str] = None,
        user: Optional[str] = None,
        app: Optional[str] = None,
    ) -> Any:
        container_id = validate_identifier(container_id, "container_id")
        params: Dict[str, Any] = {}
        if node is not None:
            params["node"] = _validate_node(node)
        if user is not None:
            params["user"] = _validate_hint(user, "user")
        if app is not None:
            params["app"] = validate_identifier(app, "app")
        return self._get_json("/api/logs/containers/{0}".format(container_id), params)

    def read_log(
        self,
        container_id: str,
        file_name: str,
        node: Optional[str] = None,
        user: Optional[str] = None,
        app: Optional[str] = None,
        tail: Optional[int] = None,
        offset: Optional[int] = None,
        length: Optional[int] = None,
    ) -> LogRead:
        container_id = validate_identifier(container_id, "container_id")
        file_name = validate_log_name(file_name)
        if tail is not None and (offset is not None or length is not None):
            raise ValidationError("tail cannot be combined with offset or length")
        if (offset is None) != (length is None):
            raise ValidationError("offset and length must be provided together")

        params: Dict[str, Any] = {}
        if node is not None:
            params["node"] = _validate_node(node)
        if user is not None:
            params["user"] = _validate_hint(user, "user")
        if app is not None:
            params["app"] = validate_identifier(app, "app")

        if tail is not None:
            tail = _bounded_int(tail, "tail", 1, maximum=self.settings.max_log_bytes)
            params["tail"] = tail
        elif offset is not None and length is not None:
            offset = _bounded_int(offset, "offset", 0)
            length = _bounded_int(length, "length", 1, maximum=self.settings.max_log_bytes)
            params["offset"] = offset
            params["length"] = length
        else:
            params["tail"] = min(DEFAULT_LOG_TAIL, self.settings.max_log_bytes)

        response = self._request(
            "/api/logs/containers/{0}/files/{1}".format(container_id, quote(file_name, safe="")),
            params,
        )
        log_headers = {
            name: value
            for name, value in response.headers.items()
            if name.startswith("x-burrow-log-")
        }
        return LogRead(
            status=response.status,
            headers=log_headers,
            text=response.body.decode("utf-8", "replace"),
        )

    def health(self) -> Dict[str, Any]:
        response = self._request("/api/healthz")
        return {
            "status": response.status,
            "text": response.body.decode("utf-8", "replace"),
        }

    def system(self) -> Any:
        return self._get_json("/api/system")

    def surface_get(
        self,
        surface: str,
        path: str,
        query: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        normalized_path = _validate_surface_path(surface, path)
        validated_query = _validate_query(query)
        response = self._request(
            "{0}/{1}".format(SURFACE_PREFIXES[surface], normalized_path),
            validated_query or None,
        )
        content_type = response.headers.get("content-type", "")
        result: Dict[str, Any] = {
            "surface": surface,
            "path": normalized_path,
            "status": response.status,
            "content_type": content_type,
        }
        lower_type = content_type.lower()
        binary_type = any(
            marker in lower_type
            for marker in (
                "application/zip",
                "application/octet-stream",
                "application/pdf",
            )
        )
        try:
            text = response.body.decode("utf-8")
        except UnicodeDecodeError:
            text = None
        if binary_type or text is None:
            result["binary"] = True
            result["size"] = len(response.body)
            if len(response.body) <= 100000:
                result["base64"] = base64.b64encode(response.body).decode("ascii")
            else:
                result["note"] = "Binary response is larger than 100000 bytes and was not returned."
        else:
            stripped = text.lstrip()
            if "json" in lower_type or stripped.startswith(("{", "[")):
                try:
                    parsed = json.loads(text)
                except ValueError as exc:
                    if "json" in lower_type:
                        raise InvalidResponseError(response.status, text) from exc
                    result["text"] = text
                else:
                    result["json"] = parsed
            else:
                result["text"] = text
        headers = {
            key: value for key, value in response.headers.items() if key.startswith("x-burrow-")
        }
        if headers:
            result["headers"] = headers
        return result

    def download_surface(
        self,
        surface: str,
        path: str,
        query: Optional[Mapping[str, Any]] = None,
        filename: Optional[str] = None,
    ) -> Dict[str, Any]:
        request = self.download_request(surface, path, query, filename)
        normalized_path = request.path
        validated_query = request.query
        selected_name = request.filename
        directory = Path(self.settings.download_dir).expanduser()
        destination = _unique_download_path(directory, selected_name)
        url = "{0}/{1}".format(
            self.settings.url_for(SURFACE_PREFIXES[surface]),
            normalized_path,
        )
        if validated_query:
            url += "?" + urlencode(validated_query, doseq=True, quote_via=quote, safe="")
        headers = (
            {"Authorization": self.settings.authorization} if self.settings.authorization else None
        )
        password = self._proxy_password()
        try:
            response = self.transport.download(
                self.settings,
                url,
                destination,
                headers=headers,
                proxy_password=password,
                max_time=self.settings.download_timeout,
                max_bytes=self.settings.max_download_bytes,
            )
        except HttpError as exc:
            if exc.status == 407 and self.settings.proxy_url and self.settings.proxy_auth != "none":
                if self.settings.proxy_auth in ("basic", "ntlm"):
                    password = self._resolve_password()
                response = self.transport.download(
                    self.settings,
                    url,
                    destination,
                    headers=headers,
                    proxy_password=password,
                    max_time=self.settings.download_timeout,
                    max_bytes=self.settings.max_download_bytes,
                )
            else:
                raise
        return {
            "file": str(response.path),
            "size": response.size,
            "sha256": response.sha256,
            "status": response.status,
            "content_type": response.headers.get("content-type", ""),
        }

    def download_request(
        self,
        surface: str,
        path: str,
        query: Optional[Mapping[str, Any]] = None,
        filename: Optional[str] = None,
    ) -> DownloadRequest:
        normalized_path = _validate_surface_path(surface, path)
        validated_query = _validate_query(query)
        selected_name = _download_name(filename, normalized_path)
        return DownloadRequest(
            surface=surface,
            path=normalized_path,
            query=validated_query,
            filename=selected_name,
        )

    def events(
        self,
        topics: Iterable[str],
        timeout_seconds: float = 10.0,
        max_events: int = 50,
    ) -> Dict[str, Any]:
        topic_list = list(topics)
        if not 1 <= len(topic_list) <= MAX_EVENT_TOPICS:
            raise ValidationError(
                "topics must contain 1 through {0} entries".format(MAX_EVENT_TOPICS)
            )
        if timeout_seconds <= 0 or timeout_seconds > 30:
            raise ValidationError("timeout_seconds must be between 0 and 30")
        if isinstance(max_events, bool) or not isinstance(max_events, int):
            raise ValidationError("max_events must be an integer")
        if not 1 <= max_events <= 200:
            raise ValidationError("max_events must be between 1 and 200")

        encoded_topics = []
        for topic in topic_list:
            if not isinstance(topic, str) or not topic:
                raise ValidationError("each topic must be a non-empty string")
            if any(ord(char) < 32 for char in topic) or len(topic) > 2000:
                raise ValidationError("topic contains invalid characters")
            encoded_topics.append(quote(topic, safe=""))

        url = self.settings.url_for("/api/events") + "?topics=" + ",".join(encoded_topics)
        response = self._request_url(
            url,
            max_time=timeout_seconds,
            allow_timeout_body=True,
        )
        text = response.body.decode("utf-8", "replace")
        frames = [
            frame.strip() for frame in text.replace("\r\n", "\n").split("\n\n") if frame.strip()
        ]
        return {
            "status": response.status,
            "content_type": response.headers.get("content-type", ""),
            "events": frames[:max_events],
            "truncated": len(frames) > max_events,
        }
