"""Windows DPAPI-backed credential file.

DPAPI encrypts the credential with the current Windows user profile. It does
not use Credential Manager, so a locked or unavailable vault does not block the
MCP. The encrypted file is only readable by the same Windows user profile.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Optional

from .credentials_model import CredentialTarget
from .errors import CredentialStoreError, CredentialStoreUnavailable

CRYPTPROTECT_UI_FORBIDDEN = 0x1


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _DataBlob(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
        ]

    _CRYPT32 = ctypes.WinDLL("crypt32", use_last_error=True)
    _KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _CRYPT32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        wintypes.LPCWSTR,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    ]
    _CRYPT32.CryptProtectData.restype = wintypes.BOOL
    _CRYPT32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    ]
    _CRYPT32.CryptUnprotectData.restype = wintypes.BOOL
    _KERNEL32.LocalFree.argtypes = [ctypes.c_void_p]
    _KERNEL32.LocalFree.restype = ctypes.c_void_p


def windows_credential_path() -> Path:
    root = os.environ.get("APPDATA")
    if not root:
        root = str(Path.home() / "AppData" / "Roaming")
    return Path(root) / "burrow-mcp" / "credentials.dpapi"


class WindowsCredentialStore:
    """Encrypts one credential payload with Windows DPAPI."""

    def __init__(
        self,
        target: Optional[CredentialTarget] = None,
        path: Optional[Path] = None,
    ) -> None:
        if sys.platform != "win32":
            raise CredentialStoreUnavailable("Windows DPAPI is only available on Windows")
        self.target = target or CredentialTarget()
        self.path = Path(path) if path is not None else windows_credential_path()

    @classmethod
    def is_available(cls) -> bool:
        return sys.platform == "win32"

    @property
    def name(self) -> str:
        return "windows-dpapi"

    @staticmethod
    def _blob(data: bytes):
        buffer = ctypes.create_string_buffer(data, max(1, len(data)))
        return (
            _DataBlob(
                len(data),
                ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)),
            ),
            buffer,
        )

    @staticmethod
    def _protect(data: bytes) -> bytes:
        input_blob, input_buffer = WindowsCredentialStore._blob(data)
        _ = input_buffer
        output_blob = _DataBlob()
        ok = _CRYPT32.CryptProtectData(
            ctypes.byref(input_blob),
            "burrow-mcp",
            None,
            None,
            None,
            CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(output_blob),
        )
        if not ok:
            raise CredentialStoreError(
                "Windows DPAPI encryption failed with error {0}".format(ctypes.get_last_error())
            )
        try:
            return ctypes.string_at(output_blob.pbData, output_blob.cbData)
        finally:
            _KERNEL32.LocalFree(ctypes.cast(output_blob.pbData, ctypes.c_void_p))

    @staticmethod
    def _unprotect(data: bytes) -> bytes:
        input_blob, input_buffer = WindowsCredentialStore._blob(data)
        _ = input_buffer
        output_blob = _DataBlob()
        description = wintypes.LPWSTR()
        ok = _CRYPT32.CryptUnprotectData(
            ctypes.byref(input_blob),
            ctypes.byref(description),
            None,
            None,
            None,
            CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(output_blob),
        )
        if not ok:
            raise CredentialStoreError(
                "Windows DPAPI decryption failed with error {0}".format(ctypes.get_last_error())
            )
        try:
            return ctypes.string_at(output_blob.pbData, output_blob.cbData)
        finally:
            _KERNEL32.LocalFree(ctypes.cast(output_blob.pbData, ctypes.c_void_p))
            if description:
                _KERNEL32.LocalFree(ctypes.cast(description, ctypes.c_void_p))

    def get(self) -> Optional[str]:
        if not self.path.exists():
            return None
        try:
            encrypted = self.path.read_bytes()
            clear = self._unprotect(encrypted)
            payload = json.loads(clear.decode("utf-8"))
        except OSError as exc:
            raise CredentialStoreError(
                "Cannot read Windows DPAPI credential file {0}".format(self.path)
            ) from exc
        except ValueError as exc:
            raise CredentialStoreError("Windows DPAPI credential file is invalid") from exc
        if not isinstance(payload, dict):
            raise CredentialStoreError("Windows DPAPI credential file must contain a JSON object")
        if payload.get("service") != self.target.service:
            return None
        if payload.get("account") != self.target.account:
            return None
        password = payload.get("password")
        if password is None:
            return None
        if not isinstance(password, str):
            raise CredentialStoreError("Windows DPAPI credential password is not a string")
        return password

    def set(self, password: str) -> None:
        payload = json.dumps(
            {
                "service": self.target.service,
                "account": self.target.account,
                "password": password,
            },
            ensure_ascii=False,
        ).encode("utf-8")
        encrypted = self._protect(payload)
        temporary = self.path.with_suffix(".tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_bytes(encrypted)
            os.replace(str(temporary), str(self.path))
        except OSError as exc:
            try:
                temporary.unlink()
            except OSError:
                pass
            raise CredentialStoreError(
                "Cannot write Windows DPAPI credential file {0}".format(self.path)
            ) from exc

    def delete(self) -> bool:
        if not self.path.exists():
            return False
        try:
            self.path.unlink()
        except OSError as exc:
            raise CredentialStoreError(
                "Cannot delete Windows DPAPI credential file {0}".format(self.path)
            ) from exc
        return True
