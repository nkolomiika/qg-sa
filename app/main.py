"""FastAPI-приложение: вход через Keycloak, поиск тикетов дистрибутива в Jira."""
import logging

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware
from starlette.status import HTTP_303_SEE_OTHER

from .auth import SESSION_USER_KEY, TEST_USER, get_current_user, login_redirect, oauth
from .config import get_settings
from .jira_client import JiraError, search_distributive_issues

logger = logging.getLogger("qg_sa")
settings = get_settings()

app = FastAPI(title="QG SA — Distributive Tickets")
app.add_middleware(SessionMiddleware, secret_key=settings.app_secret_key)
app.mount("/static", StaticFiles(directory="app/static"), name="static")

templates = Jinja2Templates(directory="app/templates")
# Доступно во всех шаблонах: показываем баннер в TEST-режиме.
templates.env.globals["test_mode"] = settings.is_test_mode

if settings.is_test_mode:
    logger.warning(
        "MODE=TEST: авторизация Keycloak ОТКЛЮЧЕНА. Не используйте в проде."
    )


# ---------- Auth routes ----------

@app.get("/login")
async def login(request: Request):
    # В TEST-режиме Keycloak не задействуем — сразу логиним тестового пользователя.
    if settings.is_test_mode:
        request.session[SESSION_USER_KEY] = TEST_USER
        next_url = request.session.pop("next", None) or "/"
        return RedirectResponse(url=next_url, status_code=HTTP_303_SEE_OTHER)
    redirect_uri = f"{settings.app_base_url.rstrip('/')}/auth/callback"
    return await oauth.keycloak.authorize_redirect(request, redirect_uri)


@app.get("/auth/callback")
async def auth_callback(request: Request):
    try:
        token = await oauth.keycloak.authorize_access_token(request)
    except Exception as exc:  # noqa: BLE001
        logger.warning("OIDC callback failed: %s", exc)
        return templates.TemplateResponse(
            "error.html",
            {"request": request, "user": None, "message": "Ошибка входа через Keycloak."},
            status_code=400,
        )

    userinfo = token.get("userinfo") or {}
    request.session[SESSION_USER_KEY] = {
        "sub": userinfo.get("sub"),
        "name": userinfo.get("name") or userinfo.get("preferred_username"),
        "email": userinfo.get("email"),
    }
    next_url = request.session.pop("next", None) or "/"
    return RedirectResponse(url=next_url, status_code=HTTP_303_SEE_OTHER)


@app.get("/logout")
async def logout(request: Request):
    request.session.pop(SESSION_USER_KEY, None)
    request.session.clear()
    # В TEST-режиме нет сессии Keycloak — просто возвращаемся на главную.
    if settings.is_test_mode:
        return RedirectResponse(url="/", status_code=HTTP_303_SEE_OTHER)
    # Завершаем сессию и в Keycloak
    metadata = await oauth.keycloak.load_server_metadata()
    end_session = metadata.get("end_session_endpoint")
    post_logout = settings.app_base_url.rstrip("/") + "/"
    if end_session:
        url = (
            f"{end_session}?client_id={settings.keycloak_client_id}"
            f"&post_logout_redirect_uri={post_logout}"
        )
        return RedirectResponse(url=url, status_code=HTTP_303_SEE_OTHER)
    return RedirectResponse(url="/", status_code=HTTP_303_SEE_OTHER)


# ---------- App routes ----------

@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    user = get_current_user(request)
    if not user:
        return templates.TemplateResponse(
            "login.html", {"request": request, "user": None}
        )
    return templates.TemplateResponse(
        "index.html",
        {"request": request, "user": user, "projects": settings.projects_list},
    )


@app.post("/search", response_class=HTMLResponse)
async def search(
    request: Request,
    ticker: str = Form(...),
    version: str = Form(...),
):
    user = get_current_user(request)
    if not user:
        return login_redirect(request)

    ticker = ticker.strip()
    version = version.strip()
    if not ticker or not version:
        return templates.TemplateResponse(
            "index.html",
            {
                "request": request,
                "user": user,
                "projects": settings.projects_list,
                "error": "Укажите и тикер, и версию.",
                "ticker": ticker,
                "version": version,
            },
            status_code=400,
        )

    try:
        result = await search_distributive_issues(settings, ticker, version)
    except JiraError as exc:
        return templates.TemplateResponse(
            "index.html",
            {
                "request": request,
                "user": user,
                "projects": settings.projects_list,
                "error": str(exc),
                "ticker": ticker,
                "version": version,
            },
            status_code=502,
        )

    return templates.TemplateResponse(
        "results.html",
        {
            "request": request,
            "user": user,
            "ticker": ticker,
            "version": version,
            "projects": settings.projects_list,
            "jql": result["jql"],
            "total": result["total"],
            "issues": result["issues"],
        },
    )


@app.get("/healthz")
async def healthz():
    return {"status": "ok"}
