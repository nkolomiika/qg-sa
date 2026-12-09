"""Клиент Works (sbertrack): Quality Gate по анализу защищенности.

Поток:
  1. TQL по APPSEC: запросы на АЗ с Affects Version/s = <введённая версия>
     POST {JIRA_URL}/rest/api/unit/v3/find/tql
     (Works сравнивает версию по вхождению, точное совпадение проверяем сами).
  2. Связи каждой задачи APPSEC:
     POST {JIRA_URL}/rest/api/unit/v1/link/find  {"unitId": "APPSEC-1", ...}
     — оставляем только задачи из STS.
  3. Сами задачи STS пачкой:
     POST {JIRA_URL}/rest/api/unit/v3/find  {"filters": {"units": [...]}, ...}
"""
import asyncio
import json
import logging
import re
import time
import uuid
from functools import lru_cache
from typing import Any, Dict, Iterable, List, Optional

import httpx

from .config import Settings, normalize_product_code
from .product_catalog import CatalogError, product_catalog, product_search_terms

logger = logging.getLogger("qg_sa.jira")


class JiraError(Exception):
    """Ошибка обращения к API Works.

    message — короткий текст для пользователя;
    detail  — подробности для лога (URL, статус, тело ответа).
    """

    def __init__(self, message: str, detail: str = ""):
        super().__init__(message)
        self.message = message
        self.detail = detail


# ---------- TQL ----------

