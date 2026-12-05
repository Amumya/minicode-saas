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

    def ensure_tenant(self, tenant) -> str:
        self.started.append(tenant.user_id)
        return "http://tenant.test"


def test_unauth_pages_redirect_and_api_returns_401(tmp_path):
    settings = Settings(
        data_dir=tmp_path,
        database_path=tmp_path / "saas.db",
        cookie_secure=False,
    )
    app = create_app(settings, orchestrator=FakeOrchestrator())
    client = TestClient(app)

    page = client.get("/", follow_redirects=False)
    assert page.status_code == 303
    assert page.headers["location"].startswith("/login")

    api = client.get("/runs", follow_redirects=False)
    assert api.status_code == 401
    assert api.headers["x-minicode-saas"] == "login-required"


def test_signup_creates_session_and_proxies_to_tenant(tmp_path):
    settings = Settings(
        data_dir=tmp_path,
        database_path=tmp_path / "saas.db",
        cookie_secure=False,
    )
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
        settings,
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
        import asyncio
        asyncio.run(proxy_client.aclose())


def test_sse_response_is_streamed_through_gateway(tmp_path):
    settings = Settings(
        data_dir=tmp_path,
        database_path=tmp_path / "saas.db",
        cookie_secure=False,
    )

    def upstream(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=MockStream([b"data: {\"kind\":\"start\"}\n\n"]),
        )

    proxy_client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    app = create_app(
        settings,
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
        import asyncio
        asyncio.run(proxy_client.aclose())
