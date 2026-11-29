"""Proxy password lookup and native credential stores."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Mapping, Optional, Tuple

from .credentials_model import CredentialTarget
from .errors import (
    CredentialError,
    CredentialStoreError,
    CredentialStoreUnavailable,
)
from .windows_credentials import WindowsCredentialStore

SECURITY_PATH = "/usr/bin/security"
NOT_FOUND_EXIT_CODE = 44


def default_credential_file() -> Path:
    if sys.platform == "win32":
        root = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(root) / "burrow-mcp" / "credentials.json"
    root = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(root) / "burrow-mcp" / "credentials.json"


def _require_private_file(path: Path) -> None:
    if os.name == "posix":
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & 0o077:
            raise CredentialStoreError(
                "Credential file {0} is accessible by group or others. Run chmod 600 {0}.".format(
                    path
                )
            )


def read_password_file(path_value: str) -> str:
    path = Path(path_value).expanduser()
    try:
        _require_private_file(path)
        data = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise CredentialError(
            "BURROW_PROXY_PASSWORD_FILE does not exist: {0}".format(path)
        ) from exc
    except PermissionError as exc:
        raise CredentialError("Cannot read BURROW_PROXY_PASSWORD_FILE: {0}".format(path)) from exc
    except OSError as exc:
        raise CredentialError("Cannot read BURROW_PROXY_PASSWORD_FILE: {0}".format(path)) from exc
    return data.rstrip("\r\n")


class MacSecurityCredentialStore:
    """Generic-password item access through /usr/bin/security."""

    def __init__(self, target: CredentialTarget, security_path: str = SECURITY_PATH) -> None:
        self.target = target
        self.security_path = security_path

    @classmethod
    def is_available(cls) -> bool:
        return sys.platform == "darwin" and os.path.exists(SECURITY_PATH)

    @property
    def name(self) -> str:
        return "macos-keychain"

    def _run(self, args: list) -> subprocess.CompletedProcess:
        try:
            return subprocess.run(
                [self.security_path, *args],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
            )
        except OSError as exc:
            raise CredentialStoreUnavailable("macOS security command is unavailable") from exc

    @staticmethod
    def _stderr_detail(proc: subprocess.CompletedProcess) -> str:
        detail = proc.stderr.decode("utf-8", "replace") if proc.stderr else ""
        return " ".join(detail.split())[:300]

    def get(self) -> Optional[str]:
        proc = self._run(
            [
                "find-generic-password",
                "-s",
                self.target.service,
                "-a",
                self.target.account,
                "-w",
            ]
        )
        if proc.returncode == NOT_FOUND_EXIT_CODE:
            return None
        if proc.returncode != 0:
            detail = self._stderr_detail(proc)
            raise CredentialStoreError(
                "macOS Keychain read failed{0}".format(": " + detail if detail else "")
            )
        return proc.stdout.decode("utf-8", "replace").rstrip("\r\n")

    def set(self, password: str) -> None:
        proc = self._run(
            [
                "add-generic-password",
                "-U",
                "-s",
                self.target.service,
                "-a",
                self.target.account,
                "-w",
                password,
            ],
        )
        if proc.returncode != 0:
            detail = self._stderr_detail(proc)
            raise CredentialStoreError(
                "macOS Keychain write failed{0}".format(": " + detail if detail else "")
            )

    def delete(self) -> bool:
        proc = self._run(
            [
                "delete-generic-password",
                "-s",
                self.target.service,
                "-a",
                self.target.account,
            ]
        )
        if proc.returncode == 0:
            return True
        if proc.returncode == NOT_FOUND_EXIT_CODE:
            return False
        detail = self._stderr_detail(proc)
        raise CredentialStoreError(
            "macOS Keychain delete failed{0}".format(": " + detail if detail else "")
        )


class LinuxSecretServiceCredentialStore:
    """Generic-password access through libsecret's secret-tool CLI."""

    def __init__(self, target: CredentialTarget, secret_tool_path: Optional[str] = None) -> None:
        self.target = target
        self.secret_tool_path = secret_tool_path or shutil.which("secret-tool")
        if not self.secret_tool_path:
            raise CredentialStoreUnavailable("secret-tool is not installed")

    @classmethod
    def is_available(cls) -> bool:
        return sys.platform.startswith("linux") and shutil.which("secret-tool") is not None

    @property
    def name(self) -> str:
        return "linux-secret-service"

    def _run(self, args: list, input_text: Optional[str] = None) -> subprocess.CompletedProcess:
        try:
            return subprocess.run(
                [self.secret_tool_path, *args],
                input=input_text.encode("utf-8") if input_text is not None else None,
                stdin=subprocess.DEVNULL if input_text is None else None,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
            )
        except OSError as exc:
            raise CredentialStoreUnavailable("secret-tool is unavailable") from exc

    @staticmethod
    def _stderr_detail(proc: subprocess.CompletedProcess) -> str:
        detail = proc.stderr.decode("utf-8", "replace") if proc.stderr else ""
        return " ".join(detail.split())[:300]

    def get(self) -> Optional[str]:
        proc = self._run(
            [
                "lookup",
                "service",
                self.target.service,
                "account",
                self.target.account,
            ]
        )
        if proc.returncode == 1:
            return None
        if proc.returncode != 0:
            detail = self._stderr_detail(proc)
            raise CredentialStoreError(
                "Linux Secret Service read failed{0}".format(": " + detail if detail else "")
            )
        return proc.stdout.decode("utf-8", "replace").rstrip("\r\n")

    def set(self, password: str) -> None:
        proc = self._run(
            [
                "store",
                "--label=burrow-mcp",
                "service",
                self.target.service,
                "account",
                self.target.account,
            ],
            input_text=password,
        )
        if proc.returncode != 0:
            detail = self._stderr_detail(proc)
            raise CredentialStoreError(
                "Linux Secret Service write failed{0}".format(": " + detail if detail else "")
            )

    def delete(self) -> bool:
        proc = self._run(
            [
                "clear",
                "service",
                self.target.service,
                "account",
                self.target.account,
            ]
        )
        if proc.returncode == 0:
            return True
        if proc.returncode == 1:
            return False
        detail = self._stderr_detail(proc)
        raise CredentialStoreError(
            "Linux Secret Service delete failed{0}".format(": " + detail if detail else "")
        )


