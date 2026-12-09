"""Сводка QG по продуктам, для которых в Works есть запросы АЗ."""
import asyncio
import time
from collections import defaultdict

import httpx

from .config import normalize_product_code
from .jira_client import _fetch_all, _version_tokens, apply_quality_gate, load_children
from .product_catalog import product_catalog


def group_assessments(issues, catalog, szi_products):
    # Один и тот же продукт в справочнике STS и в версии APPSEC может называться по-разному.
    by_code = {}
    labels = {}
    phrases = defaultdict(lambda: defaultdict(set))
    # Коды из старых карточек также участвуют, даже если их уже убрали из справочника.
    observed = {}
    for issue in issues:
        for code in issue["product_codes"]:
            observed.setdefault(code, code)
        observed.update(issue["product_names"])
    for code, label in [*szi_products.items(), *catalog, *observed.items()]:
        key = normalize_product_code(code)
        alias = normalize_product_code(label)
        product = by_code.setdefault(key, alias if alias in szi_products else key)
        name = labels.setdefault(product, szi_products.get(product) or label)
        for term in (code, label, name):
            words = tuple(_version_tokens(term))
            if words:
                phrases[words[0]][words].add(product)

    display_codes = {}
    for code, _ in [*catalog, *observed.items()]:
        product = by_code[normalize_product_code(code)]
        if product not in display_codes or normalize_product_code(code) == product:
            display_codes[product] = code

    groups = {}
    unassigned = 0
    for issue in issues:
        products = {by_code[normalize_product_code(code)] for code in issue["product_codes"]}
        if not products:
            for version in issue["affects_versions"]:
                words = _version_tokens(version)
                matches = [(len(term), ids) for i, word in enumerate(words)
                           for term, ids in phrases.get(word, {}).items()
                           if tuple(words[i:i + len(term)]) == term]
                if matches:
                    longest = max(length for length, _ in matches)
                    for length, ids in matches:
                        if length == longest and len(ids) == 1:
                            products.update(ids)
        if not products:
            unassigned += 1
        for product in products:
            group = groups.setdefault(product, {
                "id": product, "code": display_codes.get(product, product),
                "name": labels[product], "issues": [],
            })
            group["issues"].append(issue)
    return groups, unassigned


class ProductOverview:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.value = None
        self.expires = 0.0

    async def get(self, settings):
        async with self.lock:
            if time.monotonic() < self.expires:
                return self.value
            catalog = await product_catalog(settings).values()
            async with httpx.AsyncClient(timeout=settings.jira_timeout, verify=settings.jira_verify_ssl) as client:
                issues = await _fetch_all(client, settings, settings.jira_appsec_query.strip(), settings.jira_page_size)
                groups, unassigned = group_assessments(issues, catalog, settings.szi_products)
                included = {issue["key"]: issue for group in groups.values() for issue in group["issues"]}
                await load_children(client, settings, list(included.values()))

            for group in groups.values():
                results = []
                for issue in group["issues"]:
                    row = dict(issue, children=[dict(child) for child in issue["children"]])
                    row["qg"] = apply_quality_gate(settings, row, group["name"])
                    results.append(row)
                results.sort(key=lambda i: i.get("created") or "", reverse=True)
                results.sort(key=lambda i: i["qg"]["passed"])
                group["issues"] = results
                group["passed"] = sum(row["qg"]["passed"] for row in results)
                group["total"] = len(results)
            self.value = {"groups": groups, "unassigned": unassigned}
            self.expires = time.monotonic() + settings.search_cache_ttl
            return self.value
