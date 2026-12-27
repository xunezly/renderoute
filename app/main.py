from __future__ import annotations

import time
from typing import Any
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.config import (
    ADMIN_COOKIE_NAME,
    ADMIN_SESSION_TTL_SECONDS,
    APP_NAME,
    BASE_DIR,
    COOKIE_NAME,
    COOKIE_SECURE,
    MAX_GLOBAL_ROUTERS_PER_USER,
    MAX_ROUTERS_PER_USER,
    RENDER_EXTERNAL_URL,
    SEO_LAST_REVIEWED,
    SITE_URL,
    SOURCE_REPOSITORY_URL,
    TELEGRAM_URL,
    firebase_client_config,
    SESSION_TTL_SECONDS,
)
from app.db import GlobalRouterLimitReached, RouterLimitReached, db
from app.litellm_gateway import (
    count_anthropic_tokens,
    evict_litellm_router,
    extract_usage,
    fetch_upstream_models,
    map_litellm_error,
    run_anthropic_messages,
    run_chat_completions,
    run_responses,
)
from app.firebase_auth import FirebaseTokenError, verify_google_firebase_token
from app.security import (
    admin_login_limiter,
    create_session_token,
    verify_csrf_token,
    verify_session_token,
)

app = FastAPI(title=APP_NAME, version="1.0.0", docs_url=None, redoc_url=None, openapi_url=None)

# Allow browser/CLI tools to call gateway endpoints smoothly
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

STATIC_DIR = BASE_DIR / "app" / "static"
TEMPLATES_DIR = BASE_DIR / "app" / "templates"

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


def _request_origin(request: Request) -> str:
    if RENDER_EXTERNAL_URL:
        return RENDER_EXTERNAL_URL
    return _public_base_url(request)


def _seo_context(
    title: str,
    description: str,
    path: str = "/",
    *,
    index: bool = True,
    page_type: str = "SoftwareSourceCode",
    origin: str | None = None,
) -> dict[str, Any]:
    effective_origin = (origin or RENDER_EXTERNAL_URL or SITE_URL).rstrip("/")
    canonical = effective_origin + (path if path.startswith("/") else f"/{path}")
    schema: dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": page_type,
        "name": "renderoute" if page_type == "SoftwareSourceCode" else title,
        "description": description,
        "url": canonical,
    }
    if page_type == "SoftwareSourceCode":
        schema.update({
            "codeSampleType": "full",
            "programmingLanguage": ["Python", "JavaScript", "HTML", "CSS"],
            "runtimePlatform": "Python 3.12",
            "license": f"{effective_origin}/license",
        })
        if SOURCE_REPOSITORY_URL:
            schema["codeRepository"] = SOURCE_REPOSITORY_URL
    else:
        schema["headline"] = title
        schema["dateModified"] = SEO_LAST_REVIEWED
    return {
        "site_url": effective_origin,
        "canonical": canonical,
        "title": title,
        "description": description,
        "image_alt": "renderoute connects Claude Code and OpenAI-compatible clients to your model providers",
        "index": index,
        "structured_data": schema,
        "source_repository_url": SOURCE_REPOSITORY_URL,
        "telegram_url": TELEGRAM_URL,
    }


def _doc_context(request: Request, template: str, seo: dict[str, Any]) -> Any:
    origin = seo["site_url"]
    context = {
        "page_template": template,
        "seo": seo,
        "last_reviewed": SEO_LAST_REVIEWED,
        "site_url": origin,
        "source_repository_url": SOURCE_REPOSITORY_URL,
        "telegram_url": TELEGRAM_URL,
        "license_text": (BASE_DIR / "LICENSE").read_text(encoding="utf-8"),
    }
    return templates.TemplateResponse(request, "docs_base.html", context)


@app.middleware("http")
async def security_headers_middleware(request: Request, call_next: Any) -> Response:
    path = request.url.path
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    is_admin_surface = (
        path == "/admin"
        or path.startswith("/admin/")
        or path.startswith("/api/admin/")
        or path in {"/api/auth/login", "/api/auth/credentials"}
    )
    if is_admin_surface:
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private"
        response.headers["Pragma"] = "no-cache"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self' data:; connect-src 'self'; font-src 'self'; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        )
    else:
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    return response


# ---------------------------------------------------------------------------
# Helpers & Auth Dependencies
# ---------------------------------------------------------------------------

def _public_base_url(request: Request) -> str:
    if RENDER_EXTERNAL_URL:
        return RENDER_EXTERNAL_URL
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    return f"{proto}://{host}".rstrip("/")


def _client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for", "").strip()
    if fwd:
        return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _verify_same_origin(request: Request) -> None:
    origin = request.headers.get("origin", "").strip()
    if not origin:
        return
    origin_parts = urlsplit(origin)
    expected_host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").split(",")[0].strip()
    if not origin_parts.netloc or origin_parts.netloc.lower() != expected_host.lower():
        raise HTTPException(status_code=403, detail="Cross-origin request blocked.")


def _current_admin_session(request: Request) -> dict[str, Any] | None:
    payload = verify_session_token(request.cookies.get(ADMIN_COOKIE_NAME))
    if not payload or payload.get("r") != "admin":
        return None
    admin = db.get_admin()
    if not admin:
        return None
    if int(payload.get("tv", -1)) != int(admin["token_version"]):
        return None
    return {
        "id": str(admin["id"]),
        "email": admin["username"],
        "display_name": "Administrator",
        "role": "admin",
        "token_version": int(admin["token_version"]),
        "csrf": str(payload.get("csrf") or ""),
    }


