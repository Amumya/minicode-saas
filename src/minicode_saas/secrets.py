"""Per-user provider keys.

MVP storage: one 0600 file per user in a 0700 directory outside SQLite. This
keeps keys out of normal database queries/backups that people may share. It is
still local-disk protection, not KMS; production deployments should use a
secret manager or envelope encryption.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path


class SecretStoreError(RuntimeError):
    pass


class SecretStore:
    def __init__(self, directory: Path) -> None:
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        try:
            self.directory.chmod(0o700)
        except OSError:
            pass

    def _path(self, user_id: int) -> Path:
        return self.directory / f"user-{user_id}.key"

    def has(self, user_id: int) -> bool:
        return self._path(user_id).is_file()

    def get(self, user_id: int) -> str:
        path = self._path(user_id)
        try:
            return path.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise SecretStoreError(f"读取用户 {user_id} 的模型 key 失败") from exc

    def set(self, user_id: int, api_key: str) -> None:
        value = api_key.strip()
        if not value:
            raise SecretStoreError("API key 不能为空")
        path = self._path(user_id)
        fd, temp_name = tempfile.mkstemp(prefix=".key-", dir=self.directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(value)
            os.chmod(temp_name, 0o600)
            os.replace(temp_name, path)
        finally:
            if os.path.exists(temp_name):
                os.unlink(temp_name)

    def delete(self, user_id: int) -> bool:
        path = self._path(user_id)
        if not path.exists():
            return False
        path.unlink()
        return True

    def masked(self, user_id: int) -> str:
        if not self.has(user_id):
            return ""
        key = self.get(user_id)
        if len(key) <= 8:
            return "****"
        return f"{key[:4]}...{key[-4:]}"
