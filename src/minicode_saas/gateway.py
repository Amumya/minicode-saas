"""SaaS gateway: authentication, account settings, admin, and tenant proxy.

Architecture:
    browser -> gateway (cookie session) -> per-user minicode container
    tenant container -> workspace volume + private Redis container + user key

The gateway is the only public entrypoint. Tenant/Redis containers live on a
private Docker network and use an internal token generated per user.
"""

from __future__ import annotations

import asyncio
import base64
import secrets
import time
from urllib.parse import parse_qs, quote

import httpx
from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from starlette.background import BackgroundTask

from minicode_saas.config import Settings
from minicode_saas.db import Database, User
from minicode_saas.orchestrator import DockerOrchestrator, OrchestratorError
from minicode_saas.secrets import SecretStore, SecretStoreError
from minicode_saas.security import hash_password, new_session_token, token_hash, verify_password
from minicode_saas.templates import account_page, admin_page, auth_page, error_page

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
admin_security = HTTPBasic(auto_error=False)


def create_app(
    settings: Settings | None = None,
    *,
    db: Database | None = None,
    orchestrator=None,
    proxy_client: httpx.AsyncClient | None = None,
    secret_store: SecretStore | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    settings.ensure_dirs()
    database = db or Database(settings.database_path)
    database.initialize()
    orch = orchestrator or DockerOrchestrator(settings)
    secrets_store = secret_store or SecretStore(settings.resolved_secret_dir)

    app = FastAPI(title="minicode-saas", docs_url=None, redoc_url=None)
    app.state.settings = settings
    app.state.db = database
    app.state.orchestrator = orch
    app.state.secrets = secrets_store
    app.state.tenant_urls: dict[int, str] = {}
    app.state.active_requests: dict[int, int] = {}
    app.state.reaper_task: asyncio.Task | None = None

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
            )
        return tenant

    def provider_key(user: User) -> str:
        if secrets_store.has(user.id):
            return secrets_store.get(user.id)
        return settings.platform_api_key

    def tenant_url(user: User) -> str:
        cached = app.state.tenant_urls.get(user.id)
        if cached:
            return cached
        tenant = get_tenant(user)
        try:
            url = orch.ensure_tenant(tenant, provider_key(user))
        except OrchestratorError:
            database.set_tenant_status(user.id, "error")
            raise
        app.state.tenant_urls[user.id] = url
        database.set_tenant_status(user.id, "running")
        database.touch_tenant(user.id)
        return url

    def invalidate_tenant(user: User) -> None:
        app.state.tenant_urls.pop(user.id, None)
        tenant = database.get_tenant(user.id)
        if tenant is None:
            return
        try:
            url = orch.recreate_tenant(tenant, provider_key(user))
            app.state.tenant_urls[user.id] = url
            database.set_tenant_status(user.id, "running")
        except OrchestratorError:
            database.set_tenant_status(user.id, "error")

    def render_error(status: int, message: str, request: Request) -> Response:
        if request.url.path.startswith(API_PREFIXES):
            return JSONResponse({"detail": message}, status_code=status)
        return HTMLResponse(error_page(status, message), status_code=status)

    async def read_form(request: Request) -> dict[str, str]:
        raw = (await request.body()).decode("utf-8", "replace")
        form = parse_qs(raw, keep_blank_values=True)
        return {key: values[0] for key, values in form.items()}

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
        return HTMLResponse(auth_page("login", next_url=next_url, notice=settings.demo_notice))

    @app.get("/signup", response_class=HTMLResponse)
    def signup_page(request: Request):
        if current_user(request) is not None:
            return RedirectResponse("/", status_code=303)
        next_url = safe_next(request.query_params.get("next"))
        return HTMLResponse(auth_page("signup", next_url=next_url, notice=settings.demo_notice))

    @app.post("/login")
    async def login(request: Request):
        form = await read_form(request)
        email = form.get("email", "").strip().lower()
        password = form.get("password", "")
        next_url = safe_next(form.get("next", "/"))
        user = database.get_user_by_email(email)
        if user is None or not verify_password(password, user.password_hash):
            return HTMLResponse(
                auth_page("login", "邮箱或密码不正确", next_url, settings.demo_notice),
                status_code=400,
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
        form = await read_form(request)
        email = form.get("email", "").strip().lower()
        password = form.get("password", "")
        next_url = safe_next(form.get("next", "/"))
        if "@" not in email or len(email) > 254:
            return HTMLResponse(
                auth_page("signup", "邮箱格式不正确", next_url, settings.demo_notice),
                status_code=400,
            )
        if len(password) < 8:
            return HTMLResponse(
                auth_page("signup", "密码至少 8 位", next_url, settings.demo_notice),
                status_code=400,
            )
        try:
            user = database.create_user(email, hash_password(password))
        except ValueError as exc:
            return HTMLResponse(
                auth_page("signup", str(exc), next_url, settings.demo_notice),
                status_code=400,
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

    @app.get("/logout")
    @app.post("/logout")
    def logout(request: Request):
        raw = request.cookies.get(SESSION_COOKIE, "")
        if raw:
            database.delete_session(token_hash(raw))
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(SESSION_COOKIE, path="/")
        return response

    # ---------------------------------------------------------------- account

    @app.get("/account", response_class=HTMLResponse)
    def account(request: Request):
        user = current_user(request)
        if user is None:
            return unauthorized(request)
        return HTMLResponse(account_page(
            user.email,
            secrets_store.has(user.id),
            secrets_store.masked(user.id),
        ))

    @app.post("/account/api-key")
    async def save_api_key(request: Request):
        user = current_user(request)
        if user is None:
            return unauthorized(request)
        form = await read_form(request)
        api_key = form.get("api_key", "").strip()
        if len(api_key) < 8:
            return HTMLResponse(account_page(
                user.email, secrets_store.has(user.id), secrets_store.masked(user.id),
                error="API key 看起来太短",
            ), status_code=400)
        try:
            secrets_store.set(user.id, api_key)
        except SecretStoreError as exc:
            return HTMLResponse(account_page(
                user.email, secrets_store.has(user.id), secrets_store.masked(user.id),
                error=str(exc),
            ), status_code=400)
        invalidate_tenant(user)
        return HTMLResponse(account_page(
            user.email, True, secrets_store.masked(user.id), saved=True,
        ))

    @app.post("/account/api-key/delete")
    def delete_api_key(request: Request):
        user = current_user(request)
        if user is None:
            return unauthorized(request)
        secrets_store.delete(user.id)
        invalidate_tenant(user)
        return HTMLResponse(account_page(
            user.email, False, "", saved=True,
        ))

    # ---------------------------------------------------------------- admin

    def admin_required(credentials: HTTPBasicCredentials | None = Depends(admin_security)) -> str:
        if not settings.admin_token:
            raise_or_404 = HTMLResponse(error_page(404, "未启用管理后台"), status_code=404)
            raise _AdminDenied(raise_or_404)
        if credentials is None:
            raise _AdminDenied(HTMLResponse(
                error_page(401, "需要管理后台账号密码"),
                status_code=401,
                headers={"WWW-Authenticate": 'Basic realm="minicode-saas admin"'},
            ))
        expected = settings.admin_token
        supplied = credentials.password
        if not secrets.compare_digest(supplied, expected):
            raise _AdminDenied(HTMLResponse(
                error_page(401, "管理后台密码错误"),
                status_code=401,
                headers={"WWW-Authenticate": 'Basic realm="minicode-saas admin"'},
            ))
        return credentials.username

    @app.exception_handler(_AdminDenied)
    async def _admin_denied(request: Request, exc: "_AdminDenied"):
        return exc.response

    @app.get("/admin", response_class=HTMLResponse)
    def admin(request: Request, admin_user: str = Depends(admin_required)):
        return HTMLResponse(admin_page(database.list_tenant_rows(), admin_user))

    @app.post("/admin/tenants/{user_id}/start")
    def admin_start(user_id: int, admin_user: str = Depends(admin_required)):
        user = database.get_user(user_id)
        tenant = database.get_tenant(user_id)
        if user is None or tenant is None:
            return HTMLResponse(error_page(404, "租户不存在"), status_code=404)
        try:
            url = orch.ensure_tenant(tenant, provider_key(user))
        except OrchestratorError as exc:
            return HTMLResponse(error_page(503, f"启动失败：{exc}"), status_code=503)
        app.state.tenant_urls[user_id] = url
        database.set_tenant_status(user_id, "running")
        database.touch_tenant(user_id)
        return RedirectResponse("/admin", status_code=303)

    @app.post("/admin/tenants/{user_id}/stop")
    def admin_stop(user_id: int, admin_user: str = Depends(admin_required)):
        tenant = database.get_tenant(user_id)
        if tenant is None:
            return HTMLResponse(error_page(404, "租户不存在"), status_code=404)
        orch.stop_tenant(tenant)
        app.state.tenant_urls.pop(user_id, None)
        database.set_tenant_status(user_id, "idle")
        return RedirectResponse("/admin", status_code=303)

    @app.post("/admin/tenants/{user_id}/delete")
    def admin_delete(user_id: int, admin_user: str = Depends(admin_required)):
        tenant = database.get_tenant(user_id)
        if tenant is not None:
            orch.remove_tenant(tenant, remove_data=True)
        database.delete_user(user_id)
        secrets_store.delete(user_id)
        app.state.tenant_urls.pop(user_id, None)
        return RedirectResponse("/admin", status_code=303)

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
        except OrchestratorError as exc:
            return render_error(503, f"租户启动失败：{exc}", request)

        database.touch_tenant(user.id)
        app.state.active_requests[user.id] = app.state.active_requests.get(user.id, 0) + 1
        target = f"{base.rstrip('/')}/{path}"
        if request.url.query:
            target += "?" + request.url.query

        headers = {}
        for key, value in request.headers.items():
            lower = key.lower()
            if lower in HOP_HEADERS or lower in {"cookie", "content-length", "authorization"}:
                continue
            headers[key] = value
        tenant = database.get_tenant(user.id)
        assert tenant is not None
        headers["authorization"] = f"Bearer {tenant.internal_token}"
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
            _release_active(user.id)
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
            _release_active(user.id)
            database.touch_tenant(user.id)

        return StreamingResponse(
            upstream.aiter_raw(),
            status_code=upstream.status_code,
            headers=response_headers,
            background=BackgroundTask(cleanup),
        )

    def _release_active(user_id: int) -> None:
        remaining = app.state.active_requests.get(user_id, 0) - 1
        if remaining > 0:
            app.state.active_requests[user_id] = remaining
        else:
            app.state.active_requests.pop(user_id, None)

    # ---------------------------------------------------------------- idle reaper

    async def idle_reaper() -> None:
        while True:
            await asyncio.sleep(settings.idle_check_interval)
            cutoff = int(time.time()) - settings.idle_timeout_seconds
            for tenant in database.list_tenants():
                if tenant.status != "running":
                    continue
                if app.state.active_requests.get(tenant.user_id):
                    continue
                if tenant.last_active_at > cutoff:
                    continue
                try:
                    orch.stop_tenant(tenant)
                    database.set_tenant_status(tenant.user_id, "idle")
                    app.state.tenant_urls.pop(tenant.user_id, None)
                except Exception:
                    continue

    @app.on_event("startup")
    async def _start_reaper() -> None:
        app.state.reaper_task = asyncio.create_task(idle_reaper())

    @app.on_event("shutdown")
    async def _stop_reaper() -> None:
        task = app.state.reaper_task
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    return app


class _AdminDenied(Exception):
    def __init__(self, response: Response) -> None:
        self.response = response


def main() -> None:
    import os

    import uvicorn

    host = os.environ.get("SAAS_BIND_HOST", "0.0.0.0")
    port = int(os.environ.get("SAAS_BIND_PORT", "8000"))
    uvicorn.run("minicode_saas.gateway:create_app", host=host, port=port, factory=True)