def _current_principal(request: Request) -> dict[str, Any] | None:
    admin_session = _current_admin_session(request)
    if admin_session:
        return admin_session
    payload = verify_session_token(request.cookies.get(COOKIE_NAME))
    if not payload or payload.get("r") != "user":
        return None
    user = db.get_user(str(payload["u"]))
    return {**user, "role": "user"} if user else None


def require_admin(request: Request) -> dict[str, Any]:
    session = _current_admin_session(request)
    if not session:
        raise HTTPException(status_code=401, detail="Admin authentication required.")
    return session


def require_admin_csrf(request: Request) -> dict[str, Any]:
    _verify_same_origin(request)
    session = require_admin(request)
    provided = request.headers.get("x-csrf-token")
    if not verify_csrf_token(provided, session.get("csrf")):
        raise HTTPException(status_code=403, detail="Invalid or missing CSRF token.")
    return session


def require_user(request: Request) -> dict[str, Any]:
    payload = verify_session_token(request.cookies.get(COOKIE_NAME))
    if not payload or payload.get("r") != "user":
        raise HTTPException(status_code=401, detail="Sign in with Google to continue.")
    user = db.get_user(str(payload["u"]))
    if not user:
        raise HTTPException(status_code=401, detail="Sign in with Google to continue.")
    return {**user, "role": "user"}


def _set_session_cookie(request: Request, response: Response, subject: str, role: str) -> None:
    is_https = (request.headers.get("x-forwarded-proto") or request.url.scheme) == "https"
    response.set_cookie(
        key=COOKIE_NAME,
        value=create_session_token(subject, role=role),
        httponly=True,
        samesite="lax",
        secure=COOKIE_SECURE and is_https,
        max_age=SESSION_TTL_SECONDS,
        path="/",
    )


def _set_admin_session_cookie(
    request: Request,
    response: Response,
    subject: str,
    token_version: int,
) -> str:
    token = create_session_token(
        subject,
        role="admin",
        token_version=token_version,
        ttl_seconds=ADMIN_SESSION_TTL_SECONDS,
        include_csrf=True,
    )
    payload = verify_session_token(token) or {}
    is_https = (request.headers.get("x-forwarded-proto") or request.url.scheme) == "https"
    response.set_cookie(
        key=ADMIN_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="strict",
        secure=COOKIE_SECURE and is_https,
        max_age=ADMIN_SESSION_TTL_SECONDS,
        path="/",
    )
    return str(payload.get("csrf") or "")


def _extract_gateway_api_key(request: Request) -> str:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    x_api_key = request.headers.get("x-api-key", "").strip()
    if x_api_key:
        return x_api_key
    anthropic_token = request.headers.get("anthropic-auth-token", "").strip()
    if anthropic_token:
        return anthropic_token
    return ""


def _resolve_router_for_gateway(request: Request, slug: str | None = None) -> dict[str, Any]:
    api_key = _extract_gateway_api_key(request)
    if not api_key:
        raise HTTPException(
            status_code=401,
            detail="Missing API key. Pass Authorization: Bearer <ro-...> or x-api-key: <ro-...>.",
        )
    router = db.get_router_by_api_key(api_key)
    if not router:
        router = db.get_global_router_by_api_key(api_key)
    if not router:
        raise HTTPException(status_code=401, detail="Invalid router API key.")
    if slug and router["slug"] != slug:
        raise HTTPException(
            status_code=403,
            detail=f"API key does not match router '/r/{slug}'.",
        )
    if not router["is_active"]:
        raise HTTPException(
            status_code=403,
            detail=f"Router '{router['name']}' is currently paused.",
        )
    if router.get("is_global") and not (router.get("member_routers") or []):
        raise HTTPException(
            status_code=400,
            detail=f"Global route '{router['name']}' has no active connected routers.",
        )
    return router


def _anthropic_error_response(status_code: int, message: str) -> JSONResponse:
    err_type = "invalid_request_error" if 400 <= status_code < 500 else "api_error"
    if status_code == 401:
        err_type = "authentication_error"
    elif status_code == 403:
        err_type = "permission_error"
    elif status_code == 404:
        err_type = "not_found_error"
    elif status_code == 429:
        err_type = "rate_limit_error"
    return JSONResponse(
        status_code=status_code,
        content={"type": "error", "error": {"type": err_type, "message": message}},
    )


def _openai_error_response(status_code: int, message: str) -> JSONResponse:
    err_type = "invalid_request_error" if 400 <= status_code < 500 else "server_error"
    if status_code == 401:
        err_type = "authentication_error"
    elif status_code == 429:
        err_type = "rate_limit_error"
    return JSONResponse(
        status_code=status_code,
        content={"error": {"message": message, "type": err_type, "code": status_code}},
    )


# ---------------------------------------------------------------------------
# Pydantic Schemas
# ---------------------------------------------------------------------------

class LoginRequest(BaseModel):
    # Kept username as a backwards-compatible alias for the old admin session.
    email: str | None = None
    username: str | None = None
    password: str


class FirebaseLoginRequest(BaseModel):
    id_token: str = Field(min_length=100, max_length=8192)


class CredentialsUpdateRequest(BaseModel):
    email: str | None = None
    username: str | None = None
    current_password: str
    new_password: str | None = None
    confirm_password: str | None = None


class FetchModelsRequest(BaseModel):
    base_url: str
    api_key: str | None = None
    provider: str = "openai"
    router_id: str | None = None


class RouterCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    provider: str = "openai"
    base_url: str = Field(min_length=1, max_length=500)
    api_key: str = Field(min_length=1, max_length=1000)
    models: list[str] = Field(min_length=1)
    default_model: str | None = None
    max_output_tokens: int | None = Field(default=None, ge=1, le=1_000_000)


class RouterUpdateRequest(BaseModel):
    name: str | None = None
    provider: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    models: list[str] | None = None
    default_model: str | None = None
    max_output_tokens: int | None = Field(default=None, ge=1, le=1_000_000)
    is_active: bool | None = None


class GlobalRouterCreateRequest(BaseModel):
    name: str = Field(default="", max_length=100)
    member_router_ids: list[str] = Field(min_length=1)
    max_output_tokens: int | None = Field(default=None, ge=1, le=1_000_000)


class GlobalRouterUpdateRequest(BaseModel):
    name: str | None = Field(default=None, max_length=100)
    member_router_ids: list[str] | None = None
    max_output_tokens: int | None = Field(default=None, ge=1, le=1_000_000)
    is_active: bool | None = None


class RouterTestRequest(BaseModel):
    format: str = "anthropic"  # anthropic | openai_chat | openai_responses
    model: str | None = None
    prompt: str = "Say hello in one short sentence."
    include_tool: bool = False


# ---------------------------------------------------------------------------
# Health & Pages
# ---------------------------------------------------------------------------

@app.get("/healthz")
async def healthz() -> dict[str, Any]:
    return {"status": "ok", "app": APP_NAME}


@app.get("/", response_class=HTMLResponse)
async def landing_page(request: Request) -> HTMLResponse:
    principal = _current_principal(request)
    return templates.TemplateResponse(request, "landing.html", {
        "is_authenticated": bool(principal),
        **_seo_context(
            "RendeRoute: Open-Source AI Router API",
            "Self-host RendeRoute to connect Claude Code and OpenAI-compatible clients to your model providers through one base URL and API key. View setup guides and API compatibility.",
            origin=_request_origin(request),
        ),
    })


@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request) -> Response:
    principal = _current_principal(request)
    if principal:
        return RedirectResponse(url="/admin" if principal["role"] == "admin" else "/dashboard", status_code=302)
    return templates.TemplateResponse(request, "login.html", {"firebase_config": firebase_client_config(), **_seo_context("Sign in | RendeRoute", "Sign in to your private RendeRoute user workspace with Google.", "/login", index=False)})


@app.get("/admin/login", response_class=HTMLResponse)
async def admin_login_page(request: Request) -> Response:
    if _current_admin_session(request):
        return RedirectResponse(url="/admin", status_code=302)
    return templates.TemplateResponse(request, "admin_login.html", _seo_context("Administrator sign in | RendeRoute", "Separate administrator sign-in for RendeRoute.", "/admin/login", index=False))


@app.get("/admin", response_class=HTMLResponse)
async def admin_page(request: Request) -> Response:
    admin_session = _current_admin_session(request)
    if not admin_session:
        return RedirectResponse(url="/admin/login", status_code=302)
    return templates.TemplateResponse(
        request,
        "admin.html",
        {
            "admin_email": admin_session["email"],
            "csrf_token": admin_session["csrf"],
            **_seo_context("Admin Security Console | RendeRoute", "Protected administrator console.", "/admin", index=False),
        },
    )


@app.get("/dashboard", response_class=HTMLResponse)
async def dashboard_page(request: Request) -> Response:
    user = _current_principal(request)
    if not user or user["role"] != "user":
        return RedirectResponse(url="/login", status_code=302)
    return templates.TemplateResponse(request, "index.html", {
        "current_user": user,
        "firebase_config": firebase_client_config(),
        "router_limit": MAX_ROUTERS_PER_USER,
        "global_router_limit": MAX_GLOBAL_ROUTERS_PER_USER,
        **_seo_context("Your model gateways | RendeRoute", "Manage your private AI model gateways.", "/dashboard", index=False, origin=_request_origin(request)),
    })




# ---------------------------------------------------------------------------
# Public developer documentation and search discovery
# ---------------------------------------------------------------------------

def _render_doc(request: Request, template: str, title: str, description: str, path: str, index: bool = True) -> Any:
    return _doc_context(request, template, _seo_context(title, description, path, index=index, page_type="TechArticle", origin=_request_origin(request)))


@app.get("/docs", response_class=HTMLResponse)
async def docs_index(request: Request) -> Any:
    return _render_doc(request, "docs_index_content.html", "RendeRoute Developer Documentation", "Set up RendeRoute, connect an OpenAI-compatible provider to Claude Code, understand API compatibility, and diagnose common errors.", "/docs")


@app.get("/docs/claude-code", response_class=HTMLResponse)
async def docs_claude_code(request: Request) -> Any:
    return _render_doc(request, "claude_code_content.html", "Use a Codex API with Claude Code | RendeRoute", "Connect an OpenAI-compatible provider to Claude Code with RendeRoute. Router configuration, environment variables, request tests, tool calls, and common errors.", "/docs/claude-code")


@app.get("/docs/responses-to-messages", response_class=HTMLResponse)
async def docs_responses_messages(request: Request) -> Any:
    return _render_doc(request, "responses_messages_content.html", "Responses API and Anthropic Messages Compatibility | RendeRoute", "See which Responses API and Anthropic Messages requests RendeRoute supports, how provider translation works, and the limits of a Claude Code proxy.", "/docs/responses-to-messages")


