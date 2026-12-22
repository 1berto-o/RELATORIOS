"""Ciclo de vida da persistência: pool, migrações, carga do snapshot ativo e publicação.

Com DATABASE_URL: o PostgreSQL é a fonte dos dados; a memória do processo é apenas
cache do snapshot ativo, recarregado após reinício. Sem DATABASE_URL: modo memória
(desenvolvimento/testes), com o comportamento anterior.

O banco só é consultado na carga inicial, em sincronizações/importações, em operações
administrativas e na verificação de /api/health (resultado em cache). Consultas públicas
usam o cache, permitindo que o Neon suspenda a computação quando não há uso.

Gravações ficam bloqueadas (somente leitura) quando PERSISTENCE_READ_ONLY=true ou quando o
banco tem migrações mais novas que este código (reversão de versão): os dados persistidos
nunca são alterados por uma versão que não conhece o esquema atual.
"""

from __future__ import annotations

import logging
import time
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from datetime import datetime, timezone
from threading import Lock, Thread
from typing import Any, Callable, TypeVar

import psycopg

from app.core.config import Settings
from app.db.migrate import SchemaNewerThanCode, current_version, migrate
from app.db.postgres import Database, DatabaseProbeError, DatabaseUnavailable
from app.services.consultant_cards import API_BUILD_ID
from app.services.sgt_sync import SgtRawData
from app.services.simple_store import AppState, register_loader, set_state
from app.services.snapshot_store import SnapshotStore

logger = logging.getLogger(__name__)

T = TypeVar("T")

_RETRY_BACKOFF_SECONDS = 30.0
_LOAD_WAIT_SECONDS = 60.0


class PersistenceReadOnly(Exception):
    """Gravação recusada: persistência em modo somente leitura."""


