"""FastAPI-приложение: вход через Keycloak, Quality Gate по анализу защищенности в Works.

Пользователь вводит версию дистрибутива (полное имя, например "Platform V Corax 17.392.0").
Находим запросы на АЗ в APPSEC с этой Affects Version/s, их связанные задачи STS
и для каждого запроса АЗ считаем статус КГ.
"""
import csv
import io
import logging
import math
import secrets
import time
from datetime import datetime
from typing import Literal, Optional
from urllib.parse import quote, urlencode

from fastapi import Depends, FastAPI, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.security import APIKeyHeader
from fastapi.responses import Response
from PIL import Image
from starlette.concurrency import run_in_threadpool
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware
from starlette.status import HTTP_303_SEE_OTHER

from . import accounts, search_api
from .i18n import translator
from .auth import SESSION_USER_KEY, TEST_USER, get_current_user, login_redirect, oauth
from .config import get_settings, normalize_product_code
from .jira_client import JiraError, search_quality_gate
from .product_catalog import CatalogError, product_catalog
from .product_overview import ProductOverview

settings = get_settings()
product_overview = ProductOverview()

# ---------- Logging ----------
_LOG_FORMAT = "%(asctime)s %(levelname)-8s %(name)s: %(message)s"
logging.basicConfig(level=settings.log_level.upper(), format=_LOG_FORMAT, force=True)
for _name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
    logging.getLogger(_name).handlers.clear()
    logging.getLogger(_name).propagate = True
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

logger = logging.getLogger("qg_sa")

class StripPrefixMiddleware:
    """Срезает префикс приложения (APP_BASE_PATH) из пути запроса.

    Прокси может передавать запрос как с префиксом (/qgsa/search), так и без него
    (/search) — приложение отвечает в обоих случаях.
    """

    def __init__(self, app, prefix: str):
        self.app = app
        self.prefix = prefix.rstrip("/")

    async def __call__(self, scope, receive, send):
        if self.prefix and scope["type"] in ("http", "websocket"):
            path = scope.get("path", "")
            if path == self.prefix or path.startswith(self.prefix + "/"):
                scope = dict(scope)
                scope["path"] = path[len(self.prefix):] or "/"
                raw = scope.get("raw_path")
                if raw:
                    scope["raw_path"] = raw[len(self.prefix.encode()):] or b"/"
        await self.app(scope, receive, send)


app = FastAPI(title="QG SA — Distributive Tickets", openapi_url=None)
session_secret = settings.app_secret_key
if session_secret in {"", "dev-insecure-secret-change-me", "change-me-to-a-long-random-string"}:
    session_secret = secrets.token_urlsafe(48)
app.add_middleware(SessionMiddleware, secret_key=session_secret)
app.add_middleware(StripPrefixMiddleware, prefix=settings.base_path)
app.mount("/static", StaticFiles(directory="app/static"), name="static")

templates = Jinja2Templates(directory="app/templates")

PER_PAGE_OPTIONS = (20, 50, 100)
DEFAULT_PER_PAGE = 20
FLASH_KEY = "flash"
VERSION_HINT = "Затронутая версия, код или название продукта"

logger.info("Префикс приложения: %r", settings.base_path or "(нет)")
if settings.is_test_mode:
    logger.warning("MODE=TEST: авторизация Keycloak ОТКЛЮЧЕНА. Не используйте в проде.")


# ---------- Helpers ----------

def _fmt_date(value: Optional[str]) -> str:
    """ISO-дата из Works -> 'дд.мм.гггг'. Непонятное оставляем как есть."""
    if not value:
        return "—"
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).strftime("%d.%m.%Y")
    except ValueError:
        return str(value)[:10]


templates.env.filters["date"] = _fmt_date
templates.env.globals["asset_version"] = str(int(datetime.now().timestamp()))
templates.env.globals["app_name"] = settings.app_name
templates.env.globals["app_footer"] = settings.app_footer
templates.env.globals["version_hint"] = VERSION_HINT
# Префикс приложения за прокси: в шаблонах {{ base }}, в JS window.BASE
BASE = settings.base_path
templates.env.globals["base"] = BASE


def _url(path: str = "/") -> str:
    """Путь приложения с префиксом: _url("/search") -> "/qg-sa/search"."""
    return BASE + path


