from __future__ import annotations

import tempfile
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.api.deps import parse_filters
from app.core.config import get_settings
from app.core.security import require_admin
from app.db.session import get_db
from app.models.entities import Atendimento, Consultor, ImportBatch, MetricDefinition
from app.services.directory import DirectoryService
from app.services.excel_importer import ExcelImportService
from app.services.metrics import MetricFilters, MetricsService
from app.services.metric_catalog import ensure_metric_definitions

router = APIRouter()

# in-memory preview cache for commit step (local R1)
_PREVIEW_CACHE: dict[str, object] = {}


@router.get("/health")
def health():
    return {"status": "ok", "app": get_settings().app_name, "version": "1.0.0"}


@router.get("/meta")
def meta(db: Session = Depends(get_db)):
    ensure_metric_definitions(db)
    settings = get_settings()
    current = db.scalar(select(ImportBatch).where(ImportBatch.is_current.is_(True)))
    return {
        "active_statuses": sorted(settings.active_status_set),
        "stalled_days_threshold": settings.stalled_days_threshold,
        "current_import": None
        if not current
        else {
            "id": current.id,
            "uuid": current.uuid,
            "filename": current.original_filename,
            "imported_at": current.imported_at.isoformat(),
            "hash": current.file_hash_sha256,
            "rows_found": current.rows_found,
        },
        "methodology_notes": [
            "Carteira ativa provisória: Aceito/Em execução + Aceito/Contratado.",
            "Snapshots medem mudanças entre importações, não histórico real de eventos.",
            "Produção/receita são agregadas por atendimento.",
            "Sem ranking individual de produtividade.",
        ],
    }


@router.post("/imports/preview")
async def import_preview(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    _: None = Depends(require_admin),
):
    if not file.filename or not file.filename.lower().endswith(".xlsx"):
        raise HTTPException(400, "Envie um arquivo .xlsx válido.")
    settings = get_settings()
    tmp_dir = settings.upload_dir / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = tmp_dir / f"{uuid.uuid4()}_{Path(file.filename).name}"
    content = await file.read()
    if len(content) > 50 * 1024 * 1024:
        raise HTTPException(400, "Arquivo excede 50MB.")
    tmp_path.write_bytes(content)
    service = ExcelImportService(db)
    preview = service.preview(tmp_path, file.filename)
    preview_id = str(uuid.uuid4())
    _PREVIEW_CACHE[preview_id] = preview
    friendly_issues = [
        {
            "severity": i.severity,
            "titulo": {
                "missing_atendimentos": "Planilha incompleta",
                "missing_columns": "Colunas obrigatórias ausentes",
                "null_ids": "Atendimentos sem identificação",
                "duplicate_ids": "Identificadores duplicados",
                "inverted_negociacao_aceitacao": "Datas de negociação/aceitação inconsistentes",
                "multi_consultores": "Atendimentos com vários funcionários",
                "unrecognized_consultores": "Funcionários novos na planilha",
                "future_real_dates": "Datas futuras indevidas",
                "missing_sheets": "Algumas abas não foram encontradas",
            }.get(i.code, i.code),
            "message": i.message,
            "recommendation": i.recommendation,
        }
        for i in preview.issues
    ]
    return {
        "preview_id": preview_id,
        "original_filename": preview.original_filename,
        "file_hash": preview.file_hash,
        "identical_hash_seen_before": preview.identical_hash_seen_before,
        "sheets_found": preview.sheets_found,
        "missing_sheets": preview.missing_sheets,
        "rows_found": preview.rows_found,
        "rows_valid": preview.rows_valid,
        "rows_invalid": preview.rows_invalid,
        "issues": [i.__dict__ for i in preview.issues],
        "friendly": {
            "titulo": "Resumo da planilha",
            "pode_importar": bool(preview.summary.get("can_commit")),
            "atendimentos_encontrados": preview.rows_found,
            "arquivo_ja_importado": preview.identical_hash_seen_before,
            "estrutura_compativel": bool(preview.summary.get("can_commit")),
            "problemas": friendly_issues,
            "mensagem": (
                "Tudo certo para atualizar os dados."
                if preview.summary.get("can_commit")
                else "Corrija os problemas indicados antes de confirmar."
            ),
        },
        "summary": preview.summary,
    }


