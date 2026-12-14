"""API simplificada: importação Excel + sincronização SGT em memória."""

from __future__ import annotations

import logging
import time
from datetime import date
from threading import Lock

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile

from app.core.config import Settings, get_settings
from app.services.attendance_hours import (
    build_attendance_hours_payload,
    hours_consumed_by_attendance,
)
from app.services.consultant_cards import API_BUILD_ID, build_consultant_cards
from app.services.deadline import compute_deadline, today_sao_paulo
from app.services.irregularity import company_irregularity_sort_key
from app.services.product_catalog import default_selected_ids
from app.services.service_groups import (
    SERVICE_GROUPS,
    count_attendances_for_group,
    count_eligible_attendances,
    count_unclassified_attendances,
    default_selected_group_ids,
    group_to_dict,
    groups_for_attendance,
    known_group_ids,
    product_counts_for_scope,
    product_with_groups_dict,
    products_for_group,
)
from app.services.sgt_client import SgtApiError, SgtAuthError, SgtClient
from app.services.sgt_sync import sync_from_sgt
from app.services.simple_excel import load_workbook_bytes
from app.services.simple_store import (
    UNASSIGNED_EMPLOYEE_ID,
    AttendanceDetail,
    CompanyCard,
    clear_state,
    count_companies_for_employee,
    employee_matches_query,
    filter_companies_by_name_query,
    filter_companies_for_view,
    get_state,
    product_ids_in_catalog,
    products_by_id_map,
    set_state,
)
from app.services.sync_guard import sync_guard, sync_status_payload

logger = logging.getLogger(__name__)

router = APIRouter()

_XLSX_MAGIC = b"PK"  # ZIP container used by .xlsx
_import_lock = Lock()


def _serialize_attendance(
    a: AttendanceDetail,
    *,
    today: date | None = None,
    products_by_id: dict | None = None,
    consumed_by_atd: dict[str, tuple[float | None, str]] | None = None,
    source_kind: str | None = None,
) -> dict:
    prazo = compute_deadline(a.data_execucao, a.porte, today=today)
    grupos = [
        {"id": g.id, "nome": g.nome}
        for g in groups_for_attendance(a, products_by_id=products_by_id)
    ]
    if consumed_by_atd is not None and a.atendimento_id in consumed_by_atd:
        consumidas, hours_status = consumed_by_atd[a.atendimento_id]
    elif consumed_by_atd is not None:
        consumidas, hours_status = 0.0, "no_launches"
    else:
        consumidas, hours_status = None, "unavailable"
    horas = build_attendance_hours_payload(
        a.porte,
        consumidas=consumidas,
        hours_status=hours_status,
        source_kind=source_kind,
    )
    return {
        "atendimento_id": a.atendimento_id,
        "porte": a.porte or "Não informado",
        "data_execucao": a.data_execucao,
        "data_execucao_label": (
            a.data_execucao if a.data_execucao else "Data de execução não informada"
        ),
        "status": a.status,
        "produto_nacional": a.produto_nacional,
        "produto_id": a.produto_id,
        "titulo": a.titulo,
        "sem_consultor": bool(a.sem_consultor),
        "shared": bool(a.shared),
        "responsavel_estimado_id": a.responsavel_estimado_id or a.ultimo_consultor_id,
        "responsavel_estimado_nome": a.responsavel_estimado_nome or a.ultimo_consultor_nome,
        "ultimo_consultor_id": a.ultimo_consultor_id or a.responsavel_estimado_id,
        "ultimo_consultor_nome": a.ultimo_consultor_nome or a.responsavel_estimado_nome,
        "participantes": [{"id": p.id, "nome": p.nome} for p in a.participantes],
        "grupos": grupos,
        "nao_classificado": len(grupos) == 0,
        "prazo": prazo,
        "horas": horas,
    }


