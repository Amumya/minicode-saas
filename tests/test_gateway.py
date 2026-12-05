import asyncio

import httpx
from fastapi.testclient import TestClient

from minicode_saas.config import Settings
from minicode_saas.gateway import create_app


class MockStream(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes]) -> None:
        self.chunks = chunks

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk


class FakeOrchestrator:
    def __init__(self) -> None:
        self.started: list[int] = []
        self.api_keys: list[str] = []
        self.recreated: list[int] = []
        self.stopped: list[int] = []

    def ensure_tenant(self, tenant, api_key: str) -> str:
        self.started.append(tenant.user_id)
        self.api_keys.append(api_key)
        return "http://tenant.test"

    def recreate_tenant(self, tenant, api_key: str) -> str:
        self.recreated.append(tenant.user_id)
        self.api_keys.append(api_key)
        return "http://tenant.test"

    def stop_tenant(self, tenant) -> None:
        self.stopped.append(tenant.user_id)

    def remove_tenant(self, tenant, remove_data: bool = False) -> None:
        self.stopped.append(tenant.user_id)


def settings_for(tmp_path, **kwargs) -> Settings:
    return Settings(
        data_dir=tmp_path,
        database_path=tmp_path / "saas.db",
        cookie_secure=False,
        **kwargs,
    )


def test_unauth_pages_redirect_and_api_returns_401(tmp_path):
    app = create_app(settings_for(tmp_path), orchestrator=FakeOrchestrator())
    client = TestClient(app)

    page = client.get("/", follow_redirects=False)
    assert page.status_code == 303
    assert page.headers["location"].startswith("/login")

    api = client.get("/runs", follow_redirects=False)
    assert api.status_code == 401
    assert api.headers["x-minicode-saas"] == "login-required"


def test_signup_page_has_demo_notice(tmp_path):
    app = create_app(settings_for(tmp_path), orchestrator=FakeOrchestrator())
    client = TestClient(app)
    page = client.get("/signup")
    assert "演示站点" in page.text


def test_signup_creates_session_and_proxies_to_tenant(tmp_path):
    captured: dict[str, str] = {}

    def upstream(request: httpx.Request) -> httpx.Response:
        captured["auth"] = request.headers.get("authorization", "")
        captured["path"] = request.url.path
        return httpx.Response(
            200,
            stream=MockStream([b"tenant-root"]),
            headers={"content-type": "text/plain"},
        )

    proxy_client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    orchestrator = FakeOrchestrator()
    app = create_app(
        settings_for(tmp_path),
        orchestrator=orchestrator,
        proxy_client=proxy_client,
    )
    try:
        client = TestClient(app)
        signup = client.post(
            "/signup",
            data={"email": "user@example.com", "password": "password123", "next": "/"},
            follow_redirects=False,
        )
        assert signup.status_code == 303
        assert "minicode_saas_session" in client.cookies

        login_page = client.get("/login", follow_redirects=False)
        assert login_page.status_code == 303
        assert login_page.headers["location"] == "/"

        page = client.get("/", follow_redirects=False)
        assert page.status_code == 200
        assert page.text == "tenant-root"
        assert captured["auth"].startswith("Bearer ")
        assert captured["path"] == "/"
        assert orchestrator.started
    finally:
        asyncio.run(proxy_client.aclose())


def test_sse_response_is_streamed_through_gateway(tmp_path):
    def upstream(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=MockStream([b"data: {\"kind\":\"start\"}\n\n"]),
        )

    proxy_client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    app = create_app(
        settings_for(tmp_path),
        orchestrator=FakeOrchestrator(),
        proxy_client=proxy_client,
    )
    try:
        client = TestClient(app)
        client.post(
            "/signup",
            data={"email": "sse@example.com", "password": "password123"},
        )
        response = client.get("/runs/abc/events")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert "data:" in response.text
    finally:
        asyncio.run(proxy_client.aclose())


def test_account_can_save_and_delete_user_key(tmp_path):
    orchestrator = FakeOrchestrator()
    app = create_app(settings_for(tmp_path), orchestrator=orchestrator)
    client = TestClient(app)
    client.post(
        "/signup",
        data={"email": "key@example.com", "password": "password123"},
    )

    page = client.get("/account")
    assert page.status_code == 200
    assert "还没有配置" in page.text

    saved = client.post(
        "/account/api-key",
        data={"api_key": "sk-user-secret-123"},
    )
    assert saved.status_code == 200
    assert "保存成功" in saved.text
    assert orchestrator.recreated
    assert orchestrator.api_keys[-1] == "sk-user-secret-123"

    after = client.get("/account")
    assert "sk-u" in after.text

    removed = client.post("/account/api-key/delete")
    assert removed.status_code == 200
    assert "还没有配置" in removed.text


def test_admin_requires_token_and_lists_tenants(tmp_path):
    app = create_app(
        settings_for(tmp_path, admin_token="admin-secret"),
        orchestrator=FakeOrchestrator(),
    )
    client = TestClient(app)
    client.post(
        "/signup",
        data={"email": "admin-test@example.com", "password": "password123"},
    )

    assert client.get("/admin").status_code == 401
    page = client.get("/admin", auth=("admin", "admin-secret"))
    assert page.status_code == 200
    assert "管理后台" in page.text
    assert "admin-test@example.com" in page.text

    # 管理后台动作：停止当前租户
    client.get("/", follow_redirects=False)  # 触发 tenant 创建
    rows = client.get("/admin", auth=("admin", "admin-secret"))
    assert "minicode-tenant-" in rows.text
    stop = client.post(
        "/admin/tenants/1/stop",
        auth=("admin", "admin-secret"),
        follow_redirects=False,
    )
    assert stop.status_code == 303
