"""API pública de consulta (somente leitura, sem login).

Operações de escrita ficam em `admin_routes` e exigem o segredo administrativo.
"""

from __future__ import annotations

import logging
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query

from app.core.config import Settings, get_settings
from app.services.attendance_hours import build_attendance_hours_payload
from app.services.consultant_cards import (
    API_BUILD_ID,
    build_consultant_cards,
    eligible_attendance_ids,
)
from app.services.deadline import compute_deadline, today_sao_paulo
from app.services.financeiro import build_financeiro_payload
from app.services.hours_ledger import (
    HoursLedger,
    attendance_hours_breakdown,
    employee_hours_payload,
)
from app.services.irregularity import company_irregularity_sort_key
from app.services.management_indicators import (
    build_employee_indicators,
    build_management_indicators,
)
from app.services.persistence_runtime import get_runtime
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
from app.services.simple_store import (
    UNASSIGNED_EMPLOYEE_ID,
    AppState,
    AttendanceDetail,
    CompanyCard,
    count_companies_for_employee,
    employee_matches_query,
    filter_companies_by_name_query,
    filter_companies_for_view,
    get_state,
    product_ids_in_catalog,
    products_by_id_map,
)
from app.services.sync_guard import sync_status_payload

logger = logging.getLogger(__name__)

router = APIRouter()


