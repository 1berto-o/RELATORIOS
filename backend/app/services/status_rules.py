"""Regras provisórias de status — textos do Excel, sem mapeamento para IDs da API."""

from __future__ import annotations

STATUS_GROUP = {
    "Em Prospecção (rascunho)": "prospeccao",
    "Em Prospecção": "prospeccao",
    "Aceito/Contratado": "contratado",
    "Aceito/Em execução": "execucao",
    "Concluído": "concluido",
    "Contrato Cancelado": "cancelado",
    "Arquivado": "arquivado",
}

FUNNEL_LABELS = {
    "prospeccao": "Em Prospecção",
    "contratado": "Contratado",
    "execucao": "Em Execução",
    "concluido": "Concluído",
    "cancelado": "Cancelado",
    "arquivado": "Arquivado",
    "outro": "Outro",
}

ACTIVE_DEFAULT = {"Aceito/Em execução", "Aceito/Contratado"}
NEGATIVE_CLOSURE = {"Contrato Cancelado", "Arquivado"}
SUCCESS_REALIZATION_EXCLUDED = {"Contrato Cancelado", "Arquivado", "Em Prospecção (rascunho)", "Em Prospecção"}


def group_for(status: str | None) -> str:
    if not status:
        return "outro"
    return STATUS_GROUP.get(status, "outro")


def is_active(status: str | None, active_set: set[str] | None = None) -> bool:
    active = active_set or ACTIVE_DEFAULT
    return bool(status) and status in active


def is_concluded(status: str | None) -> bool:
    return status == "Concluído"


def exclude_from_success_realization(status: str | None) -> bool:
    return bool(status) and status in SUCCESS_REALIZATION_EXCLUDED
