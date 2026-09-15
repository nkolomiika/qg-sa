"""Клиент Jira: поиск тикетов дистрибутива по JQL в проектах STS/AppSec."""
from typing import Any, Dict, List

import httpx

from .config import Settings


class JiraError(Exception):
    """Ошибка обращения к Jira API."""


def _escape_jql_value(value: str) -> str:
    """Экранирует значение для безопасной подстановки в JQL."""
    return value.replace("\\", "\\\\").replace('"', '\\"')


def build_jql(settings: Settings, ticker: str, version: str) -> str:
    projects = ", ".join(settings.projects_list)
    return settings.jira_jql_template.format(
        projects=projects,
        ticker=_escape_jql_value(ticker.strip()),
        version=_escape_jql_value(version.strip()),
    )


def _auth_and_headers(settings: Settings):
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    auth = None
    if settings.jira_auth_type.lower() == "basic":
        auth = (settings.jira_email, settings.jira_api_token)
    else:  # bearer (PAT)
        headers["Authorization"] = f"Bearer {settings.jira_api_token}"
    return auth, headers


async def search_distributive_issues(
    settings: Settings, ticker: str, version: str, max_results: int = 100
) -> Dict[str, Any]:
    """Ищет тикеты для дистрибутива. Возвращает {jql, total, issues}."""
    jql = build_jql(settings, ticker, version)
    base = settings.jira_url.rstrip("/")
    url = f"{base}/rest/api/{settings.jira_api_version}/search"
    auth, headers = _auth_and_headers(settings)

    payload = {
        "jql": jql,
        "maxResults": max_results,
        "fields": [
            "summary",
            "status",
            "issuetype",
            "priority",
            "assignee",
            "reporter",
            "created",
            "updated",
            "labels",
            "fixVersions",
            "project",
        ],
    }

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(url, json=payload, headers=headers, auth=auth)
    except httpx.RequestError as exc:
        raise JiraError(f"Не удалось подключиться к Jira: {exc}") from exc

    if resp.status_code == 401:
        raise JiraError("Jira: ошибка аутентификации (401). Проверьте токен.")
    if resp.status_code == 403:
        raise JiraError("Jira: доступ запрещён (403).")
    if resp.status_code == 400:
        raise JiraError(f"Jira: некорректный JQL (400): {resp.text}")
    if resp.status_code >= 400:
        raise JiraError(f"Jira вернула {resp.status_code}: {resp.text}")

    data = resp.json()
    issues = [_normalize_issue(base, i) for i in data.get("issues", [])]
    return {"jql": jql, "total": data.get("total", len(issues)), "issues": issues}


def _normalize_issue(base_url: str, issue: Dict[str, Any]) -> Dict[str, Any]:
    fields = issue.get("fields", {}) or {}
    status = (fields.get("status") or {}).get("name")
    issuetype = (fields.get("issuetype") or {}).get("name")
    priority = (fields.get("priority") or {}).get("name")
    assignee = (fields.get("assignee") or {}) or {}
    project = (fields.get("project") or {}) or {}
    fix_versions: List[str] = [
        v.get("name") for v in (fields.get("fixVersions") or []) if v.get("name")
    ]
    return {
        "key": issue.get("key"),
        "url": f"{base_url}/browse/{issue.get('key')}",
        "summary": fields.get("summary"),
        "status": status,
        "type": issuetype,
        "priority": priority,
        "assignee": assignee.get("displayName") or "—",
        "project": project.get("key") or project.get("name"),
        "labels": fields.get("labels") or [],
        "fix_versions": fix_versions,
        "created": fields.get("created"),
        "updated": fields.get("updated"),
    }
