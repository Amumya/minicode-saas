"""Configuration for the SaaS deployment layer.

The SaaS repo deliberately treats minicode as a runtime image: it does not
import minicode internals. All tenant processes are disposable containers with
their own workspace volume and their own Redis container.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_DEMO_NOTICE = (
    "这是一个演示站点：账号、工作区和历史数据会定期清理，请不要存放重要内容。"
)


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} 应该是整数：{raw!r}") from exc


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    database_path: Path
    secret_dir: Path | None = None
    session_ttl_seconds: int = 7 * 24 * 3600
    cookie_secure: bool = False
    tenant_image: str = "minicode-tenant:latest"
    redis_image: str = "redis:7-alpine"
    tenant_network: str = "minicode-saas"
    platform_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com/anthropic"
    deepseek_model: str = "deepseek-flash"
    tenant_memory_limit: str = "2g"
    tenant_cpus: float = 2.0
    tenant_pids_limit: int = 512
    tenant_redis_memory: str = "128m"
    idle_timeout_seconds: int = 30 * 60
    idle_check_interval: int = 60
    admin_token: str = ""
    demo_notice: str = DEFAULT_DEMO_NOTICE
    public_origin: str = ""

    @classmethod
    def from_env(cls) -> "Settings":
        data_dir = Path(os.environ.get("SAAS_DATA_DIR", "data")).expanduser().resolve()
        secret_raw = os.environ.get("SAAS_SECRET_DIR", "").strip()
        secret_dir = (
            Path(secret_raw).expanduser().resolve()
            if secret_raw
            else data_dir / "secrets"
        )
        database_raw = os.environ.get("SAAS_DATABASE_PATH", "").strip()
        database_path = (
            Path(database_raw).expanduser().resolve()
            if database_raw
            else data_dir / "saas.db"
        )
        api_key = os.environ.get("SAAS_PLATFORM_DEEPSEEK_API_KEY", "").strip()
        if not api_key:
            api_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
        try:
            cpus = float(os.environ.get("SAAS_TENANT_CPUS", "2"))
        except ValueError as exc:
            raise ValueError("SAAS_TENANT_CPUS 应该是数字") from exc
        idle_minutes = _env_int("SAAS_IDLE_TIMEOUT_MINUTES", 30)
        return cls(
            data_dir=data_dir,
            database_path=database_path,
            secret_dir=secret_dir,
            session_ttl_seconds=_env_int("SAAS_SESSION_TTL_SECONDS", 7 * 24 * 3600),
            cookie_secure=_env_bool("SAAS_COOKIE_SECURE", False),
            tenant_image=os.environ.get("SAAS_TENANT_IMAGE", "minicode-tenant:latest").strip(),
            redis_image=os.environ.get("SAAS_REDIS_IMAGE", "redis:7-alpine").strip(),
            tenant_network=os.environ.get("SAAS_TENANT_NETWORK", "minicode-saas").strip(),
            platform_api_key=api_key,
            deepseek_base_url=os.environ.get(
                "SAAS_DEEPSEEK_BASE_URL", "https://api.deepseek.com/anthropic"
            ).strip(),
            deepseek_model=os.environ.get("SAAS_DEEPSEEK_MODEL", "deepseek-flash").strip(),
            tenant_memory_limit=os.environ.get("SAAS_TENANT_MEMORY", "2g").strip(),
            tenant_cpus=cpus,
            tenant_pids_limit=_env_int("SAAS_TENANT_PIDS", 512),
            tenant_redis_memory=os.environ.get("SAAS_TENANT_REDIS_MEMORY", "128m").strip(),
            idle_timeout_seconds=max(60, idle_minutes * 60),
            idle_check_interval=max(10, _env_int("SAAS_IDLE_CHECK_SECONDS", 60)),
            admin_token=os.environ.get("SAAS_ADMIN_TOKEN", "").strip(),
            demo_notice=os.environ.get("SAAS_DEMO_NOTICE", DEFAULT_DEMO_NOTICE).strip(),
            public_origin=os.environ.get("SAAS_PUBLIC_ORIGIN", "").strip(),
        )

    @property
    def resolved_secret_dir(self) -> Path:
        return self.secret_dir or (self.data_dir / "secrets")

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        secrets = self.resolved_secret_dir
        secrets.mkdir(parents=True, exist_ok=True)
        try:
            secrets.chmod(0o700)
        except OSError:
            pass
