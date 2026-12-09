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

# Фиктивный пользователь для режима MODE=TEST (авторизация отключена).
TEST_USER = {
    "sub": "test-user",
    "name": "TEST MODE (без Keycloak)",
    "email": "test@local",
}


def get_current_user(request: Request):
    """Возвращает данные пользователя из сессии или None.

    В режиме MODE=TEST авторизация Keycloak отключена: всегда возвращается
    тестовый пользователь, чтобы можно было проверять работу с Jira.
    """
    if settings.is_test_mode:
        return request.session.get(SESSION_USER_KEY) or TEST_USER
    return request.session.get(SESSION_USER_KEY)


def login_redirect(request: Request) -> RedirectResponse:
    """Редирект неаутентифицированного пользователя на страницу входа."""
    # Адрес возврата — путь с префиксом, а не внутренний URL за прокси
    query = f"?{request.url.query}" if request.url.query else ""
    request.session["next"] = f"{settings.base_path}{request.url.path}{query}"
    return RedirectResponse(url=f"{settings.base_path}/login", status_code=HTTP_303_SEE_OTHER)