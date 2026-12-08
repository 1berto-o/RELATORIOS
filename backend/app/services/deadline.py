"""Cálculo de prazo a partir da data de execução e do porte."""

from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

PRAZO_MICRO = 75
PRAZO_PEQUENA = 90
PRAZO_DEMAIS = 120

STATUS_OK = "ok"
STATUS_WARN = "warn"
STATUS_LATE = "late"
STATUS_NONE = "none"

TZ_SP = ZoneInfo("America/Sao_Paulo")


def today_sao_paulo() -> date:
    return datetime.now(TZ_SP).date()


def _norm(text: str) -> str:
    value = unicodedata.normalize("NFKD", text.strip().lower())
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    value = re.sub(r"[^a-z0-9\s]", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def classify_porte(raw: str | None) -> tuple[str | None, int | None, str | None]:
    """
    Retorna (categoria, dias, rotulo_seguro).
    categoria: micro | pequena | demais | None
    """
    if not raw or not str(raw).strip():
        return None, None, None
    label = str(raw).strip()
    n = _norm(label)

    if n in {"micro", "micro empresa", "microempresa"} or n.startswith("micro empr"):
        return "micro", PRAZO_MICRO, label

    if n in {
        "pequena",
        "pequeno",
        "pequena empresa",
        "pequeno porte",
        "empresa de pequeno porte",
        "epp",
    } or "pequeno porte" in n or n.startswith("pequena empr"):
        return "pequena", PRAZO_PEQUENA, label

    if n in {"demais", "demais portes", "medio", "media", "medio porte", "grande", "grande porte"}:
        return "demais", PRAZO_DEMAIS, label

    return None, None, label


def parse_iso_date(value: str | None) -> date | None:
    if not value:
        return None
    text = str(value).strip()
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def countdown_label(remaining: int) -> str:
    if remaining > 1:
        return f"Faltam {remaining} dias"
    if remaining == 1:
        return "Falta 1 dia"
    if remaining == 0:
        return "Vence hoje"
    late = abs(remaining)
    if late == 1:
        return "Atrasado há 1 dia"
    return f"Atrasado há {late} dias"


def status_from_remaining(remaining: int) -> str:
    if remaining >= 5:
        return STATUS_OK
    if remaining >= 0:
        return STATUS_WARN
    return STATUS_LATE


def compute_deadline(
    data_execucao: str | None,
    porte_raw: str | None,
    *,
    today: date | None = None,
) -> dict[str, Any]:
    """Monta o pacote de prazo para um atendimento."""
    today = today or today_sao_paulo()
    categoria, dias, porte_label = classify_porte(porte_raw)
    exec_date = parse_iso_date(data_execucao)

    base: dict[str, Any] = {
        "data_execucao": data_execucao,
        "porte": porte_label,
        "porte_categoria": categoria,
        "prazo_dias": dias,
        "data_final_prevista": None,
        "status": STATUS_NONE,
        "status_label": None,
        "contagem": None,
        "dias_restantes": None,
        "iniciada": bool(exec_date),
        "pode_calcular": False,
        "motivo": None,
    }

    if not exec_date:
        base["motivo"] = "sem_data_execucao"
        base["status_label"] = "Não iniciada"
        return base

    if categoria is None or dias is None:
        base["motivo"] = "porte_nao_identificado"
        base["status_label"] = "Porte não identificado"
        return base

    due = exec_date + timedelta(days=dias)
    remaining = (due - today).days
    label = countdown_label(remaining)
    base["data_final_prevista"] = due.isoformat()
    base["dias_restantes"] = remaining
    base["contagem"] = label
    base["status"] = status_from_remaining(remaining)
    base["status_label"] = label
    base["pode_calcular"] = True
    base["motivo"] = None
    return base