@router.post("/imports/commit")
def import_commit(
    preview_id: str = Form(...),
    force_duplicate_hash: bool = Form(False),
    db: Session = Depends(get_db),
    _: None = Depends(require_admin),
):
    preview = _PREVIEW_CACHE.get(preview_id)
    if not preview:
        raise HTTPException(404, "Pré-visualização expirada ou inexistente. Envie o arquivo novamente.")
    service = ExcelImportService(db)
    try:
        batch = service.commit(preview, force_duplicate_hash=force_duplicate_hash)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    _PREVIEW_CACHE.pop(preview_id, None)
    return {
        "id": batch.id,
        "uuid": batch.uuid,
        "filename": batch.original_filename,
        "hash": batch.file_hash_sha256,
        "rows_found": batch.rows_found,
        "imported_at": batch.imported_at.isoformat(),
        "identical_hash_seen_before": batch.identical_hash_seen_before,
    }


@router.get("/imports")
def list_imports(db: Session = Depends(get_db)):
    batches = db.scalars(select(ImportBatch).order_by(ImportBatch.imported_at.desc())).all()
    return [
        {
            "id": b.id,
            "uuid": b.uuid,
            "filename": b.original_filename,
            "imported_at": b.imported_at.isoformat(),
            "hash": b.file_hash_sha256,
            "rows_found": b.rows_found,
            "rows_valid": b.rows_valid,
            "rows_invalid": b.rows_invalid,
            "status": b.status,
            "is_current": b.is_current,
            "identical_hash_seen_before": b.identical_hash_seen_before,
            "validation_summary": b.validation_summary,
        }
        for b in batches
    ]


@router.get("/imports/{import_id}/diffs")
def import_diffs(import_id: int, db: Session = Depends(get_db)):
    batch = db.get(ImportBatch, import_id)
    if not batch:
        raise HTTPException(404, "Importação não encontrada.")
    return MetricsService(db).import_diffs(import_id)


@router.get("/metrics/overview")
def metrics_overview(filters: MetricFilters = Depends(parse_filters), db: Session = Depends(get_db)):
    return MetricsService(db).overview(filters)


@router.get("/metrics/funnel")
def metrics_funnel(filters: MetricFilters = Depends(parse_filters), db: Session = Depends(get_db)):
    return MetricsService(db).funnel(filters)


@router.get("/metrics/deadlines")
def metrics_deadlines(filters: MetricFilters = Depends(parse_filters), db: Session = Depends(get_db)):
    return MetricsService(db).deadline_stats(filters)


@router.get("/metrics/production")
def metrics_production(filters: MetricFilters = Depends(parse_filters), db: Session = Depends(get_db)):
    return MetricsService(db).production_revenue(filters)


@router.get("/metrics/consultores")
def metrics_consultores(
    mode: str = Query(default="integral", pattern="^(integral|rateado)$"),
    filters: MetricFilters = Depends(parse_filters),
    db: Session = Depends(get_db),
):
    return MetricsService(db).consultores(filters, mode=mode)


@router.get("/metrics/quality")
def metrics_quality(import_batch_id: int | None = None, db: Session = Depends(get_db)):
    return MetricsService(db).quality(import_batch_id)


@router.get("/metrics/definitions")
def metric_definitions(db: Session = Depends(get_db)):
    ensure_metric_definitions(db)
    rows = db.scalars(select(MetricDefinition).order_by(MetricDefinition.code)).all()
    return [
        {
            "code": r.code,
            "name": r.name,
            "description": r.description,
            "formula": r.formula,
            "unit": r.unit,
            "version": r.version,
            "priority": r.priority,
            "limitations": r.limitations,
            "inclusion_rules": r.inclusion_rules,
            "exclusion_rules": r.exclusion_rules,
        }
        for r in rows
    ]


@router.get("/atendimentos")
def list_atendimentos(
    q: str | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=200),
    filters: MetricFilters = Depends(parse_filters),
    db: Session = Depends(get_db),
):
    service = MetricsService(db)
    items = service.list_atendimentos(filters)
    # ensure empresa relationship loaded
    ids = [a.id for a in items]
    if ids:
        loaded = {
            a.id: a
            for a in db.scalars(
                select(Atendimento).options(selectinload(Atendimento.empresa)).where(Atendimento.id.in_(ids))
            )
        }
        items = [loaded.get(a.id, a) for a in items]
    if q:
        ql = q.lower()
        items = [
            a
            for a in items
            if ql in (a.external_id or "").lower()
            or ql in (a.produto_nome or "").lower()
            or ql in (a.status or "").lower()
            or ql in (a.consultores_raw or "").lower()
            or ql in ((a.empresa.nome if a.empresa else "") or "").lower()
        ]
    total = len(items)
    start = (page - 1) * page_size
    page_items = items[start : start + page_size]
    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "items": [_atendimento_dict(a) for a in page_items],
    }


