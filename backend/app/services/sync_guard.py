"""Coordenação da sincronização SGT: lock, progresso e reclaim de execuções abandonadas."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from threading import Lock, Thread
from typing import Any, Callable


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class SyncSnapshot:
    running: bool
    started_at: str | None = None
    updated_at: str | None = None
    progress: str | None = None
    last_error: str | None = None
    elapsed_seconds: float | None = None


class SyncGuard:
    """Lock com heartbeat e reclaim após tempo máximo sem progresso real."""

    def __init__(self, *, max_age_seconds: float = 720.0) -> None:
        self._lock = Lock()
        self._held = False
        self._started_at: datetime | None = None
        self._updated_at: datetime | None = None
        self._progress: str | None = None
        self._last_error: str | None = None
        self._max_age_seconds = max(10.0, float(max_age_seconds))

    @property
    def max_age_seconds(self) -> float:
        return self._max_age_seconds

    def snapshot(self) -> SyncSnapshot:
        with self._lock:
            running = self._held
            started = self._started_at
            updated = self._updated_at
            elapsed = None
            if started is not None:
                elapsed = (_utc_now() - started).total_seconds()
            return SyncSnapshot(
                running=running,
                started_at=started.isoformat() if started else None,
                updated_at=updated.isoformat() if updated else None,
                progress=self._progress if running else None,
                last_error=None if running else self._last_error,
                elapsed_seconds=elapsed if running else None,
            )

    def try_acquire(self, *, progress: str = "Iniciando sincronização SGT…") -> bool:
        """Tenta adquirir o lock. Reclama se não houver heartbeat dentro do prazo."""
        with self._lock:
            now = _utc_now()
            if self._held:
                # Reclaim por inatividade de heartbeat (updated_at), não só tempo total.
                anchor = self._updated_at or self._started_at
                assert anchor is not None
                idle = (now - anchor).total_seconds()
                if idle < self._max_age_seconds:
                    return False
                # Execução abandonada / sem progresso: libera para nova tentativa.
                self._held = False
                self._last_error = (
                    "Sincronização anterior ficou sem progresso e foi liberada automaticamente."
                )
            self._held = True
            self._started_at = now
            self._updated_at = now
            self._progress = progress
            self._last_error = None
            return True

    def heartbeat(self, progress: str) -> None:
        with self._lock:
            if not self._held:
                return
            self._updated_at = _utc_now()
            self._progress = progress

    def release(self, *, error: str | None = None) -> None:
        with self._lock:
            self._held = False
            self._started_at = None
            self._updated_at = _utc_now()
            self._progress = None
            if error:
                self._last_error = error

    def run_in_background(self, target: Callable[[], None], *, name: str = "sgt-sync") -> None:
        thread = Thread(target=target, name=name, daemon=True)
        thread.start()


# Instância de processo (memória compartilhada pelo worker uvicorn).
sync_guard = SyncGuard(max_age_seconds=720.0)


def sync_status_payload() -> dict[str, Any]:
    snap = sync_guard.snapshot()
    return {
        "sync_running": snap.running,
        "sync_started_at": snap.started_at,
        "sync_updated_at": snap.updated_at,
        "sync_progress": snap.progress,
        "sync_elapsed_seconds": snap.elapsed_seconds,
        "sync_last_error": snap.last_error,
        "sync_max_age_seconds": sync_guard.max_age_seconds,
    }
