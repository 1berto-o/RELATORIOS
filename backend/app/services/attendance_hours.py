"""Horas previstas/consumidas/saldo por atendimento (não por consultor).

Metas por porte (por atendimento):
- Microempresa: 76 h
- Pequena empresa: 96 h
- Demais: 120 h

Consumo: soma deduplicada de lançamentos SGT (`quantidade_apropriada`)
vinculados ao atendimento, de todos os colaboradores envolvidos.

Carga diária do consultor permanece em `producao_hours` (8–10 h/dia).
"""

from __future__ import annotations

from typing import Any, Iterable

from app.services.deadline import classify_porte
from app.services.producao_hours import ProductionLaunch, sum_launch_hours

META_HORAS_MICRO = 76.0
META_HORAS_PEQUENA = 96.0
META_HORAS_DEMAIS = 120.0

META_HORAS_POR_CATEGORIA: dict[str, float] = {
    "micro": META_HORAS_MICRO,
    "pequena": META_HORAS_PEQUENA,
    "demais": META_HORAS_DEMAIS,
}

# Limiar visual de proximidade do consumo (documentado; alinhado ao aviso de prazo).
CONSUMO_PROXIMO_PCT = 85.0

PORTE_ORIGEM = "sgt.cliente.portecliente.descricao"


def meta_horas_for_porte(porte_raw: str | None) -> tuple[float | None, str | None, str | None]:
    """Retorna (meta_horas, porte_categoria, porte_label).

    Sem classificação confiável → meta None (não atribui silenciosamente).
    """
    categoria, _dias, label = classify_porte(porte_raw)
    if categoria is None:
        return None, None, label
    return META_HORAS_POR_CATEGORIA[categoria], categoria, label


def classify_consumo_situacao(
    *,
    meta: float | None,
    consumidas: float | None,
    hours_status: str,
) -> str:
    """Situação do consumo do atendimento.

    Valores: porte_pendente | indisponivel | sem_apropriacao | dentro |
    proximo | na_meta | excedido
    """
    if meta is None:
        return "porte_pendente"
    if hours_status == "unavailable":
        return "indisponivel"
    if hours_status == "no_launches" or consumidas is None or consumidas <= 0:
        return "sem_apropriacao"
    consumed = float(consumidas)
    if consumed > meta:
        return "excedido"
    if abs(consumed - meta) < 1e-9:
        return "na_meta"
    pct = (consumed / meta) * 100.0
    if pct >= CONSUMO_PROXIMO_PCT:
        return "proximo"
    return "dentro"


def situacao_consumo_label(situacao: str) -> str:
    labels = {
        "porte_pendente": "Porte pendente de classificação",
        "indisponivel": "Horas apropriadas indisponíveis",
        "sem_apropriacao": "Sem apropriação",
        "dentro": "Dentro da previsão",
        "proximo": f"Próximo do limite (≥ {CONSUMO_PROXIMO_PCT:.0f}%)",
        "na_meta": "Na meta",
        "excedido": "Excedeu a meta",
    }
    return labels.get(situacao, situacao)


def hours_consumed_by_attendance(
    launches: Iterable[ProductionLaunch],
    *,
    atendimento_ids: set[str] | None = None,
) -> dict[str, tuple[float | None, str]]:
    """Soma deduplicada por atendimento (todos os colaboradores).

    Não exige mapeamento consultor↔colaborador: o vínculo é o id do atendimento.
    """
    buckets: dict[str, list[ProductionLaunch]] = {}
    seen: set[str] = set()
    for launch in launches:
        if launch.launch_id in seen:
            continue
        if atendimento_ids is not None and launch.atendimento_id not in atendimento_ids:
            continue
        seen.add(launch.launch_id)
        buckets.setdefault(launch.atendimento_id, []).append(launch)

    out: dict[str, tuple[float | None, str]] = {}
    for atd_id, items in buckets.items():
        out[atd_id] = sum_launch_hours(items)
    return out


def build_attendance_hours_payload(
    porte_raw: str | None,
    *,
    consumidas: float | None = None,
    hours_status: str = "no_launches",
    source_kind: str | None = None,
) -> dict[str, Any]:
    """Pacote de horas do atendimento para a API/UI."""
    meta, categoria, porte_label = meta_horas_for_porte(porte_raw)
    if source_kind is not None and source_kind != "sgt":
        consumidas = None
        hours_status = "unavailable"

    if hours_status == "no_launches":
        consumidas_val: float | None = 0.0
        status_for_sit = "no_launches"
    elif hours_status == "unavailable":
        consumidas_val = None
        status_for_sit = "unavailable"
    else:
        consumidas_val = consumidas
        status_for_sit = hours_status

    restantes: float | None = None
    percentual: float | None = None
    if meta is not None and consumidas_val is not None:
        restantes = meta - consumidas_val
        percentual = (consumidas_val / meta) * 100.0 if meta else None

    situacao = classify_consumo_situacao(
        meta=meta,
        consumidas=consumidas_val,
        hours_status=status_for_sit,
    )

    return {
        "porte_origem": PORTE_ORIGEM,
        "porte_categoria": categoria,
        "porte_label": porte_label or (str(porte_raw).strip() if porte_raw else None),
        "horas_previstas": meta,
        "horas_consumidas": consumidas_val,
        "horas_restantes": restantes,
        "percentual_consumido": percentual,
        "situacao": situacao,
        "situacao_label": situacao_consumo_label(situacao),
        "horas_status": hours_status if source_kind == "sgt" or source_kind is None else "unavailable",
        "horas_fonte": "sgt_producao_apropriada" if (source_kind or "sgt") == "sgt" else None,
        "meta_regra": {
            "micro": META_HORAS_MICRO,
            "pequena": META_HORAS_PEQUENA,
            "demais": META_HORAS_DEMAIS,
            "proximo_pct": CONSUMO_PROXIMO_PCT,
        },
        "porte_pendente": meta is None,
    }


def attendance_hours_map_for_state(
    launches: Iterable[ProductionLaunch],
    *,
    atendimento_ids: set[str] | None = None,
    source_kind: str | None,
) -> dict[str, dict[str, Any]]:
    """Pré-cálculo opcional; preferir `build_attendance_hours_payload` por atendimento."""
    consumed = hours_consumed_by_attendance(launches, atendimento_ids=atendimento_ids)
    # Caller still needs porte per attendance — this helper only returns consumption.
    return {
        atd: {"consumidas": vals[0], "hours_status": vals[1], "source_kind": source_kind}
        for atd, vals in consumed.items()
    }