@router.get("/atendimentos/{external_id}")
def get_atendimento(external_id: str, db: Session = Depends(get_db)):
    a = db.scalar(
        select(Atendimento)
        .options(selectinload(Atendimento.consultores), selectinload(Atendimento.empresa))
        .where(Atendimento.external_id == external_id)
    )
    if not a:
        raise HTTPException(404, "Atendimento não encontrado.")
    return _atendimento_dict(a, detail=True)


@router.get("/consultores")
def list_consultores(db: Session = Depends(get_db)):
    rows = db.scalars(select(Consultor).order_by(Consultor.nome)).all()
    return [
        {
            "id": c.id,
            "nome": c.nome,
            "status": c.status,
            "regional": c.regional,
            "unidade": c.unidade,
            "source": c.source,
        }
        for c in rows
    ]


@router.get("/funcionarios")
def list_funcionarios(
    q: str | None = None,
    sort: str = Query(default="nome"),
    db: Session = Depends(get_db),
):
    return {"items": DirectoryService(db).list_funcionarios(q=q, sort=sort)}


@router.get("/funcionarios/{consultor_id}")
def get_funcionario(consultor_id: int, db: Session = Depends(get_db)):
    detail = DirectoryService(db).funcionario_detail(consultor_id)
    if not detail:
        raise HTTPException(404, "Funcionário não encontrado.")
    return detail


@router.get("/empresas")
def list_empresas(
    q: str | None = None,
    sort: str = Query(default="nome"),
    db: Session = Depends(get_db),
):
    return {"items": DirectoryService(db).list_empresas(q=q, sort=sort)}


@router.get("/empresas/{empresa_id}")
def get_empresa(empresa_id: int, db: Session = Depends(get_db)):
    detail = DirectoryService(db).empresa_detail(empresa_id)
    if not detail:
        raise HTTPException(404, "Empresa não encontrada.")
    return detail


@router.get("/filters/options")
def filter_options(db: Session = Depends(get_db)):
    items = db.scalars(select(Atendimento)).all()
    statuses = sorted({a.status for a in items if a.status})
    produtos = sorted({a.produto_nome for a in items if a.produto_nome})
    consultores = db.scalars(select(Consultor).order_by(Consultor.nome)).all()
    return {
        "statuses": statuses,
        "produtos": produtos,
        "consultores": [{"id": c.id, "nome": c.nome} for c in consultores],
    }


def _atendimento_dict(a: Atendimento, detail: bool = False) -> dict:
    empresa = a.empresa if "empresa" in a.__dict__ else None
    data = {
        "external_id": a.external_id,
        "empresa_id": a.empresa_id,
        "empresa_nome": empresa.nome if empresa else None,
        "status": a.status,
        "produto_nome": a.produto_nome,
        "regional": a.regional,
        "unidade": a.unidade,
        "data_emissao": a.data_emissao.isoformat() if a.data_emissao else None,
        "data_aceitacao": a.data_aceitacao.isoformat() if a.data_aceitacao else None,
        "data_execucao": a.data_execucao.isoformat() if a.data_execucao else None,
        "data_encerramento_tecnico": a.data_encerramento_tecnico.isoformat()
        if a.data_encerramento_tecnico
        else None,
        "data_conclusao": a.data_conclusao.isoformat() if a.data_conclusao else None,
        "data_conclusao_prevista": a.data_conclusao_prevista.isoformat()
        if a.data_conclusao_prevista
        else None,
        "data_cancelamento": a.data_cancelamento.isoformat() if a.data_cancelamento else None,
        "receita_prevista": a.receita_prevista,
        "receita_apropriada": a.receita_apropriada,
        "producao_prevista": a.producao_prevista,
        "producao_apropriada": a.producao_apropriada,
        "consultores_raw": a.consultores_raw,
        "has_multiple_consultores": a.has_multiple_consultores,
        "has_indicadores": a.has_indicadores,
        "has_inputs": a.has_inputs,
        "missing_in_current_import": a.missing_in_current_import,
    }
    if detail:
        data.update(
            {
                "proposta": a.proposta,
                "setor": a.setor,
                "comentario": a.comentario,
                "status_auditoria_dr": a.status_auditoria_dr,
                "status_auditoria_dn": a.status_auditoria_dn,
                "data_negociacao": a.data_negociacao.isoformat() if a.data_negociacao else None,
                "data_inicio_prevista": a.data_inicio_prevista.isoformat() if a.data_inicio_prevista else None,
            }
        )
    return data
