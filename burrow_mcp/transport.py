"""curl-backed HTTP transport for Burrow."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Tuple

from .errors import PROXY_AUTH_FAILED_MESSAGE, HttpError, TransportError
from .sanitize import sanitize_text
from .settings import Settings


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: Dict[str, str]
    body: bytes


@dataclass(frozen=True)
class DownloadResponse:
    status: int
    path: Path
    size: int
    sha256: str
    headers: Dict[str, str]


def _curl_quote(value: str) -> str:
    if "\x00" in value:
        raise TransportError("curl configuration cannot contain a NUL byte")
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", "\\r")
        .replace("\n", "\\n")
        .replace("\t", "\\t")
    )
    return '"{0}"'.format(escaped)


def _write_private_file(path: Path, value: str) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    fd = os.open(str(path), flags, 0o600)
    try:
        try:
            os.fchmod(fd, 0o600)
        except (AttributeError, OSError):
            pass
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            fd = -1
            handle.write(value)
            handle.flush()
            os.fsync(handle.fileno())
    finally:
        if fd >= 0:
            os.close(fd)


def _curl_path(path: object) -> str:
    return str(path).replace("\\", "/")


def _parse_header_file(raw: bytes) -> Tuple[Optional[int], Dict[str, str]]:
    status: Optional[int] = None
    headers: Dict[str, str] = {}
    current_name: Optional[str] = None
    for line in raw.decode("iso-8859-1", "replace").splitlines():
        if line.startswith("HTTP/"):
            parts = line.split(None, 2)
            if len(parts) >= 2 and parts[1].isdigit():
                status = int(parts[1])
                headers = {}
                current_name = None
                continue
        if not line:
            current_name = None
            continue
        if line[0] in (" ", "\t") and current_name:
            headers[current_name] = headers[current_name] + " " + line.strip()
            continue
        if ":" in line:
            name, value = line.split(":", 1)
            key = name.strip().lower()
            if key:
                text = value.strip()
                if key in headers:
                    headers[key] = headers[key] + ", " + text
                else:
                    headers[key] = text
                current_name = key
    return status, headers


def find_curl() -> str:
    return shutil.which("curl") or "curl"


def curl_version(curl_path: Optional[str] = None, timeout: float = 5.0) -> str:
    path = curl_path or find_curl()
    try:
        proc = subprocess.run(
            [path, "--version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise TransportError("Cannot run curl at {0}".format(path)) from exc
    if proc.returncode != 0:
        raise TransportError("curl --version failed with exit code {0}".format(proc.returncode))
    first = proc.stdout.decode("utf-8", "replace").splitlines()
    return first[0] if first else "curl (version unknown)"


class CurlTransport:
    """Executes GET requests through a temporary curl config file."""

    def __init__(
        self,
        curl_path: Optional[str] = None,
        environ: Optional[Mapping[str, str]] = None,
    ) -> None:
        self.curl_path = curl_path or find_curl()
        self.environ = environ

    def _proxy_user(self, settings: Settings, password: Optional[str]) -> Optional[str]:
        if not settings.proxy_username:
            return None
        if settings.proxy_auth == "negotiate":
            return None
        if password is None:
            return None
        return "{0}:{1}".format(settings.proxy_username, password)

    def _config(
        self,
        settings: Settings,
        url: str,
        headers: Mapping[str, str],
        proxy_password: Optional[str],
        header_path: Path,
        body_path: Path,
        max_time: Optional[float] = None,
        max_filesize: Optional[int] = None,
        method: str = "GET",
        request_body_path: Optional[Path] = None,
    ) -> str:
        lines: List[str] = [
            "silent",
            "show-error",
            "request = {0}".format(_curl_quote(method)),
            "url = {0}".format(_curl_quote(url)),
            "output = {0}".format(_curl_quote(_curl_path(body_path))),
            "dump-header = {0}".format(_curl_quote(_curl_path(header_path))),
            "max-time = {0}".format(
                _curl_quote("{0:g}".format(max_time if max_time is not None else settings.timeout))
            ),
        ]
        if max_filesize is not None:
            lines.append("max-filesize = {0}".format(_curl_quote(str(max_filesize))))
        if request_body_path is not None:
            lines.append(
                "data-binary = {0}".format(_curl_quote("@" + _curl_path(request_body_path)))
            )
        if settings.proxy_url:
            lines.extend(
                [
                    "noproxy = {0}".format(_curl_quote("")),
                    "proxy = {0}".format(_curl_quote(settings.proxy_url)),
                ]
            )
            if settings.proxy_auth == "basic":
                lines.append("proxy-basic")
            elif settings.proxy_auth == "ntlm":
                lines.append("proxy-ntlm")
            elif settings.proxy_auth == "negotiate":
                lines.append("proxy-negotiate")
            proxy_user = self._proxy_user(settings, proxy_password)
            if proxy_user is not None:
                lines.append("proxy-user = {0}".format(_curl_quote(proxy_user)))
        if settings.ca_bundle:
            lines.append("cacert = {0}".format(_curl_quote(_curl_path(settings.ca_bundle))))
        for name, value in headers.items():
            if "\r" in value or "\n" in value:
                raise TransportError("HTTP header values must not contain newlines")
            lines.append("header = {0}".format(_curl_quote("{0}: {1}".format(name, value))))
        return "\n".join(lines) + "\n"

    def request(
        self,
        settings: Settings,
        url: str,
        headers: Optional[Mapping[str, str]] = None,
        proxy_password: Optional[str] = None,
        max_time: Optional[float] = None,
        allow_timeout_body: bool = False,
        method: str = "GET",
        body: Optional[bytes] = None,
    ) -> HttpResponse:
        request_headers = dict(headers or {})
        secrets = [proxy_password, settings.authorization]
        with tempfile.TemporaryDirectory(prefix="burrow-mcp-") as directory:
            root = Path(directory)
            config_path = root / "curl.conf"
            header_path = root / "headers.txt"
            body_path = root / "body.bin"
            request_body_path = root / "request.bin"
            if body is not None:
                _write_private_file(request_body_path, body.decode("utf-8"))
            config = self._config(
                settings,
                url,
                request_headers,
                proxy_password,
                header_path,
                body_path,
                max_time=max_time,
                method=method,
                request_body_path=request_body_path if body is not None else None,
            )
            _write_private_file(config_path, config)

            env = dict(self.environ if self.environ is not None else os.environ)
            if settings.proxy_url:
                env["NO_PROXY"] = ""
                env["no_proxy"] = ""

            try:
                proc = subprocess.run(
                    [self.curl_path, "-q", "--config", str(config_path)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    env=env,
                    timeout=(max_time if max_time is not None else settings.timeout) + 5,
                    check=False,
                )
            except FileNotFoundError as exc:
                raise TransportError(
                    "curl executable not found: {0}".format(self.curl_path)
                ) from exc
            except subprocess.TimeoutExpired as exc:
                raise TransportError("curl request timed out") from exc
            except OSError as exc:
                raise TransportError(
                    "Cannot run curl: {0}".format(sanitize_text(exc, secrets))
                ) from exc

            raw_headers = header_path.read_bytes() if header_path.exists() else b""
            status, response_headers = _parse_header_file(raw_headers)
            body = body_path.read_bytes() if body_path.exists() else b""

            if proc.returncode != 0:
                if status == 407:
                    return HttpResponse(status=407, headers=response_headers, body=body)
                if allow_timeout_body and proc.returncode == 28 and status == 200:
                    return HttpResponse(status=status, headers=response_headers, body=body)
                detail = proc.stderr.decode("utf-8", "replace")
                if not detail:
                    detail = "curl exited with code {0}".format(proc.returncode)
                raise TransportError(sanitize_text(detail, secrets))
            if status is None:
                raise TransportError("curl returned no HTTP status")
            return HttpResponse(status=status, headers=response_headers, body=body)

    def download(
        self,
        settings: Settings,
        url: str,
        destination: Path,
        headers: Optional[Mapping[str, str]] = None,
        proxy_password: Optional[str] = None,
        max_time: Optional[float] = None,
        max_bytes: Optional[int] = None,
    ) -> DownloadResponse:
        destination = Path(destination)
        parent = destination.parent
        created_parent = not parent.exists()
        try:
            parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise TransportError("Cannot create download directory {0}".format(parent)) from exc
        if created_parent and os.name == "posix":
            try:
                os.chmod(parent, 0o700)
            except OSError:
                pass
        try:
            fd, temporary_name = tempfile.mkstemp(
                prefix=".burrow-download-",
                suffix=".part",
                dir=str(parent),
            )
            os.close(fd)
        except OSError as exc:
            raise TransportError(
                "Cannot create a temporary download file in {0}".format(parent)
            ) from exc
        temporary = Path(temporary_name)
        if os.name == "posix":
            try:
                os.chmod(temporary, 0o600)
            except OSError:
                pass

        with tempfile.TemporaryDirectory(prefix="burrow-mcp-download-") as directory:
            root = Path(directory)
            config_path = root / "curl.conf"
            header_path = root / "headers.txt"
            try:
                config = self._config(
                    settings,
                    url,
                    dict(headers or {}),
                    proxy_password,
                    header_path,
                    temporary,
                    max_time=max_time if max_time is not None else settings.download_timeout,
                    max_filesize=max_bytes,
                )
                _write_private_file(config_path, config)
            except Exception:
                temporary.unlink(missing_ok=True)
                raise
            env = dict(self.environ if self.environ is not None else os.environ)
            if settings.proxy_url:
                env["NO_PROXY"] = ""
                env["no_proxy"] = ""
            secrets = [proxy_password, settings.authorization]
            try:
                proc = subprocess.run(
                    [self.curl_path, "-q", "--config", str(config_path)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    env=env,
                    timeout=(max_time if max_time is not None else settings.download_timeout) + 5,
                    check=False,
                )
            except FileNotFoundError as exc:
                temporary.unlink(missing_ok=True)
                raise TransportError(
                    "curl executable not found: {0}".format(self.curl_path)
                ) from exc
            except subprocess.TimeoutExpired as exc:
                temporary.unlink(missing_ok=True)
                raise TransportError("curl download timed out") from exc
            except OSError as exc:
                temporary.unlink(missing_ok=True)
                raise TransportError(
                    "Cannot run curl: {0}".format(sanitize_text(exc, secrets))
                ) from exc

            raw_headers = header_path.read_bytes() if header_path.exists() else b""
            status, response_headers = _parse_header_file(raw_headers)
            if status == 407:
                temporary.unlink(missing_ok=True)
                raise HttpError(407, PROXY_AUTH_FAILED_MESSAGE, url)
            if proc.returncode != 0:
                detail = ""
                try:
                    detail = temporary.read_bytes()[:4096].decode("utf-8", "replace")
                except OSError:
                    pass
                if not detail:
                    detail = proc.stderr.decode("utf-8", "replace")
                temporary.unlink(missing_ok=True)
                if proc.returncode == 63:
                    raise TransportError("Download exceeds the configured byte limit.")
                raise TransportError(
                    sanitize_text(
                        detail or "curl exited with code {0}".format(proc.returncode),
                        secrets,
                    )
                )
            if status is None:
                temporary.unlink(missing_ok=True)
                raise TransportError("curl returned no HTTP status")
            if not 200 <= status < 300:
                detail = ""
                try:
                    detail = temporary.read_bytes()[:4096].decode("utf-8", "replace")
                except OSError:
                    pass
                temporary.unlink(missing_ok=True)
                raise HttpError(
                    status,
                    sanitize_text(detail or "Download failed.", secrets),
                    url,
                )

            digest = hashlib.sha256()
            size = 0
            try:
                with temporary.open("rb") as handle:
                    while True:
                        chunk = handle.read(1024 * 1024)
                        if not chunk:
                            break
                        size += len(chunk)
                        digest.update(chunk)
                os.replace(str(temporary), str(destination))
            except OSError as exc:
                temporary.unlink(missing_ok=True)
                raise TransportError(
                    "Cannot finalize download {0}: {1}".format(destination, exc)
                ) from exc
            return DownloadResponse(
                status=status,
                path=destination,
                size=size,
                sha256=digest.hexdigest(),
                headers=response_headers,
            )