def _escape_tql_value(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


_VERSION_TOKEN_STRIP = "()[]{},;\"'"


def _version_tokens(text: str) -> List[str]:
    """'Platform V Corax 17.392.0' -> ['platform', 'v', 'corax', '17.392.0'].
    Скобки и запятые по краям слова отбрасываются: '(17.392.0)' -> '17.392.0'."""
    out = []
    for t in (text or "").casefold().split():
        t = t.strip(_VERSION_TOKEN_STRIP)
        if t:
            out.append(t)
    return out


def version_matches(name: str, version: str) -> bool:
    """Имя версии делится по пробелам, введённая версия должна совпасть со словом ЦЕЛИКОМ
    (без учёта регистра). Если введено несколько слов, они должны идти подряд.

      "17.392.0" -> "Platform V Corax 17.392.0"        (да)
      "17.392.0" -> "17.392.0"                          (да)
      "17.392.0" -> "Platform V Corax 17.392.0-fstec"  (нет)
      "17.392.0" -> "Platform V Corax 17.392.0-beta"   (нет)
      "17.392"   -> "Platform V Corax 17.392.0"        (нет)
      "corax 17.392.0" -> "Platform V Corax 17.392.0"  (да)
    """
    v = _version_tokens(version)
    if not v:
        return not (version or "").strip()
    n = _version_tokens(name)
    k = len(v)
    return any(n[i:i + k] == v for i in range(len(n) - k + 1))


def _all_strings(value: Any) -> List[str]:
    """Все строки из значения атрибута любой вложенности (dict/list/str)."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _all_strings(v)]
    if isinstance(value, (list, tuple)):
        return [s for v in value for s in _all_strings(v)]
    return []


def version_check(issue: Dict[str, Any], version: str) -> str:
    """Проверка версии тикета по ВСЕМ строкам из Affects Version/s (имя, код, title...):
      "match"    — есть точное совпадение по словам ("Platform V Corax 17.392.0");
      "mismatch" — версия встречается только как часть другого номера ("17.392.0-fstec");
      "unknown"  — введённой версии в данных нет вовсе (например, пришли только id),
                   проверить нельзя.
    """
    strings = list(issue.get("affects_versions") or [])
    strings += _all_strings(issue.get("_affects_raw"))
    if any(version_matches(s, version) for s in strings):
        return "match"
    v = " ".join((version or "").casefold().split())
    if any(v in " ".join(s.casefold().split()) for s in strings):
        return "mismatch"
    return "unknown"


def matches_version(issue: Dict[str, Any], version: str) -> bool:
    """Версия из формы подходит под ЛЮБУЮ из Affects Version/s задачи."""
    if not (version or "").strip():
        return True
    return any(version_matches(av, version) for av in issue.get("affects_versions") or [])


# ---------- HTTP ----------

def _auth_and_headers(settings: Settings):
    """(auth, headers, cookies). Works ждёт Bearer + cookie api_swtr_as21=true."""
    token = settings.jira_api_token.strip()
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    headers = {
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}",
        "Origin": settings.jira_url.split("/swtr")[0],
        "X-Tql-Batch-Id": str(uuid.uuid4()),
    }
    return None, headers, settings.jira_cookies_dict


def _body_snippet(resp: httpx.Response, limit: int = 1000) -> str:
    text = resp.text or ""
    return text[:limit] + ("…" if len(text) > limit else "")


def _extract_error_detail(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        return _body_snippet(resp, 500)
    if isinstance(body, dict):
        for key in ("uiErrorMessage", "message", "error", "detail", "errorMessage"):
            if body.get(key):
                return str(body[key])
        msgs = body.get("errorMessages") or body.get("errors")
        if msgs:
            return str(msgs)
    return _body_snippet(resp, 500)


def _raise_for_status(resp: httpx.Response) -> None:
    if resp.status_code < 400:
        return
    status = resp.status_code
    api_detail = _extract_error_detail(resp)
    log_detail = (
        f"{resp.request.method} {resp.request.url} -> {status}\n"
        f"headers: {dict(resp.headers)}\n"
        f"body: {_body_snippet(resp)}"
    )
    if status == 401:
        raise JiraError("Works: ошибка аутентификации (401). Проверьте токен.", log_detail)
    if status == 403:
        raise JiraError(f"Works: доступ запрещён (403). {api_detail}".strip(), log_detail)
    if status == 400:
        raise JiraError(f"Works: некорректный TQL (400). {api_detail}".strip(), log_detail)
    if status == 404:
        raise JiraError(f"Works: эндпоинт не найден (404): {resp.request.url.path}", log_detail)
    raise JiraError(f"Works вернул {status}. {api_detail}".strip(), log_detail)


async def _tql_page(
    client: httpx.AsyncClient,
    settings: Settings,
    tql: str,
    page: int,
    size: int,
    attributes: list[str],
) -> Dict[str, Any]:
    url = settings.jira_url.rstrip("/") + settings.jira_tql_path
    auth, headers, cookies = _auth_and_headers(settings)
    payload = {
        "attributes": attributes,
        "calculatedAttributes": [],
        "query": tql,
        "page": {"size": size, "page": page},
        "timeZone": settings.jira_timezone,
    }

    logger.info(
        "TQL search: POST %s page=%s size=%s cookies=%s verify=%s",
        url, page, size, list(cookies), settings.jira_verify_ssl,
    )
    logger.debug("TQL query: %s", tql)

    started = time.perf_counter()
    try:
        resp = await client.post(
            url, json=payload, headers=headers, cookies=cookies, auth=auth
        )
    except httpx.ConnectError as exc:
        raise JiraError(
            f"Не удалось подключиться к Works ({url}): {exc}",
            f"{type(exc).__name__}: {exc!r}",
        ) from exc
    except httpx.TimeoutException as exc:
        raise JiraError(
            f"Works не ответил за {settings.jira_timeout}s ({url})",
            f"{type(exc).__name__}: {exc!r}",
        ) from exc
    except httpx.RequestError as exc:
        raise JiraError(
            f"Ошибка запроса к Works ({url}): {exc}",
            f"{type(exc).__name__}: {exc!r}",
        ) from exc

    elapsed_ms = (time.perf_counter() - started) * 1000
    logger.info(
        "TQL response: %s %s in %.0f ms, %s bytes, content-type=%s",
        resp.status_code, resp.reason_phrase, elapsed_ms,
        len(resp.content), resp.headers.get("content-type"),
    )
    logger.debug("TQL body: %s", _body_snippet(resp, 3000))

    _raise_for_status(resp)

    try:
        data = resp.json()
    except ValueError as exc:
        raise JiraError(
            "Works вернул не JSON (возможно, страница логина или прокси).",
            f"POST {url} -> {resp.status_code}\nbody: {_body_snippet(resp)}",
        ) from exc
    return data


def _search_attributes(settings: Settings, index_only: bool = False) -> list[str]:
    fields = [] if index_only else settings.attributes_list
    fields.extend((settings.jira_appsec_product_attr, settings.jira_appsec_version_attr))
    if index_only:
        fields.extend(field for field in settings.attributes_list if field.startswith("affects_version"))
    return list(dict.fromkeys(field for field in fields if field))


async def _fetch_all(client: httpx.AsyncClient, settings: Settings, tql: str,
                     size: int, *, index_only: bool = False) -> List[Dict[str, Any]]:
    """Все страницы одного TQL с дедупликацией по ключу, без ограничения количества.
    Останавливается, когда страница пустая, не принесла новых задач или собран total."""
    issues: List[Dict[str, Any]] = []
    seen: set = set()
    page = 0
    attributes = _search_attributes(settings, index_only)
    while True:
        data = await _tql_page(client, settings, tql, page, size, attributes)
        items = _extract_items(data)
        total = _find_total(data, settings)
        if page == 0:
            logger.debug("TQL response structure: %s", _describe(data))
        new = 0
        for it in items:
            unit = normalize_unit(settings, it)
            key = unit.get("key")
            if not key or key in seen:
                continue
            seen.add(key)
            if index_only:
                unit = {field: unit[field] for field in ("key", "product_codes", "product_names", "affects_versions", "_affects_raw")}
            issues.append(unit)
            new += 1
        logger.debug("TQL page %s: %s items, %s new (total=%s, collected=%s)",
                     page, len(items), new, total, len(issues))
        if new == 0 and isinstance(data, dict) and data.get("hasNext") is True:
            raise JiraError("Works не вернул новых задач на следующей странице поиска.")
        if not items or new == 0:
            break
        if isinstance(data, dict) and isinstance(data.get("hasNext"), bool):
            if not data["hasNext"]:
                break
            page += 1
            continue
        if total is not None and len(issues) >= total:
            break
        if total is None and len(items) < size:
            break
        page += 1
    return issues


def _extract_items(data: Any) -> List[Dict[str, Any]]:
    """Список задач из ответа, независимо от обёртки."""
    if isinstance(data, list):
        return [d for d in data if isinstance(d, dict)]
    if isinstance(data, dict):
        for key in ("content", "units", "items", "data", "results", "result", "rows"):
            value = data.get(key)
            if isinstance(value, list):
                return [d for d in value if isinstance(d, dict)]
            if isinstance(value, dict):
                nested = _extract_items(value)
                if nested:
                    return nested
        if "code" in data and "attributes" in data:
            return [data]
    return []


_TOTAL_KEYS = ("totalElements", "total", "totalCount", "totalItems", "total_count",
               "elementsCount", "totalRecords", "count", "hits", "numFound")


def _as_int(v: Any) -> Optional[int]:
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, str) and v.strip().isdigit():
        return int(v)
    return None


def _by_path(data: Any, path: str) -> Optional[int]:
    cur = data
    for part in path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return _as_int(cur)


def _find_total(data: Any, settings: Optional[Settings] = None, depth: int = 0) -> Optional[int]:
    """Общий счётчик: явный путь из настроек, затем известные ключи, затем любой ключ с 'total'."""
    if settings is not None and settings.jira_total_path:
        v = _by_path(data, settings.jira_total_path)
        if v is not None:
            return v
    if not isinstance(data, dict) or depth > 3:
        return None
    for key in _TOTAL_KEYS:
        v = _as_int(data.get(key))
        if v is not None:
            return v
    for key, val in data.items():
        if "total" in key.lower() and _as_int(val) is not None:
            return _as_int(val)
    for key, val in data.items():
        if isinstance(val, dict):
            v = _find_total(val, None, depth + 1)
            if v is not None:
                return v
    return None


def _extract_total(data: Any, fallback: int) -> int:
    v = _find_total(data)
    return v if v is not None else fallback


def _describe(data: Any, depth: int = 0) -> str:
    """Короткое описание структуры ответа для лога (ключи и размеры, без данных)."""
    if isinstance(data, dict):
        parts = []
        for k, v in data.items():
            if isinstance(v, list):
                parts.append(f"{k}: list[{len(v)}]")
            elif isinstance(v, dict) and depth < 1:
                parts.append(f"{k}: {{{_describe(v, depth + 1)}}}")
            elif isinstance(v, (int, float, bool, str)) or v is None:
                parts.append(f"{k}={v!r}" if not isinstance(v, str) or len(v) < 40 else f"{k}=str")
            else:
                parts.append(f"{k}: {type(v).__name__}")
        return ", ".join(parts)
    if isinstance(data, list):
        return f"list[{len(data)}]"
    return type(data).__name__


def _attr_map(item: Dict[str, Any]) -> Dict[str, Any]:
    """code -> value. Понимает формы:
    attributes: [{code, value}]                  — карточка из UI-API
    attributes: [{attribute: {code}, value}]     — плагин
    attributes: {code: value}                    — словарь

    Многозначный атрибут может прийти несколькими элементами с одним code
    (по элементу на значение) — значения объединяются в список, а не
    перезаписывают друг друга.
    """
    attrs = item.get("attributes")
    out: Dict[str, Any] = {}
    if isinstance(attrs, dict):
        return dict(attrs)
    for a in attrs or []:
        if not isinstance(a, dict):
            continue
        attribute = a.get("attribute") or a
        code = a.get("code") or attribute.get("code")
        value = a.get("value") if "value" in a else a.get("values")
        if str(attribute.get("name", "")).casefold() == "код продукта":
            out.setdefault("_product_by_name", value)
        if not code:
            continue
        if code not in out:
            out[code] = value
            continue
        prev = out[code]
        merged = list(prev) if isinstance(prev, list) else ([] if prev is None else [prev])
        merged.extend(value if isinstance(value, list) else ([] if value is None else [value]))
        out[code] = merged
    return out


def _user_name(user: Any) -> str:
    if isinstance(user, str):
        return user
    if not isinstance(user, dict):
        return "—"
    first = (user.get("firstName") or "").strip()
    last = (user.get("lastName") or "").strip()
    login = user.get("login") or user.get("externalId") or user.get("displayName") or ""
    if first and last and first != last:
        return f"{last} {first}"
    return login or first or last or "—"


def _names(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        for k in ("name", "displayName", "title", "code"):
            v = value.get(k)
            if isinstance(v, str) and v.strip():
                return [v]
        for k in ("values", "items", "value"):
            if k in value:
                return _names(value[k])
        return []
    if isinstance(value, list):
        out: List[str] = []
        for v in value:
            out.extend(_names(v))
        return out
    return [str(value)]


_ID_SPLIT = re.compile(r"[\s,;]+|(?<=\d)(?=GHSA-)|(?<=[0-9a-z]{4})(?=CVE-)")


def _split_ids(values: List[str]) -> List[str]:
    """'CVE-2026-1 GHSA-x' / 'CVE-2026-1GHSA-x' -> ['CVE-2026-1', 'GHSA-x']."""
    out: List[str] = []
    for v in values:
        for part in _ID_SPLIT.split(v or ""):
            part = part.strip()
            if part and part not in out:
                out.append(part)
    return out


def _first_name(value: Any) -> Optional[str]:
    names = _names(value)
    return names[0] if names else None


def _description_text(raw: Any) -> str:
    """ProseMirror JSON (строка или dict) -> плоский текст."""
    if not raw:
        return ""
    if isinstance(raw, str):
        try:
            doc = json.loads(raw)
        except ValueError:
            return raw
    else:
        doc = raw
    return "".join(_walk_prosemirror(doc)).strip()


def _walk_prosemirror(node: Any) -> Iterable[str]:
    if not isinstance(node, dict):
        return
    ntype = node.get("type")
    if ntype == "text":
        yield node.get("text", "")
        return
    if ntype == "hardBreak":
        yield "\n"
        return
    if ntype == "horizontalRule":
        yield "\n---\n"
        return
    parts: List[str] = []
    for child in node.get("content") or []:
        parts.extend(_walk_prosemirror(child))
    text = "".join(parts)
    yield text + ("\n" if ntype in ("paragraph", "heading", "listItem") else "")


_DONE_WORDS = ("закрыт", "решен", "решён", "выполнен", "отклон", "отмен", "resolved", "done", "closed",
               "rslvd", "cncl", "cancel", "rejected")
_ACTIVE_WORDS = ("в работе", "анализ", "провер", "тест", "review", "progress", "wip", "inprg", "analys")


def _status_kind(name: Optional[str], code: Optional[str]) -> str:
    """Грубая категория статуса для подсветки: done | active | new."""
    text = f"{name or ''} {code or ''}".lower()
    if any(w in text for w in _DONE_WORDS):
        return "done"
    if any(w in text for w in _ACTIVE_WORDS):
        return "active"
    return "new"


def _is_closed(settings: Settings, status_name: Any, status_code: Any, space_code: str) -> bool:
    """Закрыт ли тикет (закрытые показываются, но не блокируют гейт):
    1) код или имя статуса есть в JIRA_CLOSED_STATUSES;
    2) имя статуса совпадает с элементом JIRA_CLOSED_STATUS_NAMES или начинается с него
       как с отдельного слова (CLOSED, Отменен, Отклонено, "Закрыт (дубль)").
    """
    closed_codes = {x.lower() for x in settings.closed_statuses_list}
    for v in (status_code, status_name):
        if isinstance(v, str) and v.strip().lower() in closed_codes:
            return True
    name = " ".join(status_name.lower().split()) if isinstance(status_name, str) else ""
    for p in settings.closed_status_names:
        if name == p or (name.startswith(p) and not name[len(p)].isalnum()):
            return True
    return False


def normalize_unit(settings: Settings, item: Dict[str, Any]) -> Dict[str, Any]:
    """Приводит задачу Works к плоскому dict для шаблонов."""
    unit = item.get("unit") if isinstance(item.get("unit"), dict) else item
    attrs = {**_attr_map(unit), **_attr_map(item)}
    key = unit.get("code") or item.get("code")
    space = item.get("space") or unit.get("space") or {}
    suit = item.get("suit") or unit.get("suit") or {}
    if isinstance(space, str):
        space = {"code": space}
    if isinstance(suit, str):
        suit = {"name": suit}

    status = attrs.get("workflow_status")
    status_name = status.get("name") if isinstance(status, dict) else status
    status_code = status.get("code") if isinstance(status, dict) else None
    space_code = space.get("code") or space.get("name") or (key or "").split("-")[0]
    closed = _is_closed(settings, status_name, status_code, space_code)

    affects: List[str] = []
    version_fields = dict.fromkeys((settings.jira_appsec_version_attr, "affects_version_s", "affects_version_s_crpv", "affects_version"))
    raw_versions = {key: attrs[key] for key in version_fields if key and key in attrs}
    for name in _names(list(raw_versions.values())):
        if name and name not in affects:
            affects.append(name)

    product = attrs.get(settings.jira_appsec_product_attr) or attrs.get("_product_by_name")
    product_codes = []
    product_names = {}
    for value in product if isinstance(product, list) else [product]:
        code = value.get("code") if isinstance(value, dict) else value
        if isinstance(code, str) and code.strip():
            product_codes.append(code.strip())
            if isinstance(value, dict) and isinstance(value.get("name"), str) and value["name"].strip():
                product_names[code.strip()] = value["name"].strip()

    return {
        # Поля, которые использует results.html
        "key": key,
        "url": settings.jira_issue_url_template.format(key=key, space=space_code),
        "summary": unit.get("summary") or item.get("summary"),
        "status": status_name,
        "status_kind": _status_kind(status_name, status_code),
        "closed": closed,
        "type": suit.get("name") or suit.get("code"),
        "priority": _first_name(attrs.get("priority")),
        "assignee": _user_name(attrs.get("assigned_to")),
        "reporter": _user_name(attrs.get("reporter")),
        "project": space_code,
        "labels": _names(attrs.get("label")),
        "fix_versions": _names(attrs.get("fix_version_s")),
        "created": unit.get("createdAt") or item.get("createdAt"),
        "updated": unit.get("updatedAt") or item.get("updatedAt"),
        # Дополнительно из Works
        # STS: affects_version_s_crpv, APPSEC: affects_version_s
        "affects_versions": affects,
        "_affects_raw": raw_versions,
        "product_code": next(iter(product_codes), None),
        "product_codes": product_codes,
        "product_names": product_names,
        "component": _names(attrs.get("sber_component")),
        "vulnerability_ids": _split_ids(_names(attrs.get("vulnerability_identifier_sts"))),
        "package": _first_name(attrs.get("vulnerable_package_sts")),
        "package_version": _first_name(attrs.get("version_vulnerable_package")),
        "resolution": _first_name(attrs.get("Resolution_appsec")),
        "triage": _first_name(attrs.get("triage_result")),
        "cvss_initial": _first_name(attrs.get("initial_criticality_cvss")),
        "cvss_revised": _first_name(attrs.get("revised_criticality_cvss")),
        "description": _description_text(unit.get("description")),
    }


# ---------- Общий POST ----------

async def _post_json(client: httpx.AsyncClient, settings: Settings, path: str,
                     payload: Dict[str, Any], what: str) -> Any:
    """POST {jira_url}{path} с авторизацией Works; ошибки -> JiraError."""
    url = settings.jira_url.rstrip("/") + path
    auth, headers, cookies = _auth_and_headers(settings)
    logger.debug("%s: POST %s %s", what, url, json.dumps(payload, ensure_ascii=False)[:500])
    started = time.perf_counter()
    try:
        resp = await client.post(url, json=payload, headers=headers, cookies=cookies, auth=auth)
    except httpx.ConnectError as exc:
        raise JiraError(f"Не удалось подключиться к Works ({url}): {exc}", repr(exc)) from exc
    except httpx.TimeoutException as exc:
        raise JiraError(f"Works не ответил за {settings.jira_timeout}s ({url})", repr(exc)) from exc
    except httpx.RequestError as exc:
        raise JiraError(f"Ошибка запроса к Works ({url}): {exc}", repr(exc)) from exc
    logger.debug("%s: %s in %.0f ms", what, resp.status_code,
                 (time.perf_counter() - started) * 1000)
    _raise_for_status(resp)
    try:
        return resp.json()
    except ValueError as exc:
        raise JiraError("Works вернул не JSON (возможно, страница логина или прокси).",
                        f"POST {url} -> {resp.status_code}\nbody: {_body_snippet(resp)}") from exc


def _has_next(data: Any, got: int, size: int) -> bool:
    if isinstance(data, dict) and isinstance(data.get("hasNext"), bool):
        return data["hasNext"]
    return got >= size


# ---------- Шаг 1: задачи APPSEC по версии ----------

def build_appsec_tql(settings: Settings, terms: list[str]) -> str:
    scope = settings.jira_appsec_query.strip()
    attr = settings.jira_appsec_version_attr.strip()
    if not attr:
        return scope
    filters = [f'{attr} = "{_escape_tql_value(term)}"' for term in terms]
    if len(filters) == 1:
        return f"{scope} AND {filters[0]}"
    return f"({scope}) AND ({' OR '.join(filters)})"


# ---------- Шаг 2: связи задачи ----------

async def find_linked_keys(client: httpx.AsyncClient, settings: Settings, key: str) -> List[str]:
    """Ключи задач, связанных с key (без удалённых связей), только из JIRA_LINKED_SPACES."""
    spaces = settings.linked_spaces
    types = settings.link_types
    size = 100
    out: List[str] = []
    page = 0
    while True:
        payload = {"unitId": key, "type": [], "page": {"page": {"page": page, "size": size}}}
        data = await _post_json(client, settings, settings.jira_link_find_path, payload,
                                f"links {key}")
        items = _extract_items(data)
        for link in items:
            if link.get("deleted"):
                continue
            if types and str(link.get("type") or "").lower() not in types:
                continue
            src, dst = link.get("source"), link.get("destination")
            other = dst if (src or "").upper() == key.upper() else src
            if not other:
                continue
            if other.split("-")[0].upper() in spaces and other not in out:
                out.append(other)
        if not items or not _has_next(data, len(items), size) or page >= 50:
            break
        page += 1
    logger.info("Links %s -> %s", key, out)
    return out


# ---------- Шаг 3: задачи по списку ключей ----------

_MINIMAL_ATTRIBUTES = ["workflow_status", "priority", "assigned_to"]


async def find_units(client: httpx.AsyncClient, settings: Settings,
                     keys: List[str]) -> Dict[str, Dict[str, Any]]:
    """key -> нормализованная задача. Запрос пачками по 100 ключей."""
    result: Dict[str, Dict[str, Any]] = {}
    attributes = _search_attributes(settings)
    for start in range(0, len(keys), 100):
        chunk = keys[start:start + 100]
        page = 0
        while True:
            payload = {"page": {"page": page, "size": len(chunk)},
                       "attributes": attributes, "calculatedAttributes": [],
                       "filters": {"units": chunk}}
            try:
                data = await _post_json(client, settings, settings.jira_unit_find_path,
                                        payload, "units")
            except JiraError as exc:
                if attributes is _MINIMAL_ATTRIBUTES or "(400)" not in exc.message:
                    raise
                # Какой-то атрибут из JIRA_ATTRIBUTES не принят — повторяем с минимальным набором
                logger.warning("units: %s — повтор с минимальным набором атрибутов", exc.message)
                attributes = _MINIMAL_ATTRIBUTES
                continue
            items = _extract_items(data)
            for it in items:
                u = normalize_unit(settings, it)
                if u.get("key"):
                    result[u["key"]] = u
            if not items or not _has_next(data, len(items), len(chunk)) or page >= 50:
                break
            page += 1
    return result


async def load_children(client, settings, issues):
    """Читает связи каждого запроса АЗ один раз и загружает общие STS пачками."""
    linked = {}
    batch_size = max(1, settings.jira_link_concurrency)
    for start in range(0, len(issues), batch_size):
        batch = issues[start:start + batch_size]
        keys = [issue["key"] for issue in batch]
        links = await asyncio.gather(*(find_linked_keys(client, settings, key) for key in keys))
        linked.update(zip(keys, links))
    keys = list(dict.fromkeys(key for links in linked.values() for key in links))
    units = await find_units(client, settings, keys)
    missing = set(keys).difference(units)
    if missing:
        raise JiraError("Works вернул неполные данные связанных задач STS. Повторите запрос.")
    for issue in issues:
        issue["children"] = _sort_issues([dict(units[key]) for key in linked[issue["key"]]])


# ---------- Quality Gate ----------

def _sort_issues(issues: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Открытые сверху, внутри — новые сверху."""
    out = sorted(issues, key=lambda i: i.get("created") or "", reverse=True)
    return sorted(out, key=lambda i: bool(i.get("closed")))


