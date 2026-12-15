"""Encryption at rest for third-party provider credentials (Phase 7).

Provider access tokens and refresh tokens are encrypted with Fernet
(AES-128-CBC + HMAC-SHA256) before they touch the database. The key lives
only in the environment (INTEGRATIONS_ENCRYPTION_KEY) and is never stored,
logged, or returned by any API.

If no key is configured, storing credentials is refused with a clear error
rather than silently falling back to plaintext. Decryption of a value that
was encrypted under a different key raises, so a rotated key cannot be
mistaken for a valid credential.

Generate a key:
    python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
"""
from __future__ import annotations

import json
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken

from app.core.config import get_settings

ENV_VAR = "INTEGRATIONS_ENCRYPTION_KEY"
_MIN_KEY_LENGTH = 32


class EncryptionNotConfigured(Exception):
    """No usable encryption key; credential storage is unavailable."""


class DecryptionFailed(Exception):
    """Ciphertext could not be decrypted (wrong key or tampered payload)."""


@lru_cache(maxsize=4)
def _fernet(key: str) -> Fernet:
    try:
        return Fernet(key.encode("utf-8"))
    except (ValueError, TypeError) as exc:
        raise EncryptionNotConfigured(
            f"{ENV_VAR} is not a valid Fernet key. Generate one with: "
            f'python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"'
        ) from exc


def _current_fernet() -> Fernet:
    key = (get_settings().integrations_encryption_key or "").strip()
    if not key:
        raise EncryptionNotConfigured(
            f"{ENV_VAR} is not set. Provider credentials cannot be stored until "
            f"an encryption key is configured."
        )
    if len(key) < _MIN_KEY_LENGTH:
        raise EncryptionNotConfigured(
            f"{ENV_VAR} is too short to be a Fernet key. Generate one with: "
            f'python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"'
        )
    return _fernet(key)


def encryption_configured() -> bool:
    """True only when a usable key is present — used for honest status reporting."""
    try:
        _current_fernet()
    except EncryptionNotConfigured:
        return False
    return True


def encrypt_credentials(payload: dict) -> str:
    """Serialize and encrypt a credential dict. Returns an opaque token string."""
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return _current_fernet().encrypt(raw).decode("utf-8")


def decrypt_credentials(ciphertext: str) -> dict:
    if not ciphertext:
        return {}
    try:
        raw = _current_fernet().decrypt(ciphertext.encode("utf-8"))
    except InvalidToken as exc:
        raise DecryptionFailed(
            "Stored credentials could not be decrypted. The encryption key may have "
            "changed; reconnect the integration."
        ) from exc
    return json.loads(raw.decode("utf-8"))


def hint_for(secret_value: str) -> str:
    """A non-secret display hint: last 4 characters only, never the whole value."""
    value = (secret_value or "").strip()
    if len(value) < 8:
        return ""
    return f"…{value[-4:]}"