def _serialize_attendance(
    a: AttendanceDetail,
    *,
    today: date | None = None,
    products_by_id: dict | None = None,
    consumed_by_atd: dict[str, tuple[float | None, str]] | None = None,
    source_kind: str | None = None,
    ledger: HoursLedger | None = None,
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
    if ledger is not None and source_kind == "sgt":
        horas.update(
            attendance_hours_breakdown(
                ledger.attendance(a.atendimento_id),
                colab_names=ledger.state.colab_names,
                colab_to_employee=ledger.colab_to_employee,
            )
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
    ledger: HoursLedger | None = None,
) -> dict:
    atendimentos = [
        _serialize_attendance(
            a,
            today=today,
            products_by_id=products_by_id,
            consumed_by_atd=consumed_by_atd,
            source_kind=source_kind,
            ledger=ledger,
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


def _persistence_payload() -> dict:
    runtime = get_runtime()
    if runtime is None:
        return {"modo": "memoria", "persistente": False}
    return runtime.status_payload()


@router.get("/health/live")
def health_live() -> dict:
    """Liveness para o health check do Render: não consulta o banco."""
    return {"status": "ok", "api_build": API_BUILD_ID}


@router.get("/health")
def health() -> dict:
    """Saúde da API e do banco (SELECT 1 real, timeout rígido, resultado em cache).

    Sempre HTTP 200 enquanto o processo responde: banco indisponível aparece em
    `banco_ok=false` / `banco.estado`, sem derrubar a API.
    """
    runtime = get_runtime()
    persist = _persistence_payload()
    if runtime is None or not runtime.enabled:
        banco = {"configurado": False, "acessivel": None, "estado": "nao_configurado", "latencia_ms": None}
    else:
        banco = runtime.check_database()
    return {
        "status": "ok",
        "api_build": API_BUILD_ID,
        "persistencia": persist.get("modo"),
        "banco_configurado": banco["configurado"],
        "banco_ok": banco["acessivel"],
        "banco": banco,
        "snapshot_carregado": persist.get("carregado"),
        "somente_leitura": persist.get("somente_leitura", False),
    }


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
            "carga_diaria_global": True,
            "horas_por_atendimento": True,
            "horas_responsavel_participante": True,
            "persistencia_postgres": True,
            "api_administrativa_protegida": True,
            "indicadores_gerenciais": True,
            "financeiro": True,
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
        "admin_configured": settings.admin_token_value is not None,
        "persistencia": _persistence_payload(),
        "sync_run_id": state.sync_run_id,
        "shared_memory": True,
        "single_instance_required": True,
        "note": (
            "Consulta pública sem login. Sincronização, importação e limpeza são operações "
            "administrativas protegidas. Com PostgreSQL configurado, os dados persistem entre "
            "reinícios; a memória é apenas cache do snapshot ativo. "
            "Filtros de grupos e produtos são por navegador e não alteram o estado global. "
            "Grupos usam união; combinação com produtos usa interseção. "
            "Manter uma única instância do backend."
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


MAX_PERIOD_DAYS = 3 * 366


def _parse_period(inicio: str | None, fim: str | None) -> tuple[date | None, date | None]:
    """Datas AAAA-MM-DD (America/Sao_Paulo), inclusivas; vazias = sem limite."""
    parsed: list[date | None] = []
    for name, raw in (("inicio", inicio), ("fim", fim)):
        text = (raw or "").strip()
        if not text:
            parsed.append(None)
            continue
        try:
            parsed.append(date.fromisoformat(text))
        except ValueError:
            raise HTTPException(status_code=400, detail=f"Data inválida em '{name}' (use AAAA-MM-DD).")
    start, end = parsed
    if start and end:
        if start > end:
            raise HTTPException(status_code=400, detail="'inicio' deve ser anterior ou igual a 'fim'.")
        if (end - start).days + 1 > MAX_PERIOD_DAYS:
            raise HTTPException(status_code=400, detail="Período máximo de 3 anos.")
    return start, end


@router.get("/indicadores")
def indicadores_gerenciais(
    produto: list[str] | None = Query(default=None),
    grupo: list[str] | None = Query(default=None),
    inicio: str | None = None,
    fim: str | None = None,
) -> dict:
    """Indicadores gerenciais agregados (visão geral, setores e funcionários)."""
    state = get_state()
    selected = _parse_product_filter(produto)
    selected_groups = _parse_group_filter(grupo)
    start, end = _parse_period(inicio, fim)
    payload = build_management_indicators(
        state,
        selected_group_ids=selected_groups,
        selected_product_ids=selected,
        inicio=start,
        fim=end,
        today=today_sao_paulo(),
    )
    return {
        **payload,
        "produto_ids": sorted(selected) if selected is not None else None,
        "grupo_ids": sorted(selected_groups) if selected_groups is not None else None,
        **sync_status_payload(),
    }


@router.get("/financeiro")
def financeiro(
    produto: list[str] | None = Query(default=None),
    grupo: list[str] | None = Query(default=None),
    inicio: str | None = None,
    fim: str | None = None,
) -> dict:
    """Receita/faturamento registrado e valores dos atendimentos informados pelo SGT."""
    state = get_state()
    selected = _parse_product_filter(produto)
    selected_groups = _parse_group_filter(grupo)
    start, end = _parse_period(inicio, fim)
    payload = build_financeiro_payload(
        state,
        selected_group_ids=selected_groups,
        selected_product_ids=selected,
        inicio=start,
        fim=end,
    )
    return {
        **payload,
        "produto_ids": sorted(selected) if selected is not None else None,
        "grupo_ids": sorted(selected_groups) if selected_groups is not None else None,
        **sync_status_payload(),
    }


@router.get("/indicadores/funcionarios/{employee_id}")
def indicadores_funcionario(
    employee_id: str,
    produto: list[str] | None = Query(default=None),
    grupo: list[str] | None = Query(default=None),
    inicio: str | None = None,
    fim: str | None = None,
) -> dict:
    """Detalhe gerencial de um funcionário: carga diária, evolução e atendimentos."""
    state = get_state()
    selected = _parse_product_filter(produto)
    selected_groups = _parse_group_filter(grupo)
    start, end = _parse_period(inicio, fim)
    payload = build_employee_indicators(
        state,
        employee_id,
        selected_group_ids=selected_groups,
        selected_product_ids=selected,
        inicio=start,
        fim=end,
        today=today_sao_paulo(),
    )
    if not payload.get("found"):
        raise HTTPException(status_code=404, detail="Funcionário não encontrado")
    return {
        **payload,
        "produto_ids": sorted(selected) if selected is not None else None,
        "grupo_ids": sorted(selected_groups) if selected_groups is not None else None,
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
    # Mesma fonte de horas dos cards: consumo do atendimento = responsável + participantes.
    detail_ledger = HoursLedger(state, atendimento_ids=atd_ids)
    consumed_by_atd = {
        atd: hours.total.value_status() for atd, hours in detail_ledger.by_attendance.items()
    }
    return {
        "funcionario": {
            "id": employee.id,
            "nome": employee.nome,
            "sem_consultor": employee.id == UNASSIGNED_EMPLOYEE_ID,
            "empresas_count": scoped_count,
            "horas_resumo": _employee_scope_hours(
                state, employee.id, selected_groups=selected_groups, selected_products=selected
            ),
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
                ledger=detail_ledger,
            )
            for c in companies
        ],
    }


def _employee_scope_hours(
    state: AppState,
    employee_id: str,
    *,
    selected_groups: set[str] | None,
    selected_products: set[str] | None,
) -> dict:
    """Horas do funcionário no escopo grupo/projeto — idênticas às do card."""
    scope = eligible_attendance_ids(
        state,
        selected_group_ids=selected_groups,
        selected_product_ids=selected_products,
    )
    ledger = HoursLedger(state, atendimento_ids=scope)
    return employee_hours_payload(
        ledger.employee(employee_id),
        available=state.source_kind == "sgt" and employee_id != UNASSIGNED_EMPLOYEE_ID,
    )
