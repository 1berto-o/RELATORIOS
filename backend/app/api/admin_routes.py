"""API administrativa: sincronização, importação, limpeza, snapshots e backup.

Todas as rotas exigem o segredo administrativo (`require_admin`), validado antes de
qualquer leitura do corpo da requisição. As rotas legadas (/sync/sgt, /import, /data)
continuam existindo com a mesma proteção, para compatibilidade.
"""

from __future__ import annotations

import logging
import time
from threading import Lock

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from starlette.datastructures import UploadFile

from app.core.admin_auth import require_admin
from app.core.config import Settings, get_settings
from app.db.postgres import DatabaseUnavailable
from app.services.persistence_runtime import PersistenceReadOnly, get_runtime
from app.services.product_catalog import default_selected_ids
from app.services.sgt_client import SgtApiError, SgtAuthError, SgtClient
from app.services.sgt_sync import build_state_from_raw, collect_sgt_data
from app.services.simple_excel import load_workbook_bytes
from app.services.simple_store import clear_state, set_state
from app.services.snapshot_store import (
    SnapshotValidationError,
    decode_backup,
    encode_backup,
    snapshot_rows_from_raw,
    validate_sgt_rows,
)
from app.services.sync_guard import sync_guard, sync_status_payload

logger = logging.getLogger(__name__)

router = APIRouter(dependencies=[Depends(require_admin)])

_XLSX_MAGIC = b"PK"  # ZIP container used by .xlsx
_GZIP_MAGIC = b"\x1f\x8b"
_FORM_OVERHEAD_BYTES = 1024 * 1024
_import_lock = Lock()


def import_in_progress() -> bool:
    return _import_lock.locked()


def _db_error(exc: DatabaseUnavailable | PersistenceReadOnly) -> HTTPException:
    return HTTPException(status_code=503, detail=str(exc))


def _require_writable() -> None:
    """Recusa a operação antes de qualquer efeito se a persistência estiver bloqueada."""
    runtime = get_runtime()
    if runtime is None or not runtime.enabled:
        return
    try:
        runtime.ensure_writable()
    except (DatabaseUnavailable, PersistenceReadOnly) as exc:
        raise _db_error(exc) from exc


def _require_persistence():
    runtime = get_runtime()
    if runtime is None or not runtime.enabled:
        raise HTTPException(
            status_code=409,
            detail="Persistência PostgreSQL não configurada (DATABASE_URL ausente).",
        )
    return runtime


async def _read_single_upload(request: Request, settings: Settings, *, max_bytes: int) -> tuple[str, bytes]:
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > max_bytes + _FORM_OVERHEAD_BYTES:
        raise HTTPException(status_code=413, detail=f"Arquivo excede o limite de {settings.max_upload_mb} MB.")
    form = await request.form(max_files=1, max_fields=5)
    upload = form.get("file")
    if not isinstance(upload, UploadFile):
        raise HTTPException(status_code=400, detail="Envie o arquivo no campo 'file'.")
    raw = await upload.read(max_bytes + 1)
    await form.close()
    if not raw:
        raise HTTPException(status_code=400, detail="Arquivo vazio.")
    if len(raw) > max_bytes:
        raise HTTPException(status_code=413, detail=f"Arquivo excede o limite de {settings.max_upload_mb} MB.")
    return (upload.filename or "").strip(), raw


