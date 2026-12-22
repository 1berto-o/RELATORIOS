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

    # Segredo das operações administrativas. Sem valor padrão: ausente = operações bloqueadas.
    admin_api_token: str | None = None
    admin_max_failed_attempts: int = 10
    admin_failed_window_seconds: float = 300.0
    # Origem do cliente para o limite de tentativas. Na entrada pública do Render a Cloudflare
    # define CF-Connecting-IP e recusa requisições que já o tragam.
    admin_client_ip_header: str = "cf-connecting-ip"
    # Proxies confiáveis que acrescentam entradas ao final do X-Forwarded-For. 0 = ignorar o
    # cabeçalho: no Render a organização da cadeia não é documentada e o cliente controla
    # as entradas à esquerda.
    admin_trusted_proxy_hops: int = 0

    # PostgreSQL (Neon em produção, conexão direta — sem "-pooler").
    # Ausente = modo memória (somente desenvolvimento/testes).
    database_url: str | None = None
    db_connect_timeout: float = 10.0
    db_statement_timeout_ms: int = 120_000
    db_pool_max_size: int = 4
    # Snapshots bem-sucedidos mantidos para reversão (inclui o ativo).
    db_snapshot_retention: int = 3
    # Janela de lançamentos fora do escopo elegível carregada para a carga diária.
    db_daily_window_days: int = 3
    # Contingência: carrega o snapshot ativo, mas bloqueia toda gravação no banco.
    persistence_read_only: bool = False
    # Verificação real do banco em /api/health (timeout rígido e cache do resultado).
    db_health_timeout: float = 5.0
    db_health_cache_seconds: float = 30.0
    # Limite de descompactação de backups (RAM do Render Free: 512 MB).
    backup_max_decompressed_mb: int = 128

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() in {"production", "prod"}

    @property
    def has_sgt_token(self) -> bool:
        return bool(self.sgt_integration_token and str(self.sgt_integration_token).strip())

    @property
    def admin_token_value(self) -> str | None:
        """Segredo administrativo utilizável ou None.

        Mínimo de 32 caracteres e 10 caracteres distintos (recusa valores repetitivos; um
        segredo gerado por `secrets` sempre atende). A proteção contra força bruta depende
        de o segredo ser aleatório, pois o segredo correto nunca é bloqueado pelo limite.
        """
        token = (self.admin_api_token or "").strip()
        return token if len(token) >= 32 and len(set(token)) >= 10 else None

    @property
    def has_database(self) -> bool:
        return bool(self.database_url and str(self.database_url).strip())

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
