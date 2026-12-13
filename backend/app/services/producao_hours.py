"""Horas apropriadas a partir de lançamentos SGT (`/integracao-producao-apropriada`)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Iterable

from zoneinfo import ZoneInfo

from app.services.deadline import today_sao_paulo
from app.services.parsing import normalize_name

TZ_SP = ZoneInfo("America/Sao_Paulo")

DAILY_NORMAL_MAX = 8.0
DAILY_ATTENTION_MAX = 10.0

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


def parse_apropriacao_datetime(value: Any) -> datetime | None:
    """Interpreta datadeapropriacao; sem timezone assume UTC."""
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt
    text = str(value).strip()
    if not text:
        return None
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        if len(text) >= 10 and text[4] == "-" and text[7] == "-":
            try:
                d = date.fromisoformat(text[:10])
                return datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
            except ValueError:
                return None
        return None


def apropriacao_date_sp(value: Any) -> str | None:
    dt = parse_apropriacao_datetime(value)
    if dt is None:
        return None
    return dt.astimezone(TZ_SP).date().isoformat()


def classify_daily_load(hours: float) -> str:
    """normal | atencao | excesso (por pessoa/dia)."""
    if hours <= DAILY_NORMAL_MAX:
        return "normal"
    if hours <= DAILY_ATTENTION_MAX:
        return "atencao"
    return "excesso"


@dataclass(frozen=True)
class ProductionLaunch:
    launch_id: str
    atendimento_id: str
    colaborador_id: str
    hours: float | None
    apropriacao_date: str | None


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
                apropriacao_date=apropriacao_date_sp(
                    row.get("datadeapropriacao") or row.get("data_apropriacao")
                ),
            )
        )
    return out


def iter_trusted_launches(
    launches: Iterable[ProductionLaunch],
    *,
    eligible_atendimento_ids: set[str],
    colab_to_employee: dict[str, str],
    employee_id: str | None = None,
    atendimento_ids: set[str] | None = None,
) -> Iterable[ProductionLaunch]:
    """Lançamentos elegíveis, deduplicados, com vínculo confiável consultor↔atendimento."""
    seen: set[str] = set()
    for launch in launches:
        if launch.launch_id in seen:
            continue
        if launch.atendimento_id not in eligible_atendimento_ids:
            continue
        if atendimento_ids is not None and launch.atendimento_id not in atendimento_ids:
            continue
        employee = colab_to_employee.get(launch.colaborador_id)
        if not employee:
            continue
        if employee_id is not None and employee != employee_id:
            continue
        seen.add(launch.launch_id)
        yield launch


def sum_launch_hours(launches: Iterable[ProductionLaunch]) -> tuple[float | None, str]:
    total = 0.0
    counted = 0
    missing = 0
    for launch in launches:
        counted += 1
        if launch.hours is None:
            missing += 1
            continue
        total += launch.hours
    if counted == 0:
        return None, "no_launches"
    if missing and total > 0:
        return total, "partial"
    if missing and total == 0:
        return None, "unavailable"
    return total, "calculated"


def daily_hours_by_employee(
    launches: Iterable[ProductionLaunch],
    *,
    eligible_atendimento_ids: set[str],
    colab_to_employee: dict[str, str],
) -> dict[tuple[str, str], float]:
    totals: dict[tuple[str, str], float] = {}
    seen: set[str] = set()
    for launch in launches:
        if launch.launch_id in seen:
            continue
        if launch.atendimento_id not in eligible_atendimento_ids:
            continue
        if launch.hours is None or not launch.apropriacao_date:
            continue
        employee = colab_to_employee.get(launch.colaborador_id)
        if not employee:
            continue
        seen.add(launch.launch_id)
        key = (employee, launch.apropriacao_date)
        totals[key] = totals.get(key, 0.0) + launch.hours
    return totals


def carga_diaria_payload(
    *,
    employee_id: str,
    reference_date: date | None,
    daily_totals: dict[tuple[str, str], float],
) -> dict[str, Any] | None:
    ref = reference_date or today_sao_paulo()
    ref_iso = ref.isoformat()
    hours = daily_totals.get((employee_id, ref_iso))
    if hours is None:
        return {
            "data": ref_iso,
            "horas": None,
            "situacao": "sem_lancamentos",
            "label": f"Sem apropriação em {ref.strftime('%d/%m')}",
        }
    situacao = classify_daily_load(hours)
    labels = {
        "normal": f"{hours:.2g} h em {ref.strftime('%d/%m')}",
        "atencao": f"{hours:.2g} h hoje · atenção (8–10 h)",
        "excesso": f"{hours:.2g} h hoje · acima de 10 h",
    }
    return {
        "data": ref_iso,
        "horas": hours,
        "situacao": situacao,
        "label": labels[situacao],
    }


def build_colab_id_to_employee_id(colab_by_id: dict[int, str]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for cid, nome in colab_by_id.items():
        mapping[str(cid)] = normalize_name(nome) or f"colab:{cid}"
    return mapping