def _szi_name(settings: Settings, appsec: Dict[str, Any], version: str) -> Optional[str]:
    """Название СЗИ, если запрос АЗ относится к СЗИ: по коду продукта, иначе по названию
    продукта в версии/теме."""
    szi = settings.szi_products
    for raw_code in appsec.get("product_codes") or [appsec.get("product_code")]:
        code = normalize_product_code(raw_code or "")
        if code in szi:
            return szi[code]
    texts = [version, appsec.get("summary") or ""] + list(appsec.get("affects_versions") or [])
    hay = [" ".join(t.lower().split()) for t in texts if t]
    for name in szi.values():
        n = " ".join(name.lower().split())
        if n and any(n in h for h in hay):
            return name
    return None


def apply_quality_gate(settings: Settings, appsec: Dict[str, Any], version: str) -> Dict[str, Any]:
    """Статус КГ запроса АЗ по связанным задачам STS (учитываются только незакрытые):
      СЗИ       — не пройден при любой открытой задаче;
      не СЗИ    — не пройден при открытой задаче с приоритетом Critical/Blocker.
    """
    children = appsec.get("children") or []
    szi_name = _szi_name(settings, appsec, version)
    blocking_prio = settings.blocking_priorities_set
    open_children = [c for c in children if not c.get("closed")]
    critical = [c for c in open_children
                if (c.get("priority") or "").strip().lower() in blocking_prio]
    crit_keys = {c["key"] for c in critical}
    for c in children:
        c["blocking"] = (not c.get("closed")) and (bool(szi_name) or c["key"] in crit_keys)

    if szi_name:
        passed = not open_children
        reason = "Открытых задач нет" if passed else f"Открытых задач: {len(open_children)}"
    else:
        passed = not critical
        reason = ("Открытых Critical/Blocker нет" if passed
                  else f"Открытых Critical/Blocker: {len(critical)}")
    return {"passed": passed, "is_szi": bool(szi_name),
            "rule": f"СЗИ · {szi_name}" if szi_name else "Не СЗИ", "reason": reason,
            "open_count": len(open_children), "critical_count": len(critical),
            "total": len(children)}


