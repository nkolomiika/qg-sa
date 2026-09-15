from functools import lru_cache
from typing import List

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    # App
    # TEST -> авторизация Keycloak отключена (для локального тестирования Jira),
    # PROD -> обязательный вход через Keycloak.
    mode: str = "PROD"
    app_secret_key: str = "dev-insecure-secret-change-me"
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    app_base_url: str = "http://localhost:8000"

    # Keycloak
    keycloak_server_url: str = "http://localhost:8080"
    keycloak_realm: str = "master"
    keycloak_client_id: str = "qg-sa"
    keycloak_client_secret: str = ""

    # Jira
    jira_url: str = "https://jira.example.com"
    jira_auth_type: str = "bearer"  # bearer | basic
    jira_api_token: str = ""
    jira_email: str = ""
    jira_api_version: int = 2

    # Distributive search
    jira_projects: str = "STS,AppSec"
    jira_jql_template: str = (
        'project in ({projects}) AND labels = "{ticker}" '
        'AND fixVersion = "{version}" ORDER BY created DESC'
    )

    @property
    def is_test_mode(self) -> bool:
        return self.mode.strip().upper() == "TEST"

    @property
    def projects_list(self) -> List[str]:
        return [p.strip() for p in self.jira_projects.split(",") if p.strip()]

    @property
    def oidc_metadata_url(self) -> str:
        base = self.keycloak_server_url.rstrip("/")
        return f"{base}/realms/{self.keycloak_realm}/.well-known/openid-configuration"


@lru_cache
def get_settings() -> Settings:
    return Settings()