@app.get("/docs/troubleshooting", response_class=HTMLResponse)
async def docs_troubleshooting(request: Request) -> Any:
    return _render_doc(request, "troubleshooting_content.html", "Claude Code Proxy Not Working? RendeRoute Fixes", "Fix common RendeRoute and Claude Code proxy errors: 401, 404, model not found, tool calls, timeouts, and upstream provider configuration.", "/docs/troubleshooting")


@app.get("/license", response_class=HTMLResponse)
async def license_page(request: Request) -> Any:
    return _render_doc(request, "license_content.html", "MIT License | RendeRoute", "The MIT License for the RendeRoute router API project.", "/license", index=False)


@app.get("/robots.txt", response_class=PlainTextResponse)
async def robots_txt(request: Request) -> str:
    origin = _request_origin(request)
    return f"""User-agent: *
Allow: /
Disallow: /api/
Disallow: /admin
Disallow: /login
Disallow: /dashboard
Disallow: /v1/
Disallow: /r/
Disallow: /healthz

Sitemap: {origin}/sitemap.xml
"""


@app.get("/sitemap.xml")
async def sitemap_xml(request: Request) -> Response:
    origin = _request_origin(request)
    paths = ["/", "/docs", "/docs/claude-code", "/docs/responses-to-messages", "/docs/troubleshooting"]
    urls = "".join(f"<url><loc>{origin}{path}</loc><lastmod>{SEO_LAST_REVIEWED}</lastmod></url>" for path in paths)
    xml = f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>'
    return Response(content=xml, media_type="application/xml")


# ---------------------------------------------------------------------------
# Authentication APIs (Google users + separate admin login)
# ---------------------------------------------------------------------------

@app.post("/api/auth/firebase")
async def api_firebase_login(body: FirebaseLoginRequest, request: Request, response: Response) -> dict[str, Any]:
    try:
        identity = verify_google_firebase_token(body.id_token)
        user = db.upsert_google_user(**identity)
    except FirebaseTokenError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    _set_session_cookie(request, response, user["id"], "user")
    return {"ok": True, "email": user["email"], "display_name": user["display_name"]}


@app.post("/api/auth/login")
async def api_login(body: LoginRequest, request: Request, response: Response) -> dict[str, Any]:
    _verify_same_origin(request)
    identifier = (body.email or body.username or "").strip()
    if not identifier:
        raise HTTPException(status_code=400, detail="Admin email is required.")
    ip = _client_ip(request)
    ip_key = f"ip:{ip}"
    email_key = f"email:{identifier.lower()}"
    allowed, retry_after = admin_login_limiter.check(ip_key, email_key)
    if not allowed:
        db.record_admin_audit(
            event="login_rate_limited",
            detail=f"Blocked repeated attempts for {identifier.lower()}",
            ip_address=ip,
            success=False,
        )
        raise HTTPException(
            status_code=429,
            detail=f"Too many failed attempts. Try again in {retry_after} seconds.",
            headers={"Retry-After": str(retry_after)},
        )
    admin = db.verify_admin(identifier, body.password)
    if not admin:
        admin_login_limiter.record_failure(ip_key, email_key)
        db.record_admin_audit(
            event="login_failed",
            detail=f"Failed login for {identifier.lower()}",
            ip_address=ip,
            success=False,
        )
        raise HTTPException(status_code=401, detail="Invalid admin email or password.")
    admin_login_limiter.reset(ip_key, email_key)
    csrf_token = _set_admin_session_cookie(request, response, "1", int(admin["token_version"]))
    db.record_admin_audit(
        event="login_success",
        detail=f"Signed in as {admin['username']}",
        ip_address=ip,
        success=True,
    )
    return {"ok": True, "email": admin["username"], "role": "admin", "csrf_token": csrf_token}


@app.get("/api/auth/me")
async def api_me(request: Request, user: dict[str, Any] = Depends(require_user)) -> dict[str, Any]:
    return {
        "email": user["email"],
        "display_name": user["display_name"],
        "photo_url": user["photo_url"],
        "public_base_url": _public_base_url(request),
        "router_limit": MAX_ROUTERS_PER_USER,
        "global_router_limit": MAX_GLOBAL_ROUTERS_PER_USER,
        "role": "user",
    }


@app.post("/api/auth/logout")
async def api_logout(request: Request, response: Response) -> dict[str, Any]:
    if _current_admin_session(request):
        db.record_admin_audit(event="logout", detail="Admin signed out", ip_address=_client_ip(request), success=True)
    response.delete_cookie(key=COOKIE_NAME, path="/")
    response.delete_cookie(key=ADMIN_COOKIE_NAME, path="/")
    return {"ok": True}


@app.get("/api/admin/overview")
async def api_admin_overview(admin_session: dict[str, Any] = Depends(require_admin)) -> dict[str, Any]:
    overview = db.get_admin_overview(recent_users_limit=50)
    return {
        "admin": {
            "email": admin_session["email"],
            "token_version": admin_session["token_version"],
        },
        "overview": overview,
    }


@app.post("/api/admin/revoke-sessions")
async def api_admin_revoke_sessions(
    request: Request,
    response: Response,
    admin_session: dict[str, Any] = Depends(require_admin_csrf),
) -> dict[str, Any]:
    new_tv = db.bump_admin_token_version()
    csrf_token = _set_admin_session_cookie(request, response, "1", new_tv)
    db.record_admin_audit(
        event="sessions_revoked",
        detail="Revoked all other active admin sessions",
        ip_address=_client_ip(request),
        success=True,
    )
    return {"ok": True, "csrf_token": csrf_token, "token_version": new_tv}