def _serialize_company(
    c: CompanyCard,
    *,
    today: date | None = None,
    products_by_id: dict | None = None,
    consumed_by_atd: dict[str, tuple[float | None, str]] | None = None,
    source_kind: str | None = None,
) -> dict:
    atendimentos = [
        _serialize_attendance(
            a,
            today=today,
            products_by_id=products_by_id,
            consumed_by_atd=consumed_by_atd,
            source_kind=source_kind,
        )
        for a in c.atendimentos
    ]
    return {
        "company_key": c.company_key,
        "nome": c.nome,
        "cnpj": c.cnpj,
        "cliente_id": c.cliente_id,
        "porte": c.porte or "Não informado",
        "shared": c.shared,
        "atendimentos_count": len(atendimentos),
        "atendimentos": atendimentos,
    }


def _parse_product_filter(produto: list[str] | None) -> set[str] | None:
    """Interpreta query de produtos. None=sem filtro; set vazio=nenhum."""
    if produto is None:
        return None
    cleaned = [p.strip() for p in produto if p is not None and str(p).strip()]
    if not cleaned:
        return set()
    state = get_state()
    # Sem dados carregados: não 400 — retorna vazio (API reiniciou / ainda sem sync).
    if not state.source_filename:
        return set()
    known = product_ids_in_catalog(state)
    if not known:
        return set()
    unknown = sorted({p for p in cleaned if p not in known})
    if unknown:
        raise HTTPException(
            status_code=400,
            detail=f"Produto(s) inválido(s) ou inexistente(s) no catálogo: {', '.join(unknown)}",
        )
    return set(cleaned)


def _parse_group_filter(grupo: list[str] | None) -> set[str] | None:
    """Interpreta query de grupos. None=sem filtro; set vazio=nenhum."""
    if grupo is None:
        return None
    cleaned = [g.strip() for g in grupo if g is not None and str(g).strip()]
    if not cleaned:
        return set()
    known = known_group_ids()
    unknown = sorted({g for g in cleaned if g not in known})
    if unknown:
        raise HTTPException(
            status_code=400,
            detail=f"Grupo(s) inválido(s): {', '.join(unknown)}",
        )
    return set(cleaned)


def _run_sgt_sync_job(settings: Settings) -> None:
    """Executa a sincronização em background, sempre liberando o lock no finally."""
    error_msg: str | None = None
    try:
        sync_guard.heartbeat("Conectando à API SGT…")
        deadline = time.monotonic() + float(settings.sgt_sync_max_seconds)
        with SgtClient(
            settings.sgt_integration_token or "",
            base_url=settings.sgt_api_base_url,
            timeout=settings.sgt_http_timeout,
            page_limit=settings.sgt_page_limit,
            deadline_monotonic=deadline,
        ) as client:
            # Estado novo montado isoladamente; só publica no sucesso.
            state = sync_from_sgt(client, on_progress=sync_guard.heartbeat)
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
    except Exception as exc:  # noqa: BLE001 — captura para liberar lock
        error_msg = f"Falha inesperada na sincronização SGT: {exc.__class__.__name__}"
        logger.exception("SGT sync unexpected error")
    finally:
        sync_guard.release(error=error_msg)


@router.get("/health")
def health() -> dict:
    """Health check público, sem dados da planilha."""
    return {"status": "ok", "api_build": API_BUILD_ID}


@router.get("/meta")
def meta() -> dict:
    """Versão e capacidades — usado para validar deploy."""
    import os

    return {
        "api_build": API_BUILD_ID,
        "git_commit": os.getenv("RENDER_GIT_COMMIT"),
        "features": {
            "funcionarios_catalogo": True,
            "funcionarios_cards": True,
            "carga_diaria": True,
            "horas_por_atendimento": True,
        },
    }


