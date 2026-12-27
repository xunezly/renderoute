from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import uuid
from typing import Any

from app.config import (
    ADMIN_PASSWORD,
    ADMIN_PASSWORD_FROM_ENV,
    ADMIN_USERNAME,
    ADMIN_EMAIL,
    DATABASE_URL,
    MAX_GLOBAL_ROUTERS_PER_USER,
    MAX_ROUTERS_PER_USER,
    DB_PATH,
    MAX_LOG_ROWS,
)
from app.security import (
    dummy_verify_password,
    generate_global_router_api_key,
    generate_router_api_key,
    hash_api_key,
    hash_password,
    mask_secret,
    verify_password,
)

_LOCK = threading.RLock()


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    return slug[:48] or f"router-{uuid.uuid4().hex[:6]}"


class RouterLimitReached(Exception):
    """The user already owns the configured maximum number of routers."""


class GlobalRouterLimitReached(Exception):
    """The user already owns the configured maximum number of global routes."""


class _Database:
    def __init__(self) -> None:
        self._is_postgres = DATABASE_URL.startswith(("postgres://", "postgresql://"))
        self._pg_mod: Any = None
        if self._is_postgres:
            try:
                import psycopg  # type: ignore

                self._pg_mod = psycopg
            except ImportError as exc:
                raise RuntimeError(
                    "DATABASE_URL is set to PostgreSQL, but 'psycopg' is not installed. "
                    "Add psycopg[binary] to requirements.txt or unset DATABASE_URL to use SQLite."
                ) from exc
        else:
            DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> Any:
        if self._is_postgres:
            url = DATABASE_URL.replace("postgres://", "postgresql://", 1)
            return self._pg_mod.connect(url)
        conn = sqlite3.connect(str(DB_PATH), check_same_thread=False, timeout=30)
        conn.execute("PRAGMA busy_timeout=30000")
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _q(self, sql: str) -> str:
        if self._is_postgres:
            return sql.replace("?", "%s")
        return sql

    def _fetchall(self, conn: Any, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        cur = conn.cursor()
        cur.execute(self._q(sql), params)
        rows = cur.fetchall()
        if self._is_postgres:
            cols = [desc[0] for desc in cur.description or []]
            return [dict(zip(cols, row)) for row in rows]
        return [dict(row) for row in rows]

    def _fetchone(self, conn: Any, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        rows = self._fetchall(conn, sql, params)
        return rows[0] if rows else None

    def _execute(self, conn: Any, sql: str, params: tuple[Any, ...] = ()) -> None:
        cur = conn.cursor()
        cur.execute(self._q(sql), params)

    def _init_schema(self) -> None:
        with _LOCK:
            conn = self._connect()
            try:
                pk_type = "BIGSERIAL PRIMARY KEY" if self._is_postgres else "INTEGER PRIMARY KEY AUTOINCREMENT"
                self._execute(
                    conn,
                    """
                    CREATE TABLE IF NOT EXISTS admins (
                        id INTEGER PRIMARY KEY,
                        username TEXT UNIQUE NOT NULL,
                        password_hash TEXT NOT NULL,
                        token_version INTEGER NOT NULL DEFAULT 1,
                        password_updated_via_ui INTEGER NOT NULL DEFAULT 0,
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL
                    )
                    """,
                )
                self._execute(
                    conn,
                    f"""
                    CREATE TABLE IF NOT EXISTS admin_audit_logs (
                        id {pk_type},
                        event TEXT NOT NULL,
                        detail TEXT,
                        ip_address TEXT,
                        success INTEGER NOT NULL DEFAULT 1,
                        created_at REAL NOT NULL
                    )
                    """,
                )
                self._execute(
                    conn,
                    """
                    CREATE TABLE IF NOT EXISTS users (
                        id TEXT PRIMARY KEY,
                        firebase_uid TEXT UNIQUE NOT NULL,
                        email TEXT UNIQUE NOT NULL,
                        display_name TEXT NOT NULL,
                        photo_url TEXT,
                        is_active INTEGER NOT NULL DEFAULT 1,
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL,
                        last_login_at REAL NOT NULL
                    )
                    """,
                )
                self._execute(
                    conn,
                    """
                    CREATE TABLE IF NOT EXISTS global_routers (
                        id TEXT PRIMARY KEY,
                        owner_id TEXT NOT NULL,
                        name TEXT NOT NULL,
                        slug TEXT UNIQUE NOT NULL,
                        member_router_ids_json TEXT NOT NULL,
                        router_api_key TEXT UNIQUE NOT NULL,
                        router_api_key_hash TEXT UNIQUE NOT NULL,
                        max_output_tokens INTEGER,
                        is_active INTEGER NOT NULL DEFAULT 1,
                        request_count INTEGER NOT NULL DEFAULT 0,
                        error_count INTEGER NOT NULL DEFAULT 0,
                        total_prompt_tokens INTEGER NOT NULL DEFAULT 0,
                        total_completion_tokens INTEGER NOT NULL DEFAULT 0,
                        total_tokens INTEGER NOT NULL DEFAULT 0,
                        last_used_at REAL,
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL
                    )
                    """,
                )
                self._execute(conn, "CREATE INDEX IF NOT EXISTS idx_global_routers_owner_id ON global_routers (owner_id)")
                self._execute(
                    conn,
                    """
                    CREATE TABLE IF NOT EXISTS routers (
                        id TEXT PRIMARY KEY,
                        owner_id TEXT,
                        name TEXT NOT NULL,
                        slug TEXT UNIQUE NOT NULL,
                        provider TEXT NOT NULL DEFAULT 'openai',
                        base_url TEXT NOT NULL,
                        upstream_api_key TEXT NOT NULL,
                        router_api_key TEXT UNIQUE NOT NULL,
                        router_api_key_hash TEXT UNIQUE NOT NULL,
                        models_json TEXT NOT NULL,
                        default_model TEXT,
                        max_output_tokens INTEGER,
                        is_active INTEGER NOT NULL DEFAULT 1,
                        request_count INTEGER NOT NULL DEFAULT 0,
                        error_count INTEGER NOT NULL DEFAULT 0,
                        total_prompt_tokens INTEGER NOT NULL DEFAULT 0,
                        total_completion_tokens INTEGER NOT NULL DEFAULT 0,
                        total_tokens INTEGER NOT NULL DEFAULT 0,
                        last_used_at REAL,
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL
                    )
                    """,
                )
                self._execute(
                    conn,
                    f"""
                    CREATE TABLE IF NOT EXISTS request_logs (
                        id {pk_type},
                        router_id TEXT,
                        router_name TEXT,
                        endpoint TEXT NOT NULL,
                        model TEXT,
                        stream INTEGER NOT NULL DEFAULT 0,
                        status_code INTEGER NOT NULL,
                        latency_ms INTEGER NOT NULL,
                        prompt_tokens INTEGER,
                        completion_tokens INTEGER,
                        error_message TEXT,
                        user_id TEXT,
                        created_at REAL NOT NULL
                    )
                    """,
                )
                self._ensure_user_schema(conn)
                self._ensure_admin(conn)
                conn.commit()
            finally:
                conn.close()


    def _ensure_user_schema(self, conn: Any) -> None:
        """Non-destructive migration for installations created before accounts."""
        if self._is_postgres:
            admin_names = {
                row["column_name"]
                for row in self._fetchall(
                    conn,
                    "SELECT column_name FROM information_schema.columns WHERE table_name = ?",
                    ("admins",),
                )
            }
            router_names = {
                row["column_name"]
                for row in self._fetchall(
                    conn,
                    "SELECT column_name FROM information_schema.columns WHERE table_name = ?",
                    ("routers",),
                )
            }
            log_names = {
                row["column_name"]
                for row in self._fetchall(
                    conn,
                    "SELECT column_name FROM information_schema.columns WHERE table_name = ?",
                    ("request_logs",),
                )
            }
        else:
            admin_names = {row["name"] for row in self._fetchall(conn, "PRAGMA table_info(admins)")}
            router_names = {row["name"] for row in self._fetchall(conn, "PRAGMA table_info(routers)")}
            log_names = {row["name"] for row in self._fetchall(conn, "PRAGMA table_info(request_logs)")}
        if "token_version" not in admin_names:
            self._execute(conn, "ALTER TABLE admins ADD COLUMN token_version INTEGER NOT NULL DEFAULT 1")
        if "password_updated_via_ui" not in admin_names:
            self._execute(conn, "ALTER TABLE admins ADD COLUMN password_updated_via_ui INTEGER NOT NULL DEFAULT 0")
        if "owner_id" not in router_names:
            self._execute(conn, "ALTER TABLE routers ADD COLUMN owner_id TEXT")
        if "max_output_tokens" not in router_names:
            self._execute(conn, "ALTER TABLE routers ADD COLUMN max_output_tokens INTEGER")
        added_tokens_col = False
        if "total_prompt_tokens" not in router_names:
            self._execute(conn, "ALTER TABLE routers ADD COLUMN total_prompt_tokens INTEGER NOT NULL DEFAULT 0")
            added_tokens_col = True
        if "total_completion_tokens" not in router_names:
            self._execute(conn, "ALTER TABLE routers ADD COLUMN total_completion_tokens INTEGER NOT NULL DEFAULT 0")
            added_tokens_col = True
        if "total_tokens" not in router_names:
            self._execute(conn, "ALTER TABLE routers ADD COLUMN total_tokens INTEGER NOT NULL DEFAULT 0")
            added_tokens_col = True
        if "user_id" not in log_names:
            self._execute(conn, "ALTER TABLE request_logs ADD COLUMN user_id TEXT")
        self._execute(conn, "CREATE INDEX IF NOT EXISTS idx_routers_owner_id ON routers (owner_id)")
        self._execute(conn, "CREATE INDEX IF NOT EXISTS idx_request_logs_user_id ON request_logs (user_id)")
        self._execute(
            conn,
            """UPDATE request_logs SET user_id = (
                   SELECT owner_id FROM routers WHERE routers.id = request_logs.router_id
               ) WHERE user_id IS NULL""",
        )
        if added_tokens_col:
            self._execute(
                conn,
                """
                UPDATE routers SET
                    total_prompt_tokens = COALESCE((SELECT SUM(COALESCE(prompt_tokens, 0)) FROM request_logs WHERE request_logs.router_id = routers.id), 0),
                    total_completion_tokens = COALESCE((SELECT SUM(COALESCE(completion_tokens, 0)) FROM request_logs WHERE request_logs.router_id = routers.id), 0),
                    total_tokens = COALESCE((SELECT SUM(COALESCE(prompt_tokens, 0) + COALESCE(completion_tokens, 0)) FROM request_logs WHERE request_logs.router_id = routers.id), 0)
                """,
            )

    def _ensure_admin(self, conn: Any) -> None:
        now = time.time()
        existing = self._fetchone(conn, "SELECT * FROM admins WHERE id = 1")
        if existing is None:
            initial_identifier = ADMIN_EMAIL or ADMIN_USERNAME
            self._execute(
                conn,
                """
                INSERT INTO admins (id, username, password_hash, token_version, password_updated_via_ui, created_at, updated_at)
                VALUES (1, ?, ?, 1, 0, ?, ?)
                """,
                (initial_identifier, hash_password(ADMIN_PASSWORD), now, now),
            )
        elif ADMIN_PASSWORD_FROM_ENV and not int(existing.get("password_updated_via_ui") or 0):
            # Sync env-configured credentials only until the admin updates them in the dashboard.
            if not verify_password(ADMIN_PASSWORD, existing["password_hash"]):
                self._execute(
                    conn,
                    """
                    UPDATE admins
                    SET password_hash = ?, token_version = token_version + 1, updated_at = ?
                    WHERE id = 1
                    """,
                    (hash_password(ADMIN_PASSWORD), now),
                )

    @property
    def storage_backend(self) -> str:
        return "postgresql" if self._is_postgres else f"sqlite ({DB_PATH.name})"

    @property
    def storage_persistent_hint(self) -> str:
        if self._is_postgres:
            return "PostgreSQL (persistent across Render redeploys)"
        path_str = str(DB_PATH)
        if path_str.startswith("/data"):
            return "SQLite on /data persistent disk"
        return "Local SQLite (ephemeral on Render free tier unless DATABASE_URL or a Render Disk is attached)"

    # --- Users / Google Firebase Auth ---

    @staticmethod
    def _serialize_user(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"],
            "firebase_uid": row["firebase_uid"],
            "email": row["email"],
            "display_name": row["display_name"],
            "photo_url": row.get("photo_url") or "",
            "is_active": bool(row["is_active"]),
            "created_at": row["created_at"],
        }

    def upsert_google_user(
        self,
        *,
        firebase_uid: str,
        email: str,
        display_name: str,
        photo_url: str,
    ) -> dict[str, Any]:
        now = time.time()
        with _LOCK:
            conn = self._connect()
            try:
                self._execute(
                    conn,
                    """
                    INSERT INTO users (
                        id, firebase_uid, email, display_name, photo_url,
                        is_active, created_at, updated_at, last_login_at
                    ) VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?)
                    ON CONFLICT(firebase_uid) DO UPDATE SET
                        email = excluded.email,
                        display_name = excluded.display_name,
                        photo_url = excluded.photo_url,
                        updated_at = excluded.updated_at,
                        last_login_at = excluded.last_login_at
                    """,
                    (uuid.uuid4().hex, firebase_uid, email.lower(), display_name, photo_url, now, now, now),
                )
                conn.commit()
                row = self._fetchone(conn, "SELECT * FROM users WHERE firebase_uid = ?", (firebase_uid,))
                assert row is not None
                if not row["is_active"]:
                    raise ValueError("This account is disabled.")
                return self._serialize_user(row)
            finally:
                conn.close()

    def get_user(self, user_id: str) -> dict[str, Any] | None:
        with _LOCK:
            conn = self._connect()
            try:
                row = self._fetchone(conn, "SELECT * FROM users WHERE id = ?", (user_id,))
                return self._serialize_user(row) if row and row["is_active"] else None
            finally:
                conn.close()

    def count_user_routers(self, user_id: str) -> int:
        with _LOCK:
            conn = self._connect()
            try:
                row = self._fetchone(conn, "SELECT COUNT(*) AS total FROM routers WHERE owner_id = ?", (user_id,))
                return int(row["total"] if row else 0)
            finally:
                conn.close()

    # --- Admin ---

    def verify_admin(self, username: str, password: str) -> dict[str, Any] | None:
        with _LOCK:
            conn = self._connect()
            try:
                raw_login = username.strip().lower()
                alias_login = ADMIN_USERNAME.lower() if raw_login == ADMIN_EMAIL else raw_login
                row = self._fetchone(
                    conn,
                    "SELECT id, username, password_hash, token_version FROM admins WHERE lower(username) = ? OR lower(username) = ?",
                    (raw_login, alias_login),
                )
                if not row:
                    # Also accept ADMIN_EMAIL when admin row still holds legacy username.
                    dummy_verify_password(password)
                    return None
                if not verify_password(password, row["password_hash"]):
                    return None
                return {
                    "id": row["id"],
                    "username": row["username"],
                    "token_version": int(row.get("token_version") or 1),
                }
            finally:
                conn.close()

    def get_admin(self) -> dict[str, Any] | None:
        with _LOCK:
            conn = self._connect()
            try:
                row = self._fetchone(
                    conn,
                    "SELECT id, username, token_version, password_updated_via_ui, created_at, updated_at FROM admins WHERE id = 1",
                )
                if row:
                    row["token_version"] = int(row.get("token_version") or 1)
                    row["password_updated_via_ui"] = bool(row.get("password_updated_via_ui"))
                return row
            finally:
                conn.close()

    def bump_admin_token_version(self) -> int:
        with _LOCK:
            conn = self._connect()
            try:
                self._execute(
                    conn,
                    "UPDATE admins SET token_version = token_version + 1, updated_at = ? WHERE id = 1",
                    (time.time(),),
                )
                conn.commit()
                row = self._fetchone(conn, "SELECT token_version FROM admins WHERE id = 1")
                return int(row["token_version"]) if row else 1
            finally:
                conn.close()

    def update_admin_credentials(
        self,
        current_password: str,
        new_username: str | None = None,
        new_password: str | None = None,
    ) -> tuple[bool, dict[str, Any] | str]:
        with _LOCK:
            conn = self._connect()
            try:
                row = self._fetchone(conn, "SELECT * FROM admins WHERE id = 1")
                if not row or not verify_password(current_password, row["password_hash"]):
                    return False, "Current password is incorrect."
                username = (new_username or row["username"]).strip().lower()
                if not username or "@" not in username and len(username) < 3:
                    return False, "Enter a valid admin email address."
                if new_password and verify_password(new_password, row["password_hash"]):
                    return False, "New password must be different from your current password."
                password_hash = hash_password(new_password) if new_password else row["password_hash"]
                pw_via_ui = 1 if new_password else int(row.get("password_updated_via_ui") or 0)
                new_token_version = int(row.get("token_version") or 1) + 1
                self._execute(
                    conn,
                    """
                    UPDATE admins
                    SET username = ?, password_hash = ?, token_version = ?,
                        password_updated_via_ui = ?, updated_at = ?
                    WHERE id = 1
                    """,
                    (username, password_hash, new_token_version, pw_via_ui, time.time()),
                )
                conn.commit()
                return True, {"username": username, "token_version": new_token_version}
            finally:
                conn.close()

    def record_admin_audit(
        self,
        *,
        event: str,
        detail: str = "",
        ip_address: str = "",
        success: bool = True,
    ) -> None:
        with _LOCK:
            conn = self._connect()
            try:
                self._execute(
                    conn,
                    """
                    INSERT INTO admin_audit_logs (event, detail, ip_address, success, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (event[:64], detail[:240], ip_address[:64], 1 if success else 0, time.time()),
                )
                self._execute(
                    conn,
                    """
                    DELETE FROM admin_audit_logs
                    WHERE id NOT IN (
                        SELECT id FROM admin_audit_logs ORDER BY id DESC LIMIT 100
                    )
                    """,
                )
                conn.commit()
            finally:
                conn.close()

    def get_admin_overview(self, recent_users_limit: int = 50) -> dict[str, Any]:
        safe_limit = max(1, min(recent_users_limit, 200))
        with _LOCK:
            conn = self._connect()
            try:
                users_agg = self._fetchone(
                    conn,
                    "SELECT COUNT(*) AS total, SUM(CASE WHEN is_active = 1 THEN 1 ELSE 0 END) AS active FROM users",
                ) or {"total": 0, "active": 0}
                routers_agg = self._fetchone(
                    conn,
                    """
                    SELECT
                        COUNT(*) AS total,
                        SUM(CASE WHEN is_active = 1 THEN 1 ELSE 0 END) AS active,
                        COALESCE(SUM(request_count), 0) AS requests,
                        COALESCE(SUM(error_count), 0) AS errors,
                        COALESCE(SUM(total_tokens), 0) AS tokens
                    FROM routers
                    """,
                ) or {"total": 0, "active": 0, "requests": 0, "errors": 0, "tokens": 0}
                global_agg = self._fetchone(
                    conn,
                    """
                    SELECT
                        COUNT(*) AS total,
                        COALESCE(SUM(request_count), 0) AS requests,
                        COALESCE(SUM(error_count), 0) AS errors,
                        COALESCE(SUM(total_tokens), 0) AS tokens
                    FROM global_routers
                    """,
                ) or {"total": 0, "requests": 0, "errors": 0, "tokens": 0}
                users = self._fetchall(
                    conn,
                    """
                    SELECT
                        u.id,
                        u.display_name,
                        u.email,
                        u.is_active,
                        u.created_at,
                        u.last_login_at,
                        COUNT(r.id) AS router_count,
                        COALESCE(SUM(r.total_tokens), 0) AS router_tokens
                    FROM users u
                    LEFT JOIN routers r ON r.owner_id = u.id
                    GROUP BY u.id, u.display_name, u.email, u.is_active, u.created_at, u.last_login_at
                    ORDER BY u.created_at DESC
                    LIMIT ?
                    """,
                    (safe_limit,),
                )
                global_by_user = {
                    row["owner_id"]: {
                        "count": int(row["cnt"] or 0),
                        "tokens": int(row["tok"] or 0),
                    }
                    for row in self._fetchall(
                        conn,
                        "SELECT owner_id, COUNT(*) AS cnt, COALESCE(SUM(total_tokens), 0) AS tok FROM global_routers GROUP BY owner_id",
                    )
                }
                for u in users:
                    g_info = global_by_user.get(u["id"], {"count": 0, "tokens": 0})
                    u["is_active"] = bool(u["is_active"])
                    u["router_count"] = int(u["router_count"] or 0)
                    u["global_router_count"] = g_info["count"]
                    u["total_tokens"] = int(u["router_tokens"] or 0) + g_info["tokens"]
                audit_logs = self._fetchall(
                    conn,
                    "SELECT id, event, detail, ip_address, success, created_at FROM admin_audit_logs ORDER BY id DESC LIMIT 25",
                )
                for a in audit_logs:
                    a["success"] = bool(a["success"])
                return {
                    "total_users": int(users_agg.get("total") or 0),
                    "active_users": int(users_agg.get("active") or 0),
                    "total_routers": int(routers_agg.get("total") or 0),
                    "active_routers": int(routers_agg.get("active") or 0),
                    "total_global_routers": int(global_agg.get("total") or 0),
                    "total_requests": int(routers_agg.get("requests") or 0) + int(global_agg.get("requests") or 0),
                    "total_errors": int(routers_agg.get("errors") or 0) + int(global_agg.get("errors") or 0),
                    "total_tokens": int(routers_agg.get("tokens") or 0) + int(global_agg.get("tokens") or 0),
                    "storage_backend": self.storage_backend,
                    "storage_hint": self.storage_persistent_hint,
                    "users": users,
                    "audit_logs": audit_logs,
                }
            finally:
                conn.close()

    # --- Routers ---

    @staticmethod
    def _serialize_router(row: dict[str, Any], include_secrets: bool = False) -> dict[str, Any]:
        models = json.loads(row["models_json"] or "[]")
        default_model = row.get("default_model") or (models[0] if models else None)
        raw_max_out = row.get("max_output_tokens")
        max_output_tokens = int(raw_max_out) if raw_max_out is not None and int(raw_max_out) > 0 else None
        item: dict[str, Any] = {
            "id": row["id"],
            "owner_id": row.get("owner_id"),
            "name": row["name"],
            "slug": row["slug"],
            "provider": row["provider"],
            "base_url": row["base_url"],
            "upstream_api_key_masked": mask_secret(row["upstream_api_key"]),
            "router_api_key": row["router_api_key"],
            "router_api_key_masked": mask_secret(row["router_api_key"], 7, 4),
            "models": models,
            "default_model": default_model,
            "max_output_tokens": max_output_tokens,
            "is_active": bool(row["is_active"]),
            "request_count": int(row["request_count"] or 0),
            "error_count": int(row["error_count"] or 0),
            "total_prompt_tokens": int(row.get("total_prompt_tokens") or 0),
            "total_completion_tokens": int(row.get("total_completion_tokens") or 0),
            "total_tokens": int(row.get("total_tokens") or 0),
            "last_used_at": row["last_used_at"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
        if include_secrets:
            item["upstream_api_key"] = row["upstream_api_key"]
            item["router_api_key_hash"] = row["router_api_key_hash"]
        return item

    def _unique_slug(self, conn: Any, name: str, exclude_id: str | None = None, table: str = "routers") -> str:
        base = _slugify(name)
        candidate = base
        idx = 2
        while True:
            if exclude_id:
                existing = self._fetchone(
                    conn,
                    f"SELECT id FROM {table} WHERE slug = ? AND id != ?",
                    (candidate, exclude_id),
                )
            else:
                existing = self._fetchone(conn, f"SELECT id FROM {table} WHERE slug = ?", (candidate,))
            if not existing:
                return candidate
            candidate = f"{base}-{idx}"
            idx += 1

    def list_routers(self, include_secrets: bool = False, user_id: str = "") -> list[dict[str, Any]]:
        with _LOCK:
            conn = self._connect()
            try:
                if user_id:
                    rows = self._fetchall(conn, "SELECT * FROM routers WHERE owner_id = ? ORDER BY created_at DESC", (user_id,))
                else:
                    rows = self._fetchall(conn, "SELECT * FROM routers ORDER BY created_at DESC")
                return [self._serialize_router(r, include_secrets=include_secrets) for r in rows]
            finally:
                conn.close()

    def get_router(self, router_id: str, include_secrets: bool = False, user_id: str = "") -> dict[str, Any] | None:
        with _LOCK:
            conn = self._connect()
            try:
                if user_id:
                    row = self._fetchone(conn, "SELECT * FROM routers WHERE id = ? AND owner_id = ?", (router_id, user_id))
                else:
                    row = self._fetchone(conn, "SELECT * FROM routers WHERE id = ?", (router_id,))
                return self._serialize_router(row, include_secrets=include_secrets) if row else None
            finally:
                conn.close()

    def get_router_by_slug(self, slug: str, include_secrets: bool = True) -> dict[str, Any] | None:
        with _LOCK:
            conn = self._connect()
            try:
                row = self._fetchone(conn, "SELECT * FROM routers WHERE slug = ?", (slug,))
                return self._serialize_router(row, include_secrets=include_secrets) if row else None
            finally:
                conn.close()

    def get_router_by_api_key(self, api_key: str) -> dict[str, Any] | None:
        if not api_key:
            return None
        key_hash = hash_api_key(api_key.strip())
        with _LOCK:
            conn = self._connect()
            try:
                row = self._fetchone(
                    conn,
                    "SELECT * FROM routers WHERE router_api_key_hash = ?",
                    (key_hash,),
                )
                return self._serialize_router(row, include_secrets=True) if row else None
            finally:
                conn.close()

    def create_router(
        self,
        *,
        name: str,
        provider: str,
        base_url: str,
        upstream_api_key: str,
        owner_id: str,
        models: list[str],
        default_model: str | None = None,
        max_output_tokens: int | None = None,
    ) -> dict[str, Any]:
        now = time.time()
        router_id = uuid.uuid4().hex
        router_api_key = generate_router_api_key()
        router_api_key_hash = hash_api_key(router_api_key)
        clean_models = list(dict.fromkeys([m.strip() for m in models if m and m.strip()]))
        chosen_default = (
            default_model.strip()
            if default_model and default_model.strip() in clean_models
            else (clean_models[0] if clean_models else None)
        )
        clean_max_out = int(max_output_tokens) if max_output_tokens and int(max_output_tokens) > 0 else None
        with _LOCK:
            conn = self._connect()
            try:
                if self._is_postgres:
                    self._execute(conn, "SELECT id FROM users WHERE id = ? FOR UPDATE", (owner_id,))
                else:
                    conn.execute("BEGIN IMMEDIATE")
                router_count = self._fetchone(conn, "SELECT COUNT(*) AS total FROM routers WHERE owner_id = ?", (owner_id,))
                if int((router_count or {}).get("total", 0)) >= MAX_ROUTERS_PER_USER:
                    raise RouterLimitReached(f"You can create up to {MAX_ROUTERS_PER_USER} routers per account. Delete a router to free a slot.")
                slug = self._unique_slug(conn, name)
                self._execute(
                    conn,
                    """
                    INSERT INTO routers (
                        id, owner_id, name, slug, provider, base_url, upstream_api_key,
                        router_api_key, router_api_key_hash, models_json,
                        default_model, max_output_tokens, is_active, request_count, error_count,
                        total_prompt_tokens, total_completion_tokens, total_tokens,
                        last_used_at, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 0, 0, 0, 0, 0, NULL, ?, ?)
                    """,
                    (
                        router_id,
                        owner_id,
                        name.strip(),
                        slug,
                        provider.strip().lower() or "openai",
                        base_url.strip().rstrip("/"),
                        upstream_api_key.strip(),
                        router_api_key,
                        router_api_key_hash,
                        json.dumps(clean_models),
                        chosen_default,
                        clean_max_out,
                        now,
                        now,
                    ),
                )
                conn.commit()
                row = self._fetchone(conn, "SELECT * FROM routers WHERE id = ?", (router_id,))
                assert row is not None
                return self._serialize_router(row, include_secrets=False)
            except RouterLimitReached:
                conn.rollback()
                raise
            finally:
                conn.close()

    def update_router(
        self,
        router_id: str,
        user_id: str,
        *,
        name: str | None = None,
        provider: str | None = None,
        base_url: str | None = None,
        upstream_api_key: str | None = None,
        models: list[str] | None = None,
        default_model: str | None = None,
        max_output_tokens: int | None = None,
        update_max_output_tokens: bool = False,
        is_active: bool | None = None,
    ) -> dict[str, Any] | None:
        with _LOCK:
            conn = self._connect()
            try:
                row = self._fetchone(conn, "SELECT * FROM routers WHERE id = ? AND owner_id = ?", (router_id, user_id))
                if not row:
                    return None
                new_name = name.strip() if name is not None and name.strip() else row["name"]
                new_slug = self._unique_slug(conn, new_name, exclude_id=router_id) if new_name != row["name"] else row["slug"]
                new_provider = (
                    provider.strip().lower()
                    if provider is not None and provider.strip()
                    else row["provider"]
                )
                new_base_url = (
                    base_url.strip().rstrip("/")
                    if base_url is not None and base_url.strip()
                    else row["base_url"]
                )
                new_upstream_key = (
                    upstream_api_key.strip()
                    if upstream_api_key is not None and upstream_api_key.strip()
                    else row["upstream_api_key"]
                )
                if models is not None:
                    clean_models = list(dict.fromkeys([m.strip() for m in models if m and m.strip()]))
                else:
                    clean_models = json.loads(row["models_json"] or "[]")
                candidate_default = default_model.strip() if default_model is not None else row.get("default_model")
                new_default = candidate_default if candidate_default in clean_models else (clean_models[0] if clean_models else None)
                if update_max_output_tokens:
                    new_max_out = int(max_output_tokens) if max_output_tokens and int(max_output_tokens) > 0 else None
                else:
                    new_max_out = row.get("max_output_tokens")
                new_active = int(is_active) if is_active is not None else int(row["is_active"])
                self._execute(
                    conn,
                    """
                    UPDATE routers SET
                        name = ?, slug = ?, provider = ?, base_url = ?,
                        upstream_api_key = ?, models_json = ?, default_model = ?,
                        max_output_tokens = ?, is_active = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        new_name,
                        new_slug,
                        new_provider,
                        new_base_url,
                        new_upstream_key,
                        json.dumps(clean_models),
                        new_default,
                        new_max_out,
                        new_active,
                        time.time(),
                        router_id,
                    ),
                )
                conn.commit()
                updated = self._fetchone(conn, "SELECT * FROM routers WHERE id = ? AND owner_id = ?", (router_id, user_id))
                assert updated is not None
                return self._serialize_router(updated, include_secrets=False)
            finally:
                conn.close()

    def rotate_router_key(self, router_id: str, user_id: str) -> dict[str, Any] | None:
        new_key = generate_router_api_key()
        new_hash = hash_api_key(new_key)
        with _LOCK:
            conn = self._connect()
            try:
                row = self._fetchone(conn, "SELECT id FROM routers WHERE id = ? AND owner_id = ?", (router_id, user_id))
                if not row:
                    return None
                self._execute(
                    conn,
                    """
                    UPDATE routers SET router_api_key = ?, router_api_key_hash = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (new_key, new_hash, time.time(), router_id),
                )
                conn.commit()
                updated = self._fetchone(conn, "SELECT * FROM routers WHERE id = ? AND owner_id = ?", (router_id, user_id))
                assert updated is not None
                return self._serialize_router(updated, include_secrets=False)
            finally:
                conn.close()

    def delete_router(self, router_id: str, user_id: str) -> bool:
        with _LOCK:
            conn = self._connect()
            try:
                row = self._fetchone(conn, "SELECT id FROM routers WHERE id = ? AND owner_id = ?", (router_id, user_id))
                if not row:
                    return False
                self._execute(conn, "DELETE FROM routers WHERE id = ?", (router_id,))
                # Detach deleted router from any Global Routes owned by this user.
                g_rows = self._fetchall(conn, "SELECT id, member_router_ids_json FROM global_routers WHERE owner_id = ?", (user_id,))
                now = time.time()
                for gr in g_rows:
                    ids = json.loads(gr["member_router_ids_json"] or "[]")
                    if router_id in ids:
                        new_ids = [i for i in ids if i != router_id]
                        self._execute(
                            conn,
                            "UPDATE global_routers SET member_router_ids_json = ?, updated_at = ? WHERE id = ?",
                            (json.dumps(new_ids), now, gr["id"]),
                        )
                conn.commit()
                return True
            finally:
                conn.close()

    # --- Global Routes (Merged Routers) ---

    def _hydrate_global_router(
        self,
        conn: Any,
        row: dict[str, Any],
        *,
        include_member_secrets: bool = False,
    ) -> dict[str, Any]:
        member_ids = list(dict.fromkeys(json.loads(row["member_router_ids_json"] or "[]")))
        members: list[dict[str, Any]] = []
        active_members: list[dict[str, Any]] = []
        if member_ids:
            owner_id = row["owner_id"]
            owner_rows = self._fetchall(conn, "SELECT * FROM routers WHERE owner_id = ?", (owner_id,))
            by_id = {r["id"]: r for r in owner_rows}
            for mid in member_ids:
                m_row = by_id.get(mid)
                if not m_row:
                    continue
                serialized = self._serialize_router(m_row, include_secrets=include_member_secrets)
                members.append(serialized)
                if serialized["is_active"]:
                    active_members.append(serialized)

        merged_models: list[str] = []
        model_owners: dict[str, list[str]] = {}
        for m in active_members:
            for mid in m["models"]:
                if mid not in model_owners:
                    model_owners[mid] = []
                    merged_models.append(mid)
                model_owners[mid].append(m["name"])

        raw_max_out = row.get("max_output_tokens")
        max_output_tokens = int(raw_max_out) if raw_max_out is not None and int(raw_max_out) > 0 else None
        member_summaries = [
            {
                "id": m["id"],
                "name": m["name"],
                "slug": m["slug"],
                "provider": m["provider"],
                "is_active": m["is_active"],
                "model_count": len(m["models"]),
            }
            for m in members
        ]
        item: dict[str, Any] = {
            "id": row["id"],
            "is_global": True,
            "owner_id": row["owner_id"],
            "name": row["name"],
            "slug": row["slug"],
            "member_router_ids": [m["id"] for m in members],
            "members": member_summaries,
            "router_api_key": row["router_api_key"],
            "router_api_key_masked": mask_secret(row["router_api_key"], 8, 4),
            "models": merged_models,
            "default_model": merged_models[0] if merged_models else None,
            "model_owners": model_owners,
            "max_output_tokens": max_output_tokens,
            "is_active": bool(row["is_active"]),
            "request_count": int(row["request_count"] or 0),
            "error_count": int(row["error_count"] or 0),
            "total_prompt_tokens": int(row.get("total_prompt_tokens") or 0),
            "total_completion_tokens": int(row.get("total_completion_tokens") or 0),
            "total_tokens": int(row.get("total_tokens") or 0),
            "last_used_at": row["last_used_at"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
        if include_member_secrets:
            item["member_routers"] = active_members
        return item

    def list_global_routers(self, user_id: str) -> list[dict[str, Any]]:
        with _LOCK:
            conn = self._connect()
            try:
                rows = self._fetchall(
                    conn,
                    "SELECT * FROM global_routers WHERE owner_id = ? ORDER BY created_at DESC",
                    (user_id,),
                )
                return [self._hydrate_global_router(conn, r, include_member_secrets=False) for r in rows]
            finally:
                conn.close()

    def get_global_router(
        self,
        global_router_id: str,
        user_id: str,
        *,
        include_member_secrets: bool = False,
    ) -> dict[str, Any] | None:
        with _LOCK:
            conn = self._connect()
            try:
                row = self._fetchone(
                    conn,
                    "SELECT * FROM global_routers WHERE id = ? AND owner_id = ?",
                    (global_router_id, user_id),
                )
                return self._hydrate_global_router(conn, row, include_member_secrets=include_member_secrets) if row else None
            finally:
                conn.close()

    def get_global_router_by_api_key(self, api_key: str) -> dict[str, Any] | None:
        if not api_key:
            return None
        key_hash = hash_api_key(api_key.strip())
        with _LOCK:
            conn = self._connect()
            try:
                row = self._fetchone(
                    conn,
                    "SELECT * FROM global_routers WHERE router_api_key_hash = ?",
                    (key_hash,),
                )
                return self._hydrate_global_router(conn, row, include_member_secrets=True) if row else None
            finally:
                conn.close()

    def create_global_router(
        self,
        *,
        owner_id: str,
        name: str,
        member_router_ids: list[str],
        max_output_tokens: int | None = None,
    ) -> dict[str, Any]:
        now = time.time()
        clean_ids = list(dict.fromkeys([mid.strip() for mid in member_router_ids if mid and mid.strip()]))
        if not clean_ids:
            raise ValueError("Select at least one router to merge.")
        clean_max_out = int(max_output_tokens) if max_output_tokens and int(max_output_tokens) > 0 else None
        gid = uuid.uuid4().hex
        api_key = generate_global_router_api_key()
        api_key_hash = hash_api_key(api_key)
        with _LOCK:
            conn = self._connect()
            try:
                if self._is_postgres:
                    self._execute(conn, "SELECT id FROM users WHERE id = ? FOR UPDATE", (owner_id,))
                else:
                    conn.execute("BEGIN IMMEDIATE")
                cnt_row = self._fetchone(
                    conn,
                    "SELECT COUNT(*) AS total FROM global_routers WHERE owner_id = ?",
                    (owner_id,),
                )
                if int((cnt_row or {}).get("total", 0)) >= MAX_GLOBAL_ROUTERS_PER_USER:
                    raise GlobalRouterLimitReached(
                        f"You can create up to {MAX_GLOBAL_ROUTERS_PER_USER} global routes per account. Delete one to free a slot."
                    )
                owned_rows = self._fetchall(conn, "SELECT id, name FROM routers WHERE owner_id = ?", (owner_id,))
                owned_map = {r["id"]: r["name"] for r in owned_rows}
                valid_ids = [mid for mid in clean_ids if mid in owned_map]
                if len(valid_ids) != len(clean_ids):
                    raise ValueError("One or more selected routers do not exist in your account.")
                if not valid_ids:
                    raise ValueError("Select at least one valid router to merge.")
                chosen_name = name.strip()
                if not chosen_name:
                    if len(valid_ids) == len(owned_map) and len(valid_ids) > 1:
                        chosen_name = "GLOBAL_ALL"
                    else:
                        chosen_name = "_".join(re.sub(r"\s+", "_", owned_map[mid].strip()) for mid in valid_ids)[:80]
                slug = self._unique_slug(conn, chosen_name, table="global_routers")
                self._execute(
                    conn,
                    """
                    INSERT INTO global_routers (
                        id, owner_id, name, slug, member_router_ids_json,
                        router_api_key, router_api_key_hash, max_output_tokens,
                        is_active, request_count, error_count,
                        total_prompt_tokens, total_completion_tokens, total_tokens,
                        last_used_at, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, 0, 0, 0, 0, 0, NULL, ?, ?)
                    """,
                    (
                        gid,
                        owner_id,
                        chosen_name,
                        slug,
                        json.dumps(valid_ids),
                        api_key,
                        api_key_hash,
                        clean_max_out,
                        now,
                        now,
                    ),
                )
                conn.commit()
                row = self._fetchone(conn, "SELECT * FROM global_routers WHERE id = ?", (gid,))
                assert row is not None
                return self._hydrate_global_router(conn, row, include_member_secrets=False)
            except (GlobalRouterLimitReached, ValueError):
                conn.rollback()
                raise
            finally:
                conn.close()

    def update_global_router(
        self,
        global_router_id: str,
        user_id: str,
        *,
        name: str | None = None,
        member_router_ids: list[str] | None = None,
        max_output_tokens: int | None = None,
        update_max_output_tokens: bool = False,
        is_active: bool | None = None,
    ) -> dict[str, Any] | None:
        with _LOCK:
            conn = self._connect()
            try:
                row = self._fetchone(
                    conn,
                    "SELECT * FROM global_routers WHERE id = ? AND owner_id = ?",
                    (global_router_id, user_id),
                )
                if not row:
                    return None
                new_name = name.strip() if name is not None and name.strip() else row["name"]
                new_slug = (
                    self._unique_slug(conn, new_name, exclude_id=global_router_id, table="global_routers")
                    if new_name != row["name"]
                    else row["slug"]
                )
                if member_router_ids is not None:
                    clean_ids = list(dict.fromkeys([mid.strip() for mid in member_router_ids if mid and mid.strip()]))
                    owned_ids = {r["id"] for r in self._fetchall(conn, "SELECT id FROM routers WHERE owner_id = ?", (user_id,))}
                    if not clean_ids or any(mid not in owned_ids for mid in clean_ids):
                        raise ValueError("Select at least one valid router from your account.")
                    new_member_json = json.dumps(clean_ids)
                else:
                    new_member_json = row["member_router_ids_json"]
                if update_max_output_tokens:
                    new_max_out = int(max_output_tokens) if max_output_tokens and int(max_output_tokens) > 0 else None
                else:
                    new_max_out = row.get("max_output_tokens")
                new_active = int(is_active) if is_active is not None else int(row["is_active"])
                self._execute(
                    conn,
                    """
                    UPDATE global_routers SET
                        name = ?, slug = ?, member_router_ids_json = ?,
                        max_output_tokens = ?, is_active = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (new_name, new_slug, new_member_json, new_max_out, new_active, time.time(), global_router_id),
                )
                conn.commit()
                updated = self._fetchone(
                    conn,
                    "SELECT * FROM global_routers WHERE id = ? AND owner_id = ?",
                    (global_router_id, user_id),
                )
                assert updated is not None
                return self._hydrate_global_router(conn, updated, include_member_secrets=False)
            finally:
                conn.close()

    def rotate_global_router_key(self, global_router_id: str, user_id: str) -> dict[str, Any] | None:
        new_key = generate_global_router_api_key()
        new_hash = hash_api_key(new_key)
        with _LOCK:
            conn = self._connect()
            try:
                row = self._fetchone(
                    conn,
                    "SELECT id FROM global_routers WHERE id = ? AND owner_id = ?",
                    (global_router_id, user_id),
                )
                if not row:
                    return None
                self._execute(
                    conn,
                    "UPDATE global_routers SET router_api_key = ?, router_api_key_hash = ?, updated_at = ? WHERE id = ?",
                    (new_key, new_hash, time.time(), global_router_id),
                )
                conn.commit()
                updated = self._fetchone(
                    conn,
                    "SELECT * FROM global_routers WHERE id = ? AND owner_id = ?",
                    (global_router_id, user_id),
                )
                assert updated is not None
                return self._hydrate_global_router(conn, updated, include_member_secrets=False)
            finally:
                conn.close()

    def delete_global_router(self, global_router_id: str, user_id: str) -> bool:
        with _LOCK:
            conn = self._connect()
            try:
                row = self._fetchone(
                    conn,
                    "SELECT id FROM global_routers WHERE id = ? AND owner_id = ?",
                    (global_router_id, user_id),
                )
                if not row:
                    return False
                self._execute(conn, "DELETE FROM global_routers WHERE id = ?", (global_router_id,))
                conn.commit()
                return True
            finally:
                conn.close()

    # --- Logs & Metrics ---

    def record_request(
        self,
        *,
        router_id: str | None,
        router_name: str | None,
        endpoint: str,
        model: str | None,
        stream: bool,
        status_code: int,
        latency_ms: int,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        error_message: str | None = None,
        is_global: bool = False,
        owner_id_override: str | None = None,
    ) -> None:
        now = time.time()
        is_error = 1 if status_code >= 400 else 0
        trimmed_err = (error_message or "")[:500] or None
        p_tok = max(0, int(prompt_tokens or 0))
        c_tok = max(0, int(completion_tokens or 0))
        t_tok = p_tok + c_tok
        with _LOCK:
            conn = self._connect()
            try:
                owner_id = owner_id_override
                if router_id:
                    if is_global:
                        owner = self._fetchone(conn, "SELECT owner_id FROM global_routers WHERE id = ?", (router_id,))
                        owner_id = owner_id or (owner.get("owner_id") if owner else None)
                        self._execute(
                            conn,
                            """
                            UPDATE global_routers
                            SET request_count = request_count + 1,
                                error_count = error_count + ?,
                                total_prompt_tokens = total_prompt_tokens + ?,
                                total_completion_tokens = total_completion_tokens + ?,
                                total_tokens = total_tokens + ?,
                                last_used_at = ?
                            WHERE id = ?
                            """,
                            (is_error, p_tok, c_tok, t_tok, now, router_id),
                        )
                    else:
                        owner = self._fetchone(conn, "SELECT owner_id FROM routers WHERE id = ?", (router_id,))
                        owner_id = owner_id or (owner.get("owner_id") if owner else None)
                        self._execute(
                            conn,
                            """
                            UPDATE routers
                            SET request_count = request_count + 1,
                                error_count = error_count + ?,
                                total_prompt_tokens = total_prompt_tokens + ?,
                                total_completion_tokens = total_completion_tokens + ?,
                                total_tokens = total_tokens + ?,
                                last_used_at = ?
                            WHERE id = ?
                            """,
                            (is_error, p_tok, c_tok, t_tok, now, router_id),
                        )
                self._execute(
                    conn,
                    """
                    INSERT INTO request_logs (
                        router_id, router_name, endpoint, model, stream,
                        status_code, latency_ms, prompt_tokens, completion_tokens,
                        error_message, user_id, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        router_id,
                        router_name,
                        endpoint,
                        model,
                        1 if stream else 0,
                        status_code,
                        latency_ms,
                        prompt_tokens,
                        completion_tokens,
                        trimmed_err,
                        owner_id,
                        now,
                    ),
                )
                # Keep table bounded so SQLite stays small on Render.
                self._execute(
                    conn,
                    """
                    DELETE FROM request_logs
                    WHERE id NOT IN (
                        SELECT id FROM request_logs ORDER BY id DESC LIMIT ?
                    )
                    """,
                    (MAX_LOG_ROWS,),
                )
                conn.commit()
            finally:
                conn.close()

    def list_logs(self, limit: int = 100, router_id: str | None = None, user_id: str = "") -> list[dict[str, Any]]:
        safe_limit = max(1, min(limit, 250))
        with _LOCK:
            conn = self._connect()
            try:
                if router_id:
                    rows = self._fetchall(
                        conn,
                        "SELECT * FROM request_logs WHERE router_id = ? AND user_id = ? ORDER BY id DESC LIMIT ?",
                        (router_id, user_id, safe_limit),
                    )
                else:
                    rows = self._fetchall(
                        conn,
                        "SELECT * FROM request_logs WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                        (user_id, safe_limit),
                    )
                for r in rows:
                    r["stream"] = bool(r["stream"])
                return rows
            finally:
                conn.close()

    def clear_logs(self, user_id: str) -> None:
        with _LOCK:
            conn = self._connect()
            try:
                self._execute(conn, "DELETE FROM request_logs WHERE user_id = ?", (user_id,))
                conn.commit()
            finally:
                conn.close()

    def stats(self, user_id: str = "") -> dict[str, Any]:
        if not user_id:
            raise ValueError("A user ID is required to calculate private gateway metrics.")
        routers = self.list_routers(include_secrets=False, user_id=user_id)
        global_routers = self.list_global_routers(user_id=user_id)
        total_models = sum(len(r["models"]) for r in routers)
        active_routers = sum(1 for r in routers if r["is_active"])
        total_requests = sum(r["request_count"] for r in routers) + sum(g["request_count"] for g in global_routers)
        total_errors = sum(r["error_count"] for r in routers) + sum(g["error_count"] for g in global_routers)
        total_prompt_tokens = sum(r["total_prompt_tokens"] for r in routers) + sum(g["total_prompt_tokens"] for g in global_routers)
        total_completion_tokens = sum(r["total_completion_tokens"] for r in routers) + sum(g["total_completion_tokens"] for g in global_routers)
        total_tokens = sum(r["total_tokens"] for r in routers) + sum(g["total_tokens"] for g in global_routers)
        return {
            "total_routers": len(routers),
            "active_routers": active_routers,
            "total_global_routers": len(global_routers),
            "global_router_limit": MAX_GLOBAL_ROUTERS_PER_USER,
            "total_models": total_models,
            "total_requests": total_requests,
            "total_errors": total_errors,
            "total_prompt_tokens": total_prompt_tokens,
            "total_completion_tokens": total_completion_tokens,
            "total_tokens": total_tokens,
            "storage_backend": self.storage_backend,
            "storage_hint": self.storage_persistent_hint,
        }


db = _Database()
