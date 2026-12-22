"""This computer's device key (and, under another account name, a server's entry passphrase): kept in the OS keyring when one is available, otherwise in memory only.

The keyring package is optional (not stdlib). Without it, or when its backend fails (for example a headless
Linux session with no secret service), the key is kept in memory for this run only. The user's own key is never
stored anywhere by this module.
"""
from __future__ import annotations

import importlib
from collections.abc import Callable
from typing import Any

SERVICE = "mahiki-desktop"
ACCOUNT = "device-key"


class DeviceKeyStore:
    def __init__(self, import_module: Callable[[str], Any] = importlib.import_module, account: str = ACCOUNT) -> None:
        self.account = account
        self._keyring = self._import_keyring(import_module)
        self._memory = ""

    @staticmethod
    def _import_keyring(import_module: Callable[[str], Any]) -> Any | None:
        try:
            return import_module("keyring")
        except BaseException as exc:  # noqa: BLE001 - a broken native backend must not stop the app opening
            if isinstance(exc, KeyboardInterrupt):
                raise
            return None

    @property
    def in_keyring(self) -> bool:
        """True when the OS keyring package is present (it may still refuse a save)."""
        return self._keyring is not None

    def load(self) -> str:
        if self._keyring is not None:
            try:
                return str(self._keyring.get_password(SERVICE, self.account) or "")
            except Exception:  # noqa: BLE001 - no usable backend: fall back to memory
                pass
        return self._memory

    def save(self, key: str) -> bool:
        """Keeps the key. Returns True when it went into the OS keyring, False when only memory has it."""
        self._memory = key
        if self._keyring is None:
            return False
        try:
            self._keyring.set_password(SERVICE, self.account, key)
            return True
        except Exception:  # noqa: BLE001
            return False

    def forget(self) -> None:
        self._memory = ""
        if self._keyring is not None:
            try:
                self._keyring.delete_password(SERVICE, self.account)
            except Exception:  # noqa: BLE001 - nothing stored, or no backend
                pass