@router.get("/status")
def status(settings: Settings = Depends(get_settings)) -> dict:
    state = get_state()
    products = products_by_id_map(state)
    nao_classificados = (
        count_unclassified_attendances(
            state.companies_by_employee, products_by_id=products
        )
        if state.source_filename
        else 0
    )
    payload = {
        "loaded": bool(state.source_filename),
        "source_filename": state.source_filename,
        "source_kind": state.source_kind,
        "synced_at": state.synced_at,
        "stats": state.stats,
        "funcionarios": len(state.employees),
        "produtos": len(state.products),
        "produtos_com_atendimento": sum(1 for p in state.products if p.atendimentos_count > 0),
        "atendimentos_nao_classificados": nao_classificados,
        "hierarquia": "grupo > projeto > consultor > empresa > atendimento",
        "sgt_configured": settings.has_sgt_token,
        "shared_memory": True,
        "single_instance_required": True,
        "note": (
            "Os dados ficam em memória e são compartilhados por todos os visitantes. "
            "Filtros de grupos e produtos são por navegador e não alteram o estado global. "
            "Grupos usam união; combinação com produtos usa interseção. "
            "Navegação gerencial recomendada: Grupo → Projeto → Consultor → Empresa → Atendimento. "
            "A sincronização SGT é operação única do sistema. "
            "Manter uma única instância do backend. "
            "Reinício da API exige nova importação Excel ou sincronização SGT."
        ),
    }
    payload.update(sync_status_payload())
    payload["api_build"] = API_BUILD_ID
    return payload


@router.get("/produtos")
def list_produtos(
    grupo: list[str] | None = Query(default=None),
) -> dict:
    """Catálogo de produtos com pelo menos um atendimento elegível.

    Produtos com zero atendimentos permanecem no estado interno/classificação,
    mas não entram na listagem da UI. Cada item expõe o nome original do SGT e
    os grupos oficiais associados (podem ser vários). Query opcional `grupo`
    restringe aos projetos com atendimentos nesses grupos (união) e define
    `atendimentos_count` pelo mesmo conjunto elegível da listagem.
    """
    state = get_state()
    selected_groups = _parse_group_filter(grupo)
    products_by_id = products_by_id_map(state)
    visible = [p for p in state.products if p.atendimentos_count > 0]
    scoped_counts: dict[str, int] | None = None
    if selected_groups is not None:
        if len(selected_groups) == 0:
            visible = []
            scoped_counts = {}
        else:
            scoped_counts = product_counts_for_scope(
                state.companies_by_employee,
                selected_group_ids=selected_groups,
                products_by_id=products_by_id,
            )
            visible = [p for p in visible if scoped_counts.get(p.id, 0) > 0]
    items = []
    for product in visible:
        payload = product_with_groups_dict(product)
        if scoped_counts is not None:
            # Contagem no escopo dos grupos = listagem com os mesmos filtros.
            payload["atendimentos_count"] = scoped_counts.get(product.id, 0)
            payload["contagem_escopo"] = "grupos_selecionados"
        else:
            payload["contagem_escopo"] = "catalogo_elegivel"
        items.append(payload)
    return {
        "loaded": bool(state.source_filename),
        "source_kind": state.source_kind,
        "source": "integracao-produto-nacional" if state.source_kind == "sgt" else "planilha",
        "source_endpoint_referencia": "/integracao-produto-nacional",
        "default_selected_ids": default_selected_ids(visible),
        "grupo_ids": sorted(selected_groups) if selected_groups is not None else None,
        "atendimentos_no_escopo": (
            count_eligible_attendances(
                state.companies_by_employee,
                selected_group_ids=selected_groups,
                selected_product_ids=None,
                products_by_id=products_by_id,
            )
            if selected_groups is not None and state.source_filename
            else None
        ),
        "items": items,
        **sync_status_payload(),
    }


@router.get("/grupos")
def list_grupos() -> dict:
    """Nove grupos oficiais com projetos e hierarquia gerencial."""
    state = get_state()
    products = products_by_id_map(state)
    items = []
    for g in SERVICE_GROUPS:
        produtos = products_for_group(
            g.id,
            state.products,
            state.companies_by_employee,
            products_by_id=products,
        )
        items.append(
            group_to_dict(
                g,
                atendimentos_count=count_attendances_for_group(
                    state.companies_by_employee,
                    g.id,
                    products_by_id=products,
                ),
                produtos=produtos,
            )
        )
    return {
        "loaded": bool(state.source_filename),
        "source_kind": state.source_kind,
        "default_selected_ids": default_selected_group_ids(),
        "hierarquia": "grupo > projeto > consultor > empresa > atendimento",
        "combinacao": {
            "grupos": "uniao",
            "produtos": "intersecao_com_grupos",
            "selecao_vazia": "nenhum_atendimento",
        },
        "atendimentos_nao_classificados": count_unclassified_attendances(
            state.companies_by_employee, products_by_id=products
        )
        if state.source_filename
        else 0,
        "items": items,
        **sync_status_payload(),
    }


