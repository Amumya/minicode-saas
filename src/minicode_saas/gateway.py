"""SaaS gateway: authentication + reverse proxy to per-user tenant containers.

Design:
    browser -> gateway (cookie session) -> tenant container (minicode serve)
    tenant container -> workspace volume + Redis DB + platform model key

The gateway is the only public entrypoint. Tenant containers live on a private
Docker network and use an internal token generated per user.
"""

from __future__ import annotations

import secrets
import time
from urllib.parse import parse_qs, quote

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from starlette.background import BackgroundTask

from minicode_saas.config import Settings
from minicode_saas.db import Database, TenantLimitError, User
from minicode_saas.orchestrator import DockerOrchestrator, OrchestratorError
from minicode_saas.security import hash_password, new_session_token, token_hash, verify_password
from minicode_saas.templates import auth_page, error_page

SESSION_COOKIE = "minicode_saas_session"
PUBLIC_PATHS = {"/login", "/signup", "/logout", "/favicon.ico", "/_saas/healthz"}
API_PREFIXES = (
    "/runs", "/workspaces", "/conversations", "/memory", "/tasks",
    "/healthz", "/api", "/skills",
)
HOP_HEADERS = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade", "host",
}


def create_app(
    settings: Settings | None = None,
    *,
    db: Database | None = None,
    orchestrator=None,
    proxy_client: httpx.AsyncClient | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    settings.ensure_dirs()
    database = db or Database(settings.database_path)
    database.initialize()
    orch = orchestrator or DockerOrchestrator(settings)

    app = FastAPI(title="minicode-saas", docs_url=None, redoc_url=None)
    app.state.settings = settings
    app.state.db = database
    app.state.orchestrator = orch
    app.state.tenant_urls: dict[int, str] = {}

    # ---------------------------------------------------------------- helpers

    def current_user(request: Request) -> User | None:
        raw = request.cookies.get(SESSION_COOKIE, "")
        if not raw:
            return None
        return database.get_session_user(token_hash(raw))

    def safe_next(value: str | None) -> str:
        if value and value.startswith("/") and not value.startswith("//"):
            return value
        return "/"

    def set_session_cookie(response: Response, raw_token: str) -> None:
        response.set_cookie(
            SESSION_COOKIE,
            raw_token,
            max_age=settings.session_ttl_seconds,
            httponly=True,
            samesite="lax",
            secure=settings.cookie_secure,
            path="/",
        )

    def unauthorized(request: Request) -> Response:
        if request.url.path.startswith(API_PREFIXES):
            return JSONResponse(
                {"detail": "未登录或会话已过期"},
                status_code=401,
                headers={"X-Minicode-Saas": "login-required"},
            )
        target = request.url.path
        if request.url.query:
            target += "?" + request.url.query
        return RedirectResponse(f"/login?next={quote(target, safe='')}", status_code=303)

    def get_tenant(user: User):
        tenant = database.get_tenant(user.id)
        if tenant is None:
            tenant = database.create_tenant(
                user.id,
                container_name=f"minicode-tenant-{user.id}",
                workspace_volume=f"minicode-ws-{user.id}",
                internal_token=secrets.token_urlsafe(32),
                max_redis_db=settings.max_tenant_redis_db,
            )
        return tenant

    def tenant_url(user: User) -> str:
        cached = app.state.tenant_urls.get(user.id)
        if cached:
            return cached
        tenant = get_tenant(user)
        try:
            url = orch.ensure_tenant(tenant)
        except OrchestratorError:
            database.set_tenant_status(user.id, "error")
            raise
        app.state.tenant_urls[user.id] = url
        database.set_tenant_status(user.id, "running")
        return url

    def render_error(status: int, message: str, request: Request) -> Response:
        if request.url.path.startswith(API_PREFIXES):
            return JSONResponse({"detail": message}, status_code=status)
        return HTMLResponse(error_page(status, message), status_code=status)

    # ---------------------------------------------------------------- public

    @app.get("/_saas/healthz")
    def healthz() -> dict:
        return {"ok": True, "service": "minicode-saas"}

    @app.get("/favicon.ico")
    def favicon() -> Response:
        return Response(status_code=204)

    @app.get("/login", response_class=HTMLResponse)
    def login_page(request: Request):
        if current_user(request) is not None:
            return RedirectResponse("/", status_code=303)
        next_url = safe_next(request.query_params.get("next"))
        return HTMLResponse(auth_page("login", next_url=next_url))

    @app.get("/signup", response_class=HTMLResponse)
    def signup_page(request: Request):
        if current_user(request) is not None:
            return RedirectResponse("/", status_code=303)
        next_url = safe_next(request.query_params.get("next"))
        return HTMLResponse(auth_page("signup", next_url=next_url))

    async def _form(request: Request) -> tuple[str, str, str]:
        # 登录页是普通 HTML form，默认 application/x-www-form-urlencoded。
        # 手写 parse_qs 可以少一个 python-multipart 依赖。
        raw = (await request.body()).decode("utf-8", "replace")
        form = parse_qs(raw, keep_blank_values=True)
        return (
            str((form.get("email") or [""])[0]).strip().lower(),
            str((form.get("password") or [""])[0]),
            safe_next(str((form.get("next") or ["/"])[0])),
        )

    @app.post("/login")
    async def login(request: Request):
        email, password, next_url = await _form(request)
        user = database.get_user_by_email(email)
        if user is None or not verify_password(password, user.password_hash):
            return HTMLResponse(
                auth_page("login", "邮箱或密码不正确", next_url), status_code=400
            )
        raw = new_session_token()
        database.create_session(
            user.id,
            token_hash(raw),
            int(time.time()) + settings.session_ttl_seconds,
        )
        response = RedirectResponse(next_url, status_code=303)
        set_session_cookie(response, raw)
        return response

    @app.post("/signup")
    async def signup(request: Request):
        email, password, next_url = await _form(request)
        if "@" not in email or len(email) > 254:
            return HTMLResponse(
                auth_page("signup", "邮箱格式不正确", next_url), status_code=400
            )
        if len(password) < 8:
            return HTMLResponse(
                auth_page("signup", "密码至少 8 位", next_url), status_code=400
            )
        try:
            user = database.create_user(email, hash_password(password))
        except ValueError as exc:
            return HTMLResponse(auth_page("signup", str(exc), next_url), status_code=400)
        raw = new_session_token()
        database.create_session(
            user.id,
            token_hash(raw),
            int(time.time()) + settings.session_ttl_seconds,
        )
        response = RedirectResponse(next_url, status_code=303)
        set_session_cookie(response, raw)
        return response

    @app.get("/logout")
    @app.post("/logout")
    def logout(request: Request):
        raw = request.cookies.get(SESSION_COOKIE, "")
        if raw:
            database.delete_session(token_hash(raw))
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(SESSION_COOKIE, path="/")
        return response

    # ---------------------------------------------------------------- tenant proxy

    @app.api_route(
        "/{path:path}",
        methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"],
    )
    async def proxy(path: str, request: Request):
        user = current_user(request)
        if user is None:
            return unauthorized(request)
        try:
            base = tenant_url(user)
        except TenantLimitError:
            return render_error(503, "租户数量已达上限", request)
        except OrchestratorError as exc:
            return render_error(503, f"租户启动失败：{exc}", request)

        target = f"{base.rstrip('/')}/{path}"
        if request.url.query:
            target += "?" + request.url.query

        headers = {}
        for key, value in request.headers.items():
            lower = key.lower()
            if lower in HOP_HEADERS or lower in {"cookie", "content-length", "authorization"}:
                continue
            headers[key] = value
        headers["authorization"] = f"Bearer {tenant_token(user)}"
        headers["x-forwarded-host"] = request.headers.get("host", "")
        headers["x-forwarded-proto"] = request.url.scheme
        headers["x-forwarded-for"] = request.client.host if request.client else ""

        body = await request.body()
        client = proxy_client or httpx.AsyncClient(
            timeout=httpx.Timeout(connect=15.0, read=None, write=30.0, pool=10.0),
            follow_redirects=False,
        )
        request_obj = client.build_request(request.method, target, headers=headers, content=body)
        try:
            upstream = await client.send(request_obj, stream=True)
        except httpx.HTTPError as exc:
            if proxy_client is None:
                await client.aclose()
            app.state.tenant_urls.pop(user.id, None)
            return render_error(502, f"租户连接失败：{exc}", request)

        response_headers = {
            key: value
            for key, value in upstream.headers.items()
            if key.lower() not in HOP_HEADERS | {"content-length"}
        }

        async def cleanup() -> None:
            await upstream.aclose()
            if proxy_client is None:
                await client.aclose()

        return StreamingResponse(
            upstream.aiter_raw(),
            status_code=upstream.status_code,
            headers=response_headers,
            background=BackgroundTask(cleanup),
        )

    def tenant_token(user: User) -> str:
        tenant = database.get_tenant(user.id)
        if tenant is None:
            # tenant_url creates the row first, so this is only a defensive path.
            raise OrchestratorError("租户记录不存在")
        return tenant.internal_token

    return app


def main() -> None:
    import os

    import uvicorn

    host = os.environ.get("SAAS_BIND_HOST", "0.0.0.0")
    port = int(os.environ.get("SAAS_BIND_PORT", "8000"))
    uvicorn.run("minicode_saas.gateway:create_app", host=host, port=port, factory=True)
