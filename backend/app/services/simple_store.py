"""Armazenamento em memória para a consulta operacional simplificada."""

from __future__ import annotations

from dataclasses import dataclass, field
from threading import RLock
from typing import Any

from app.services.product_catalog import ProductInfo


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


_lock = RLock()
_state = AppState()


def get_state() -> AppState:
    """Referência publicada (imutável após set_state — escritores substituem o objeto)."""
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
