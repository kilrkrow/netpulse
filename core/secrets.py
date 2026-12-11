"""Secrets (API keys, header values) in the OS secure store: Credential Manager on Windows, keyring elsewhere.

Secrets are never written to the settings file. A store that is not available raises SecretStoreError on set();
get() returns "" so lookups simply run keyless.
"""

from __future__ import annotations

from typing import Dict

SERVICE = "NetPulse"


class SecretStoreError(Exception):
    pass


class SecretStore:
    def get(self, name: str) -> str:
        raise NotImplementedError

    def set(self, name: str, value: str) -> None:
        raise NotImplementedError

    def delete(self, name: str) -> None:
        raise NotImplementedError

    def has(self, name: str) -> bool:
        return bool(self.get(name))


class KeyringSecretStore(SecretStore):
    def __init__(self, service: str = SERVICE):
        self.service = service

    @staticmethod
    def _keyring():
        try:
            import keyring
        except ImportError:
            return None
        try:
            from keyring.backends import fail
            if isinstance(keyring.get_keyring(), fail.Keyring):
                return None
        except Exception:
            pass
        return keyring

    @property
    def available(self) -> bool:
        return self._keyring() is not None

    def get(self, name: str) -> str:
        kr = self._keyring()
        if kr is None:
            return ""
        try:
            return kr.get_password(self.service, name) or ""
        except Exception:
            return ""

    def set(self, name: str, value: str) -> None:
        kr = self._keyring()
        if kr is None:
            raise SecretStoreError("the OS secure store is not available, so the key was not saved")
        try:
            kr.set_password(self.service, name, value)
        except Exception:
            raise SecretStoreError("the OS secure store refused the key, so it was not saved") from None

    def delete(self, name: str) -> None:
        kr = self._keyring()
        if kr is None:
            return
        try:
            kr.delete_password(self.service, name)
        except Exception:
            pass


class MemorySecretStore(SecretStore):
    """For tests and simulated runs."""

    def __init__(self, values: Dict[str, str] = None, available: bool = True):
        self.values = dict(values or {})
        self.available = available

    def get(self, name: str) -> str:
        return self.values.get(name, "")

    def set(self, name: str, value: str) -> None:
        if not self.available:
            raise SecretStoreError("the OS secure store is not available, so the key was not saved")
        self.values[name] = value

    def delete(self, name: str) -> None:
        self.values.pop(name, None)