# ---------- Поиск ----------

class _AppsecSnapshot:
    """Общая выборка для поиска по реальному написанию полей в карточках APPSEC."""

    def __init__(self):
        self.lock = asyncio.Lock()
        self.rows = []
        self.expires = 0.0

    async def read(self, client, settings):
        async with self.lock:
            if time.monotonic() >= self.expires:
                self.rows = await _fetch_all(client, settings, settings.jira_appsec_query.strip(),
                                             settings.jira_page_size, index_only=True)
                self.expires = time.monotonic() + 60
            return self.rows


@lru_cache(maxsize=1)
def _snapshot_for(loop, url, token, cookies, path, scope, attributes, product_attr, version_attr):
    return _AppsecSnapshot()


async def search_quality_gate(settings: Settings, version: str) -> Dict[str, Any]:
    """Запросы на АЗ (APPSEC) по версии + их задачи STS + статус КГ.

    Возвращает {"tql", "appsec": [задача APPSEC + "children" (STS) + "qg"]}.
    """
    version = (version or "").strip()
    if not version:
        raise JiraError("Укажите затронутую версию или код продукта.")
    try:
        catalog = await product_catalog(settings).values()
        warning = None
    except CatalogError as exc:
        catalog = ()
        warning = f"{exc} Использованы поля тикетов и локальные названия продуктов."
    codes, terms = product_search_terms(catalog, settings.szi_products, version)
    accepted_codes = {normalize_product_code(term) for term in terms}
    tql = build_appsec_tql(settings, terms)
    client = httpx.AsyncClient(timeout=settings.jira_timeout, verify=settings.jira_verify_ssl)
    async with client:
        logger.info("APPSEC TQL: %s", tql)
        found = await _fetch_all(client, settings, tql, settings.jira_page_size)

        # Works сравнивает версию по вхождению ("17.392.0" находит и "...17.392.0-fstec"),
        # поэтому оставляем только точные совпадения по словам.
        appsec: List[Dict[str, Any]] = []
        for i in found:
            checks = {version_check(i, term) for term in terms}
            if "match" not in checks and ("mismatch" in checks or not settings.jira_appsec_version_attr):
                continue
            appsec.append(i)
        queries = [tql]
        if codes:
            predicates = " OR ".join(
                f'{settings.jira_appsec_product_attr} = "{_escape_tql_value(code)}"' for code in codes
            )
            product_tql = f"({settings.jira_appsec_query.strip()}) AND ({predicates})"
            queries.append(product_tql)
            seen = {issue["key"] for issue in appsec}
            for issue in await _fetch_all(client, settings, product_tql, settings.jira_page_size):
                actual = {normalize_product_code(code) for code in issue["product_codes"]}
                if issue["key"] in seen or (actual and actual.isdisjoint(accepted_codes)):
                    continue
                seen.add(issue["key"])
                appsec.append(issue)

        # В старых карточках встречаются коды, которых уже нет в справочнике Works.
        # Проверяем индекс и для числового ввода, сохраняя значимые ведущие нули.
        scope = settings.jira_appsec_query.strip()
        snapshot = _snapshot_for(asyncio.get_running_loop(), settings.jira_url, settings.jira_api_token,
                                 settings.jira_cookies, settings.jira_tql_path, scope, settings.jira_attributes,
                                 settings.jira_appsec_product_attr, settings.jira_appsec_version_attr)
        seen = {issue["key"] for issue in appsec}
        queries.append(scope)
        extra_keys = []
        for row in await snapshot.read(client, settings):
            key = row["key"]
            if not key or key in seen:
                continue
            actual = {normalize_product_code(code) for code in row["product_codes"]}
            names = {name.casefold() for name in row["product_names"].values()}
            if actual & accepted_codes or version.casefold() in names or any(
                version_check(row, term) == "match" for term in terms
            ):
                extra_keys.append(key)
        if extra_keys:
            details = await find_units(client, settings, extra_keys)
            appsec.extend(details[key] for key in extra_keys if key in details)

        await load_children(client, settings, appsec)

    for issue in appsec:
        issue["qg"] = apply_quality_gate(settings, issue, version)

    # Сначала не прошедшие КГ, затем новые сверху
    appsec = sorted(appsec, key=lambda i: i.get("created") or "", reverse=True)
    appsec = sorted(appsec, key=lambda i: i["qg"]["passed"])
    logger.info("QG %r: %s запросов АЗ, не пройдено: %s", version, len(appsec),
                sum(1 for i in appsec if not i["qg"]["passed"]))
    return {"tql": "\n".join(queries), "appsec": appsec, "warning": warning}