# --------------------------------------------------------------- sincronização
def _run_sgt_sync_job(settings: Settings, execution_id: int) -> None:
    """Coleta, valida, persiste e publica. Falhas preservam o snapshot ativo."""
    error_msg: str | None = None
    runtime = get_runtime()
    persistent = runtime is not None and runtime.enabled
    run_id: int | None = None

    def progress(msg: str) -> None:
        sync_guard.heartbeat(msg, execution_id=execution_id)

    try:
        if persistent:
            progress("Registrando execução no banco de dados…")
            run_id = runtime.begin_run(source_kind="sgt", source_label="SGT API")
        progress("Conectando à API SGT…")
        deadline = time.monotonic() + float(settings.sgt_sync_max_seconds)
        with SgtClient(
            settings.sgt_integration_token or "",
            base_url=settings.sgt_api_base_url,
            timeout=settings.sgt_http_timeout,
            page_limit=settings.sgt_page_limit,
            deadline_monotonic=deadline,
        ) as client:
            raw = collect_sgt_data(client, on_progress=progress)
        progress("Montando relacionamento consultor ↔ atendimento ↔ empresa")
        state = build_state_from_raw(raw)
        validate_sgt_rows(snapshot_rows_from_raw(raw, state))
        if not sync_guard.is_current(execution_id):
            raise SnapshotValidationError("Execução substituída por outra sincronização; resultado descartado.")
        if persistent:
            progress("Gravando snapshot no banco de dados…")
            counts = runtime.publish_sgt(run_id, raw, state)
            logger.info("SGT snapshot %s gravado: %s", run_id, counts)
        else:
            set_state(state)
        logger.info(
            "SGT sync finished ok funcionarios=%s atendimentos=%s produtos=%s",
            state.stats.get("funcionarios"),
            state.stats.get("atendimentos_em_execucao"),
            state.stats.get("produtos"),
        )
    except SgtAuthError as exc:
        error_msg = str(exc)
        logger.warning("SGT sync auth error")
    except SgtApiError as exc:
        error_msg = str(exc)
        logger.warning("SGT sync API error: %s", error_msg)
    except SnapshotValidationError as exc:
        error_msg = str(exc)
        logger.warning("SGT sync rejeitada: %s", error_msg)
    except DatabaseUnavailable as exc:
        # Mensagem pública (status) sem detalhes do destino do banco.
        error_msg = "Banco de dados indisponível durante a sincronização. Dados anteriores preservados."
        logger.warning("SGT sync sem banco: %s", exc)
    except PersistenceReadOnly as exc:
        error_msg = f"{exc} Dados anteriores preservados."
        logger.warning("SGT sync recusada: %s", exc)
    except Exception as exc:  # noqa: BLE001 — captura para liberar lock
        error_msg = f"Falha inesperada na sincronização SGT: {exc.__class__.__name__}"
        logger.exception("SGT sync unexpected error")
    finally:
        if error_msg and run_id is not None and runtime is not None:
            runtime.fail_run(run_id, error_msg)
        sync_guard.release(error=error_msg, execution_id=execution_id)


def _start_sync(settings: Settings) -> dict:
    if not settings.has_sgt_token:
        raise HTTPException(
            status_code=503,
            detail="Integração SGT não configurada (SGT_INTEGRATION_TOKEN ausente).",
        )
    _require_writable()
    if import_in_progress():
        raise HTTPException(
            status_code=409,
            detail="Há uma importação Excel em andamento. Aguarde a conclusão antes de sincronizar.",
        )
    sync_guard.set_max_age(settings.sgt_sync_max_seconds)
    execution_id = sync_guard.acquire(progress="Fila de sincronização SGT iniciada…")
    if execution_id is None:
        snap = sync_guard.snapshot()
        detail = "Já existe uma sincronização SGT em andamento. Aguarde a conclusão."
        if snap.progress:
            detail = f"{detail} Progresso: {snap.progress}"
        if snap.elapsed_seconds is not None:
            detail = f"{detail} (há {int(snap.elapsed_seconds)}s)."
        raise HTTPException(status_code=409, detail=detail)

    sync_guard.run_in_background(lambda: _run_sgt_sync_job(settings, execution_id))
    return {
        "ok": True,
        "accepted": True,
        "execution_id": execution_id,
        "message": (
            "Sincronização SGT iniciada em segundo plano. "
            "Os dados ativos só serão substituídos após a conclusão validada."
        ),
        **sync_status_payload(),
    }


@router.post("/admin/sync/sgt")
@router.post("/sync/sgt", include_in_schema=False)
def sync_sgt(settings: Settings = Depends(get_settings)) -> dict:
    return _start_sync(settings)


# ------------------------------------------------------------------ importação
@router.post("/admin/import")
@router.post("/import", include_in_schema=False)
async def import_excel(request: Request, settings: Settings = Depends(get_settings)) -> dict:
    if sync_guard.snapshot().running:
        raise HTTPException(
            status_code=409,
            detail="Há uma sincronização SGT em andamento. Aguarde a conclusão antes de importar.",
        )
    _require_writable()
    name, raw = await _read_single_upload(request, settings, max_bytes=settings.max_upload_bytes)
    name = name or "planilha.xlsx"
    if not name.lower().endswith(".xlsx"):
        raise HTTPException(status_code=400, detail="Envie um arquivo Excel no formato .xlsx.")
    if not raw.startswith(_XLSX_MAGIC):
        raise HTTPException(status_code=400, detail="Arquivo inválido. Esperado um .xlsx válido.")

    if not _import_lock.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="Já existe uma importação em andamento. Aguarde a conclusão.")
    runtime = get_runtime()
    run_id: int | None = None
    try:
        try:
            state = load_workbook_bytes(raw, name)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception:
            raise HTTPException(
                status_code=400,
                detail="Não foi possível ler a planilha. Verifique o arquivo e tente novamente.",
            ) from None
        if runtime is not None and runtime.enabled:
            try:
                run_id = runtime.begin_run(source_kind="excel", source_label=name)
                runtime.publish_excel(run_id, filename=name, content=raw, state=state)
            except (DatabaseUnavailable, PersistenceReadOnly) as exc:
                if run_id is not None:
                    runtime.fail_run(run_id, str(exc))
                raise _db_error(exc) from exc
            except Exception as exc:
                if run_id is not None:
                    runtime.fail_run(run_id, f"Falha ao gravar importação: {exc.__class__.__name__}")
                raise
        else:
            set_state(state)
    finally:
        _import_lock.release()

    visible_products = [p for p in state.products if p.atendimentos_count > 0]
    return {
        "ok": True,
        "message": "Importação concluída. Os dados anteriores foram substituídos.",
        "source_filename": state.source_filename,
        "source_kind": state.source_kind,
        "sync_run_id": run_id,
        "stats": state.stats,
        "default_selected_ids": default_selected_ids(visible_products),
    }


