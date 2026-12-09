"""Локальный QG SA с синтетическими ответами Works. Запуск: .venv/bin/python run_demo.py"""
import json
import os
import re
from datetime import date, timedelta

import uvicorn
from fastapi import FastAPI, HTTPException

DEMO_URL = "http://127.0.0.1:8000"
PRODUCTS = [
    ("_kfk", "Platform V Corax"), ("IAM", "Platform V IAM SE"), ("285902", "OST"),
    ("_am", "Platform V Synapse App Mesh"), ("AUD", "Platform V Audit SE"),
    ("PSQ", "Platform V Pangolin DB"), ("K8S", "Platform V DropApp"),
    ("ATLAS", "Atlas"), ("BILL", "Billing"), ("CLOUD", "Cloud Console"),
    ("DATA", "Data Hub"), ("EVENT", "Event Bus"), ("FLOW", "Flow"),
    ("GATE", "Gateway"), ("HELP", "Help Desk"), ("IDM", "Platform V IDM"),
    ("JOB", "Job Runner"), ("KEY", "Key Store"), ("LOG", "Log Viewer"),
    ("METR", "Metrics"), ("NOTE", "Notes"), ("OPS", "Ops Portal"),
    ("PAY", "Payments"), ("QUEUE", "Queue Manager"), ("REG", "Registry"),
    ("SYNC", "Sync Service"), ("TRACE", "Trace Explorer"),
]


def demo_works():
    api = FastAPI(docs_url=None, redoc_url=None)
    units, assessments, links = {}, [], {}
    for product_index, (code, name) in enumerate(PRODUCTS):
        count = 43 if code == "_kfk" else 1 + product_index % 5
        for release in range(count):
            number = len(assessments) + 1
            key = f"APPSEC-{1000 + number}"
            version = f"{name} {17 if code == '_kfk' else 3}.{release + 1}.0"
            created = (date(2026, 11, 30) - timedelta(days=release)).isoformat() + "T10:00:00Z"
            attributes = {
                "workflow_status": {"name": "В работе" if release % 3 else "Закрыта"},
                "affects_version_s": [version], "priority": "Medium",
                "assigned_to": {"displayName": ["А. Орлова", "И. Волков", "М. Ким"][number % 3]},
            }
            if code != "_kfk" or release % 4:
                attributes["product_code_list_sts"] = {"code": code, "name": name}
            issue = {"code": key, "summary": f"Анализ защищённости · {version}",
                     "createdAt": created, "attributes": attributes}
            assessments.append(issue)
            units[key] = issue
            links[key] = []
            if number % 4:
                child = f"STS-{2000 + number}"
                links[key].append({"source": key, "destination": child, "type": "plain_connection"})
                units[child] = {"code": child, "summary": f"Проверка настройки доступа · {name}",
                                "createdAt": created, "attributes": {
                                    "priority": "Critical" if number % 3 else "Medium",
                                    "workflow_status": {"name": "Закрыт" if number % 2 else "В работе"},
                                    "assigned_to": attributes["assigned_to"]}}

    @api.get("/rest/api/suit/v1/bug_appsec")
    async def catalog():
        return {"attributes": [{"code": "product_code_list_sts", "directoryValues": [
            {"code": code, "name": name} for code, name in PRODUCTS]}]}

    @api.post("/rest/api/unit/v3/find/tql")
    async def query(body: dict):
        filters = re.findall(r'(affects_version_s|product_code_list_sts) = ("(?:[^"\\]|\\.)*")', body["query"])
        matches = assessments
        if filters:
            filters = [(field, json.loads(value).casefold()) for field, value in filters]
            def match(issue):
                attrs = issue["attributes"]
                for field, value in filters:
                    if field == "affects_version_s" and any(value in v.casefold() for v in attrs[field]):
                        return True
                    if field == "product_code_list_sts" and attrs.get(field, {}).get("code", "").casefold() == value:
                        return True
                return False
            matches = [issue for issue in assessments if match(issue)]
        size = body["page"]["size"]
        start = body["page"]["page"] * size
        return {"content": matches[start:start + size], "total": len(matches), "hasNext": start + size < len(matches)}

    @api.post("/rest/api/unit/v1/link/find")
    async def linked(body: dict):
        return {"content": links.get(body["unitId"], []), "hasNext": False}

    @api.post("/rest/api/unit/v3/find")
    async def details(body: dict):
        return {"content": [units[key] for key in body["filters"]["units"] if key in units], "hasNext": False}

    @api.get("/units/{key}")
    async def unit(key: str):
        if key not in units:
            raise HTTPException(404)
        return units[key]

    return api


if __name__ == "__main__":
    os.environ.update(MODE="TEST", APP_BASE_URL=DEMO_URL, APP_BASE_PATH="", APP_NAME="QG SA · Демо",
                      JIRA_URL=DEMO_URL + "/_demo/works", JIRA_API_TOKEN="local-demo",
                      JIRA_COOKIES="", JIRA_ISSUE_URL_TEMPLATE=DEMO_URL + "/_demo/works/units/{key}")
    from app.main import app
    app.mount("/_demo/works", demo_works())
    uvicorn.run(app, host="127.0.0.1", port=8000, access_log=False)
