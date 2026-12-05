"""Docker-backed tenant orchestration.

One tenant = one minicode container + one workspace volume + one private Redis
container. The gateway is the only component allowed to talk to the Docker API.
"""

from __future__ import annotations

import time
import urllib.error
import urllib.request

from minicode_saas.config import Settings
from minicode_saas.db import Tenant


class OrchestratorError(RuntimeError):
    pass


class DockerOrchestrator:
    def __init__(self, settings: Settings, client=None) -> None:
        self.settings = settings
        if client is None:
            try:
                import docker
            except ImportError as exc:
                raise OrchestratorError(
                    "缺少 docker Python SDK：pip install 'minicode-saas[docker]'"
                ) from exc
            client = docker.from_env()
        self.client = client
        self._ensure_network()

    # ---------------------------------------------------------------- helpers

    def _ensure_network(self) -> None:
        try:
            self.client.networks.get(self.settings.tenant_network)
        except Exception:
            try:
                self.client.networks.create(
                    self.settings.tenant_network,
                    driver="bridge",
                    labels={"minicode.saas.managed": "true"},
                )
            except Exception as exc:
                raise OrchestratorError(f"创建 Docker 网络失败：{exc}") from exc

    def _ensure_volume(self, name: str, user_id: int) -> None:
        try:
            self.client.volumes.get(name)
        except Exception:
            self.client.volumes.create(
                name,
                labels={
                    "minicode.saas.managed": "true",
                    "minicode.saas.user_id": str(user_id),
                },
            )

    def _container_ip(self, container) -> str:
        container.reload()
        networks = (container.attrs.get("NetworkSettings") or {}).get("Networks") or {}
        network = networks.get(self.settings.tenant_network) or {}
        ip = str(network.get("IPAddress") or "").strip()
        if not ip:
            raise OrchestratorError("租户容器没有拿到 Docker 网络地址")
        return ip

    def _wait_redis(self, container, timeout: float = 20.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            result = container.exec_run(["redis-cli", "ping"])
            if result.exit_code == 0 and b"PONG" in (result.output or b""):
                return
            time.sleep(0.25)
        raise OrchestratorError("租户 Redis 未就绪")

    def _wait_tenant(self, base_url: str, timeout: float = 25.0) -> None:
        deadline = time.monotonic() + timeout
        last_error = ""
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(f"{base_url}/healthz", timeout=1.5) as response:
                    if response.status == 200:
                        return
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_error = str(exc)
            time.sleep(0.25)
        raise OrchestratorError(f"租户服务未就绪：{last_error or 'timeout'}")

    # ---------------------------------------------------------------- redis per tenant

    def _redis_name(self, user_id: int) -> str:
        return f"minicode-redis-{user_id}"

    def _ensure_redis(self, tenant: Tenant) -> str:
        name = self._redis_name(tenant.user_id)
        volume = f"minicode-redis-data-{tenant.user_id}"
        self._ensure_volume(volume, tenant.user_id)
        try:
            container = self.client.containers.get(name)
            if container.status != "running":
                container.start()
        except Exception:
            try:
                container = self.client.containers.run(
                    self.settings.redis_image,
                    name=name,
                    command=["redis-server", "--appendonly", "yes"],
                    detach=True,
                    network=self.settings.tenant_network,
                    volumes={volume: {"bind": "/data", "mode": "rw"}},
                    labels={
                        "minicode.saas.managed": "true",
                        "minicode.saas.user_id": str(tenant.user_id),
                        "minicode.saas.role": "redis",
                    },
                    mem_limit=self.settings.tenant_redis_memory,
                    restart_policy={"Name": "unless-stopped"},
                )
            except Exception as exc:
                raise OrchestratorError(f"启动租户 Redis 失败：{exc}") from exc
        self._wait_redis(container)
        return f"redis://{name}:6379/0"

    # ---------------------------------------------------------------- tenant

    def ensure_tenant(self, tenant: Tenant, api_key: str) -> str:
        """Start Redis + tenant container if needed, return tenant internal URL."""
        redis_url = self._ensure_redis(tenant)
        expected_env = self._expected_env(tenant, api_key, redis_url)

        container = None
        try:
            container = self.client.containers.get(tenant.container_name)
        except Exception:
            container = None

        if container is not None and not self._env_matches(container, expected_env):
            # Provider key changed, or old deployment used the shared Redis.
            try:
                container.remove(force=True)
            except Exception as exc:
                raise OrchestratorError(f"重建租户容器失败：{exc}") from exc
            container = None

        if container is None:
            container = self._create_container(tenant, expected_env)
        elif container.status != "running":
            container.start()

        url = f"http://{self._container_ip(container)}:8765"
        self._wait_tenant(url)
        return url

    def recreate_tenant(self, tenant: Tenant, api_key: str) -> str:
        try:
            container = self.client.containers.get(tenant.container_name)
            container.remove(force=True)
        except Exception:
            pass
        return self.ensure_tenant(tenant, api_key)

    def _expected_env(self, tenant: Tenant, api_key: str, redis_url: str) -> dict[str, str]:
        return {
            "DEEPSEEK_API_KEY": api_key,
            "DEEPSEEK_BASE_URL": self.settings.deepseek_base_url,
            "DEEPSEEK_MODEL": self.settings.deepseek_model,
            "MINICODE_REDIS_URL": redis_url,
            "MINICODE_TOKEN": tenant.internal_token,
        }

    def _env_matches(self, container, expected: dict[str, str]) -> bool:
        try:
            raw = (container.attrs.get("Config") or {}).get("Env") or []
        except Exception:
            return False
        current: dict[str, str] = {}
        for item in raw:
            key, _, value = str(item).partition("=")
            current[key] = value
        return all(current.get(key) == value for key, value in expected.items())

    def _create_container(self, tenant: Tenant, environment: dict[str, str]):
        self._ensure_volume(tenant.workspace_volume, tenant.user_id)
        try:
            return self.client.containers.run(
                self.settings.tenant_image,
                name=tenant.container_name,
                detach=True,
                environment=environment,
                volumes={
                    tenant.workspace_volume: {
                        "bind": "/data/workspace",
                        "mode": "rw",
                    }
                },
                network=self.settings.tenant_network,
                labels={
                    "minicode.saas.managed": "true",
                    "minicode.saas.user_id": str(tenant.user_id),
                    "minicode.saas.role": "tenant",
                },
                mem_limit=self.settings.tenant_memory_limit,
                nano_cpus=int(self.settings.tenant_cpus * 1_000_000_000),
                pids_limit=self.settings.tenant_pids_limit,
                security_opt=["no-new-privileges:true"],
                cap_drop=["ALL"],
                restart_policy={"Name": "unless-stopped"},
            )
        except Exception as exc:
            raise OrchestratorError(f"启动租户容器失败：{exc}") from exc

    def stop_tenant(self, tenant: Tenant) -> None:
        for name in (tenant.container_name, self._redis_name(tenant.user_id)):
            try:
                container = self.client.containers.get(name)
                container.stop(timeout=10)
            except Exception:
                continue

    def remove_tenant(self, tenant: Tenant, remove_data: bool = False) -> None:
        """Remove containers. Data volumes are preserved unless explicitly requested."""
        for name in (tenant.container_name, self._redis_name(tenant.user_id)):
            try:
                self.client.containers.get(name).remove(force=True)
            except Exception:
                pass
        if remove_data:
            for volume in (
                tenant.workspace_volume,
                f"minicode-redis-data-{tenant.user_id}",
            ):
                try:
                    self.client.volumes.get(volume).remove(force=True)
                except Exception:
                    pass
