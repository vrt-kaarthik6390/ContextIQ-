"""Fernet symmetric encryption helper for stored database credentials."""

from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken


class SecretsError(Exception):
    """Raised when encryption/decryption keys or payloads are invalid."""


class SecretsCipher:
    """Encrypts and decrypts stored passwords using Fernet symmetric encryption."""

    def __init__(self, key: str | bytes) -> None:
        raw_key = key.encode("utf-8") if isinstance(key, str) else key
        if not raw_key:
            raise SecretsError(
                "SECRETS_ENCRYPTION_KEY is not configured; cannot initialize SecretsCipher"
            )
        try:
            self._fernet = Fernet(raw_key)
        except Exception as exc:
            raise SecretsError("Invalid SECRETS_ENCRYPTION_KEY format for Fernet") from exc

    def encrypt(self, plaintext: str) -> str:
        """Encrypt a plaintext secret into a UTF-8 Fernet token."""
        if not plaintext:
            raise SecretsError("Secret value must not be empty")
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("utf-8")

    def decrypt(self, ciphertext: str) -> str:
        """Decrypt a stored Fernet token back into plaintext."""
        try:
            return self._fernet.decrypt(ciphertext.encode("utf-8")).decode("utf-8")
        except InvalidToken as exc:
            raise SecretsError("Failed to decrypt stored credential") from exc

    @staticmethod
    def generate_key() -> str:
        """Generate a new URL-safe base64-encoded 32-byte Fernet key."""
        return Fernet.generate_key().decode("utf-8")