def _table_page(request, items, page, size, next_url):
    total = len(items)
    last_page = max(1, math.ceil(total / size))
    page = min(page, last_page)
    end = min(page * size, total)
    # Обычная ссылка восстанавливает все показанные строки, JS забирает только добавку.
    start = (page - 1) * size if request.headers.get("X-QG-Append") == "1" else 0
    return items[start:end], {
        "shown": end, "total": total, "more": min(size, total - end),
        "next_url": next_url(page + 1) if end < total else None,
    }


def _flash(request: Request, message: str, kind: str = "error") -> None:
    request.session[FLASH_KEY] = {"message": message, "kind": kind}


def _pop_flash(request: Request):
    return request.session.pop(FLASH_KEY, None)


def _render(request: Request, name: str, ctx: dict, status_code: int = 200):
    prefs = accounts.preferences((ctx.get("user") or {}).get("sub"))
    tr = translator(prefs["language"])
    flash = _pop_flash(request)
    if flash:
        flash["message"] = tr(flash["message"])
    ctx = {"request": request, "flash": flash, "prefs": prefs, "t": tr, **ctx}
    return templates.TemplateResponse(request, name, ctx, status_code=status_code)


def _search_url(version: str, page: int = 1, per_page: int = DEFAULT_PER_PAGE,
                fresh: bool = False, product: str = "") -> str:
    q = {"version": version.strip(), "page": page, "per_page": per_page}
    if product:
        q["product"] = product
    if fresh:
        q["fresh"] = 1
    return _url("/search?" + urlencode(q))


# ---------- Result cache (in-process) ----------
_cache: dict = {}


async def _get_results(version: str, fresh: bool = False) -> dict:
    key = " ".join(version.split()).casefold()
    now = time.monotonic()
    if not fresh:
        hit = _cache.get(key)
        if hit and now - hit[0] < settings.search_cache_ttl:
            return hit[1]
    result = await search_quality_gate(settings, version)
    if result.get("warning"):
        _cache.pop(key, None)
        return result
    _cache[key] = (now, result)
    if len(_cache) > 200:                      # не даём кэшу расти бесконечно
        oldest = min(_cache, key=lambda k: _cache[k][0])
        _cache.pop(oldest, None)
    return result


async def _lookup(version, product="", fresh=False):
    if product:
        overview = await product_overview.get(settings)
        product = normalize_product_code(product)
        group = overview["groups"].get(product)
        if group:
            version = group["name"]
        result = {"appsec": group["issues"] if group else []}
    else:
        result = await _get_results(version, fresh=fresh)
    return version, result


def _overall_verdict(appsec: list) -> Optional[dict]:
    """Общий итог для уведомления: не пройден, если не пройден хотя бы один запрос АЗ."""
    if not appsec:
        return None
    failed = [a for a in appsec if not a["qg"]["passed"]]
    if failed:
        reason = (f"Не пройден по {len(failed)} из {len(appsec)} запросов АЗ: "
                  + ", ".join(a["key"] for a in failed[:5])
                  + (" и др." if len(failed) > 5 else ""))
    else:
        reason = f"Пройден по всем запросам АЗ: {len(appsec)}"
    return {"blocked": bool(failed), "reason": reason}


def _index_ctx(user, version: str = "") -> dict:
    return {"user": user, "version": version}


# ---------- Auth routes ----------

@app.get("/login")
async def login(request: Request):
    if settings.is_test_mode:
        request.session[SESSION_USER_KEY] = TEST_USER
        next_url = request.session.pop("next", None) or _url("/")
        return RedirectResponse(url=next_url, status_code=HTTP_303_SEE_OTHER)
    redirect_uri = f"{settings.app_base_url.rstrip('/')}/auth/callback"
    return await oauth.keycloak.authorize_redirect(request, redirect_uri)


@app.get("/auth/callback")
async def auth_callback(request: Request):
    try:
        token = await oauth.keycloak.authorize_access_token(request)
    except Exception as exc:  # noqa: BLE001
        logger.warning("OIDC callback failed: %s", exc)
        return _render(
            request, "error.html",
            {"user": None, "message": "Не удалось войти через Keycloak. Попробуйте ещё раз."},
            status_code=400,
        )

    userinfo = token.get("userinfo") or {}
    request.session[SESSION_USER_KEY] = {
        "sub": userinfo.get("sub"),
        "name": userinfo.get("name") or userinfo.get("preferred_username"),
        "email": userinfo.get("email"),
    }
    next_url = request.session.pop("next", None) or _url("/")
    return RedirectResponse(url=next_url, status_code=HTTP_303_SEE_OTHER)


