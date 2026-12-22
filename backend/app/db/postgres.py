"""Pool de conexões PostgreSQL (Neon em produção).

- Conexão DIRETA do Neon (host sem "-pooler"): statement_timeout e timezone são enviados
  como parâmetros de inicialização (`options`), que o pooler do Neon (PgBouncer) rejeita.
- min_size=0: sem conexões ociosas, permitindo a suspensão automática do Neon.
- check_connection: valida a conexão ao retirá-la do pool, reconectando após a suspensão.
- SSL obrigatório para hosts remotos quando a URL não define sslmode.
"""

from __future__ import annotations

import logging
import math
import time
from contextlib import contextmanager
from typing import Any, Iterator

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg_pool import ConnectionPool, PoolTimeout

logger = logging.getLogger(__name__)

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", ""}


class DatabaseUnavailable(Exception):
    """Banco inacessível (rede, credencial, suspensão ou timeout)."""


class DatabaseProbeError(Exception):
    """Falha da verificação de saúde: estado é 'indisponivel', 'timeout' ou 'falha_consulta'."""

    def __init__(self, estado: str) -> None:
        super().__init__(estado)
        self.estado = estado


def is_pooled_host(url: str) -> bool:
    try:
        host = str(conninfo_to_dict(url).get("host") or "")
    except psycopg.ProgrammingError:
        return False
    return "-pooler" in host


def connection_kwargs(
    url: str,
    *,
    connect_timeout: float,
    statement_timeout_ms: int,
) -> dict[str, Any]:
    params = conninfo_to_dict(url)
    kwargs: dict[str, Any] = {
        "connect_timeout": max(1, int(connect_timeout)),
        "application_name": "gestor-bp-api",
        "options": f"-c statement_timeout={int(statement_timeout_ms)} -c timezone=UTC",
        "prepare_threshold": None,
    }
    host = str(params.get("host") or "")
    if "sslmode" not in params and host not in _LOCAL_HOSTS:
        kwargs["sslmode"] = "require"
    return kwargs


def safe_target(url: str) -> str:
    """Host/banco para logs e status, sem usuário ou senha."""
    try:
        params = conninfo_to_dict(url)
    except psycopg.ProgrammingError:
        return "url-invalida"
    return f"{params.get('host') or 'local'}/{params.get('dbname') or ''}"


class Database:
    def __init__(
        self,
        url: str,
        *,
        connect_timeout: float = 10.0,
        statement_timeout_ms: int = 120_000,
        max_size: int = 4,
    ) -> None:
        self.target = safe_target(url)
        if is_pooled_host(url):
            logger.warning(
                "DATABASE_URL aponta para o pooler do Neon (-pooler); use a conexão direta. "
                "O pooler rejeita os parâmetros de inicialização desta aplicação."
            )
        self._url = url
        self._timeout = float(connect_timeout) + 5.0
        self._kwargs = connection_kwargs(
            url,
            connect_timeout=connect_timeout,
            statement_timeout_ms=statement_timeout_ms,
        )
        self.pool = ConnectionPool(
            conninfo=url,
            min_size=0,
            max_size=max(1, int(max_size)),
            open=False,
            kwargs=self._kwargs,
            check=ConnectionPool.check_connection,
            max_idle=120.0,
            timeout=self._timeout,
            reconnect_timeout=60.0,
            name="gestor-bp",
        )

    def open(self) -> None:
        self.pool.open(wait=False)

    def close(self) -> None:
        self.pool.close()

    @contextmanager
    def connection(self) -> Iterator[psycopg.Connection]:
        try:
            with self.pool.connection(timeout=self._timeout) as conn:
                yield conn
        except PoolTimeout as exc:
            raise DatabaseUnavailable(
                f"Banco de dados indisponível ({self.target}): tempo de conexão esgotado."
            ) from exc
        except psycopg.OperationalError as exc:
            raise DatabaseUnavailable(
                f"Banco de dados indisponível ({self.target}): {exc.__class__.__name__}."
            ) from exc

    def probe(self, timeout: float) -> float:
        """Abre uma conexão nova e executa SELECT 1; devolve a latência em ms.

        Não usa o pool: diferencia banco recusando conexões de pool esgotado e não
        retém conexão ociosa (o Neon continua podendo suspender).
        """
        kwargs = {**self._kwargs, "connect_timeout": max(1, math.ceil(timeout))}
        started = time.monotonic()
        try:
            with psycopg.connect(self._url, autocommit=True, **kwargs) as conn:
                conn.execute("SELECT set_config('statement_timeout', %s, false)", (f"{int(timeout * 1000)}ms",))
                row = conn.execute("SELECT 1").fetchone()
        except psycopg.errors.QueryCanceled as exc:
            raise DatabaseProbeError("timeout") from exc
        except psycopg.OperationalError as exc:
            estado = "timeout" if "timeout" in str(exc).lower() else "indisponivel"
            raise DatabaseProbeError(estado) from exc
        except psycopg.Error as exc:
            raise DatabaseProbeError("falha_consulta") from exc
        if not row or row[0] != 1:
            raise DatabaseProbeError("falha_consulta")
        return (time.monotonic() - started) * 1000.0
