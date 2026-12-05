"""Docker-backed tenant orchestration.

One tenant = one container running the unmodified minicode service, one named
workspace volume, and one Redis database. The gateway is the only component
that talks to the Docker API.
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

    def _ensure_network(self) -> None:
        try:
            self.client.networks.get(self.settings.tenant_network)
        except Exception:
            self.client.networks.create(
                self.settings.tenant_network,
                driver="bridge",
                labels={"minicode.saas.managed": "true"},
            )

    def ensure_tenant(self, tenant: Tenant) -> str:
        """Start the tenant container if needed and return its internal URL."""
        volume_name = tenant.workspace_volume
        try:
            self.client.volumes.get(volume_name)
        except Exception:
            self.client.volumes.create(
                volume_name,
                labels={
                    "minicode.saas.managed": "true",
                    "minicode.saas.user_id": str(tenant.user_id),
                },
            )

        try:
            container = self.client.containers.get(tenant.container_name)
            if container.status != "running":
                container.start()
        except Exception:
            container = self._create_container(tenant)

        url = self._container_url(container)
        self._wait_ready(url)
        return url

    def _create_container(self, tenant: Tenant):
        environment = {
            "DEEPSEEK_API_KEY": self.settings.platform_api_key,
            "DEEPSEEK_BASE_URL": self.settings.deepseek_base_url,
            "DEEPSEEK_MODEL": self.settings.deepseek_model,
            "MINICODE_REDIS_URL": self.settings.redis_url(tenant.redis_db),
            "MINICODE_TOKEN": tenant.internal_token,
        }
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

    def _container_url(self, container) -> str:
        container.reload()
        networks = (container.attrs.get("NetworkSettings") or {}).get("Networks") or {}
        network = networks.get(self.settings.tenant_network) or {}
        ip = str(network.get("IPAddress") or "").strip()
        if not ip:
            raise OrchestratorError("租户容器没有拿到 Docker 网络地址")
        return f"http://{ip}:8765"

    def _wait_ready(self, base_url: str, timeout: float = 25.0) -> None:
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

    def stop_tenant(self, tenant: Tenant) -> None:
        try:
            container = self.client.containers.get(tenant.container_name)
            container.stop(timeout=10)
        except Exception:
            return
