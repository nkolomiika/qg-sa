from html import unescape
import json
import re
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from app import main
from app.config import Settings
from app.jira_client import normalize_unit
from app.product_overview import ProductOverview
from app.product_catalog import _catalog_for, product_catalog


class SearchTests(unittest.TestCase):
    def setUp(self):
        self.settings = Settings(_env_file=None, jira_url="https://tracker.test/swtr",
                                 jira_api_token="test-token")
        self.catalog = [{"code": f"code-{n}", "name": f"Продукт {n}"} for n in range(110)]
        self.catalog += [{"code": "285902", "name": "OST"}, {"code": "_am", "name": "#AM"}]
        self.catalog_requests = 0
        self.catalog_status = 200
        self.queries = []
        self.links = []
        self.details = {}
        self.products_by_query = {}
        self.versions_by_query = {}
        self.index_pages = []
        transport = httpx.MockTransport(self.works)
        client = httpx.AsyncClient
        self.enterContext(patch("httpx.AsyncClient", side_effect=lambda **kw: client(transport=transport, **kw)))
        self.enterContext(patch.object(main, "settings", self.settings))
        self.enterContext(patch.object(main, "product_overview", ProductOverview()))
        self.user = self.enterContext(patch.object(main, "get_current_user", return_value={"name": "Test"}))
        self.client = self.enterContext(TestClient(main.app))
        _catalog_for.cache_clear()
        main._cache.clear()

    def works(self, request):
        path = request.url.path.removeprefix("/swtr")
        self.assertEqual(request.headers["Authorization"], "Bearer test-token")
        self.assertEqual(request.headers["Origin"], "https://tracker.test")
        self.assertIn("api_swtr_as21=true", request.headers["Cookie"])
        if path == "/rest/api/suit/v1/bug_appsec":
            self.assertEqual(request.method, "GET")
            self.assertEqual(dict(request.url.params), {"validatorEnabled": "true"})
            self.catalog_requests += 1
            return httpx.Response(self.catalog_status, json={"attributes": [
                {"code": "unrelated", "directoryValues": [{"code": "bad", "name": "OST"}]},
                {"code": "product_code_list_sts", "directoryValues": self.catalog}]})
        body = json.loads(request.content)
        if path == "/rest/api/unit/v3/find/tql":
            query = body["query"]
            self.queries.append(query)
            if query == self.settings.jira_appsec_query and self.index_pages:
                page = body["page"]["page"]
                self.assertIn("affects_version_s", body["attributes"])
                self.assertNotIn("assigned_to", body["attributes"])
                return httpx.Response(200, json={"content": self.index_pages[page],
                                                 "hasNext": page + 1 < len(self.index_pages)})
            rows = self.products_by_query if 'product_code_list_sts = ' in query else self.versions_by_query
            return httpx.Response(200, json={"content": rows.get(query, [])})
        if path == "/rest/api/unit/v1/link/find":
            self.links.append(body["unitId"])
            links = [{"source": "APPSEC-7", "destination": "STS-1"}] if body["unitId"] == "APPSEC-7" else []
            return httpx.Response(200, json={"content": links})
        if path == "/rest/api/unit/v3/find":
            units = {"STS-1": {"code": "STS-1", "attributes": {"priority": "Critical"}}, **self.details}
            return httpx.Response(200, json={"hasNext": False, "content": [
                units[key] for key in body["filters"]["units"]]})
        self.fail(f"Unexpected request {path}")

    def test_suggestions_full_catalog_refresh_and_auth(self):
        url = "/product-codes?q=OsT"
        self.assertEqual(self.client.get(url).json(), [{"code": "285902", "name": "OST"}])
        self.assertEqual(self.client.get("/product-codes?q=_AM").json(), [{"code": "_am", "name": "#AM"}])
        self.assertEqual(self.catalog_requests, 1)
        self.catalog.append({"code": "new", "name": "OST 2"})
        product_catalog(self.settings)._expires = 0
        self.assertEqual(len(self.client.get(url).json()), 2)
        self.user.return_value = None
        self.assertEqual(self.client.get(url).status_code, 401)
        self.assertEqual(self.catalog_requests, 2)

    def test_product_and_version_paths_merge_before_quality_gate(self):
        base = self.settings.jira_appsec_query
        row = {"unit": {"code": "APPSEC-7", "summary": "Проверка"},
               "attributes": [{"attribute": {"code": "product_code_list_sts"},
                               "value": {"name": "OST", "code": "285902"}}]}
        self.assertEqual(normalize_unit(self.settings, row)["product_code"], "285902")
        for text in ("ost", "285902"):
            v_query = f'({base}) AND (affects_version_s = "285902" OR affects_version_s = "OST")'
            p_query = f'({base}) AND (product_code_list_sts = "285902")'
            self.versions_by_query[v_query] = [{"code": "APPSEC-8", "attributes": {"affects_version_s": text}},
                                               {"code": "APPSEC-9", "attributes": {"affects_version_s": text+"-beta"}}]
            self.products_by_query[p_query] = [row, {"code": "APPSEC-8"}]
            self.queries.clear()
            self.links.clear()
            response = self.client.post("/search", data={"version": text})
            self.assertEqual(response.status_code, 200)
            self.assertIn("APPSEC-7", response.text)
            self.assertIn("STS-1", response.text)
            self.assertIn("Не пройден", response.text)
            self.assertEqual(self.queries[:2], [v_query, p_query])
            self.assertCountEqual(self.links, ["APPSEC-7", "APPSEC-8"])
        self.assertEqual(self.catalog_requests, 1)

    def test_ticket_rows_show_their_own_codes_and_versions(self):
        self.versions_by_query[self.settings.jira_appsec_query] = [
            {"code": "APPSEC-7", "attributes": {"product_code_list_sts": [
                {"code": "_kfk"}, "000145", "_kfk"], "affects_version_s": ["Corax 1.0"]}}]
        self.details["STS-1"] = {"code": "STS-1", "attributes": {"product_code_list_sts": "Child-42"}}
        page = self.client.get("/search", params={"version": "Platform V Corax", "product": "KFK"})
        page.raise_for_status()
        parent = re.search(r'<tr data-row data-key="APPSEC-7">(.*?)</tr>', page.text, re.S)[1]
        child = re.search(r'<tr class="sts-child[^"]*" data-parent="APPSEC-7" hidden>(.*?)</tr>', page.text, re.S)[1]
        self.assertIn("Corax 1.0", parent)
        self.assertNotIn("Код продукта", parent + child)
        self.assertEqual(parent.count(">_kfk</span>"), 1)
        self.assertIn(">000145</span>", parent)
        self.assertIn(">Child-42</span>", child)
        self.assertNotIn(">_kfk</span>", child)

    def test_kfk_alias_native_id_case_and_versions_without_product(self):
        base = self.settings.jira_appsec_query
        self.catalog.append({"code": "_kfk", "name": "#KFK"})
        self.products_by_query[f'({base}) AND (product_code_list_sts = "_kfk")'] = [
            {"code": "APPSEC-10", "attributes": {"product_code_list_sts": {"code": "KfK"}}}]
        self.details = {
            "APPSEC-11": {"code": "APPSEC-11", "attributes": {"affects_version_s": "pLATform V cORAx 17.392.0"}},
            "APPSEC-12": {"code": "APPSEC-12", "attributes": {"affects_version_s": "Platform V IAM SE 3.0"}},
            "APPSEC-13": {"code": "APPSEC-13", "attributes": {"affects_version_s": "Platform V CoraxX 1.0"}},
        }
        self.versions_by_query[base] = list(self.details.values())
        for text in ("kfk", "KFK", "KfK"):
            with self.subTest(text=text):
                self.links.clear()
                response = self.client.post("/search", data={"version": text})
                response.raise_for_status()
                self.assertCountEqual(self.links, ["APPSEC-10", "APPSEC-11"])
        self.assertEqual(self.queries.count(base), 1)
        self.assertTrue(any('affects_version_s = "Platform V Corax"' in query for query in self.queries))
        self.links.clear()
        self.client.post("/search", data={"version": "iAm"}).raise_for_status()
        self.assertEqual(self.links, ["APPSEC-12"])

    def test_kfk_on_second_page_with_catalog_unavailable(self):
        self.catalog_status = 503
        row = {"code": "APPSEC-20", "attributes": {"product_code_list_sts": [
            {"code": "other"}, {"code": "_kFk"}]}}
        self.details["APPSEC-20"] = row
        self.index_pages = [[{"code": "APPSEC-19", "attributes": {"affects_version_s": "KFK2"}}], [row]]
        self.client.post("/search", data={"version": "KfK"}).raise_for_status()
        self.assertEqual(self.links, ["APPSEC-20"])
        self.assertEqual(self.queries.count(self.settings.jira_appsec_query), 2)

    def test_free_text_release_case_and_cache(self):
        base = self.settings.jira_appsec_query
        row = {"code": "APPSEC-14", "attributes": {"affects_version_s": "OddCase release 1.2"}}
        self.details["APPSEC-14"] = row
        self.versions_by_query[base] = [row, {"code": "APPSEC-15", "attributes": {
            "affects_version_s": "OddCase release 1.2-beta"}}]
        for text in ("ODDCASE RELEASE 1.2", "oddcase Release 1.2"):
            self.links.clear()
            self.client.post("/search", data={"version": text}).raise_for_status()
            self.assertEqual(self.links, ["APPSEC-14"])
        count = len(self.queries)
        self.client.get("/search", params={"version": "OddCase release 1.2"}).raise_for_status()
        self.assertEqual(len(self.queries), count)

    def test_empty_search_shows_message_without_counters(self):
        response = self.client.post("/search", data={"version": "Unknown"})
        response.raise_for_status()
        self.assertIn("не найдено", response.text)
        self.assertNotIn("tasks-pagination", response.text)
        self.assertNotIn("pill-count", response.text)

    def test_version_search_and_catalog_retry(self):
        self.catalog_status = 503
        response = self.client.get("/search", params={"version": "1.2.3"})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("1.2.3", main._cache)
        self.catalog_status = 200
        self.client.get("/search", params={"version": "1.2.3"}).raise_for_status()
        self.assertEqual(self.catalog_requests, 2)
        scope = self.settings.jira_appsec_query
        self.assertEqual(self.queries.count(scope), 1)
        self.assertEqual(self.queries.count(f'{scope} AND affects_version_s = "1.2.3"'), 2)

    def test_overview_counts_and_click_through(self):
        self.catalog += [{"code": "other", "name": "Платформа & API"}]
        self.versions_by_query[self.settings.jira_appsec_query] = [
            {"code": "APPSEC-7", "attributes": {"product_code_list_sts": ["_KFK", "kfk", "other"]}},
            {"code": "APPSEC-8", "attributes": {"affects_version_s": ["Platform V Corax 1.0", "Platform V Corax 2.0"]}},
            {"code": "APPSEC-9", "attributes": {"product_code_list_sts": "285902"}},
            {"code": "APPSEC-10"}, {"code": "APPSEC-7"},
        ]
        self.assertIn("data-load-overview", self.client.get("/").text)
        self.assertEqual(self.links, [])
        response = self.client.get("/?products=1")
        response.raise_for_status()
        groups = response.context["groups"]
        self.assertEqual([(g["name"], g["passed"], g["total"]) for g in groups],
                         [("OST", 1, 1), ("Platform V Corax", 1, 2), ("Платформа & API", 0, 1)])
        self.assertEqual(response.context["unassigned"], 1)
        self.assertIn("1 из 2", response.text)
        self.assertIn("Не пройден", response.text)
        self.assertCountEqual(self.links, ["APPSEC-7", "APPSEC-8", "APPSEC-9"])
        for group in groups:
            url = re.search(r'href="([^"]*product=' + group["id"] + r')">', response.text)[1]
            page = self.client.get(unescape(url))
            self.assertEqual(page.context["version"], group["name"])
            self.assertEqual(page.context["total"], group["total"])
            self.assertEqual(sum(i["qg"]["passed"] for i in page.context["issues"]), group["passed"])
            self.assertIsNone(page.context["pager"]["next_url"])
        self.assertEqual(len(self.links), 3)

    def test_overview_empty_error_retry_and_authorization(self):
        self.catalog_status = 503
        self.assertIn("Не удалось загрузить", self.client.get("/?products=1").text)
        self.catalog_status = 200
        self.assertIn("Запросов на АЗ пока нет", self.client.get("/?products=1").text)
        self.user.return_value = None
        self.assertNotIn("Последние тикеты QG SA", self.client.get("/?products=1").text)
        self.assertEqual(self.catalog_requests, 2)

    def test_uncatalogued_product_code_and_card_name_through_form(self):
        # Частичный справочник: код и название хранятся только в карточке.
        row = {"code": "APPSEC-71", "attributes": {"product_code_list_sts": {
            "code": "000145", "name": "Платформа Ёж"}}}
        other = {"code": "APPSEC-72", "attributes": {"product_code_list_sts": {
            "code": "0001450", "name": "Платформа Ёжик"}, "affects_version_s": "Версия 4.0"}}
        self.details = {r["code"]: r for r in (row, other)}
        self.index_pages = [[row, other]]
        for query in ("000145", "ПЛАТФОРМА ЁЖ", "платформа ёж", "ПлАтФоРмА Ёж", "145", "("):
            with self.subTest(query=query):
                page = self.client.post("/search", data={"version": query})
                page.raise_for_status()
                expected = [] if query in ("145", "(") else ["APPSEC-71"]
                self.assertEqual([i["key"] for i in page.context["issues"]], expected)

    def test_native_mixed_case_code_and_numeric_alias_return_same_ticket(self):
        base = self.settings.jira_appsec_query
        self.catalog.append({"code": "_AbC7", "name": "73018"})
        query = f'({base}) AND (product_code_list_sts = "_AbC7")'
        self.products_by_query[query] = [
            {"code": "APPSEC-81", "attributes": {"product_code_list_sts": "_aBc7"}},
            {"code": "APPSEC-82", "attributes": {"product_code_list_sts": "_AbC70"}}]
        for term in ("_abc7", "_ABC7", "_AbC7", "abc7", "73018"):
            with self.subTest(term=term):
                self.queries.clear()
                page = self.client.post("/search", data={"version": term})
                page.raise_for_status()
                self.assertIn(query, self.queries)
                self.assertEqual([i["key"] for i in page.context["issues"]], ["APPSEC-81"])

    def test_overview_search_accepts_case_variants_of_product_id(self):
        self.versions_by_query[self.settings.jira_appsec_query] = [
            {"code": "APPSEC-70", "attributes": {"product_code_list_sts": "_kfk"}}]
        for product in ("KFK", "kfk", "KfK"):
            with self.subTest(product=product):
                page = self.client.get("/search", params={"version": "Platform V Corax", "product": product})
                self.assertEqual([i["key"] for i in page.context["issues"]], ["APPSEC-70"])

    def test_table_pagination_preserves_product_and_final_partial_batch(self):
        scope = self.settings.jira_appsec_query
        self.versions_by_query[scope] = [
            {"code": f"APPSEC-{100+i}", "attributes": {"product_code_list_sts": "KFK"}}
            for i in range(23)
        ] + [
            {"code": f"APPSEC-{200+i}", "attributes": {"product_code_list_sts": f"code-{i}"}}
            for i in range(20)
        ]
        first = self.client.get("/?products=1")
        self.assertEqual(len(first.context["groups"]), 20)
        self.assertIn("Показать ещё 1</a>", first.text)
        more_url = first.context["pager"]["next_url"]
        extra = self.client.get(more_url, headers={"X-QG-Append": "1"})
        self.assertEqual(len(extra.context["groups"]), 1)
        self.assertNotIn(extra.context["groups"][0]["id"], [g["id"] for g in first.context["groups"]])
        self.assertNotIn("data-load-more", extra.text)
        self.assertIn("Показано 21 из 21", extra.text)
        self.assertEqual(len(self.client.get(more_url).context["groups"]), 21)

        response = self.client.get("/search?version=Platform+V+Corax&product=KFK")
        self.assertEqual(len(response.context["issues"]), 20)
        pager = response.context["pager"]
        self.assertEqual((pager["shown"], pager["total"], pager["more"]), (20, 23, 3))
        extra = self.client.get(pager["next_url"], headers={"X-QG-Append": "1"})
        self.assertEqual(len(extra.context["issues"]), 3)
        self.assertIsNone(extra.context["pager"]["next_url"])
        full = self.client.get(pager["next_url"])
        self.assertEqual(len(full.context["issues"]), 23)

    def test_invalid_catalog_retries(self):
        self.catalog.append({"name": "invalid"})
        self.assertEqual(self.client.get("/product-codes").status_code, 502)
        self.catalog.pop()
        self.assertEqual(self.client.get("/product-codes").status_code, 200)
        self.assertEqual(self.catalog_requests, 2)