@app.get("/logout")
async def logout(request: Request):
    request.session.pop(SESSION_USER_KEY, None)
    request.session.clear()
    if settings.is_test_mode:
        return RedirectResponse(url=_url("/"), status_code=HTTP_303_SEE_OTHER)
    metadata = await oauth.keycloak.load_server_metadata()
    end_session = metadata.get("end_session_endpoint")
    post_logout = settings.app_base_url.rstrip("/") + "/"
    if end_session:
        url = (
            f"{end_session}?client_id={settings.keycloak_client_id}"
            f"&post_logout_redirect_uri={post_logout}"
        )
        return RedirectResponse(url=url, status_code=HTTP_303_SEE_OTHER)
    return RedirectResponse(url=_url("/"), status_code=HTTP_303_SEE_OTHER)


# ---------- App routes ----------

@app.get("/", response_class=HTMLResponse)
async def index(request: Request, products: bool = False, page: int = Query(1, ge=1)):
    user = get_current_user(request)
    if not user:
        return _render(request, "login.html", {"user": None})
    ctx = _index_ctx(user)
    if products:
        try:
            overview = await product_overview.get(settings)
            groups = sorted(overview["groups"].values(), key=lambda group: (group["name"].casefold(), group["id"]))
            ctx["groups"], ctx["pager"] = _table_page(
                request, groups, page, DEFAULT_PER_PAGE,
                lambda n: _url(f"/?products=1&page={n}#products"),
            )
            ctx["unassigned"] = overview["unassigned"]
            ctx["product_url"] = lambda group: _search_url(group["name"], product=group["id"])
        except (CatalogError, JiraError) as exc:
            logger.warning("Product overview failed: %s", exc)
            ctx["overview_error"] = "Не удалось загрузить результаты АЗ из Works."
    return _render(request, "index.html", ctx)


@app.get("/product-codes")
async def product_codes(request: Request, q: str = "", limit: int = Query(100, ge=1, le=100)):
    if not get_current_user(request):
        raise HTTPException(401, "Требуется вход.")
    try:
        values = await product_catalog(settings).values()
    except CatalogError as exc:
        raise HTTPException(502, str(exc)) from exc
    needle = q.strip().casefold()
    ranked = []
    for code, name in values:
        identifiers = (code.casefold(), code.lstrip("_#").casefold(), name.casefold())
        if any(needle in value for value in identifiers):
            rank = 0 if needle in identifiers else 1 if any(value.startswith(needle) for value in identifiers) else 2
            ranked.append((rank, {"code": code, "name": name}))
    ranked.sort(key=lambda hit: hit[0])
    return [item for _, item in ranked[:limit]]


@app.post("/search")
async def search_submit(
    request: Request,
    version: str = Form(""),
    per_page: int = Form(DEFAULT_PER_PAGE),
):
    """Форма -> редирект на GET, чтобы страницы результатов были адресуемы."""
    user = get_current_user(request)
    if not user:
        return login_redirect(request)
    version = " ".join(version.split())
    if not version:
        _flash(request, "Укажите затронутую версию или код продукта.")
        return _render(request, "index.html", _index_ctx(user), status_code=400)
    per_page = per_page if per_page in PER_PAGE_OPTIONS else DEFAULT_PER_PAGE
    return RedirectResponse(url=_search_url(version, 1, per_page, fresh=True),
                            status_code=HTTP_303_SEE_OTHER)


