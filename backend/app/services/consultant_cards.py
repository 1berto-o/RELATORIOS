"""Cards gerenciais de consultores (segmentação por projeto + horas apropriadas)."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from app.services.producao_hours import ProductionLaunch
from app.services.service_groups import (
    GROUPS_BY_ID,
    groups_for_attendance,
    iter_eligible_attendances,
)
from app.services.simple_store import (
    UNASSIGNED_EMPLOYEE_ID,
    AppState,
    employee_matches_query,
    filter_companies_for_view,
    products_by_id_map,
)

NO_SEGMENT = "__geral__"


def _initials(nome: str) -> str:
    parts = [p for p in nome.replace(".", " ").split() if p.strip()]
    if not parts:
        return "?"
    if len(parts) == 1:
        return parts[0][:2].upper()
    return (parts[0][0] + parts[1][0]).upper()


@dataclass
class _SegmentBucket:
    atendimento_ids: set[str]
    company_keys: set[str]
    group_ids: set[str]


def _hours_for_segment(
    *,
    employee_id: str,
    atendimento_ids: set[str],
    launches: list[ProductionLaunch],
    colab_to_employee: dict[str, str],
) -> tuple[float | None, str]:
    """Retorna horas somadas e status (`calculated`, `partial`, `unavailable`, `no_launches`)."""
    total = 0.0
    has_value = False
    missing = 0
    counted: set[str] = set()
    for launch in launches:
        if launch.launch_id in counted:
            continue
        if launch.atendimento_id not in atendimento_ids:
            continue
        owner = colab_to_employee.get(launch.colaborador_id)
        if owner != employee_id:
            continue
        counted.add(launch.launch_id)
        if launch.hours is None:
            missing += 1
            continue
        has_value = True
        total += launch.hours
    if not counted:
        return None, "no_launches"
    if missing and has_value:
        return total, "partial"
    if missing and not has_value:
        return None, "unavailable"
    return total, "calculated"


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
                for g in groups_for_attendance(att, products_by_id=products_by_id):
                    bucket.group_ids.add(g.id)

        if not segments:
            continue

        split = employee.id != UNASSIGNED_EMPLOYEE_ID and len(segments) > 1
        if not split:
            pid_key = next(iter(segments))
            merged = _SegmentBucket(set(), set(), set())
            for bucket in segments.values():
                merged.atendimento_ids |= bucket.atendimento_ids
                merged.company_keys |= bucket.company_keys
                merged.group_ids |= bucket.group_ids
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
            horas, horas_status = _hours_for_segment(
                employee_id=employee.id,
                atendimento_ids=bucket.atendimento_ids,
                launches=launches,
                colab_to_employee=colab_to_employee,
            )
            hours_source = "sgt_producao_apropriada" if state.source_kind == "sgt" else None
            if state.source_kind != "sgt":
                horas_status = "unavailable"
                horas = None
            elif horas_status == "no_launches":
                horas_status = "no_launches"

            group_payload = [
                {"id": gid, "nome": GROUPS_BY_ID[gid].nome}
                for gid in sorted(bucket.group_ids)
                if gid in GROUPS_BY_ID
            ]

            card_id = f"{employee.id}|{pid}"
            items.append(
                {
                    "card_id": card_id,
                    "employee_id": employee.id,
                    "employee_nome": employee.nome,
                    "initials": _initials(employee.nome),
                    "sem_consultor": employee.id == UNASSIGNED_EMPLOYEE_ID,
                    "segment_type": "projeto",
                    "segment_id": pid if pid != NO_SEGMENT else None,
                    "segment_label": segment_label,
                    "segment_index": seg_index if seg_total > 1 else None,
                    "segment_total": seg_total if seg_total > 1 else None,
                    "atendimentos_count": len(bucket.atendimento_ids),
                    "empresas_count": len(bucket.company_keys),
                    "grupos": group_payload,
                    "horas_apropriadas": horas,
                    "horas_status": horas_status,
                    "horas_fonte": hours_source,
                    "horas_label": "Horas apropriadas (produção SGT)",
                }
            )

    items.sort(
        key=lambda row: (
            row["sem_consultor"],
            str(row["employee_nome"]).casefold(),
            str(row.get("segment_label") or "").casefold(),
        )
    )

    # Totais: lançamentos únicos no escopo dos cards visíveis
    visible_launches: set[str] = set()
    horas_total = 0.0
    horas_total_partial = False
    employee_ids_visible = {row["employee_id"] for row in items}
    for launch in launches:
        if launch.atendimento_id not in eligible_ids:
            continue
        owner = colab_to_employee.get(launch.colaborador_id)
        if not owner or owner not in employee_ids_visible:
            continue
        if launch.launch_id in visible_launches:
            continue
        visible_launches.add(launch.launch_id)
        if launch.hours is None:
            horas_total_partial = True
            continue
        horas_total += launch.hours

    summary_horas: float | None = horas_total if visible_launches and state.source_kind == "sgt" else None
    if state.source_kind == "sgt" and visible_launches and horas_total_partial and summary_horas is not None:
        summary_status = "partial"
    elif state.source_kind == "sgt" and visible_launches and not horas_total_partial:
        summary_status = "calculated"
    elif state.source_kind == "sgt":
        summary_status = "no_launches"
    else:
        summary_status = "unavailable"

    return {
        "items": items,
        "summary": {
            "cards": len(items),
            "pessoas": len({row["employee_id"] for row in items}),
            "atendimentos_elegiveis": len(eligible_ids),
            "horas_apropriadas_total": summary_horas,
            "horas_status": summary_status,
            "horas_fonte": "sgt_producao_apropriada" if state.source_kind == "sgt" else None,
            "lancamentos_contabilizados": len(visible_launches),
        },
    }