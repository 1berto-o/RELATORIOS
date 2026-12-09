from __future__ import annotations

from functools import lru_cache

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "GESTOR B+P"
    app_env: str = "development"
    api_prefix: str = "/api"

    # Origem(s) do frontend. Em produção: URL exacta do Cloudflare Pages.
    frontend_origin: str = "http://127.0.0.1:5173,http://localhost:5173"
    cors_origins: str | None = None

    max_upload_mb: int = 15

    # Integração SGT (somente backend). Nunca expor no frontend.
    sgt_integration_token: str | None = None
    sgt_api_base_url: str = "https://api.sgt.isitics.com"
    sgt_http_timeout: float = 45.0
    sgt_page_limit: int = 100
    # Tempo máximo de uma sincronização (libera lock abandonado após este prazo).
    sgt_sync_max_seconds: float = 720.0

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() in {"production", "prod"}

    @property
    def has_sgt_token(self) -> bool:
        return bool(self.sgt_integration_token and str(self.sgt_integration_token).strip())

    @property
    def cors_origin_list(self) -> list[str]:
        raw = self.cors_origins or self.frontend_origin
        return [o.strip().rstrip("/") for o in raw.split(",") if o.strip()]

    @property
    def max_upload_bytes(self) -> int:
        return max(1, self.max_upload_mb) * 1024 * 1024

    @model_validator(mode="after")
    def _normalize(self) -> Settings:
        object.__setattr__(self, "app_env", (self.app_env or "development").strip().lower())
        if self.is_production and not self.cors_origin_list:
            raise ValueError("FRONTEND_ORIGIN deve definir a origem exacta do frontend em produção.")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