@app.post("/api/auth/credentials")
async def api_update_credentials(
    body: CredentialsUpdateRequest,
    request: Request,
    response: Response,
    admin_session: dict[str, Any] = Depends(require_admin_csrf),
) -> dict[str, Any]:
    new_identifier = (body.email or body.username or "").strip()
    new_pw = body.new_password if body.new_password else None
    if new_pw is not None:
        if len(new_pw) < 10:
            raise HTTPException(status_code=400, detail="New password must be at least 10 characters.")
        if body.confirm_password is not None and new_pw != body.confirm_password:
            raise HTTPException(status_code=400, detail="New password and confirmation do not match.")
    if not new_identifier and not new_pw:
        raise HTTPException(status_code=400, detail="Provide a new email or new password.")
    ok, result = db.update_admin_credentials(
        current_password=body.current_password,
        new_username=new_identifier or None,
        new_password=new_pw,
    )
    if not ok:
        db.record_admin_audit(
            event="credentials_change_failed",
            detail=str(result),
            ip_address=_client_ip(request),
            success=False,
        )
        raise HTTPException(status_code=400, detail=str(result))
    assert isinstance(result, dict)
    csrf_token = _set_admin_session_cookie(request, response, "1", int(result["token_version"]))
    detail = "Updated admin password and rotated session token" if new_pw else "Updated admin email"
    db.record_admin_audit(
        event="credentials_updated",
        detail=detail,
        ip_address=_client_ip(request),
        success=True,
    )
    return {"ok": True, "email": result["username"], "username": result["username"], "csrf_token": csrf_token}


# ---------------------------------------------------------------------------
# Admin Routers API
# ---------------------------------------------------------------------------

@app.get("/api/routers")
async def api_list_routers(user: dict[str, Any] = Depends(require_user)) -> dict[str, Any]:
    return {"routers": db.list_routers(include_secrets=False, user_id=user["id"]), "stats": db.stats(user["id"])}


@app.post("/api/routers/fetch-models")
async def api_fetch_models(body: FetchModelsRequest, user: dict[str, Any] = Depends(require_user)) -> dict[str, Any]:
    api_key = (body.api_key or "").strip()
    if not api_key and body.router_id:
        existing = db.get_router(body.router_id, include_secrets=True, user_id=user["id"])
        if not existing:
            raise HTTPException(status_code=404, detail="Router not found.")
        api_key = existing["upstream_api_key"]
    if not api_key:
        raise HTTPException(status_code=400, detail="API key is required to fetch models.")
    if not body.base_url.strip().startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="Base URL must start with http:// or https://")
    try:
        source_url, models = await fetch_upstream_models(
            base_url=body.base_url,
            api_key=api_key,
            provider=body.provider,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"source_url": source_url, "models": models, "count": len(models)}


@app.post("/api/routers", status_code=201)
async def api_create_router(body: RouterCreateRequest, user: dict[str, Any] = Depends(require_user)) -> dict[str, Any]:
    if not body.base_url.strip().startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="Base URL must start with http:// or https://")
    clean_models = [m.strip() for m in body.models if m and m.strip()]
    if not clean_models:
        raise HTTPException(status_code=400, detail="Select or add at least one model.")
    try:
        return db.create_router(
            name=body.name,
            provider=body.provider,
            base_url=body.base_url,
            upstream_api_key=body.api_key,
            owner_id=user["id"],
            models=clean_models,
            default_model=body.default_model,
            max_output_tokens=body.max_output_tokens,
        )
    except RouterLimitReached as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@app.put("/api/routers/{router_id}")
