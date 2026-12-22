"""Proteção das operações administrativas (sem login de usuários).

O segredo vem exclusivamente de ADMIN_API_TOKEN no backend. Sem segredo configurado,
toda operação administrativa é recusada. O valor nunca é registrado em log.
"""

from __future__ import annotations

import hmac
import ipaddress
import logging
import time
from collections import deque
from threading import Lock

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.routing import APIRoute

from app.core.config import Settings, get_settings

logger = logging.getLogger(__name__)

ADMIN_HEADER = "X-Admin-Token"
_READ_METHODS = {"GET", "HEAD", "OPTIONS"}
_MAX_TRACKED_KEYS = 10_000


class FailedAttemptLimiter:
    """Limita tentativas inválidas por origem (janela deslizante, em memória).

    O bloqueio vale apenas para a origem que errou: tentativas de terceiros não afetam
    outras origens, e uma autenticação válida zera o contador da própria origem.
    """

    def __init__(self, max_keys: int = _MAX_TRACKED_KEYS) -> None:
        self._lock = Lock()
        self._attempts: dict[str, deque[float]] = {}
        self._max_keys = max_keys

    def _prune(self, key: str, window: float, now: float) -> deque[float]:
        bucket = self._attempts.setdefault(key, deque())
        while bucket and now - bucket[0] > window:
            bucket.popleft()
        return bucket

    def _evict(self, window: float, now: float) -> None:
        if len(self._attempts) <= self._max_keys:
            return
        for key in [k for k, b in self._attempts.items() if not b or now - b[-1] > window]:
            del self._attempts[key]
        while len(self._attempts) > self._max_keys:
            oldest = min(self._attempts, key=lambda k: self._attempts[k][-1])
            del self._attempts[oldest]

    def blocked(self, key: str, *, limit: int, window: float) -> bool:
        with self._lock:
            if key not in self._attempts:
                return False
            return len(self._prune(key, window, time.monotonic())) >= limit

    def register_failure(self, key: str, *, window: float) -> None:
        with self._lock:
            now = time.monotonic()
            self._prune(key, window, now).append(now)
            self._evict(window, now)

    def clear(self, key: str) -> None:
        with self._lock:
            self._attempts.pop(key, None)

    def tracked_keys(self) -> int:
        with self._lock:
            return len(self._attempts)

    def reset(self) -> None:
        with self._lock:
            self._attempts.clear()


failed_attempts = FailedAttemptLimiter()


def _normalize_ip(value: str) -> str | None:
    """IP canônico; IPv6 agrupado por /64 (um único cliente controla o prefixo inteiro)."""
    try:
        ip = ipaddress.ip_address(value.strip().strip("[]"))
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            return str(ip.ipv4_mapped)
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return str(ip)


def client_key(request: Request, settings: Settings) -> str:
    """Origem usada no limite de tentativas; nunca um valor escolhido pelo cliente.

    1. Cabeçalho definido pelo proxy de borda (CF-Connecting-IP no Render/Cloudflare).
    2. X-Forwarded-For lido da direita para a esquerda, pulando os proxies confiáveis
       (as entradas à esquerda são controladas pelo cliente e são ignoradas).
    3. Endereço da conexão.
    """
    header = (settings.admin_client_ip_header or "").strip().lower()
    if header:
        ip = _normalize_ip(request.headers.get(header, ""))
        if ip:
            return ip
    hops = max(0, int(settings.admin_trusted_proxy_hops))
    forwarded = request.headers.get("x-forwarded-for", "")
    if hops and forwarded:
        parts = [p.strip() for p in forwarded.split(",")]
        if len(parts) >= hops:
            ip = _normalize_ip(parts[-hops])
            if ip:
                return ip
    host = request.client.host if request.client else ""
    return _normalize_ip(host) or host or "desconhecido"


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
    key = client_key(request, settings)
    limit = max(1, int(settings.admin_max_failed_attempts))
    window = max(1.0, float(settings.admin_failed_window_seconds))
    if failed_attempts.blocked(key, limit=limit, window=window):
        raise HTTPException(
            status_code=429,
            detail="Muitas tentativas administrativas inválidas. Aguarde alguns minutos.",
            headers={"Retry-After": str(int(window))},
        )
    presented = _presented_token(request)
    if not presented or not hmac.compare_digest(presented.encode(), expected.encode()):
        failed_attempts.register_failure(key, window=window)
        logger.warning("admin auth rejected path=%s origem=%s", request.url.path, key)
        raise HTTPException(status_code=401, detail="Operação administrativa não autorizada.")
    failed_attempts.clear(key)


def _depends_on(dependant, target) -> bool:
    return any(d.call is target or _depends_on(d, target) for d in dependant.dependencies)


def unprotected_admin_routes(app: FastAPI) -> list[str]:
    """Rotas que alteram estado (ou sob /admin) sem `require_admin`."""
    found = []
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        writes = set(route.methods or ()) - _READ_METHODS
        admin_path = "/admin" in route.path.split("{", 1)[0]
        if (writes or admin_path) and not _depends_on(route.dependant, require_admin):
            found.append(f"{','.join(sorted(route.methods or ()))} {route.path}")
    return found


def assert_admin_routes_protected(app: FastAPI) -> None:
    """Falha na inicialização se alguma rota de escrita ficar sem proteção."""
    found = unprotected_admin_routes(app)
    if found:
        raise RuntimeError(
            "Rotas administrativas sem proteção (inicialização abortada): " + "; ".join(found)
        )
