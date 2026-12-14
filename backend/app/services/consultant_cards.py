"""Cards gerenciais de consultores (segmentação por projeto + horas apropriadas)."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from app.services.deadline import today_sao_paulo
from app.services.irregularity import is_attendance_irregular, nome_alerta_from_ratio, irregularity_ratio
from app.services.producao_hours import (
    carga_diaria_payload,
    daily_hours_by_employee,
    iter_trusted_launches,
    sum_launch_hours,
)
from app.services.service_groups import iter_eligible_attendances
from app.services.simple_store import (
    UNASSIGNED_EMPLOYEE_ID,
    AppState,
    employee_matches_query,
    filter_companies_for_view,
    products_by_id_map,
)

NO_SEGMENT = "__geral__"

API_BUILD_ID = "2.5.1-irregularity-ui"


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
    launches = list(state.production_launches)
    colab_to_employee = dict(state.colab_id_to_employee_id)
    eligible_ids = {
        att.atendimento_id
        for att in iter_eligible_attendances(
            state.companies_by_employee,
            selected_group_ids=selected_group_ids,
            selected_product_ids=selected_product_ids,
            products_by_id=products_by_id,
        )
    }

    daily_totals = (
        daily_hours_by_employee(
            launches,
            eligible_atendimento_ids=eligible_ids,
            colab_to_employee=colab_to_employee,
        )
        if state.source_kind == "sgt"
        else {}
    )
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

        segments: dict[str, _SegmentBucket] = defaultdict(
            lambda: _SegmentBucket(set(), set(), set())
        )
        for company in companies:
            for att in company.atendimentos:
                if att.atendimento_id not in eligible_ids:
                    continue
                pid = att.produto_id or NO_SEGMENT
                bucket = segments[pid]
                bucket.atendimento_ids.add(att.atendimento_id)
                bucket.company_keys.add(company.company_key)
                if is_attendance_irregular(att, today=today):
                    bucket.irregular_ids.add(att.atendimento_id)

        if not segments:
            continue

        split = employee.id != UNASSIGNED_EMPLOYEE_ID and len(segments) > 1
        if not split:
            pid_key = next(iter(segments))
            merged = _SegmentBucket(set(), set(), set())
            for bucket in segments.values():
                merged.atendimento_ids |= bucket.atendimento_ids
                merged.company_keys |= bucket.company_keys
                merged.irregular_ids |= bucket.irregular_ids
            segments = {pid_key: merged}

        ordered_pids = sorted(
            segments.keys(),
            key=lambda p: (
                products_by_id.get(p).nome.casefold()
                if p in products_by_id and products_by_id.get(p)
                else p
            ),
        )
        seg_total = len(ordered_pids)
        carga = (
            carga_diaria_payload(
                employee_id=employee.id,
                reference_date=None,
                daily_totals=daily_totals,
            )
            if employee.id != UNASSIGNED_EMPLOYEE_ID
            else None
        )

        for seg_index, pid in enumerate(ordered_pids, start=1):
            bucket = segments[pid]
            prod = products_by_id.get(pid) if pid != NO_SEGMENT else None
            segment_label = (
                prod.nome
                if prod
                else (
                    "Sem projeto classificado"
                    if pid == NO_SEGMENT
                    else employee.nome
                    if employee.id == UNASSIGNED_EMPLOYEE_ID
                    else "Projeto"
                )
            )
            scoped = iter_trusted_launches(
                launches,
                eligible_atendimento_ids=eligible_ids,
                colab_to_employee=colab_to_employee,
                employee_id=employee.id,
                atendimento_ids=bucket.atendimento_ids,
            )
            horas, horas_status = sum_launch_hours(scoped)
            hours_source = "sgt_producao_apropriada" if state.source_kind == "sgt" else None
            if state.source_kind != "sgt":
                horas_status = "unavailable"
                horas = None

            total_atd = len(bucket.atendimento_ids)
            irregulares = len(bucket.irregular_ids & bucket.atendimento_ids)
            ratio = irregularity_ratio(irregulares, total_atd)
            card_id = f"{employee.id}|{pid}"
            items.append(
                {
                    "card_id": card_id,
                    "employee_id": employee.id,
                    "employee_nome": employee.nome,
                    "sem_consultor": employee.id == UNASSIGNED_EMPLOYEE_ID,
                    "segment_type": "projeto",
                    "segment_id": pid if pid != NO_SEGMENT else None,
                    "segment_label": segment_label,
                    "segment_index": seg_index if seg_total > 1 else None,
                    "segment_total": seg_total if seg_total > 1 else None,
                    "atendimentos_count": total_atd,
                    "atendimentos_irregulares": irregulares,
                    "irregularidade_ratio": ratio,
                    "irregularidade_pct": None if ratio is None else round(ratio * 100.0, 4),
                    "nome_alerta": nome_alerta_from_ratio(ratio),
                    "empresas_count": len(bucket.company_keys),
                    "horas_apropriadas": horas,
                    "horas_status": horas_status,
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

    employee_ids_visible = {row["employee_id"] for row in items}
    filtered_total_launches = list(
        iter_trusted_launches(
            launches,
            eligible_atendimento_ids=eligible_ids,
            colab_to_employee=colab_to_employee,
        )
    )
    filtered_total_launches = [
        launch
        for launch in filtered_total_launches
        if colab_to_employee.get(launch.colaborador_id) in employee_ids_visible
    ]
    horas_total, summary_status = sum_launch_hours(filtered_total_launches)

    if state.source_kind != "sgt":
        summary_status = "unavailable"
        horas_total = None
    elif summary_status == "no_launches":
        horas_total = None

    return {
        "items": items,
        "summary": {
            "cards": len(items),
            "pessoas": len({row["employee_id"] for row in items}),
            "atendimentos_elegiveis": len(eligible_ids),
            "horas_apropriadas_total": horas_total,
            "horas_status": summary_status,
            "horas_fonte": "sgt_producao_apropriada" if state.source_kind == "sgt" else None,
            "lancamentos_contabilizados": len({l.launch_id for l in filtered_total_launches}),
        },
    }