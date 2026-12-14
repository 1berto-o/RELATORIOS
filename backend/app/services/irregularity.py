"""Proporção de atendimentos irregulares (atrasados) e alerta de nome.

Irregularidade = prazo.status == "late" (mesma regra de `deadline.compute_deadline`).
Não usa horas, empresas ou lançamentos como denominador.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Iterable

from app.services.deadline import STATUS_LATE, compute_deadline
from app.services.simple_store import AttendanceDetail

# Limiares de alerta no nome (50% tem prioridade sobre 30%).
ALERTA_VERMELHO_MIN = 0.50
ALERTA_AMARELO_MIN = 0.30


def is_attendance_irregular(
    att: AttendanceDetail,
    *,
    today: date | None = None,
) -> bool:
    prazo = compute_deadline(att.data_execucao, att.porte, today=today)
    return prazo.get("status") == STATUS_LATE


def count_irregular_attendances(
    attendances: Iterable[AttendanceDetail],
    *,
    today: date | None = None,
) -> tuple[int, int]:
    """Retorna (irregulares, total)."""
    total = 0
    irregulares = 0
    for att in attendances:
        total += 1
        if is_attendance_irregular(att, today=today):
            irregulares += 1
    return irregulares, total


def irregularity_ratio(irregulares: int, total: int) -> float | None:
    if total <= 0:
        return None
    return irregulares / float(total)


def nome_alerta_from_ratio(ratio: float | None) -> str | None:
    """vermelho | amarelo | None.

    - >= 50% → vermelho
    - >= 30% e < 50% → amarelo
    - < 30% ou sem atendimentos → None
    """
    if ratio is None:
        return None
    if ratio >= ALERTA_VERMELHO_MIN:
        return "vermelho"
    if ratio >= ALERTA_AMARELO_MIN:
        return "amarelo"
    return None


def irregularity_payload(
    attendances: Iterable[AttendanceDetail],
    *,
    today: date | None = None,
) -> dict[str, Any]:
    irregulares, total = count_irregular_attendances(attendances, today=today)
    ratio = irregularity_ratio(irregulares, total)
    return {
        "atendimentos_irregulares": irregulares,
        "atendimentos_total": total,
        "irregularidade_ratio": ratio,
        "irregularidade_pct": None if ratio is None else round(ratio * 100.0, 4),
        "nome_alerta": nome_alerta_from_ratio(ratio),
    }


def company_irregularity_sort_key(
    attendances: Iterable[AttendanceDetail],
    *,
    today: date | None = None,
) -> tuple[float, int]:
    """Chave de ordenação: (-ratio, -irregulares) — maior irregularidade primeiro."""
    irregulares, total = count_irregular_attendances(attendances, today=today)
    ratio = irregularity_ratio(irregulares, total) or 0.0
    return (-ratio, -irregulares)