# ---------------------------------------------------------------------- limpeza
@router.delete("/admin/data")
@router.delete("/data", include_in_schema=False)
def clear_data() -> dict:
    """Retira o snapshot ativo da consulta. No PostgreSQL nada é apagado (reversível)."""
    if sync_guard.snapshot().running or import_in_progress():
        raise HTTPException(status_code=409, detail="Há uma carga em andamento. Aguarde a conclusão.")
    runtime = get_runtime()
    deactivated = None
    if runtime is not None and runtime.enabled:
        try:
            deactivated = runtime.run_admin(runtime.store.deactivate, write=True)
        except (DatabaseUnavailable, PersistenceReadOnly) as exc:
            raise _db_error(exc) from exc
        runtime.active_run_id = None
    clear_state()
    message = "Dados removidos da consulta."
    if deactivated is not None:
        message += f" Snapshot {deactivated} preservado no banco e pode ser reativado."
    return {"ok": True, "message": message, "snapshot_desativado": deactivated}


# -------------------------------------------------------------------- snapshots
@router.get("/admin/runs")
def list_runs(limit: int = Query(default=20, ge=1, le=200)) -> dict:
    runtime = _require_persistence()
    try:
        runs = runtime.run_admin(lambda conn: runtime.store.list_runs(conn, limit=limit))
    except DatabaseUnavailable as exc:
        raise _db_error(exc) from exc
    return {"items": runs, **runtime.status_payload(include_target=True)}


@router.post("/admin/runs/{run_id}/activate")
def activate_run(run_id: int) -> dict:
    runtime = _require_persistence()
    if sync_guard.snapshot().running or import_in_progress():
        raise HTTPException(status_code=409, detail="Há uma carga em andamento. Aguarde a conclusão.")
    try:
        runtime.run_admin(lambda conn: runtime.store.activate_existing(conn, run_id), write=True)
        state = runtime.reload_active()
    except SnapshotValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (DatabaseUnavailable, PersistenceReadOnly) as exc:
        raise _db_error(exc) from exc
    return {"ok": True, "snapshot_ativo": state.sync_run_id, "stats": state.stats}


@router.get("/admin/db")
def db_status() -> dict:
    runtime = _require_persistence()
    try:
        usage = runtime.run_admin(runtime.store.db_usage)
    except DatabaseUnavailable as exc:
        raise _db_error(exc) from exc
    return {"uso": usage, **runtime.status_payload(include_target=True)}


# ----------------------------------------------------------------------- backup
@router.get("/admin/backup")
def backup(run_id: int | None = None) -> Response:
    runtime = _require_persistence()
    try:
        payload = runtime.run_admin(lambda conn: runtime.store.export_run(conn, run_id))
    except SnapshotValidationError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except DatabaseUnavailable as exc:
        raise _db_error(exc) from exc
    filename = f"gestor-bp-snapshot-{payload['run']['id']}.json.gz"
    return Response(
        content=encode_backup(payload),
        media_type="application/gzip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/admin/restore")
async def restore(request: Request, settings: Settings = Depends(get_settings)) -> dict:
    runtime = _require_persistence()
    if sync_guard.snapshot().running or import_in_progress():
        raise HTTPException(status_code=409, detail="Há uma carga em andamento. Aguarde a conclusão.")
    _require_writable()
    # Backups comprimidos podem ser maiores que planilhas; limite fixo de 50 MB.
    _name, raw = await _read_single_upload(request, settings, max_bytes=50 * 1024 * 1024)
    if not raw.startswith(_GZIP_MAGIC) and not raw.lstrip().startswith(b"{"):
        raise HTTPException(status_code=400, detail="Arquivo de backup inválido.")
    try:
        payload = decode_backup(raw, max_bytes=settings.backup_max_decompressed_mb * 1024 * 1024)
        run_id = runtime.run_admin(lambda conn: runtime.store.restore_backup(conn, payload), write=True)
        state = runtime.reload_active()
    except SnapshotValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (DatabaseUnavailable, PersistenceReadOnly) as exc:
        raise _db_error(exc) from exc
    return {"ok": True, "snapshot_ativo": run_id, "stats": state.stats}
