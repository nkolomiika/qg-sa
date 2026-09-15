"""OIDC-аутентификация через Keycloak (Authorization Code flow)."""
from authlib.integrations.starlette_client import OAuth
from fastapi import Request
from fastapi.responses import RedirectResponse
from starlette.status import HTTP_303_SEE_OTHER

from .config import get_settings

settings = get_settings()

oauth = OAuth()
oauth.register(
    name="keycloak",
    client_id=settings.keycloak_client_id,
    client_secret=settings.keycloak_client_secret,
    server_metadata_url=settings.oidc_metadata_url,
    client_kwargs={"scope": "openid profile email"},
)

SESSION_USER_KEY = "user"


def get_current_user(request: Request):
    """Возвращает данные пользователя из сессии или None."""
    return request.session.get(SESSION_USER_KEY)


def login_redirect(request: Request) -> RedirectResponse:
    """Редирект неаутентифицированного пользователя на страницу входа."""
    request.session["next"] = str(request.url)
    return RedirectResponse(url="/login", status_code=HTTP_303_SEE_OTHER)