@app.get("/search", response_class=HTMLResponse)
async def search(
    request: Request,
    version: str = Query(""),
    page: int = Query(1, ge=1),
    per_page: int = Query(DEFAULT_PER_PAGE),
    fresh: int = Query(0),
    product: str = Query(""),
):
    user = get_current_user(request)
    if not user:
        return login_redirect(request)

    version = " ".join(version.split())
    if not version:
        _flash(request, "Укажите затронутую версию или код продукта.")
        return _render(request, "index.html", _index_ctx(user), status_code=400)
    per_page = per_page if per_page in PER_PAGE_OPTIONS else DEFAULT_PER_PAGE

    logger.info("Search: version=%r page=%s per_page=%s user=%s",
                version, page, per_page, user.get("email") or user.get("name"))
    try:
        version, result = await _lookup(version, product, bool(fresh))
    except CatalogError as exc:
        _flash(request, str(exc))
        return _render(request, "index.html", _index_ctx(user, version), status_code=502)
    except JiraError as exc:
        logger.warning("Works search failed: %s", exc.message)
        if exc.detail:
            logger.warning("Works error detail:\n%s", exc.detail)
        _flash(request, exc.message)
        return _render(request, "index.html", _index_ctx(user, version), status_code=502)
    except Exception:  # noqa: BLE001
        logger.exception("Unexpected error during search: version=%r", version)
        _flash(request, "Внутренняя ошибка при поиске. Подробности в логах сервера.")
        return _render(request, "index.html", _index_ctx(user, version), status_code=500)

    if result.get("warning"):
        _flash(request, result["warning"])
    appsec = result["appsec"]
    total = len(appsec)
    rows, pager = _table_page(
        request, appsec, page, per_page, lambda n: _search_url(version, n, per_page, product=product)
    )
    verdict = None if result.get("warning") else _overall_verdict(appsec)

    logger.info("Search done: version=%r appsec=%s failed=%s", version, total,
                sum(1 for a in appsec if not a["qg"]["passed"]))

    return _render(
        request, "results.html",
        {
            "user": user,
            "version": version,
            "total": total,
            "verdict": verdict,
            "issues": rows,
            "per_page": per_page,
            "pager": pager,
        },
    )


@app.get("/export.csv")
async def export_csv(request: Request, version: str = Query(...)):
    """CSV: строка на каждую задачу APPSEC и под ней — её задачи STS."""
    user = get_current_user(request)
    if not user:
        return login_redirect(request)
    version = " ".join(version.split())
    try:
        result = await _get_results(version)
    except JiraError as exc:
        logger.warning("Export failed: %s", exc.message)
        _flash(request, exc.message)
        return RedirectResponse(url=_search_url(version), status_code=HTTP_303_SEE_OTHER)

    if result.get("warning"):
        raise HTTPException(502, result["warning"])

    buf = io.StringIO()
    buf.write("\ufeff")  # BOM, чтобы Excel открыл UTF-8 корректно
    writer = csv.writer(buf, delimiter=";")
    writer.writerow(["Запрос АЗ", "Статус QG", "Ключ", "Тема", "Статус", "Закрыт",
                     "Приоритет", "Исполнитель", "Создан", "Ссылка"])
    for a in result["appsec"]:
        qg = "Пройден" if a["qg"]["passed"] else "Не пройден"
        rows = [a] + list(a.get("children") or [])
        for i in rows:
            writer.writerow([
                a["key"], qg if i is a else "", i["key"], i["summary"], i["status"],
                "да" if i.get("closed") else "нет", i["priority"] or "", i["assignee"],
                _fmt_date(i["created"]), i["url"],
            ])
    buf.seek(0)
    fname = f"QG_{version}.csv".replace(" ", "_")
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename*=UTF-8''" + quote(fname, safe="")},
    )


def _profile_page(request, user, tab, **context):
    if "csrf" not in request.session:
        request.session["csrf"] = secrets.token_urlsafe(32)
    if tab == "api":
        context["api_keys"] = accounts.list_keys(user["sub"])
        context["creation_id"] = secrets.token_hex(16)
    response = _render(request, "profile.html", {
        "user": user, "tab": tab, "csrf": request.session["csrf"], **context,
    })
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/profile", response_class=HTMLResponse)
async def profile(request: Request, tab: Literal["profile", "api", "customization"] = "profile"):
    user = get_current_user(request)
    if not user:
        return login_redirect(request)
    return _profile_page(request, user, tab)


def _account_owner(request: Request, csrf: str = Form(...)):
    user = get_current_user(request)
    if not user or not user.get("sub"):
        raise HTTPException(401)
    expected = request.session.get("csrf")
    if not expected or not secrets.compare_digest(csrf.encode(), expected.encode()):
        raise HTTPException(403)
    return user


@app.post("/profile/preferences")
def save_preference(name: Literal["theme", "language"] = Form(...), value: str = Form(...),
                    user=Depends(_account_owner)):
    choices = {"theme": ("light", "dark"), "language": ("ru", "en")}
    if value not in choices[name]:
        raise HTTPException(422, "Invalid setting")
    accounts.set_value(user["sub"], name, value)
    return RedirectResponse(_url("/profile?tab=customization"), 303)


@app.post("/profile/avatar")
async def upload_avatar(request: Request, avatar: UploadFile, user=Depends(_account_owner)):
    data = await avatar.read(accounts.MAX_UPLOAD + 1)
    try:
        picture = await run_in_threadpool(accounts.avatar_image, data)
    except (OSError, ValueError, Image.DecompressionBombError):
        _flash(request, "Выберите PNG, JPEG или WebP до 10 МБ.")
    else:
        await run_in_threadpool(accounts.set_value, user["sub"], "avatar", picture)
        _flash(request, "Аватар обновлён.", "success")
    return RedirectResponse(_url("/profile"), 303)


