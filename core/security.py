"""Cybersecurity hardening utilities for SmartDesk."""

from __future__ import annotations

import base64
import ctypes
import json
import os
import re
import ssl
import sys
import urllib.parse
from pathlib import Path

import certifi
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC


LOAD_LIBRARY_SEARCH_SYSTEM32 = 0x00000800
ENCRYPTED_NOTE_PREFIX = "SMARTDESK_AES256GCM_V1:"
_PBKDF2_ITERATIONS = 310_000
_NOTE_AAD = b"SmartDesk-Note-v1"
_SQL_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def harden_windows_dll_search() -> bool:
    """Restrict Windows DLL search order to System32 (0x00000800) to prevent DLL hijacking."""
    if sys.platform != "win32":
        return False
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        res = kernel32.SetDefaultDllDirectories(LOAD_LIBRARY_SEARCH_SYSTEM32)
        return bool(res)
    except Exception:  # noqa: BLE001
        return False


def create_secure_ssl_context() -> ssl.SSLContext:
    """Build an SSLContext enforcing TLS 1.2+ and certifi CA bundle verification."""
    ctx = ssl.create_default_context(cafile=certifi.where())
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


def enforce_https_url(url: str) -> str:
    """Validate that an external API URL strictly uses HTTPS with a valid host."""
    cleaned = str(url).strip()
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme.lower() != "https" or not parsed.netloc:
        raise ValueError(f"Insecure or invalid HTTPS URL rejected: {url!r}")
    return cleaned


def validate_sql_identifier(identifier: str, allowed: frozenset[str] | None = None) -> str:
    """Validate SQL table/column identifiers against an explicit allowlist."""
    if not _SQL_IDENT_RE.match(identifier):
        raise ValueError(f"Unsafe SQL identifier rejected: {identifier!r}")
    if allowed is not None and identifier not in allowed:
        raise ValueError(f"Unexpected SQL identifier rejected: {identifier!r}")
    return identifier


def sanitize_file_path(
    raw_path: Path | str,
    base_dir: Path | str | None = None,
    allowed_extensions: tuple[str, ...] | set[str] | None = None,
) -> Path:
    """Sanitize a file path against null-byte, ADS, and path traversal attacks."""
    text = str(raw_path).strip()
    if not text or "\x00" in text:
        raise ValueError("Invalid file path: empty or contains null byte")

    raw_obj = Path(text)
    if ".." in raw_obj.parts:
        raise ValueError(f"Path traversal ('..') rejected: {raw_path!r}")

    # Reject Windows Alternate Data Streams (e.g., file.txt:hidden) while allowing C:\ drive prefix
    tail = text[2:] if len(text) >= 2 and text[1] == ":" else text
    if ":" in tail:
        raise ValueError(f"Alternate data stream syntax rejected: {raw_path!r}")

    resolved = raw_obj.expanduser().resolve()

    if base_dir is not None:
        base_resolved = Path(base_dir).expanduser().resolve()
        if not resolved.is_relative_to(base_resolved):
            raise ValueError(
                f"Path escapes allowed directory ({base_resolved}): {resolved}"
            )

    if allowed_extensions is not None:
        normalized_exts = {
            ext.lower() if ext.startswith(".") else f".{ext.lower()}"
            for ext in allowed_extensions
        }
        if resolved.suffix.lower() not in normalized_exts:
            raise ValueError(
                f"Disallowed file extension {resolved.suffix!r}; allowed: {sorted(normalized_exts)}"
            )

    return resolved


def _derive_aes256_key(passphrase: str, salt: bytes) -> bytes:
    if not passphrase:
        raise ValueError("Passphrase cannot be empty")
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=_PBKDF2_ITERATIONS,
    )
    return kdf.derive(passphrase.encode("utf-8"))


def is_encrypted_note(value: str) -> bool:
    """Return True if note content carries the SmartDesk AES-256-GCM envelope prefix."""
    return isinstance(value, str) and value.startswith(ENCRYPTED_NOTE_PREFIX)


def encrypt_note_content(plaintext: str, passphrase: str) -> str:
    """Encrypt sensitive note text with AES-256-GCM and a PBKDF2-SHA256 derived key."""
    salt = os.urandom(16)
    nonce = os.urandom(12)
    key = _derive_aes256_key(passphrase, salt)
    ct = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), _NOTE_AAD)
    envelope = {
        "v": 1,
        "salt": base64.b64encode(salt).decode("ascii"),
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "ct": base64.b64encode(ct).decode("ascii"),
    }
    return ENCRYPTED_NOTE_PREFIX + json.dumps(envelope, separators=(",", ":"))


def decrypt_note_content(token: str, passphrase: str) -> str:
    """Decrypt a note encrypted by encrypt_note_content; raises ValueError on wrong passphrase."""
    if not is_encrypted_note(token):
        raise ValueError("Content is not an AES-256-GCM encrypted note")
    try:
        envelope = json.loads(token[len(ENCRYPTED_NOTE_PREFIX):])
        salt = base64.b64decode(envelope["salt"])
        nonce = base64.b64decode(envelope["nonce"])
        ct = base64.b64decode(envelope["ct"])
        key = _derive_aes256_key(passphrase, salt)
        plain = AESGCM(key).decrypt(nonce, ct, _NOTE_AAD)
        return plain.decode("utf-8")
    except (InvalidTag, KeyError, json.JSONDecodeError, ValueError) as exc:
        raise ValueError("Invalid passphrase or corrupted encrypted note") from exc
