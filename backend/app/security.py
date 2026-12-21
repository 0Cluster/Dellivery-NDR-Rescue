from __future__ import annotations

import base64
import hashlib
import hmac
import re

from cryptography.fernet import Fernet, InvalidToken

_NON_DIGITS_RE = re.compile(r"\D+")


def normalize_phone(raw_phone: str) -> str:
    """Normalize Indian/international phone strings to a canonical digit form.

    Standard 10-digit Indian mobile numbers (with optional +91 / 91 / 0 prefix)
    normalize to the 10-digit form so opt-out matching is consistent across formats.
    """
    digits = _NON_DIGITS_RE.sub("", raw_phone or "")
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    return digits


def compute_phone_hmac(raw_phone: str, pepper: str) -> str:
    """Return deterministic HMAC-SHA256 hex digest of a normalized phone number."""
    normalized = normalize_phone(raw_phone)
    if not normalized:
        raise ValueError("Cannot compute phone HMAC for an empty phone number.")
    if not pepper:
        raise ValueError("PHONE_HMAC_PEPPER must be non-empty.")
    return hmac.new(
        pepper.encode("utf-8"),
        normalized.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def key_fingerprint(api_key: str) -> str:
    """Safe, non-reversible fingerprint of an API key for rate-limiter buckets and logs."""
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:16]


def derive_fernet_key_from_secret(secret: str) -> bytes:
    """Derive a valid 32-byte URL-safe base64 Fernet key from an arbitrary secret string."""
    digest = hashlib.sha256(secret.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


class CryptoBox:
    """Symmetric Fernet helper for encrypting phones and per-conversation TMS API keys."""

    def __init__(self, key: str | None = None, *, fallback_secret: str | None = None) -> None:
        if key and key.strip():
            raw_key = key.strip().encode("utf-8")
            try:
                self._fernet = Fernet(raw_key)
            except (ValueError, TypeError):
                # Allow passphrase-style keys only if caller didn't supply raw Fernet base64
                self._fernet = Fernet(derive_fernet_key_from_secret(key.strip()))
        elif fallback_secret:
            self._fernet = Fernet(derive_fernet_key_from_secret(fallback_secret))
        else:
            raise ValueError("DATA_ENCRYPTION_KEY must be configured.")

    def encrypt(self, plaintext: str | None) -> str | None:
        if plaintext is None or plaintext == "":
            return None
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("utf-8")

    def decrypt(self, ciphertext: str | None) -> str | None:
        if ciphertext is None or ciphertext == "":
            return None
        try:
            return self._fernet.decrypt(ciphertext.encode("utf-8")).decode("utf-8")
        except InvalidToken as exc:
            raise ValueError("Failed to decrypt stored secret; check DATA_ENCRYPTION_KEY.") from exc
