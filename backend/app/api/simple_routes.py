"""API simplificada: importação Excel + sincronização SGT em memória."""

from __future__ import annotations

from datetime import date
from threading import Lock

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile

from app.core.config import Settings, get_settings
from app.services.deadline import compute_deadline, today_sao_paulo
from app.services.sgt_client import SgtApiError, SgtAuthError, SgtClient
from app.services.sgt_sync import sync_from_sgt
from app.services.simple_excel import load_workbook_bytes
from app.services.simple_store import (
    UNASSIGNED_EMPLOYEE_ID,
    AttendanceDetail,
    CompanyCard,
    clear_state,
    get_state,
    set_state,
)

router = APIRouter()

_XLSX_MAGIC = b"PK"  # ZIP container used by .xlsx
_import_lock = Lock()
_sync_lock = Lock()


def _serialize_attendance(a: AttendanceDetail, *, today: date | None = None) -> dict:
    prazo = compute_deadline(a.data_execucao, a.porte, today=today)
    return {
        "atendimento_id": a.atendimento_id,
        "porte": a.porte or "Não informado",
        "data_execucao": a.data_execucao,
        "data_execucao_label": (
            a.data_execucao if a.data_execucao else "Data de execução não informada"
        ),
        "status": a.status,
        "produto_nacional": a.produto_nacional,
        "sem_consultor": bool(a.sem_consultor),
        "shared": bool(a.shared),
        "responsavel_estimado_id": a.responsavel_estimado_id or a.ultimo_consultor_id,
        "responsavel_estimado_nome": a.responsavel_estimado_nome or a.ultimo_consultor_nome,
        "ultimo_consultor_id": a.ultimo_consultor_id or a.responsavel_estimado_id,
        "ultimo_consultor_nome": a.ultimo_consultor_nome or a.responsavel_estimado_nome,
        "participantes": [{"id": p.id, "nome": p.nome} for p in a.participantes],
        "prazo": prazo,
    }


def _serialize_company(c: CompanyCard, *, today: date | None = None) -> dict:
    atendimentos = [_serialize_attendance(a, today=today) for a in c.atendimentos]
    return {
        "company_key": c.company_key,
        "nome": c.nome,
        "porte": c.porte or "Não informado",
        "shared": c.shared,
        "atendimentos_count": len(atendimentos),
        "atendimentos": atendimentos,
    }


@router.get("/health")
def health() -> dict:
    """Health check público, sem dados da planilha."""
    return {"status": "ok"}


@router.get("/status")
def status(settings: Settings = Depends(get_settings)) -> dict:
    state = get_state()
    return {
        "loaded": bool(state.source_filename),
        "source_filename": state.source_filename,
        "source_kind": state.source_kind,
        "synced_at": state.synced_at,
        "stats": state.stats,
        "funcionarios": len(state.employees),
        "sgt_configured": settings.has_sgt_token,
        "shared_memory": True,
        "note": (
            "Os dados ficam apenas em memória e são compartilhados por todos os visitantes. "
            "Uma reinicialização da API exige nova importação Excel ou sincronização SGT."
        ),
    }


@router.post("/import")
async def import_excel(
    file: UploadFile = File(...),
    settings: Settings = Depends(get_settings),
) -> dict:
    name = (file.filename or "").strip() or "planilha.xlsx"
    lower = name.lower()
    if not lower.endswith(".xlsx"):
        raise HTTPException(status_code=400, detail="Envie um arquivo Excel no formato .xlsx.")

    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="Arquivo vazio.")
    if len(raw) > settings.max_upload_bytes:
        raise HTTPException(
            status_code=400,
            detail=f"Arquivo excede o limite de {settings.max_upload_mb} MB.",
        )
    if not raw.startswith(_XLSX_MAGIC):
        raise HTTPException(status_code=400, detail="Arquivo inválido. Esperado um .xlsx válido.")

    if not _import_lock.acquire(blocking=False):
        raise HTTPException(
            status_code=409,
            detail="Já existe uma importação em andamento. Aguarde a conclusão.",
        )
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
        set_state(state)
    finally:
        _import_lock.release()

    return {
        "ok": True,
        "message": "Importação concluída. Os dados anteriores foram substituídos.",
        "source_filename": state.source_filename,
        "source_kind": state.source_kind,
        "stats": state.stats,
    }


@router.post("/sync/sgt")
def sync_sgt(settings: Settings = Depends(get_settings)) -> dict:
    """Sincroniza atendimentos e consultores a partir da API de integração SGT."""
    if not settings.has_sgt_token:
        raise HTTPException(
            status_code=503,
            detail="Integração SGT não configurada (SGT_INTEGRATION_TOKEN ausente).",
        )

    if not _sync_lock.acquire(blocking=False):
        raise HTTPException(
            status_code=409,
            detail="Já existe uma sincronização SGT em andamento. Aguarde a conclusão.",
        )
    try:
        client = SgtClient(
            settings.sgt_integration_token or "",
            base_url=settings.sgt_api_base_url,
            timeout=settings.sgt_http_timeout,
            page_limit=settings.sgt_page_limit,
        )
        try:
            state = sync_from_sgt(client)
        except SgtAuthError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        except SgtApiError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        set_state(state)
    finally:
        _sync_lock.release()

    return {
        "ok": True,
        "message": "Sincronização SGT concluída. Os dados anteriores foram substituídos.",
        "source_filename": state.source_filename,
        "source_kind": state.source_kind,
        "synced_at": state.synced_at,
        "stats": state.stats,
    }


@router.delete("/data")
def clear_data() -> dict:
    clear_state()
    return {"ok": True, "message": "Dados em memória removidos."}


@router.get("/funcionarios")
def list_funcionarios(q: str | None = None) -> dict:
    state = get_state()
    items = state.employees
    if q and q.strip():
        needle = q.strip().lower()
        items = [e for e in items if needle in e.nome.lower()]
    return {
        "loaded": bool(state.source_filename),
        "source_filename": state.source_filename,
        "source_kind": state.source_kind,
        "synced_at": state.synced_at,
        "items": [
            {
                "id": e.id,
                "nome": e.nome,
                "sem_consultor": e.id == UNASSIGNED_EMPLOYEE_ID,
                # Empresas distintas já filtradas (produto + Aceito/Em execução).
                "empresas_count": len(state.companies_by_employee.get(e.id, [])),
            }
            for e in items
        ],
    }


@router.get("/funcionarios/{employee_id}/empresas")
def list_empresas(employee_id: str) -> dict:
    state = get_state()
    employee = next((e for e in state.employees if e.id == employee_id), None)
    if not employee:
        raise HTTPException(status_code=404, detail="Funcionário não encontrado.")
    companies = state.companies_by_employee.get(employee_id, [])
    today = today_sao_paulo()
    return {
        "funcionario": {
            "id": employee.id,
            "nome": employee.nome,
            "sem_consultor": employee.id == UNASSIGNED_EMPLOYEE_ID,
            "empresas_count": len(companies),
        },
        "referencia": today.isoformat(),
        "timezone": "America/Sao_Paulo",
        "items": [_serialize_company(c, today=today) for c in companies],
    }
