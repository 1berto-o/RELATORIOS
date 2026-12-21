"""Cards gerenciais de consultores (um card por funcionário + horas apropriadas)."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from app.services.deadline import today_sao_paulo
from app.services.hours_ledger import HoursBucket, HoursLedger, employee_hours_payload
from app.services.irregularity import is_attendance_irregular, nome_alerta_from_ratio, irregularity_ratio
from app.services.producao_hours import carga_diaria_payload, daily_load_entries
from app.services.service_groups import iter_eligible_attendances
from app.services.simple_store import (
    UNASSIGNED_EMPLOYEE_ID,
    AppState,
    employee_matches_query,
    filter_companies_for_view,
    products_by_id_map,
)

NO_SEGMENT = "__geral__"

API_BUILD_ID = "2.6.0-persistencia-admin-horas"


@dataclass
class _SegmentBucket:
    atendimento_ids: set[str]
    company_keys: set[str]
    irregular_ids: set[str]


def build_consultant_cards(
    state: AppState,
    *,
    selected_group_ids: set[str] | None,
    selected_product_ids: set[str] | None,
    query: str | None,
) -> dict[str, Any]:
    products_by_id = products_by_id_map(state)
    eligible_ids = eligible_attendance_ids(
        state,
        selected_group_ids=selected_group_ids,
        selected_product_ids=selected_product_ids,
    )
    hours_available = state.source_kind == "sgt"
    ledger = HoursLedger(state, atendimento_ids=eligible_ids)

    # Carga diária: global (todos os grupos, projetos e status), independente dos filtros.
    daily_entries = global_daily_entries(state) if hours_available else {}
    daily_totals = {key: entry.horas for key, entry in daily_entries.items()}
    today = today_sao_paulo()

    items: list[dict[str, Any]] = []

    for employee in state.employees:
        if not employee_matches_query(
            state,
            employee,
            query,
            selected_product_ids=selected_product_ids,
            selected_group_ids=selected_group_ids,
        ):
            continue

        companies = filter_companies_for_view(
            state.companies_by_employee.get(employee.id, []),
            selected_group_ids=selected_group_ids,
            selected_product_ids=selected_product_ids,
            products_by_id=products_by_id,
        )
        if (selected_group_ids is not None or selected_product_ids is not None) and not companies:
            continue

        # Acumula por projeto só para rotular o card; a saída é sempre 1 card/pessoa.
        by_product: dict[str, _SegmentBucket] = defaultdict(
            lambda: _SegmentBucket(set(), set(), set())
        )
        for company in companies:
            for att in company.atendimentos:
                if att.atendimento_id not in eligible_ids:
                    continue
                pid = att.produto_id or NO_SEGMENT
                bucket = by_product[pid]
                bucket.atendimento_ids.add(att.atendimento_id)
                bucket.company_keys.add(company.company_key)
                if is_attendance_irregular(att, today=today):
                    bucket.irregular_ids.add(att.atendimento_id)

        if not by_product:
            continue

        merged = _SegmentBucket(set(), set(), set())
        for bucket in by_product.values():
            merged.atendimento_ids |= bucket.atendimento_ids
            merged.company_keys |= bucket.company_keys
            merged.irregular_ids |= bucket.irregular_ids

        product_pids = sorted(
            (p for p in by_product.keys() if p != NO_SEGMENT),
            key=lambda p: (
                products_by_id.get(p).nome.casefold()
                if p in products_by_id and products_by_id.get(p)
                else p
            ),
        )

        if len(product_pids) == 1:
            only_pid = product_pids[0]
            prod = products_by_id.get(only_pid)
            segment_id = only_pid
            segment_label = prod.nome if prod else "Projeto"
        elif len(product_pids) == 0:
            segment_id = None
            segment_label = (
                employee.nome
                if employee.id == UNASSIGNED_EMPLOYEE_ID
                else "Sem projeto classificado"
            )
        else:
            # Vários projetos no filtro: consolidar, sem “Recorte N/M”.
            segment_id = None
            segment_label = "Visão geral"

        is_unassigned = employee.id == UNASSIGNED_EMPLOYEE_ID
        carga = (
            carga_diaria_payload(
                employee_id=employee.id,
                reference_date=None,
                daily_totals=daily_totals,
                daily_entries=daily_entries,
            )
            if not is_unassigned
            else None
        )

        # "Sem consultor" não é pessoa: suas horas aparecem nos cards dos participantes.
        hours_fields = employee_hours_payload(
            ledger.employee(employee.id),
            available=hours_available and not is_unassigned,
        )
        if hours_available and is_unassigned:
            hours_fields["horas_status"] = "no_launches"
        hours_source = "sgt_producao_apropriada" if hours_available else None

        total_atd = len(merged.atendimento_ids)
        irregulares = len(merged.irregular_ids & merged.atendimento_ids)
        ratio = irregularity_ratio(irregulares, total_atd)
        items.append(
            {
                "card_id": employee.id,
                "employee_id": employee.id,
                "employee_nome": employee.nome,
                "sem_consultor": employee.id == UNASSIGNED_EMPLOYEE_ID,
                "segment_type": "projeto",
                "segment_id": segment_id,
                "segment_label": segment_label,
                "segment_index": None,
                "segment_total": None,
                "atendimentos_count": total_atd,
                "atendimentos_irregulares": irregulares,
                "irregularidade_ratio": ratio,
                "irregularidade_pct": None if ratio is None else round(ratio * 100.0, 4),
                "nome_alerta": nome_alerta_from_ratio(ratio),
                "empresas_count": len(merged.company_keys),
                **hours_fields,
                "horas_fonte": hours_source,
                "carga_diaria": carga,
            }
        )

    items.sort(
        key=lambda row: (
            row["sem_consultor"],
            str(row["employee_nome"]).casefold(),
            str(row.get("segment_label") or "").casefold(),
        )
    )

    return {
        "items": items,
        "summary": _summary(
            ledger,
            items,
            eligible_count=len(eligible_ids),
            hours_available=hours_available,
        ),
    }


def global_daily_entries(state: AppState) -> dict:
    """Carga diária global, calculada uma vez por estado publicado (estado é imutável)."""
    cached = state.derived_cache.get("daily_entries")
    if cached is None:
        cached = daily_load_entries(
            state.production_launches,
            colab_to_employee=state.colab_id_to_employee_id,
            owner_colab_by_attendance=state.attendance_owner_colab,
        )
        state.derived_cache["daily_entries"] = cached
    return cached


def eligible_attendance_ids(
    state: AppState,
    *,
    selected_group_ids: set[str] | None,
    selected_product_ids: set[str] | None,
) -> set[str]:
    return {
        att.atendimento_id
        for att in iter_eligible_attendances(
            state.companies_by_employee,
            selected_group_ids=selected_group_ids,
            selected_product_ids=selected_product_ids,
            products_by_id=products_by_id_map(state),
        )
    }


def _summary(
    ledger: HoursLedger,
    items: list[dict[str, Any]],
    *,
    eligible_count: int,
    hours_available: bool,
) -> dict[str, Any]:
    """Resumo = soma exata dos cards visíveis; horas fora dos cards ficam explícitas."""
    visible = {row["employee_id"] for row in items if not row["sem_consultor"]}
    resp = HoursBucket()
    part = HoursBucket()
    outside = HoursBucket()
    for employee_id, hours in ledger.by_employee.items():
        if employee_id in visible:
            resp.merge(hours.responsavel)
            part.merge(hours.participante)
        else:
            outside.merge(hours.total)
    outside.merge(ledger.unmapped)
    total = HoursBucket()
    total.merge(resp)
    total.merge(part)
    envolvidas = HoursBucket()
    envolvidas.merge(total)
    envolvidas.merge(outside)

    base: dict[str, Any] = {
        "cards": len(items),
        "pessoas": len({row["employee_id"] for row in items}),
        "atendimentos_elegiveis": eligible_count,
        "horas_fonte": "sgt_producao_apropriada" if hours_available else None,
        "regra_horas": (
            "horas_apropriadas_total = soma dos cards = responsável + participante; "
            "horas_fora_dos_cards = lançamentos do escopo de pessoas sem card visível."
        ),
    }
    if not hours_available:
        base.update(
            {
                "horas_apropriadas_total": None,
                "horas_status": "unavailable",
                "horas_responsavel_total": None,
                "horas_participante_total": None,
                "horas_fora_dos_cards": None,
                "horas_envolvidas_escopo": None,
                "lancamentos_contabilizados": 0,
            }
        )
        return base
    horas_total, status = total.value_status()
    fora, _ = outside.value_status()
    escopo, _ = envolvidas.value_status()
    base.update(
        {
            "horas_apropriadas_total": horas_total,
            "horas_status": status,
            "horas_responsavel_total": resp.amount() if total.lancamentos else None,
            "horas_participante_total": part.amount() if total.lancamentos else None,
            "horas_fora_dos_cards": fora if fora is not None else 0.0,
            "horas_envolvidas_escopo": escopo,
            "lancamentos_contabilizados": total.lancamentos,
            "lancamentos_fora_dos_cards": outside.lancamentos,
        }
    )
    return base