@app.get("/profile/avatar")
def read_avatar(request: Request):
    user = get_current_user(request)
    if not user or not user.get("sub"):
        raise HTTPException(401)
    picture = accounts.avatar(user["sub"])
    if picture is None:
        raise HTTPException(404)
    return Response(picture, media_type="image/png",
                    headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


@app.post("/profile/key", response_class=HTMLResponse)
def create_api_key(request: Request, name: str = Form("", max_length=80),
                   creation_id: str | None = Form(None, pattern=r"^[a-f0-9]{32}$"),
                   user=Depends(_account_owner)):
    return _profile_page(request, user, "api", new_key=accounts.create_key(
        user["sub"], name.strip(), creation_id or secrets.token_hex(16)))


@app.post("/profile/key/revoke")
def revoke_api_key(key_id: str = Form("legacy"), user=Depends(_account_owner)):
    accounts.revoke_key(user["sub"], key_id)
    return RedirectResponse(_url("/profile?tab=api"), 303)


api = FastAPI(title="QG SA Search API", docs_url=None, redoc_url=None,
              servers=[{"url": _url("/api")}], root_path_in_servers=False)
app.mount("/api", api)
key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def require_api_key(key: str | None = Depends(key_header)):
    if not accounts.valid_key(key):
        raise HTTPException(401, "A valid X-API-Key is required")


@api.get("/docs", include_in_schema=False)
def swagger_ui():
    assets = _url("/static/swagger")
    return get_swagger_ui_html(openapi_url=_url("/api/openapi.json"), title="QG SA · Swagger UI",
                               swagger_js_url=assets + "/swagger-ui-bundle.js",
                               swagger_css_url=assets + "/swagger-ui.css",
                               swagger_favicon_url=assets + "/favicon-32x32.png",
                               swagger_ui_parameters={"validatorUrl": None})


@api.get("/search", dependencies=[Depends(require_api_key)], summary="Search assessments and linked STS tickets")
async def api_search(
    version: str = Query(..., min_length=1, description="Affected version, product name or code (case-insensitive)"),
    product: str = Query("", description="Product group code from the overview, if searching a specific group"),
    fields: str | None = Query(None, description="Comma-separated ticket fields, e.g. key,qg.passed,children.key. "
                               "Available fields: " + ", ".join(sorted(search_api.ALLOWED))),
    exclude: str | None = Query(None, description="Ticket fields to omit. Exclusions take precedence."),
):
    """Returns the complete result set. A warning indicates incomplete source data."""
    version = " ".join(version.split())
    if not version:
        raise HTTPException(422, "Enter a version or product")
    include = search_api.parse_fields(fields)
    omit = search_api.parse_fields(exclude)
    try:
        version, result = await _lookup(version, product)
    except (CatalogError, JiraError) as exc:
        raise HTTPException(502, "Works search is unavailable") from exc
    issues = result["appsec"]
    warning = result.get("warning")
    return {"version": version, "total": len(issues), "warning": warning,
            "verdict": None if warning else _overall_verdict(issues),
            "issues": [search_api.project(issue, include, omit) for issue in issues]}


@app.get("/debug/search")
async def debug_search(request: Request, version: str = Query(...)):
    """Диагностика: TQL, найденные запросы АЗ, их связи STS и статус КГ (JSON)."""
    user = get_current_user(request)
    if not user:
        return login_redirect(request)
    try:
        result = await search_quality_gate(settings, " ".join(version.split()))
    except JiraError as exc:
        return {"error": exc.message, "detail": exc.detail}
    return {
        "tql": result["tql"],
        "warning": result.get("warning"),
        "appsec": [
            {"key": a["key"], "summary": a["summary"], "status": a["status"],
             "affects_versions": a["affects_versions"], "affects_raw": a.get("_affects_raw"),
             "product_code": a.get("product_code"), "qg": a["qg"],
             "sts": [{"key": c["key"], "status": c["status"], "closed": c["closed"],
                      "priority": c["priority"], "blocking": c.get("blocking")}
                     for c in a.get("children") or []]}
            for a in result["appsec"]
        ],
    }


@app.get("/healthz")
async def healthz():
    return {"status": "ok"}