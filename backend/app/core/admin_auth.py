"""Proteção das operações administrativas (sem login de usuários).

O segredo vem exclusivamente de ADMIN_API_TOKEN no backend. Sem segredo configurado,
toda operação administrativa é recusada. O valor nunca é registrado em log.
"""

from __future__ import annotations

import hmac
import logging
import time
from collections import deque
from threading import Lock

from fastapi import Depends, HTTPException, Request

from app.core.config import Settings, get_settings

logger = logging.getLogger(__name__)

ADMIN_HEADER = "X-Admin-Token"


class FailedAttemptLimiter:
    """Limita tentativas inválidas por origem (janela deslizante, em memória)."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._attempts: dict[str, deque[float]] = {}

    def _prune(self, key: str, window: float, now: float) -> deque[float]:
        bucket = self._attempts.setdefault(key, deque())
        while bucket and now - bucket[0] > window:
            bucket.popleft()
        return bucket

    def blocked(self, key: str, *, limit: int, window: float) -> bool:
        with self._lock:
            return len(self._prune(key, window, time.monotonic())) >= limit

    def register_failure(self, key: str, *, window: float) -> None:
        with self._lock:
            now = time.monotonic()
            self._prune(key, window, now).append(now)

    def reset(self) -> None:
        with self._lock:
            self._attempts.clear()


failed_attempts = FailedAttemptLimiter()


def _client_key(request: Request) -> str:
    # O proxy do Render acrescenta o IP real ao final; valores à esquerda vêm do cliente.
    forwarded = request.headers.get("x-forwarded-for", "")
    last = forwarded.split(",")[-1].strip() if forwarded else ""
    if last:
        return last
    return request.client.host if request.client else "desconhecido"


def _presented_token(request: Request) -> str | None:
    header = request.headers.get(ADMIN_HEADER)
    if header:
        return header.strip()
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return None


def require_admin(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> None:
    expected = settings.admin_token_value
    if expected is None:
        raise HTTPException(
            status_code=503,
            detail="Operações administrativas desabilitadas: segredo administrativo não configurado.",
        )
    key = _client_key(request)
    limit = max(1, int(settings.admin_max_failed_attempts))
    window = max(1.0, float(settings.admin_failed_window_seconds))
    if failed_attempts.blocked(key, limit=limit, window=window):
        raise HTTPException(
            status_code=429,
            detail="Muitas tentativas administrativas inválidas. Aguarde alguns minutos.",
        )
    presented = _presented_token(request)
    if not presented or not hmac.compare_digest(presented.encode(), expected.encode()):
        failed_attempts.register_failure(key, window=window)
        logger.warning("admin auth rejected path=%s origem=%s", request.url.path, key)
        raise HTTPException(status_code=401, detail="Operação administrativa não autorizada.")
