"""SQLite state for users, sessions, and tenant containers.

User files and provider keys never go through this database. Workspace data is
in per-tenant Docker volumes; provider keys are in a separate 0600 secret store.
"""

from __future__ import annotations

import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class User:
    id: int
    email: str
    password_hash: str
    created_at: int


@dataclass(frozen=True)
class Tenant:
    user_id: int
    container_name: str
    workspace_volume: str
    redis_db: int
    internal_token: str
    status: str
    created_at: int
    last_active_at: int


@dataclass(frozen=True)
class TenantRow:
    """Admin view: user + tenant fields."""
    user_id: int
    email: str
    status: str
    container_name: str
    redis_db: int
    created_at: int
    last_active_at: int


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at INTEGER NOT NULL,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS tenants (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    container_name TEXT NOT NULL UNIQUE,
    workspace_volume TEXT NOT NULL,
    redis_db INTEGER NOT NULL UNIQUE,
    internal_token TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    last_active_at INTEGER NOT NULL DEFAULT 0
);
"""


class Database:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def initialize(self) -> None:
        with self._connect() as connection:
            connection.executescript(SCHEMA)
            columns = {
                str(row["name"])
                for row in connection.execute("PRAGMA table_info(tenants)").fetchall()
            }
            if "last_active_at" not in columns:
                connection.execute(
                    "ALTER TABLE tenants ADD COLUMN last_active_at INTEGER NOT NULL DEFAULT 0"
                )

    # ---------------------------------------------------------------- users/sessions

    def create_user(self, email: str, password_hash: str) -> User:
        normalized = email.strip().lower()
        now = int(time.time())
        try:
            with self._connect() as connection:
                cursor = connection.execute(
                    "INSERT INTO users(email, password_hash, created_at) VALUES (?, ?, ?)",
                    (normalized, password_hash, now),
                )
                return User(cursor.lastrowid, normalized, password_hash, now)
        except sqlite3.IntegrityError as exc:
            raise ValueError("邮箱已注册") from exc

    def get_user_by_email(self, email: str) -> User | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM users WHERE email = ?", (email.strip().lower(),)
            ).fetchone()
        return _user(row) if row else None

    def get_user(self, user_id: int) -> User | None:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return _user(row) if row else None

    def create_session(self, user_id: int, session_hash: str, expires_at: int) -> None:
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO sessions(token_hash, user_id, expires_at, created_at) "
                "VALUES (?, ?, ?, ?)",
                (session_hash, user_id, expires_at, int(time.time())),
            )

    def get_session_user(self, session_hash: str) -> User | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT users.* FROM sessions JOIN users ON users.id = sessions.user_id "
                "WHERE sessions.token_hash = ? AND sessions.expires_at > ?",
                (session_hash, int(time.time())),
            ).fetchone()
        return _user(row) if row else None

    def delete_session(self, session_hash: str) -> None:
        with self._connect() as connection:
            connection.execute("DELETE FROM sessions WHERE token_hash = ?", (session_hash,))

    def delete_expired_sessions(self) -> int:
        with self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM sessions WHERE expires_at <= ?", (int(time.time()),)
            )
            return cursor.rowcount

    # ---------------------------------------------------------------- tenants

    def get_tenant(self, user_id: int) -> Tenant | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM tenants WHERE user_id = ?", (user_id,)
            ).fetchone()
        return _tenant(row) if row else None

    def create_tenant(
        self,
        user_id: int,
        container_name: str,
        workspace_volume: str,
        internal_token: str,
    ) -> Tenant:
        existing = self.get_tenant(user_id)
        if existing is not None:
            return existing

        now = int(time.time())
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            # redis_db 只为兼容旧表结构保留；新架构每个租户有独立 Redis 容器。
            connection.execute(
                "INSERT INTO tenants(user_id, container_name, workspace_volume, "
                "redis_db, internal_token, status, created_at, last_active_at) "
                "VALUES (?, ?, ?, ?, ?, 'provisioning', ?, ?)",
                (user_id, container_name, workspace_volume, user_id, internal_token, now, now),
            )
        tenant = self.get_tenant(user_id)
        assert tenant is not None
        return tenant

    def set_tenant_status(self, user_id: int, status: str) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE tenants SET status = ? WHERE user_id = ?", (status, user_id)
            )

    def touch_tenant(self, user_id: int, at: int | None = None) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE tenants SET last_active_at = ? WHERE user_id = ?",
                (int(at if at is not None else time.time()), user_id),
            )

    def list_tenants(self) -> list[Tenant]:
        with self._connect() as connection:
            rows = connection.execute("SELECT * FROM tenants ORDER BY created_at").fetchall()
        return [_tenant(row) for row in rows]

    def list_tenant_rows(self) -> list[TenantRow]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT users.id AS user_id, users.email AS email, tenants.* "
                "FROM tenants JOIN users ON users.id = tenants.user_id "
                "ORDER BY tenants.created_at"
            ).fetchall()
        return [
            TenantRow(
                user_id=int(row["user_id"]),
                email=str(row["email"]),
                status=str(row["status"]),
                container_name=str(row["container_name"]),
                redis_db=int(row["redis_db"]),
                created_at=int(row["created_at"]),
                last_active_at=int(row["last_active_at"]),
            )
            for row in rows
        ]

    def delete_user(self, user_id: int) -> None:
        with self._connect() as connection:
            connection.execute("DELETE FROM users WHERE id = ?", (user_id,))


def _user(row: sqlite3.Row) -> User:
    return User(
        id=int(row["id"]),
        email=str(row["email"]),
        password_hash=str(row["password_hash"]),
        created_at=int(row["created_at"]),
    )


def _tenant(row: sqlite3.Row) -> Tenant:
    return Tenant(
        user_id=int(row["user_id"]),
        container_name=str(row["container_name"]),
        workspace_volume=str(row["workspace_volume"]),
        redis_db=int(row["redis_db"]),
        internal_token=str(row["internal_token"]),
        status=str(row["status"]),
        created_at=int(row["created_at"]),
        last_active_at=int(row["last_active_at"]),
    )
