from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import threading
import time
from collections import deque
from typing import Any

from app.config import ADMIN_SESSION_TTL_SECONDS, SESSION_SECRET, SESSION_TTL_SECONDS

_PBKDF2_ITERATIONS = 200_000
_DUMMY_PASSWORD_HASH = ""


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        _PBKDF2_ITERATIONS,
    )
    salt_b64 = base64.b64encode(salt).decode("ascii")
    digest_b64 = base64.b64encode(digest).decode("ascii")
    return f"pbkdf2_sha256${_PBKDF2_ITERATIONS}${salt_b64}${digest_b64}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        algo, iter_str, salt_b64, digest_b64 = stored_hash.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        iterations = int(iter_str)
        salt = base64.b64decode(salt_b64.encode("ascii"))
        expected = base64.b64decode(digest_b64.encode("ascii"))
        actual = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            salt,
            iterations,
        )
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def generate_router_api_key() -> str:
    return f"ro-{secrets.token_urlsafe(32)}"


def generate_global_router_api_key() -> str:
    return f"rog-{secrets.token_urlsafe(32)}"


def hash_api_key(api_key: str) -> str:
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()


def mask_secret(value: str, visible_prefix: int = 6, visible_suffix: int = 4) -> str:
    if not value:
        return ""
    if len(value) <= visible_prefix + visible_suffix + 3:
        return "*" * len(value)
    return f"{value[:visible_prefix]}...{value[-visible_suffix:]}"


def dummy_verify_password(password: str) -> None:
    """Spend comparable PBKDF2 time when a login identifier does not exist."""
    global _DUMMY_PASSWORD_HASH
    if not _DUMMY_PASSWORD_HASH:
        _DUMMY_PASSWORD_HASH = hash_password(secrets.token_urlsafe(24))
    verify_password(password, _DUMMY_PASSWORD_HASH)


def create_session_token(
    subject: str,
    role: str = "admin",
    *,
    token_version: int | None = None,
    ttl_seconds: int | None = None,
    include_csrf: bool = False,
) -> str:
    if role not in {"admin", "user"}:
        raise ValueError("Unsupported session role")
    ttl = ttl_seconds if ttl_seconds is not None else (
        ADMIN_SESSION_TTL_SECONDS if role == "admin" else SESSION_TTL_SECONDS
    )
    payload: dict[str, Any] = {
        "u": subject,
        "r": role,
        "exp": int(time.time()) + ttl,
        "n": secrets.token_hex(8),
    }
    if token_version is not None:
        payload["tv"] = int(token_version)
    if include_csrf:
        payload["csrf"] = secrets.token_urlsafe(24)
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    payload_b64 = base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")
    sig = hmac.new(
        SESSION_SECRET.encode("utf-8"),
        payload_b64.encode("ascii"),
        hashlib.sha256,
    ).digest()
    sig_b64 = base64.urlsafe_b64encode(sig).rstrip(b"=").decode("ascii")
    return f"{payload_b64}.{sig_b64}"


def verify_csrf_token(provided: str | None, expected: str | None) -> bool:
    if not provided or not expected:
        return False
    return hmac.compare_digest(provided.strip(), expected.strip())


class LoginRateLimiter:
    """In-memory sliding-window brute-force protection for admin logins."""

    def __init__(self, max_attempts: int = 5, window_seconds: int = 900) -> None:
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self._failures: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def _prune(self, key: str, now: float) -> deque[float]:
        dq = self._failures.get(key)
        if dq is None:
            dq = deque()
            self._failures[key] = dq
        cutoff = now - self.window_seconds
        while dq and dq[0] <= cutoff:
            dq.popleft()
        if not dq:
            self._failures.pop(key, None)
        return dq

    def check(self, *keys: str) -> tuple[bool, int]:
        now = time.time()
        with self._lock:
            retry_after = 0
            for key in keys:
                if not key:
                    continue
                dq = self._prune(key, now)
                if len(dq) >= self.max_attempts:
                    wait = int(self.window_seconds - (now - dq[0])) + 1
                    retry_after = max(retry_after, wait)
            return retry_after == 0, retry_after

    def record_failure(self, *keys: str) -> None:
        now = time.time()
        with self._lock:
            for key in keys:
                if not key:
                    continue
                dq = self._prune(key, now)
                dq.append(now)
                self._failures[key] = dq

    def reset(self, *keys: str) -> None:
        with self._lock:
            for key in keys:
                self._failures.pop(key, None)


admin_login_limiter = LoginRateLimiter(max_attempts=5, window_seconds=900)


def verify_session_token(token: str | None) -> dict[str, Any] | None:
    if not token or "." not in token:
        return None
    try:
        payload_b64, sig_b64 = token.split(".", 1)
        expected_sig = hmac.new(
            SESSION_SECRET.encode("utf-8"),
            payload_b64.encode("ascii"),
            hashlib.sha256,
        ).digest()
        expected_b64 = base64.urlsafe_b64encode(expected_sig).rstrip(b"=").decode("ascii")
        if not hmac.compare_digest(sig_b64, expected_b64):
            return None
        padding = "=" * (-len(payload_b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(payload_b64 + padding).decode("utf-8"))
        if not isinstance(payload, dict):
            return None
        if int(payload.get("exp", 0)) < int(time.time()):
            return None
        if not payload.get("u"):
            return None
        return payload
    except Exception:
        return None