async def api_update_router(
    router_id: str,
    body: RouterUpdateRequest,
    user: dict[str, Any] = Depends(require_user),
) -> dict[str, Any]:
    if body.base_url is not None and not body.base_url.strip().startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="Base URL must start with http:// or https://")
    if body.models is not None and not [m.strip() for m in body.models if m and m.strip()]:
        raise HTTPException(status_code=400, detail="Router must keep at least one model.")
    update_max_flag = "max_output_tokens" in body.model_fields_set
    updated = db.update_router(
        router_id,
        user["id"],
        name=body.name,
        provider=body.provider,
        base_url=body.base_url,
        upstream_api_key=body.api_key,
        models=body.models,
        default_model=body.default_model,
        max_output_tokens=body.max_output_tokens,
        update_max_output_tokens=update_max_flag,
        is_active=body.is_active,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Router not found.")
    evict_litellm_router(router_id)
    return updated


@app.post("/api/routers/{router_id}/rotate-key")
async def api_rotate_router_key(router_id: str, user: dict[str, Any] = Depends(require_user)) -> dict[str, Any]:
    updated = db.rotate_router_key(router_id, user["id"])
    if not updated:
        raise HTTPException(status_code=404, detail="Router not found.")
    evict_litellm_router(router_id)
    return updated


@app.delete("/api/routers/{router_id}")
async def api_delete_router(router_id: str, user: dict[str, Any] = Depends(require_user)) -> dict[str, Any]:
    deleted = db.delete_router(router_id, user["id"])
    if not deleted:
        raise HTTPException(status_code=404, detail="Router not found.")
    evict_litellm_router(router_id)
    return {"ok": True}


async def _execute_router_test(router: dict[str, Any], body: RouterTestRequest) -> dict[str, Any]:
    started = time.perf_counter()
    endpoint = "/v1/messages"
    is_global = bool(router.get("is_global"))
    model = body.model or router.get("default_model") or (router["models"][0] if router["models"] else None)

    try:
        if body.format == "openai_chat":
            endpoint = "/v1/chat/completions"
            payload: dict[str, Any] = {
                "model": model,
                "messages": [{"role": "user", "content": body.prompt}],
                "max_tokens": 256,
            }
            if body.include_tool:
                payload["tools"] = [
                    {
                        "type": "function",
                        "function": {
                            "name": "get_weather",
                            "description": "Get the current weather for a city.",
                            "parameters": {
                                "type": "object",
                                "properties": {"city": {"type": "string"}},
                                "required": ["city"],
                            },
                        },
                    }
                ]
            _, used_model, data = await run_chat_completions(router, payload)
        elif body.format == "openai_responses":
            endpoint = "/v1/responses"
            payload = {
                "model": model,
                "input": body.prompt,
                "max_output_tokens": 256,
            }
            if body.include_tool:
                payload["tools"] = [
                    {
                        "type": "function",
                        "name": "get_weather",
                        "description": "Get the current weather for a city.",
                        "parameters": {
                            "type": "object",
                            "properties": {"city": {"type": "string"}},
                            "required": ["city"],
                        },
                    }
                ]
            _, used_model, data = await run_responses(router, payload)
        else:
            endpoint = "/v1/messages"
            payload = {
                "model": model,
                "max_tokens": 256,
                "messages": [{"role": "user", "content": body.prompt}],
            }
            if body.include_tool:
                payload["tools"] = [
                    {
                        "name": "get_weather",
                        "description": "Get the current weather for a city.",
                        "input_schema": {
                            "type": "object",
                            "properties": {"city": {"type": "string"}},
                            "required": ["city"],
                        },
                    }
                ]
            _, used_model, data = await run_anthropic_messages(router, payload)

        latency_ms = int((time.perf_counter() - started) * 1000)
        p_tok, c_tok = extract_usage(data)
        db.record_request(
            router_id=router["id"],
            router_name=router["name"],
            endpoint=endpoint,
            model=used_model,
            stream=False,
            status_code=200,
            latency_ms=latency_ms,
            prompt_tokens=p_tok,
            completion_tokens=c_tok,
            is_global=is_global,
            owner_id_override=router.get("owner_id"),
        )
        return {"status_code": 200, "latency_ms": latency_ms, "response": data}
    except Exception as exc:
        status_code, message = map_litellm_error(exc)
        latency_ms = int((time.perf_counter() - started) * 1000)
        db.record_request(
            router_id=router["id"],
            router_name=router["name"],
            endpoint=endpoint,
            model=model,
            stream=False,
            status_code=status_code,
            latency_ms=latency_ms,
            error_message=message,
            is_global=is_global,
            owner_id_override=router.get("owner_id"),
        )
        return {"status_code": status_code, "latency_ms": latency_ms, "response": {"error": message}}


@app.post("/api/routers/{router_id}/test")
async def api_test_router(
    router_id: str,
    body: RouterTestRequest,
    user: dict[str, Any] = Depends(require_user),
) -> dict[str, Any]:
    router = db.get_router(router_id, include_secrets=True, user_id=user["id"])
    if not router:
        raise HTTPException(status_code=404, detail="Router not found.")
    return await _execute_router_test(router, body)


# ---------------------------------------------------------------------------
# Global Routes (Merged Routers) API
# ---------------------------------------------------------------------------

@app.get("/api/global-routers")
async def api_list_global_routers(user: dict[str, Any] = Depends(require_user)) -> dict[str, Any]:
    return {
        "global_routers": db.list_global_routers(user_id=user["id"]),
        "limit": MAX_GLOBAL_ROUTERS_PER_USER,
    }


@app.post("/api/global-routers", status_code=201)
async def api_create_global_router(
    body: GlobalRouterCreateRequest,
    user: dict[str, Any] = Depends(require_user),
) -> dict[str, Any]:
    try:
        return db.create_global_router(
            owner_id=user["id"],
            name=body.name,
            member_router_ids=body.member_router_ids,
            max_output_tokens=body.max_output_tokens,
        )
    except GlobalRouterLimitReached as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.put("/api/global-routers/{global_router_id}")
async def api_update_global_router(
    global_router_id: str,
    body: GlobalRouterUpdateRequest,
    user: dict[str, Any] = Depends(require_user),
) -> dict[str, Any]:
    update_max_flag = "max_output_tokens" in body.model_fields_set
    try:
        updated = db.update_global_router(
            global_router_id,
            user["id"],
            name=body.name,
            member_router_ids=body.member_router_ids,
            max_output_tokens=body.max_output_tokens,
            update_max_output_tokens=update_max_flag,
            is_active=body.is_active,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not updated:
        raise HTTPException(status_code=404, detail="Global route not found.")
    evict_litellm_router(global_router_id)
    return updated


@app.post("/api/global-routers/{global_router_id}/rotate-key")
async def api_rotate_global_router_key(
    global_router_id: str,
    user: dict[str, Any] = Depends(require_user),
) -> dict[str, Any]:
    updated = db.rotate_global_router_key(global_router_id, user["id"])
    if not updated:
        raise HTTPException(status_code=404, detail="Global route not found.")
    evict_litellm_router(global_router_id)
    return updated


@app.delete("/api/global-routers/{global_router_id}")
async def api_delete_global_router(
    global_router_id: str,
    user: dict[str, Any] = Depends(require_user),
) -> dict[str, Any]:
    deleted = db.delete_global_router(global_router_id, user["id"])
    if not deleted:
        raise HTTPException(status_code=404, detail="Global route not found.")
    evict_litellm_router(global_router_id)
    return {"ok": True}


@app.post("/api/global-routers/{global_router_id}/test")
async def api_test_global_router(
    global_router_id: str,
    body: RouterTestRequest,
    user: dict[str, Any] = Depends(require_user),
) -> dict[str, Any]:
    router = db.get_global_router(global_router_id, user_id=user["id"], include_member_secrets=True)
    if not router:
        raise HTTPException(status_code=404, detail="Global route not found.")
    if not (router.get("member_routers") or []):
        raise HTTPException(status_code=400, detail="This global route has no active connected routers.")
    return await _execute_router_test(router, body)


# ---------------------------------------------------------------------------
# Logs API
# ---------------------------------------------------------------------------

@app.get("/api/logs")
async def api_list_logs(
    limit: int = 100,
    router_id: str | None = None,
    user: dict[str, Any] = Depends(require_user),
) -> dict[str, Any]:
    return {"logs": db.list_logs(limit=limit, router_id=router_id or None, user_id=user["id"])}


@app.delete("/api/logs")
async def api_clear_logs(user: dict[str, Any] = Depends(require_user)) -> dict[str, Any]:
    db.clear_logs(user["id"])
    return {"ok": True}


# ---------------------------------------------------------------------------
# Gateway Endpoints (Strictly LiteLLM!)
# Both root `/v1/...` AND scoped `/r/{slug}/v1/...` work with the same key.
# ---------------------------------------------------------------------------

async def _handle_list_models(request: Request, slug: str | None = None) -> JSONResponse:
    router = _resolve_router_for_gateway(request, slug=slug)
    is_global = bool(router.get("is_global"))
    model_owners = router.get("model_owners") or {}
    data = [
        {
            "id": m,
            "object": "model",
            "created": int(router["created_at"]),
            "owned_by": (
                f"renderoute-global:{router['slug']}({','.join(model_owners.get(m, []))})"
                if is_global
                else f"renderoute:{router['slug']}"
            ),
        }
        for m in router["models"]
    ]
    return JSONResponse(content={"object": "list", "data": data})


def _make_stream_usage_recorder(
    router: dict[str, Any],
    endpoint: str,
    model: str,
    started: float,
) -> Any:
    is_global = bool(router.get("is_global"))
    def _record(prompt_tokens: int | None, completion_tokens: int | None) -> None:
        latency_ms = int((time.perf_counter() - started) * 1000)
        db.record_request(
            router_id=router["id"],
            router_name=router["name"],
            endpoint=endpoint,
            model=model,
            stream=True,
            status_code=200,
            latency_ms=latency_ms,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            is_global=is_global,
            owner_id_override=router.get("owner_id"),
        )
    return _record


async def _handle_chat_completions(request: Request, slug: str | None = None) -> Response:
    try:
        router = _resolve_router_for_gateway(request, slug=slug)
    except HTTPException as exc:
        return _openai_error_response(exc.status_code, str(exc.detail))

    try:
        payload = await request.json()
    except Exception:
        return _openai_error_response(400, "Invalid JSON request body.")

    started = time.perf_counter()
    req_model = payload.get("model") if isinstance(payload, dict) else None
    is_stream = bool(payload.get("stream", False)) if isinstance(payload, dict) else False
    is_global = bool(router.get("is_global"))

    try:
        on_usage = _make_stream_usage_recorder(router, "/v1/chat/completions", str(req_model or ""), started) if is_stream else None
        streamed, used_model, result = await run_chat_completions(router, payload, on_usage=on_usage)
        latency_ms = int((time.perf_counter() - started) * 1000)
        if streamed:
            return StreamingResponse(
                result,
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )
        p_tok, c_tok = extract_usage(result)
        db.record_request(
            router_id=router["id"],
            router_name=router["name"],
            endpoint="/v1/chat/completions",
            model=used_model,
            stream=False,
            status_code=200,
            latency_ms=latency_ms,
            prompt_tokens=p_tok,
            completion_tokens=c_tok,
            is_global=is_global,
            owner_id_override=router.get("owner_id"),
        )
        return JSONResponse(content=result)
    except Exception as exc:
        status_code, message = map_litellm_error(exc)
        latency_ms = int((time.perf_counter() - started) * 1000)
        db.record_request(
            router_id=router["id"],
            router_name=router["name"],
            endpoint="/v1/chat/completions",
            model=req_model,
            stream=is_stream,
            status_code=status_code,
            latency_ms=latency_ms,
            error_message=message,
            is_global=is_global,
            owner_id_override=router.get("owner_id"),
        )
        return _openai_error_response(status_code, message)


async def _handle_responses(request: Request, slug: str | None = None) -> Response:
    try:
        router = _resolve_router_for_gateway(request, slug=slug)
    except HTTPException as exc:
        return _openai_error_response(exc.status_code, str(exc.detail))

    try:
        payload = await request.json()
    except Exception:
        return _openai_error_response(400, "Invalid JSON request body.")

    started = time.perf_counter()
    req_model = payload.get("model") if isinstance(payload, dict) else None
    is_stream = bool(payload.get("stream", False)) if isinstance(payload, dict) else False
    is_global = bool(router.get("is_global"))

    try:
        on_usage = _make_stream_usage_recorder(router, "/v1/responses", str(req_model or ""), started) if is_stream else None
        streamed, used_model, result = await run_responses(router, payload, on_usage=on_usage)
        latency_ms = int((time.perf_counter() - started) * 1000)
        if streamed:
            return StreamingResponse(
                result,
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )
        p_tok, c_tok = extract_usage(result)
        db.record_request(
            router_id=router["id"],
            router_name=router["name"],
            endpoint="/v1/responses",
            model=used_model,
            stream=False,
            status_code=200,
            latency_ms=latency_ms,
            prompt_tokens=p_tok,
            completion_tokens=c_tok,
            is_global=is_global,
            owner_id_override=router.get("owner_id"),
        )
        return JSONResponse(content=result)
    except Exception as exc:
        status_code, message = map_litellm_error(exc)
        latency_ms = int((time.perf_counter() - started) * 1000)
        db.record_request(
            router_id=router["id"],
            router_name=router["name"],
            endpoint="/v1/responses",
            model=req_model,
            stream=is_stream,
            status_code=status_code,
            latency_ms=latency_ms,
            error_message=message,
            is_global=is_global,
            owner_id_override=router.get("owner_id"),
        )
        return _openai_error_response(status_code, message)


async def _handle_anthropic_messages(request: Request, slug: str | None = None) -> Response:
    try:
        router = _resolve_router_for_gateway(request, slug=slug)
    except HTTPException as exc:
        return _anthropic_error_response(exc.status_code, str(exc.detail))

    try:
        payload = await request.json()
    except Exception:
        return _anthropic_error_response(400, "Invalid JSON request body.")

    started = time.perf_counter()
    req_model = payload.get("model") if isinstance(payload, dict) else None
    is_stream = bool(payload.get("stream", False)) if isinstance(payload, dict) else False
    is_global = bool(router.get("is_global"))

    try:
        on_usage = _make_stream_usage_recorder(router, "/v1/messages", str(req_model or ""), started) if is_stream else None
        streamed, used_model, result = await run_anthropic_messages(router, payload, on_usage=on_usage)
        latency_ms = int((time.perf_counter() - started) * 1000)
        if streamed:
            return StreamingResponse(
                result,
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )
        p_tok, c_tok = extract_usage(result)
        db.record_request(
            router_id=router["id"],
            router_name=router["name"],
            endpoint="/v1/messages",
            model=used_model,
            stream=False,
            status_code=200,
            latency_ms=latency_ms,
            prompt_tokens=p_tok,
            completion_tokens=c_tok,
            is_global=is_global,
            owner_id_override=router.get("owner_id"),
        )
        return JSONResponse(content=result)
    except Exception as exc:
        status_code, message = map_litellm_error(exc)
        latency_ms = int((time.perf_counter() - started) * 1000)
        db.record_request(
            router_id=router["id"],
            router_name=router["name"],
            endpoint="/v1/messages",
            model=req_model,
            stream=is_stream,
            status_code=status_code,
            latency_ms=latency_ms,
            error_message=message,
            is_global=is_global,
            owner_id_override=router.get("owner_id"),
        )
        return _anthropic_error_response(status_code, message)


async def _handle_count_tokens(request: Request, slug: str | None = None) -> Response:
    try:
        router = _resolve_router_for_gateway(request, slug=slug)
    except HTTPException as exc:
        return _anthropic_error_response(exc.status_code, str(exc.detail))
    try:
        payload = await request.json()
        tokens = count_anthropic_tokens(router, payload)
        return JSONResponse(content={"input_tokens": tokens})
    except Exception as exc:
        status_code, message = map_litellm_error(exc)
        return _anthropic_error_response(status_code, message)


# Root unified routes (single Base URL + API key!)
@app.get("/v1/models")
async def root_list_models(request: Request) -> JSONResponse:
    return await _handle_list_models(request)


@app.post("/v1/chat/completions")
async def root_chat_completions(request: Request) -> Response:
    return await _handle_chat_completions(request)


@app.post("/v1/responses")
async def root_responses(request: Request) -> Response:
    return await _handle_responses(request)


@app.post("/v1/messages")
async def root_anthropic_messages(request: Request) -> Response:
    return await _handle_anthropic_messages(request)


@app.post("/v1/messages/count_tokens")
async def root_count_tokens(request: Request) -> Response:
    return await _handle_count_tokens(request)


# Scoped per-router routes (same API key, explicit router path prefix)
@app.get("/r/{slug}/v1/models")
async def scoped_list_models(slug: str, request: Request) -> JSONResponse:
    return await _handle_list_models(request, slug=slug)


@app.post("/r/{slug}/v1/chat/completions")
async def scoped_chat_completions(slug: str, request: Request) -> Response:
    return await _handle_chat_completions(request, slug=slug)


@app.post("/r/{slug}/v1/responses")
async def scoped_responses(slug: str, request: Request) -> Response:
    return await _handle_responses(request, slug=slug)


@app.post("/r/{slug}/v1/messages")
async def scoped_anthropic_messages(slug: str, request: Request) -> Response:
    return await _handle_anthropic_messages(request, slug=slug)


@app.exception_handler(StarletteHTTPException)
async def custom_http_exception_handler(request: Request, exc: StarletteHTTPException) -> Response:
    path = request.url.path
    is_api_route = path.startswith(("/api/", "/v1/", "/r/"))
    if exc.status_code == 404 and not is_api_route:
        origin = _request_origin(request)
        seo = _seo_context(
            "Page not found | RendeRoute",
            "The requested page could not be found on RendeRoute.",
            path,
            index=False,
            page_type="WebPage",
            origin=origin,
        )
        return templates.TemplateResponse(
            request,
            "404.html",
            {"seo": seo, "site_url": origin, "source_repository_url": SOURCE_REPOSITORY_URL},
            status_code=404,
        )
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail}, headers=exc.headers)


@app.post("/r/{slug}/v1/messages/count_tokens")
async def scoped_count_tokens(slug: str, request: Request) -> Response:
    return await _handle_count_tokens(request, slug=slug)
