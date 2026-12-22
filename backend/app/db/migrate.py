"""Migrações SQL versionadas (app/db/migrations/NNNN_nome.sql).

Cada arquivo é aplicado uma única vez, em ordem, dentro de uma transação, sob
advisory lock de transação (seguro com várias instâncias).
Migrações são somente aditivas; nenhuma remove dados existentes. Não há migração
reversa: se o banco tiver versões desconhecidas por este código (reversão para uma
versão anterior da aplicação), nada é aplicado e a aplicação deve operar sem gravar.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

import psycopg

logger = logging.getLogger(__name__)

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
_LOCK_KEY = 4_242_001
_NAME_RE = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")


def available_migrations() -> list[tuple[str, Path]]:
    items = []
    for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
        match = _NAME_RE.match(path.name)
        if match:
            items.append((match.group(1), path))
    return items


def applied_versions(conn: psycopg.Connection) -> list[str]:
    exists = conn.execute("SELECT to_regclass('public.schema_migrations') IS NOT NULL").fetchone()
    if not exists or not exists[0]:
        return []
    return [row[0] for row in conn.execute("SELECT version FROM schema_migrations ORDER BY version")]


class SchemaNewerThanCode(Exception):
    """O banco contém migrações que esta versão do código não conhece."""

    def __init__(self, unknown: list[str]) -> None:
        super().__init__(", ".join(unknown))
        self.unknown = unknown


def unknown_versions(conn: psycopg.Connection) -> list[str]:
    known = {v for v, _ in available_migrations()}
    return sorted(v for v in applied_versions(conn) if v not in known)


def migrate(conn: psycopg.Connection) -> list[str]:
    """Aplica migrações pendentes; devolve as versões aplicadas nesta chamada."""
    applied_now: list[str] = []
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK_KEY,))
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version     TEXT PRIMARY KEY,
                name        TEXT NOT NULL,
                applied_at  TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
        unknown = unknown_versions(conn)
        if unknown:
            raise SchemaNewerThanCode(unknown)
        done = set(applied_versions(conn))
        for version, path in available_migrations():
            if version in done:
                continue
            logger.info("Aplicando migração %s", path.name)
            conn.execute(path.read_text(encoding="utf-8"))
            conn.execute(
                "INSERT INTO schema_migrations (version, name) VALUES (%s, %s)",
                (version, path.name),
            )
            applied_now.append(version)
    return applied_now


def current_version(conn: psycopg.Connection) -> str | None:
    versions = applied_versions(conn)
    return versions[-1] if versions else None