class FileCredentialStore:
    """Fallback store for a private JSON credential file."""

    def __init__(self, target: CredentialTarget, path: Optional[Path] = None) -> None:
        self.target = target
        self.path = Path(path) if path is not None else default_credential_file()

    @property
    def name(self) -> str:
        return "config-file"

    def get(self) -> Optional[str]:
        if not self.path.exists():
            return None
        _require_private_file(self.path)
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise CredentialStoreError(
                "Credential file {0} is unreadable or invalid JSON".format(self.path)
            ) from exc
        if not isinstance(payload, dict):
            raise CredentialStoreError(
                "Credential file {0} must contain a JSON object".format(self.path)
            )
        if payload.get("service") != self.target.service:
            return None
        if payload.get("account") != self.target.account:
            return None
        password = payload.get("password")
        if password is None:
            return None
        if not isinstance(password, str):
            raise CredentialStoreError(
                "Credential file {0} has a non-string password".format(self.path)
            )
        return password

    def set(self, password: str) -> None:
        parent = self.path.parent
        try:
            parent.mkdir(parents=True, exist_ok=True)
            if os.name == "posix":
                os.chmod(parent, 0o700)
            fd, temporary = tempfile.mkstemp(
                prefix=".credentials-", suffix=".json", dir=str(parent)
            )
            try:
                os.chmod(temporary, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    fd = -1
                    json.dump(
                        {
                            "service": self.target.service,
                            "account": self.target.account,
                            "password": password,
                        },
                        handle,
                        ensure_ascii=False,
                    )
                    handle.write("\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, self.path)
                if os.name == "posix":
                    os.chmod(self.path, 0o600)
            finally:
                if fd >= 0:
                    os.close(fd)
                try:
                    os.unlink(temporary)
                except FileNotFoundError:
                    pass
        except OSError as exc:
            raise CredentialStoreError(
                "Cannot write credential file {0}".format(self.path)
            ) from exc

    def delete(self) -> bool:
        if not self.path.exists():
            return False
        try:
            if self.get() is None:
                return False
            self.path.unlink()
        except OSError as exc:
            raise CredentialStoreError(
                "Cannot delete credential file {0}".format(self.path)
            ) from exc
        return True


def native_store(target: CredentialTarget, security_path: str = SECURITY_PATH) -> Optional[object]:
    if sys.platform == "darwin":
        store = MacSecurityCredentialStore(target, security_path=security_path)
        return store if store.is_available() else None
    if sys.platform == "win32":
        return WindowsCredentialStore(target)
    if sys.platform.startswith("linux") and LinuxSecretServiceCredentialStore.is_available():
        return LinuxSecretServiceCredentialStore(target)
    return None


def selected_store(
    target: CredentialTarget,
    file_path: Optional[Path] = None,
    prefer_native: bool = True,
) -> object:
    if prefer_native:
        store = native_store(target)
        if store is not None:
            return store
    return FileCredentialStore(target, file_path)


def _fallback_file_store(
    target: CredentialTarget, file_path: Optional[Path]
) -> FileCredentialStore:
    return FileCredentialStore(target, file_path)


class CredentialResolver:
    """Resolves a proxy password for each request without a module-level cache."""

    def __init__(
        self,
        target: CredentialTarget,
        environ: Optional[Mapping[str, str]] = None,
        store: Optional[object] = None,
        file_path: Optional[Path] = None,
    ) -> None:
        self.target = target
        self.environ = environ if environ is not None else os.environ
        self.store = store
        self.file_path = file_path

    def resolve_with_source(self) -> Tuple[Optional[str], Optional[str]]:
        environment_password = self.environ.get("BURROW_PROXY_PASSWORD")
        if environment_password:
            return environment_password, "environment"

        password_file = self.environ.get("BURROW_PROXY_PASSWORD_FILE")
        if password_file:
            return read_password_file(password_file), "password_file"

        if self.store is not None:
            try:
                password = self.store.get()
            except CredentialStoreError:
                password = None
            if password is not None:
                return password, getattr(self.store, "name", "native")
        else:
            store = native_store(self.target)
            if store is not None:
                try:
                    password = store.get()
                except CredentialStoreError:
                    password = None
                if password is not None:
                    return password, getattr(store, "name", "native")

        fallback = _fallback_file_store(self.target, self.file_path)
        password = fallback.get()
        if password is not None:
            return password, fallback.name
        return None, None

    def resolve(self) -> Optional[str]:
        return self.resolve_with_source()[0]
