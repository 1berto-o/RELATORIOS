"""Cliente HTTP para a API de integração do SGT."""

from __future__ import annotations

import logging
import time
from typing import Any, Callable

import httpx

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.sgt.isitics.com"
DEFAULT_TIMEOUT = 45.0
DEFAULT_PAGE_LIMIT = 100


class SgtAuthError(Exception):
    """Token ausente, inválido ou sem permissão."""


class SgtApiError(Exception):
    """Falha de comunicação ou resposta inesperada da API SGT."""


class SgtClient:
    def __init__(
        self,
        token: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT,
        page_limit: int = DEFAULT_PAGE_LIMIT,
        transport: httpx.BaseTransport | None = None,
        deadline_monotonic: float | None = None,
    ) -> None:
        if not token or not str(token).strip():
            raise SgtAuthError("SGT_INTEGRATION_TOKEN não configurado.")
        self._token = str(token).strip()
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.page_limit = max(1, min(int(page_limit), 200))
        self._transport = transport
        self._deadline_monotonic = deadline_monotonic
        self._shared_client: httpx.Client | None = None

    @property
    def deadline_monotonic(self) -> float | None:
        return self._deadline_monotonic

    def _headers(self) -> dict[str, str]:
        return {
            "Accept": "application/json",
            "Authorization": f"Bearer {self._token}",
            "User-Agent": "gestor-bp-sgt-sync/1.0",
        }

    def _check_deadline(self, path: str) -> None:
        if self._deadline_monotonic is None:
            return
        if time.monotonic() >= self._deadline_monotonic:
            raise SgtApiError(
                f"Tempo máximo de sincronização excedido durante consulta a {path}."
            )

    def open(self) -> None:
        """Abre um cliente HTTP reutilizável para a sessão de sync."""
        if self._shared_client is not None:
            return
        kwargs: dict[str, Any] = {
            "base_url": self.base_url,
            "headers": self._headers(),
            "timeout": httpx.Timeout(self.timeout, connect=min(15.0, self.timeout)),
        }
        if self._transport is not None:
            kwargs["transport"] = self._transport
        self._shared_client = httpx.Client(**kwargs)

    def close(self) -> None:
        if self._shared_client is not None:
            self._shared_client.close()
            self._shared_client = None

    def __enter__(self) -> SgtClient:
        self.open()
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def get_json(self, path: str, params: dict[str, Any] | None = None) -> Any:
        self._check_deadline(path)
        owns_client = self._shared_client is None
        client = self._shared_client
        if client is None:
            self.open()
            client = self._shared_client
        assert client is not None
        try:
            try:
                resp = client.get(path, params=params or {})
            except httpx.TimeoutException as exc:
                raise SgtApiError(f"Timeout ao consultar {path}.") from exc
            except httpx.HTTPError as exc:
                raise SgtApiError(f"Falha de conexão com a API SGT ({path}).") from exc
        finally:
            if owns_client:
                self.close()

        if resp.status_code in {401, 403}:
            # Nunca incluir corpo/credenciais nos logs.
            logger.warning("SGT auth failed path=%s status=%s", path, resp.status_code)
            raise SgtAuthError("Credencial SGT rejeitada ou sem permissão.")
        if resp.status_code >= 400:
            logger.warning("SGT HTTP error path=%s status=%s", path, resp.status_code)
            raise SgtApiError(f"API SGT retornou HTTP {resp.status_code} em {path}.")

        try:
            return resp.json()
        except ValueError as exc:
            raise SgtApiError(f"Resposta não-JSON em {path}.") from exc

    def iter_pages(
        self,
        path: str,
        *,
        extra_params: dict[str, Any] | None = None,
        on_page: Callable[[int, int | None, int], None] | None = None,
    ) -> list[dict[str, Any]]:
        """Percorre todas as páginas de um endpoint paginado (`data`/`meta`)."""
        items: list[dict[str, Any]] = []
        seen_ids: set[Any] = set()
        page = 1
        total_pages: int | None = None

        while True:
            self._check_deadline(path)
            params: dict[str, Any] = {"page": page, "limit": self.page_limit}
            if extra_params:
                params.update(extra_params)
            payload = self.get_json(path, params)
            if not isinstance(payload, dict):
                raise SgtApiError(f"Formato inesperado em {path}: esperado objeto.")

            batch = payload.get("data")
            if batch is None:
                batch = []
            if not isinstance(batch, list):
                raise SgtApiError(f"Formato inesperado em {path}: data não é lista.")

            for row in batch:
                if not isinstance(row, dict):
                    continue
                rid = row.get("id")
                if rid is not None:
                    if rid in seen_ids:
                        continue
                    seen_ids.add(rid)
                items.append(row)

            meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
            total_pages_raw = meta.get("totalPages")
            try:
                total_pages = int(total_pages_raw) if total_pages_raw is not None else None
            except (TypeError, ValueError):
                total_pages = None

            if on_page:
                on_page(page, total_pages, len(items))

            if not batch:
                break
            if total_pages is not None and page >= total_pages:
                break
            if total_pages is None and len(batch) < self.page_limit:
                break
            page += 1
            if page > 50_000:
                raise SgtApiError(f"Paginação excessiva em {path}.")

        return items
