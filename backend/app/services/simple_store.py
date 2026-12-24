"""Armazenamento em memória para a consulta operacional simplificada."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from threading import RLock
from typing import Any, Callable

from app.services.parsing import normalize_name
from app.services.product_catalog import ProductInfo
from app.services.producao_hours import ProductionLaunch


STATUS_EM_EXECUCAO = "Aceito/Em execução"
UNASSIGNED_EMPLOYEE_ID = "__sem_consultor__"
UNASSIGNED_EMPLOYEE_NAME = "Sem consultor identificado"


@dataclass
class ParticipantInfo:
    id: str
    nome: str


@dataclass
class AttendanceDetail:
    atendimento_id: str
    porte: str | None
    data_execucao: str | None
    # Campos legados mantidos apenas se ainda existirem no fluxo de carga
    data_emissao: str | None = None
    data_negociacao: str | None = None
    data_aceitacao: str | None = None
    status: str | None = None
    produto_nacional: str | None = None
    produto_id: str | None = None
    titulo: str | None = None
    sem_consultor: bool = False
    shared: bool = False
    # Aproximação pelo lançamento mais recente (não é responsável oficial da API).
    responsavel_estimado_id: str | None = None
    responsavel_estimado_nome: str | None = None
    # Compatibilidade com payloads anteriores.
    ultimo_consultor_id: str | None = None
    ultimo_consultor_nome: str | None = None
    participantes: list[ParticipantInfo] = field(default_factory=list)


@dataclass
class CompanyCard:
    company_key: str
    nome: str
    porte: str | None
    shared: bool
    atendimentos: list[AttendanceDetail] = field(default_factory=list)
    cnpj: str | None = None
    cliente_id: str | None = None


@dataclass
class EmployeeCard:
    id: str
    nome: str


@dataclass
class AppState:
    source_filename: str | None = None
    source_kind: str | None = None  # excel | sgt
    synced_at: str | None = None
    employees: list[EmployeeCard] = field(default_factory=list)
    companies_by_employee: dict[str, list[CompanyCard]] = field(default_factory=dict)
    company_index: dict[tuple[str, str], CompanyCard] = field(default_factory=dict)
    products: list[ProductInfo] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)
    production_launches: list[ProductionLaunch] = field(default_factory=list)
    colab_id_to_employee_id: dict[str, str] = field(default_factory=dict)
    # atendimento_id → colaborador do lançamento mais recente (todos os atendimentos com lançamento).
    attendance_owner_colab: dict[str, str] = field(default_factory=dict)
    colab_names: dict[str, str] = field(default_factory=dict)
    # Identificador do snapshot persistido que originou este estado (None = só memória).
    sync_run_id: int | None = None
    # Data (SP) a partir da qual há lançamentos de atendimentos fora do escopo elegível
    # (snapshot recarregado do PostgreSQL); None = todos os lançamentos coletados.
    launch_coverage_start: str | None = None
    # Dados financeiros do SGT (FinanceiroSnapshot); None = snapshot sem coleta financeira.
    financeiro: Any = None
    # Derivados calculados sob demanda para o estado publicado (não persistidos).
    derived_cache: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)


_lock = RLock()
_state = AppState()
# Carregador do snapshot persistido (registrado quando há PostgreSQL configurado).
_loader: Callable[[], None] | None = None
_loader_guard = threading.local()


def register_loader(loader: Callable[[], None] | None) -> None:
    global _loader
    _loader = loader


def get_state() -> AppState:
    """Referência publicada (imutável após set_state — escritores substituem o objeto)."""
    loader = _loader
    if loader is not None and not getattr(_loader_guard, "active", False):
        _loader_guard.active = True
        try:
            loader()
        finally:
            _loader_guard.active = False
    with _lock:
        return _state


def set_state(state: AppState) -> None:
    """Publicação atómica do estado completo."""
    global _state
    with _lock:
        _state = state


def clear_state() -> None:
    set_state(AppState())


def product_ids_in_catalog(state: AppState) -> set[str]:
    return {p.id for p in state.products}


def products_by_id_map(state: AppState) -> dict[str, ProductInfo]:
    return {p.id: p for p in state.products}


def filter_companies_by_products(
    companies: list[CompanyCard],
    selected_ids: set[str] | None,
) -> list[CompanyCard]:
    """Filtra atendimentos por produto; omite empresas sem elegíveis.

    selected_ids=None → sem filtro; set() → nenhum.
    """
    from app.services.service_groups import filter_companies_by_groups_and_products

    return filter_companies_by_groups_and_products(
        companies,
        selected_group_ids=None,
        selected_product_ids=selected_ids,
        products_by_id=None,
    )


def filter_companies_for_view(
    companies: list[CompanyCard],
    *,
    selected_group_ids: set[str] | None,
    selected_product_ids: set[str] | None,
    products_by_id: dict[str, ProductInfo] | None = None,
) -> list[CompanyCard]:
    from app.services.service_groups import filter_companies_by_groups_and_products

    return filter_companies_by_groups_and_products(
        companies,
        selected_group_ids=selected_group_ids,
        selected_product_ids=selected_product_ids,
        products_by_id=products_by_id,
    )


def text_matches_query(haystack: str | None, needle: str) -> bool:
    """needle já deve estar normalizado com normalize_name."""
    if not needle:
        return True
    return needle in normalize_name(haystack or "")


def attendance_matches_query(attendance: AttendanceDetail, needle: str) -> bool:
    if text_matches_query(attendance.atendimento_id, needle):
        return True
    if text_matches_query(attendance.titulo, needle):
        return True
    if text_matches_query(attendance.produto_nacional, needle):
        return True
    if text_matches_query(attendance.responsavel_estimado_nome, needle):
        return True
    if text_matches_query(attendance.ultimo_consultor_nome, needle):
        return True
    return any(text_matches_query(p.nome, needle) for p in attendance.participantes)


def company_matches_query(company: CompanyCard, needle: str) -> bool:
    if text_matches_query(company.nome, needle):
        return True
    if text_matches_query(company.cnpj, needle):
        return True
    return any(attendance_matches_query(a, needle) for a in company.atendimentos)


def employee_matches_query(
    state: AppState,
    employee: EmployeeCard,
    query: str | None,
    *,
    selected_product_ids: set[str] | None,
    selected_group_ids: set[str] | None,
) -> bool:
    """Pesquisa parcial por responsável, empresa, CNPJ ou atendimento no escopo filtrado."""
    needle = normalize_name(query or "")
    if not needle:
        return True
    if text_matches_query(employee.nome, needle):
        return True
    companies = filter_companies_for_view(
        state.companies_by_employee.get(employee.id, []),
        selected_group_ids=selected_group_ids,
        selected_product_ids=selected_product_ids,
        products_by_id=products_by_id_map(state),
    )
    return any(company_matches_query(c, needle) for c in companies)


def filter_companies_by_name_query(
    companies: list[CompanyCard],
    query: str | None,
) -> list[CompanyCard]:
    """Filtra empresas/atendimentos por texto; contagens oficiais de grupo/projeto não usam isto."""
    needle = normalize_name(query or "")
    if not needle:
        return companies
    filtered: list[CompanyCard] = []
    for company in companies:
        if text_matches_query(company.nome, needle) or text_matches_query(company.cnpj, needle):
            filtered.append(company)
            continue
        atds = [a for a in company.atendimentos if attendance_matches_query(a, needle)]
        if atds:
            filtered.append(
                CompanyCard(
                    company_key=company.company_key,
                    nome=company.nome,
                    porte=company.porte,
                    shared=company.shared,
                    atendimentos=atds,
                    cnpj=company.cnpj,
                    cliente_id=company.cliente_id,
                )
            )
    return filtered


def count_companies_for_employee(
    state: AppState,
    employee_id: str,
    selected_ids: set[str] | None,
    *,
    selected_group_ids: set[str] | None = None,
) -> int:
    return len(
        filter_companies_for_view(
            state.companies_by_employee.get(employee_id, []),
            selected_group_ids=selected_group_ids,
            selected_product_ids=selected_ids,
            products_by_id=products_by_id_map(state),
        )
    )