def _banco(configurado: bool, estado: str, latencia_ms: float | None = None) -> dict[str, Any]:
    return {
        "configurado": configurado,
        "acessivel": None if not configurado else estado == "ok",
        "estado": estado,
        "latencia_ms": None if latencia_ms is None else round(latencia_ms, 1),
        "verificado_em": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


class PersistenceRuntime:
    def __init__(self, settings: Settings, *, database: Database | None = None) -> None:
        self.settings = settings
        self.db: Database | None = database
        if self.db is None and settings.has_database:
            self.db = Database(
                str(settings.database_url),
                connect_timeout=settings.db_connect_timeout,
                statement_timeout_ms=settings.db_statement_timeout_ms,
                max_size=settings.db_pool_max_size,
            )
        self.store = SnapshotStore(
            retention=settings.db_snapshot_retention,
            daily_window_days=settings.db_daily_window_days,
            app_build=API_BUILD_ID,
        )
        self._load_lock = Lock()
        self.loaded = False
        self.last_error: str | None = None
        self._last_attempt = 0.0
        self.schema_version: str | None = None
        self.active_run_id: int | None = None
        self.loaded_at: float | None = None
        self.write_block: str | None = (
            "Contingência ativa (PERSISTENCE_READ_ONLY): gravações desabilitadas."
            if settings.persistence_read_only
            else None
        )
        self._probe_lock = Lock()
        self._probe_cache: tuple[float, dict[str, Any]] | None = None
        self._probe_future: Future | None = None
        self._probe_executor: ThreadPoolExecutor | None = None

    @property
    def enabled(self) -> bool:
        return self.db is not None

    @property
    def read_only(self) -> bool:
        return self.write_block is not None

    # ---------------------------------------------------------------- ciclo
    def startup(self, *, background: bool = True) -> None:
        if not self.enabled:
            return
        assert self.db is not None
        self.db.open()
        register_loader(self.ensure_loaded)
        if background:
            Thread(target=self._initial_load, name="db-initial-load", daemon=True).start()
        else:
            self._initial_load()

    def shutdown(self) -> None:
        register_loader(None)
        if self._probe_executor is not None:
            self._probe_executor.shutdown(wait=False, cancel_futures=True)
            self._probe_executor = None
        if self.db is not None:
            self.db.close()

    def _initial_load(self) -> None:
        try:
            self.prepare_schema()
        except Exception as exc:  # noqa: BLE001 — API continua no ar e tenta de novo depois
            self._record_error(exc, "preparar o esquema")
            return
        self.ensure_loaded(force=True)

    def prepare_schema(self) -> None:
        with self._conn() as conn:
            if self.settings.persistence_read_only:
                # Contingência: nenhuma migração nem atualização de execuções.
                self.schema_version = current_version(conn)
                if self.schema_version is None:
                    raise DatabaseUnavailable("Esquema do banco ausente (modo somente leitura).")
                return
            try:
                applied = migrate(conn)
            except SchemaNewerThanCode as exc:
                self.write_block = (
                    "Esquema do banco é mais novo que esta versão da aplicação; "
                    "gravações bloqueadas para preservar os dados."
                )
                self.schema_version = current_version(conn)
                logger.warning("Migrações desconhecidas no banco (%s): modo somente leitura.", exc)
                return
            if applied:
                logger.info("Migrações aplicadas: %s", ", ".join(applied))
            self.schema_version = current_version(conn)
            interrupted = self.store.mark_interrupted(
                conn, older_than_seconds=self.settings.sgt_sync_max_seconds
            )
            if interrupted:
                logger.warning("Execuções interrompidas marcadas como falha: %s", interrupted)

    def ensure_writable(self) -> None:
        """Recusa gravações em modo somente leitura (verifica o esquema antes da 1ª gravação)."""
        if self.db is None:
            raise DatabaseUnavailable("Persistência PostgreSQL não configurada.")
        if self.schema_version is None and self.write_block is None:
            self.prepare_schema()
        if self.write_block is not None:
            raise PersistenceReadOnly(self.write_block)

    def _conn(self):
        if self.db is None:
            raise DatabaseUnavailable("Persistência PostgreSQL não configurada.")
        return self.db.connection()

    def _record_error(self, exc: Exception, action: str) -> None:
        if isinstance(exc, DatabaseUnavailable):
            message = str(exc)
        else:
            message = f"Falha ao {action}: {exc.__class__.__name__}."
        self.last_error = message
        logger.warning("Persistência: %s", message)

    # ---------------------------------------------------------------- carga
    def ensure_loaded(self, *, force: bool = False) -> None:
        """Carrega o snapshot ativo uma vez; em falha, nova tentativa após backoff."""
        if not self.enabled or (self.loaded and not force):
            return
        now = time.monotonic()
        if not force and self.last_error and now - self._last_attempt < _RETRY_BACKOFF_SECONDS:
            return
        if not self._load_lock.acquire(timeout=_LOAD_WAIT_SECONDS):
            return
        try:
            if self.loaded and not force:
                return
            self._last_attempt = time.monotonic()
            if self.schema_version is None:
                self.prepare_schema()
            with self._conn() as conn:
                state = self.store.load_active_state(conn)
            self._publish(state)
            self.loaded = True
            self.last_error = None
            logger.info("Snapshot ativo carregado: %s", state.sync_run_id)
        except Exception as exc:  # noqa: BLE001
            self._record_error(exc, "carregar o snapshot ativo")
        finally:
            self._load_lock.release()

    def _publish(self, state: AppState) -> None:
        set_state(state)
        self.active_run_id = state.sync_run_id
        self.loaded_at = time.time()

    # ------------------------------------------------------------- gravação
    def begin_run(self, *, source_kind: str, source_label: str | None) -> int:
        self.ensure_writable()
        with self._conn() as conn:
            self.store.mark_interrupted(conn, older_than_seconds=self.settings.sgt_sync_max_seconds)
            return self.store.begin_run(conn, source_kind=source_kind, source_label=source_label)

    def fail_run(self, run_id: int, error: str) -> None:
        try:
            with self._conn() as conn:
                self.store.fail_run(conn, run_id, error)
        except Exception:  # noqa: BLE001 — registro best-effort
            logger.warning("Não foi possível registrar a falha da execução %s", run_id)

    def publish_sgt(self, run_id: int, raw: SgtRawData, state: AppState) -> dict[str, int]:
        self.ensure_writable()
        with self._conn() as conn:
            counts = self.store.save_sgt_snapshot(conn, run_id, raw, state)
        state.sync_run_id = run_id
        self._publish(state)
        self.loaded = True
        return counts

    def publish_excel(self, run_id: int, *, filename: str, content: bytes, state: AppState) -> dict[str, int]:
        self.ensure_writable()
        with self._conn() as conn:
            counts = self.store.save_excel_snapshot(
                conn, run_id, filename=filename, content=content, state=state
            )
        state.sync_run_id = run_id
        self._publish(state)
        self.loaded = True
        return counts

    # ------------------------------------------------------- administração
    def run_admin(self, fn: Callable[[psycopg.Connection], T], *, write: bool = False) -> T:
        if write:
            self.ensure_writable()
        with self._conn() as conn:
            return fn(conn)

    # ----------------------------------------------------------- verificação
    def check_database(self) -> dict[str, Any]:
        """SELECT 1 real com timeout rígido; resultado em cache por alguns segundos."""
        if self.db is None:
            return _banco(False, "nao_configurado")
        timeout = max(0.1, float(self.settings.db_health_timeout))
        ttl = max(0.0, float(self.settings.db_health_cache_seconds))
        with self._probe_lock:
            now = time.monotonic()
            if self._probe_cache and now - self._probe_cache[0] < ttl:
                return self._probe_cache[1]
            if self._probe_future is not None and not self._probe_future.done():
                # Verificação anterior ainda presa: não empilha novas conexões.
                result = _banco(True, "timeout")
            else:
                if self._probe_executor is None:
                    self._probe_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="db-health")
                self._probe_future = self._probe_executor.submit(self.db.probe, timeout)
                try:
                    result = _banco(True, "ok", self._probe_future.result(timeout=timeout))
                except FutureTimeout:
                    result = _banco(True, "timeout")
                except DatabaseProbeError as exc:
                    result = _banco(True, exc.estado)
                except Exception:  # noqa: BLE001 — health check nunca derruba a API
                    result = _banco(True, "falha_consulta")
            if result["estado"] != "ok":
                logger.warning("Verificação do banco: %s", result["estado"])
            self._probe_cache = (time.monotonic(), result)
            return result

    def reload_active(self) -> AppState:
        with self._conn() as conn:
            state = self.store.load_active_state(conn)
        self._publish(state)
        self.loaded = True
        self.last_error = None
        return state

    def status_payload(self, *, include_target: bool = False) -> dict[str, Any]:
        """Somente informação em cache: não consulta o banco.

        O host do banco só é incluído em respostas administrativas.
        """
        if not self.enabled:
            return {
                "modo": "memoria",
                "persistente": False,
                "aviso": "DATABASE_URL ausente: dados só em memória (perdidos ao reiniciar).",
            }
        assert self.db is not None
        payload = {
            "modo": "postgres",
            "persistente": True,
            "carregado": self.loaded,
            "snapshot_ativo": self.active_run_id,
            "schema_version": self.schema_version,
            "somente_leitura": self.read_only,
            "motivo_somente_leitura": self.write_block,
            "ultimo_erro": (
                "Banco de dados indisponível no momento; consulta usa o último snapshot carregado."
                if self.last_error
                else None
            ),
        }
        if include_target:
            payload["destino"] = self.db.target
            payload["ultimo_erro"] = self.last_error
        return payload


_runtime: PersistenceRuntime | None = None


def get_runtime() -> PersistenceRuntime | None:
    return _runtime


def set_runtime(runtime: PersistenceRuntime | None) -> None:
    global _runtime
    _runtime = runtime