@router.post("/import")
async def import_excel(
    file: UploadFile = File(...),
    settings: Settings = Depends(get_settings),
) -> dict:
    if sync_guard.snapshot().running:
        raise HTTPException(
            status_code=409,
            detail="Há uma sincronização SGT em andamento. Aguarde a conclusão antes de importar.",
        )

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

    visible_products = [p for p in state.products if p.atendimentos_count > 0]
    return {
        "ok": True,
        "message": "Importação concluída. Os dados anteriores foram substituídos.",
        "source_filename": state.source_filename,
        "source_kind": state.source_kind,
        "stats": state.stats,
        "default_selected_ids": default_selected_ids(visible_products),
    }


@router.post("/sync/sgt")
def sync_sgt(settings: Settings = Depends(get_settings)) -> dict:
    """Inicia sincronização SGT em background (evita timeout de proxy/HTTP)."""
    if not settings.has_sgt_token:
        raise HTTPException(
            status_code=503,
            detail="Integração SGT não configurada (SGT_INTEGRATION_TOKEN ausente).",
        )

    if _import_lock.locked():
        raise HTTPException(
            status_code=409,
            detail="Há uma importação Excel em andamento. Aguarde a conclusão antes de sincronizar.",
        )

    # Atualiza prazo de reclaim conforme configuração atual.
    sync_guard._max_age_seconds = float(settings.sgt_sync_max_seconds)  # noqa: SLF001

    if not sync_guard.try_acquire(progress="Fila de sincronização SGT iniciada…"):
        snap = sync_guard.snapshot()
        detail = "Já existe uma sincronização SGT em andamento. Aguarde a conclusão."
        if snap.progress:
            detail = f"{detail} Progresso: {snap.progress}"
        if snap.elapsed_seconds is not None:
            detail = f"{detail} (há {int(snap.elapsed_seconds)}s)."
        raise HTTPException(status_code=409, detail=detail)

    sync_guard.run_in_background(lambda: _run_sgt_sync_job(settings))
    return {
        "ok": True,
        "accepted": True,
        "message": (
            "Sincronização SGT iniciada em segundo plano. "
            "Acompanhe o progresso; os dados serão atualizados ao concluir."
        ),
        **sync_status_payload(),
    }


@router.delete("/data")
def clear_data() -> dict:
    clear_state()
    return {"ok": True, "message": "Dados em memória removidos."}


@router.get("/funcionarios/catalogo")
def list_funcionarios_catalogo() -> dict:
    """Todos os responsáveis com atendimento elegível, sem filtro de grupo/projeto."""
    state = get_state()
    items = []
    for e in state.employees:
        empresas_count = count_companies_for_employee(
            state,
            e.id,
            None,
            selected_group_ids=None,
        )
        if empresas_count == 0:
            continue
        items.append(
            {
                "id": e.id,
                "nome": e.nome,
                "sem_consultor": e.id == UNASSIGNED_EMPLOYEE_ID,
                "empresas_count": empresas_count,
            }
        )
    items.sort(key=lambda row: (row["sem_consultor"], str(row["nome"]).casefold()))
    return {
        "loaded": bool(state.source_filename),
        "source_kind": state.source_kind,
        "items": items,
        **sync_status_payload(),
    }


