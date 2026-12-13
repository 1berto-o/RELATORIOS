"""Horas apropriadas a partir de lançamentos SGT (`/integracao-producao-apropriada`)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.services.parsing import normalize_name

# OpenAPI SGT: `quantidade_apropriada` / `quantidadeapropriadas` (produção apropriada).
# Não usar `quantidade_relatorio` como horas — é quantidade de relatório, outro conceito.
_HOUR_KEYS = (
    "quantidadeapropriadas",
    "quantidadeapropriada",
    "quantidade_apropriada",
    "quantidade_apropriadas",
    "producaoapropriada",
    "producao_apropriada",
)


def _parse_positive_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if num < 0:
        return None
    return num


def hours_from_producao_row(row: dict[str, Any]) -> float | None:
    for key in _HOUR_KEYS:
        if key in row:
            parsed = _parse_positive_float(row.get(key))
            if parsed is not None:
                return parsed
    for raw_key, raw_val in row.items():
        if not isinstance(raw_key, str):
            continue
        folded = raw_key.casefold().replace("_", "")
        if "quantidade" in folded and "apropri" in folded and "relatorio" not in folded:
            parsed = _parse_positive_float(raw_val)
            if parsed is not None:
                return parsed
    return None


def launch_id_from_row(row: dict[str, Any], *, fallback_index: int) -> str:
    rid = row.get("id")
    if rid is not None:
        return f"id:{rid}"
    atd = row.get("idatendimento")
    if atd is None and isinstance(row.get("atendimento"), dict):
        atd = row["atendimento"].get("id")
    colab = row.get("idcolaborador2")
    colab_id = colab.get("id") if isinstance(colab, dict) else row.get("idcolaborador")
    ts = row.get("datadeapropriacao") or row.get("data_apropriacao")
    return f"synth:{atd}:{colab_id}:{ts}:{fallback_index}"


def colaborador_id_from_row(row: dict[str, Any]) -> str | None:
    colab = row.get("idcolaborador2")
    if isinstance(colab, dict) and colab.get("id") is not None:
        return str(int(colab["id"]))
    try:
        return str(int(row.get("idcolaborador")))
    except (TypeError, ValueError):
        return None


def atendimento_id_from_row(row: dict[str, Any]) -> str | None:
    atd = row.get("idatendimento")
    if atd is None and isinstance(row.get("atendimento"), dict):
        atd = row["atendimento"].get("id")
    try:
        return str(int(atd))
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class ProductionLaunch:
    launch_id: str
    atendimento_id: str
    colaborador_id: str
    hours: float | None


def build_production_launches(producao_rows: list[dict[str, Any]]) -> list[ProductionLaunch]:
    seen_ids: set[str] = set()
    out: list[ProductionLaunch] = []
    for idx, row in enumerate(producao_rows):
        if not isinstance(row, dict):
            continue
        atd_id = atendimento_id_from_row(row)
        colab_id = colaborador_id_from_row(row)
        if not atd_id or not colab_id:
            continue
        launch_id = launch_id_from_row(row, fallback_index=idx)
        if launch_id in seen_ids:
            continue
        seen_ids.add(launch_id)
        out.append(
            ProductionLaunch(
                launch_id=launch_id,
                atendimento_id=atd_id,
                colaborador_id=colab_id,
                hours=hours_from_producao_row(row),
            )
        )
    return out


def build_colab_id_to_employee_id(colab_by_id: dict[int, str]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for cid, nome in colab_by_id.items():
        mapping[str(cid)] = normalize_name(nome) or f"colab:{cid}"
    return mapping