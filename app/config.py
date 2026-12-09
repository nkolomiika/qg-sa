import re
from functools import lru_cache
from typing import Dict, List, Union

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def normalize_product_code(code: str) -> str:
    """'_fh' / '#FH' / 'fh' -> 'FH'. Регистр и префиксы _ # не важны."""
    return (code or "").strip().lstrip("_#").upper()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    # App
    # TEST -> авторизация Keycloak отключена (для локального тестирования),
    # PROD -> обязательный вход через Keycloak.
    mode: str = "PROD"
    app_secret_key: str = "dev-insecure-secret-change-me"
    account_db: str = "data/accounts.sqlite3"
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    app_base_url: str = "http://localhost:8000"
    # Префикс, под которым приложение опубликовано за прокси, например "/qg-sa".
    # Пусто — берётся путь из APP_BASE_URL (https://host/qg-sa -> "/qg-sa").
    app_base_path: str = ""
    # Брендинг (отображается в шапке, сайдбаре, футере и на странице входа)
    app_name: str = "Distributive Tickets"
    app_footer: str = "QG SA"
    # DEBUG | INFO | WARNING | ERROR. При DEBUG логируются TQL и тела ответов.
    log_level: str = "INFO"

    # Keycloak
    keycloak_server_url: str = "http://localhost:8080"
    keycloak_realm: str = "master"
    keycloak_client_id: str = "qg-sa"
    keycloak_client_secret: str = ""

    # Works / sbertrack. Префикс jira_ оставлен для совместимости с остальным кодом.
    jira_url: str = "https://portal.works.prod.sbt/swtr"
    jira_api_token: str = ""  # Bearer-токен Works
    # Cookie, которые Works требует на каждом API-запросе: "k1=v1; k2=v2"
    jira_cookies: str = "api_swtr_as21=true"
    # true — системный бандл (SSL_CERT_FILE); false — не проверять (только TEST);
    # путь — PEM-файл с CA.
    jira_verify_ssl: Union[bool, str] = True
    jira_timeout: float = 30.0

    # TQL-поиск: POST {jira_url}{jira_tql_path}
    jira_tql_path: str = "/rest/api/unit/v3/find/tql"
    jira_timezone: str = "Europe/Moscow"
    jira_page_size: int = 100

    # Атрибуты, которые просим вернуть вместе с задачей
    jira_attributes: str = (
        "workflow_status,priority,assigned_to,reporter,label,fix_version_s,"
        "affects_version_s_crpv,affects_version_s,sber_component,product_code_list_sts,"
        "vulnerability_identifier_sts,vulnerable_package_sts,"
        "version_vulnerable_package,Resolution_appsec,triage_result,"
        "initial_criticality_cvss,revised_criticality_cvss"
    )

    # Ссылка на задачу в UI
    # Плейсхолдеры: {key} — код задачи, {space} — код спейса (STS, APPSEC)
    jira_issue_url_template: str = (
        "https://portal.works.prod.sbt/swtr/units/all/unit/{key}?space={space}&tenant=default"
    )

    # Явный путь к общему счётчику в ответе TQL (через точку), например "page.totalElements".
    # Пусто — искать автоматически по ключам с "total".
    jira_total_path: str = ""

    # Коды закрытых статусов (workflow_status), которые НЕ считаются открытыми тикетами.
    # Берутся из URL Works после фильтра по статусу (значение из workflow_status = "...").
    jira_closed_statuses: str = "RSLVD_CSFoarAUZriILD"  # RESOLVED; допишите CLOSED, SENT BY MISTAKE и т.п.

    # Закрытые статусы по ИМЕНИ (без учёта регистра). Статус закрыт, если имя совпадает
    # с элементом списка целиком или начинается с него как с отдельного слова
    # ("закрыт" -> "Закрыт", "Закрыт (дубль)", но не "Закрытие"). Такие тикеты
    # показываются, но не блокируют гейт.
    jira_closed_status_names: str = (
        "closed,resolved,done,cancelled,canceled,rejected,declined,sent by mistake,won't fix,"
        "закрыт,закрыта,закрыто,решен,решён,решена,решено,выполнен,выполнена,выполнено,"
        "отменен,отменён,отменена,отменено,отклонен,отклонён,отклонена,отклонено,"
        "отправлен по ошибке,создан по ошибке,ошибочно создан"
    )

    # Приоритеты, блокирующие не-СЗИ продукты (по имени, без учёта регистра)
    jira_blocking_priorities: str = "Critical,Blocker"

    # СЗИ — для них не допускается ни одного открытого тикета.
    # Формат: коды через запятую/точку с запятой/перенос строки, опционально "код:название".
    # Регистр и префиксы _ # не важны: kfk, KFK, _kfk — одно и то же.
    jira_szi_products: str = """
        KFK:Platform V Corax
        PSQ:Platform V Pangolin DB
        SLO:Platform V SberLinux OS Server
        K8S:Platform V DropApp
        IAM:Platform V IAM SE
        #AM:Platform V Synapse App Mesh
        SNX:Platform V SynGX
        FEX:Platform V Synapse File Exchange
        AUD:Platform V Audit SE
        IDM:Platform V IDM
        SWA:Platform V SOWA
        SPJ:Platform V Works::Projects
    """

    # Кэш результатов поиска, секунд
    search_cache_ttl: int = 300

    # ---------- Поиск Quality Gate ----------
    # Шаг 1. Запросы на АЗ в APPSEC. К запросу добавляется
    #   AND <JIRA_APPSEC_VERSION_ATTR> = "<введённая версия>"
    # Works сравнивает версию по вхождению, точное совпадение проверяется на нашей стороне.
    jira_appsec_query: str = 'space = "APPSEC" AND suit = "security_assessment_appsec"'
    jira_appsec_version_attr: str = "affects_version_s"

    jira_product_codes_path: str = "/rest/api/suit/v1/bug_appsec"
    jira_product_codes_attribute: str = "product_code_list_sts"
    jira_appsec_product_attr: str = "product_code_list_sts"

    # Шаг 2. Связи каждой задачи APPSEC; берём только задачи из этих пространств.
    jira_link_find_path: str = "/rest/api/unit/v1/link/find"
    jira_linked_spaces: str = "STS"
    # Типы связей (decomposition, plain_connection, ...). Пусто — любые.
    jira_link_types: str = ""
    # Сколько запросов связей выполнять одновременно
    jira_link_concurrency: int = 8

    # Шаг 3. Задачи STS по списку ключей
    jira_unit_find_path: str = "/rest/api/unit/v3/find"

    @field_validator("jira_verify_ssl", mode="before")
    @classmethod
    def _parse_verify_ssl(cls, v):
        """'true'/'false' -> bool, иначе путь к PEM-файлу с CA."""
        if isinstance(v, bool):
            return v
        if isinstance(v, str):
            s = v.strip().lower()
            if s in ("1", "true", "yes", "on", ""):
                return True
            if s in ("0", "false", "no", "off"):
                return False
        return v

    @property
    def base_path(self) -> str:
        """Префикс для всех ссылок: "" или "/qg-sa" (без слэша в конце)."""
        from urllib.parse import urlparse
        raw = self.app_base_path.strip() or urlparse(self.app_base_url).path
        raw = raw.strip().strip("/")
        return f"/{raw}" if raw else ""

    @property
    def is_test_mode(self) -> bool:
        return self.mode.strip().upper() == "TEST"

    @property
    def closed_statuses_list(self) -> List[str]:
        return [x.strip() for x in self.jira_closed_statuses.split(",") if x.strip()]

    @property
    def closed_status_names(self) -> List[str]:
        return [x.strip().lower() for x in self.jira_closed_status_names.split(",") if x.strip()]

    @property
    def blocking_priorities_set(self) -> set:
        return {x.strip().lower() for x in self.jira_blocking_priorities.split(",") if x.strip()}

    @staticmethod
    def _parse_products(raw: str) -> Dict[str, str]:
        out: Dict[str, str] = {}
        for item in re.split(r"[,;\n]+", raw or ""):
            item = item.strip()
            if not item:
                continue
            code, _, name = item.partition(":")
            key = normalize_product_code(code)
            if key:
                out[key] = name.strip() or code.strip()
        return out

    @property
    def szi_products(self) -> Dict[str, str]:
        """Нормализованный код -> название (или сам код, если название не задано)."""
        return self._parse_products(self.jira_szi_products)

    @property
    def linked_spaces(self) -> set:
        return {x.strip().upper() for x in re.split(r"[,;\s]+", self.jira_linked_spaces) if x.strip()}

    @property
    def link_types(self) -> set:
        return {x.strip().lower() for x in re.split(r"[,;\s]+", self.jira_link_types) if x.strip()}

    @property
    def attributes_list(self) -> List[str]:
        return [a.strip() for a in self.jira_attributes.split(",") if a.strip()]

    @property
    def jira_cookies_dict(self) -> Dict[str, str]:
        out: Dict[str, str] = {}
        for part in self.jira_cookies.split(";"):
            if "=" in part:
                k, v = part.split("=", 1)
                if k.strip():
                    out[k.strip()] = v.strip()
        return out

    @property
    def oidc_metadata_url(self) -> str:
        base = self.keycloak_server_url.rstrip("/")
        return f"{base}/realms/{self.keycloak_realm}/.well-known/openid-configuration"


@lru_cache
def get_settings() -> Settings:
    return Settings()