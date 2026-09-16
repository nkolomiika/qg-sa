# QG SA — Distributive Tickets

Веб-приложение на FastAPI: вход через Keycloak (OIDC), поиск тикетов
дистрибутива (тикер приложения + версия) в двух пространствах Jira — **STS** и **AppSec**.

## Как это работает

1. Пользователь входит через Keycloak (Authorization Code flow, client id + secret).
2. Вводит тикер приложения и версию.
3. Бэкенд строит JQL и обращается к Jira REST API по всем проектам сразу.
4. Возвращается таблица найденных тикетов со ссылками в Jira.

По умолчанию дистрибутив определяется так:

```
project in (STS, AppSec) AND labels = "<тикер>" AND fixVersion = "<версия>" ORDER BY created DESC
```

JQL настраивается через `JIRA_JQL_TEMPLATE` в `.env` (плейсхолдеры `{projects}`, `{ticker}`, `{version}`).

## Режимы работы (MODE)

- `MODE=PROD` (по умолчанию) — обязательный вход через Keycloak.
- `MODE=TEST` — авторизация Keycloak **отключена**: приложение сразу пускает под
  тестовым пользователем, чтобы проверить работу поиска в Jira без настройки OIDC.
  В шапке показывается предупреждающий баннер. Не использовать в проде.

## Установка

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # заполните значения
```

## Настройка Keycloak

Создайте confidential-клиент в вашем realm:
- Client authentication: **On**
- Valid redirect URIs: `http://localhost:8000/auth/callback`
- Valid post logout redirect URIs: `http://localhost:8000/`
- Скопируйте Client ID и Client Secret в `.env`.

## Настройка Jira

- `JIRA_AUTH_TYPE=bearer` — для Jira Data Center/Server (Personal Access Token).
- `JIRA_AUTH_TYPE=basic` — для Jira Cloud (`JIRA_EMAIL` + API token), `JIRA_API_VERSION=3`.

## Запуск

```bash
python run.py
# или
uvicorn app.main:app --reload
```

Откройте http://localhost:8000

## Запуск в Docker

```bash
cp .env.example .env   # заполните значения (для проверки достаточно MODE=TEST + секция Jira)

# вариант 1: docker compose (рекомендуется)
docker compose up --build

# вариант 2: чистый docker
docker build -t qg-sa:latest .
docker run --rm -p 8000:8000 --env-file .env qg-sa:latest
```

Приложение будет доступно на http://localhost:8000. Порт наружу меняется
переменной `APP_PORT` в `.env`. Проверка живости — `GET /healthz` (используется
в healthcheck контейнера).

При `MODE=PROD` в Keycloak укажите redirect URI под тот адрес, по которому
открываете приложение (для локали — `http://localhost:8000/auth/callback`).

## Структура

```
app/
  main.py          # роуты FastAPI
  config.py        # настройки (pydantic-settings)
  auth.py          # OIDC / Keycloak
  jira_client.py   # обращение к Jira + построение JQL
  templates/       # Jinja2-шаблоны
  static/          # CSS
```