@router.get("/funcionarios/cards")
def list_consultant_cards(
    q: str | None = None,
    produto: list[str] | None = Query(default=None),
    grupo: list[str] | None = Query(default=None),
) -> dict:
    """Cards segmentados por projeto com horas apropriadas (lançamentos SGT)."""
    state = get_state()
    selected = _parse_product_filter(produto)
    selected_groups = _parse_group_filter(grupo)
    payload = build_consultant_cards(
        state,
        selected_group_ids=selected_groups,
        selected_product_ids=selected,
        query=q,
    )
    return {
        "loaded": bool(state.source_filename),
        "source_filename": state.source_filename,
        "source_kind": state.source_kind,
        "synced_at": state.synced_at,
        "produto_ids": sorted(selected) if selected is not None else None,
        "grupo_ids": sorted(selected_groups) if selected_groups is not None else None,
        **payload,
        **sync_status_payload(),
    }


@router.get("/funcionarios")
def list_funcionarios(
    q: str | None = None,
    produto: list[str] | None = Query(default=None),
    grupo: list[str] | None = Query(default=None),
) -> dict:
    state = get_state()
    selected = _parse_product_filter(produto)
    selected_groups = _parse_group_filter(grupo)
    items = [
        e
        for e in state.employees
        if employee_matches_query(
            state,
            e,
            q,
            selected_product_ids=selected,
            selected_group_ids=selected_groups,
        )
    ]

    serialized = []
    for e in items:
        # Contagem oficial no escopo grupo/projeto — a pesquisa por nome não altera.
        empresas_count = count_companies_for_employee(
            state,
            e.id,
            selected,
            selected_group_ids=selected_groups,
        )
        if (selected is not None or selected_groups is not None) and empresas_count == 0:
            continue
        serialized.append(
            {
                "id": e.id,
                "nome": e.nome,
                "sem_consultor": e.id == UNASSIGNED_EMPLOYEE_ID,
                "empresas_count": empresas_count,
            }
        )

    return {
        "loaded": bool(state.source_filename),
        "source_filename": state.source_filename,
        "source_kind": state.source_kind,
        "synced_at": state.synced_at,
        "produto_ids": sorted(selected) if selected is not None else None,
        "grupo_ids": sorted(selected_groups) if selected_groups is not None else None,
        "items": serialized,
        **sync_status_payload(),
    }


@router.get("/funcionarios/{employee_id}/empresas")
def list_empresas(
    employee_id: str,
    q: str | None = None,
    produto: list[str] | None = Query(default=None),
    grupo: list[str] | None = Query(default=None),
) -> dict:
    state = get_state()
    employee = next((e for e in state.employees if e.id == employee_id), None)
    if not employee:
        raise HTTPException(status_code=404, detail="Funcionário não encontrado.")
    selected = _parse_product_filter(produto)
    selected_groups = _parse_group_filter(grupo)
    products = products_by_id_map(state)
    companies = filter_companies_for_view(
        state.companies_by_employee.get(employee_id, []),
        selected_group_ids=selected_groups,
        selected_product_ids=selected,
        products_by_id=products,
    )
    # Contagem no escopo grupo/projeto (antes da pesquisa textual).
    scoped_count = len(companies)
    companies = filter_companies_by_name_query(companies, q)
    today = today_sao_paulo()
    companies = sorted(
        companies,
        key=lambda c: (
            *company_irregularity_sort_key(c.atendimentos, today=today),
            c.nome.casefold(),
        ),
    )
    atd_ids = {
        a.atendimento_id for c in companies for a in c.atendimentos
    }
    consumed_by_atd = hours_consumed_by_attendance(
        state.production_launches,
        atendimento_ids=atd_ids,
    )
    return {
        "funcionario": {
            "id": employee.id,
            "nome": employee.nome,
            "sem_consultor": employee.id == UNASSIGNED_EMPLOYEE_ID,
            "empresas_count": scoped_count,
        },
        "referencia": today.isoformat(),
        "timezone": "America/Sao_Paulo",
        "produto_ids": sorted(selected) if selected is not None else None,
        "grupo_ids": sorted(selected_groups) if selected_groups is not None else None,
        "items": [
            _serialize_company(
                c,
                today=today,
                products_by_id=products,
                consumed_by_atd=consumed_by_atd,
                source_kind=state.source_kind,
            )
            for c in companies
        ],
    }
