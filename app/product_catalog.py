"""Справочник продуктов из схемы bug_appsec в Works."""
import asyncio
import time
from functools import lru_cache

import httpx

from .config import Settings, normalize_product_code


class CatalogError(Exception):
    pass


@lru_cache(maxsize=1)
def _catalog_for(url, attribute, token, cookies, verify, timeout):
    return ProductCatalog(url, attribute, token, cookies, verify, timeout)


def product_catalog(settings: Settings):
    return _catalog_for(
        settings.jira_url.rstrip("/") + settings.jira_product_codes_path,
        settings.jira_product_codes_attribute, settings.jira_api_token,
        settings.jira_cookies, settings.jira_verify_ssl, settings.jira_timeout,
    )


class ProductCatalog:
    def __init__(self, url, attribute, token, cookies, verify, timeout):
        self.url = url
        self.attribute = attribute
        self.verify = verify
        self.timeout = timeout
        token = token.strip()
        if token.lower().startswith("bearer "):
            token = token[7:].strip()
        origin = httpx.URL(url).copy_with(path="/", query=None)
        self.headers = {"Authorization": f"Bearer {token}", "Origin": str(origin).rstrip("/"),
                        "Accept": "application/json"}
        if cookies.strip():
            self.headers["Cookie"] = cookies
        self._values = ()
        self._expires = 0.0
        self._lock = asyncio.Lock()

    async def values(self):
        async with self._lock:
            if time.monotonic() < self._expires:
                return self._values
            try:
                async with httpx.AsyncClient(timeout=self.timeout, verify=self.verify) as client:
                    response = await client.get(self.url, params={"validatorEnabled": "true"},
                                                headers=self.headers)
                    response.raise_for_status()
                    payload = response.json()
            except (httpx.HTTPError, ValueError) as exc:
                raise CatalogError("Не удалось загрузить справочник продуктов Works.") from exc

            attrs = payload.get("attributes") if isinstance(payload, dict) else None
            values = None
            if isinstance(attrs, list):
                for attr in attrs:
                    if isinstance(attr, dict) and attr.get("code") == self.attribute:
                        values = attr.get("directoryValues")
                        break
            if not isinstance(values, list) or any(
                not isinstance(item, dict) or any(
                    not isinstance(item.get(k), str) or not item[k].strip() for k in ("code", "name")
                ) for item in values
            ):
                raise CatalogError("Works вернул некорректный справочник продуктов.")
            self._values = tuple(dict.fromkeys((v["code"], v["name"]) for v in values))
            self._expires = time.monotonic() + 60
            return self._values


def product_search_terms(catalog, products, query):
    """Связывает ввод с кодами Works и названиями из Affects Version/s."""
    needle = normalize_product_code(query)
    aliases = {needle}
    for code, name in products.items():
        if needle in (code, normalize_product_code(name)):
            aliases.update((code, normalize_product_code(name)))

    codes = []
    terms = []
    matched = set()
    for code, name in catalog:
        identifiers = {normalize_product_code(code), normalize_product_code(name)}
        if aliases & identifiers:
            codes.append(code)
            terms.extend((code, name))
            matched.update(identifiers)

    for code, name in products.items():
        if (aliases | matched).intersection((code, normalize_product_code(name))):
            terms.extend((code, name))

    if not any(term.casefold() == query.casefold() for term in terms):
        terms.append(query.casefold())
    return list(dict.fromkeys(codes)), list(dict.fromkeys(terms))
