"""Horas apropriadas a partir da produção SGT."""

from __future__ import annotations

from app.services.producao_hours import (
    build_production_launches,
    hours_from_producao_row,
)
from app.services.sgt_sync import build_app_state_from_sgt


def test_hours_from_row_prefers_quantidade_apropriada():
    assert hours_from_producao_row({"quantidadeapropriadas": 3.5}) == 3.5
    assert hours_from_producao_row({"quantidade_apropriada": 2}) == 2.0
    assert hours_from_producao_row({"quantidade_relatorio": 9}) is None


def test_dedup_launch_ids():
    rows = [
        {
            "id": 99,
            "idatendimento": 1,
            "idcolaborador": 7,
            "quantidadeapropriadas": 1,
            "idcolaborador2": {"id": 7, "nome": "Ana"},
        },
        {
            "id": 99,
            "idatendimento": 1,
            "idcolaborador": 7,
            "quantidadeapropriadas": 2,
            "idcolaborador2": {"id": 7, "nome": "Ana"},
        },
    ]
    launches = build_production_launches(rows)
    assert len(launches) == 1
    assert launches[0].hours == 1.0


def test_build_state_stores_launches():
    from test_sgt_sync import _atd, _prod

    state = build_app_state_from_sgt(
        atendimentos=[_atd(10)],
        producao=[
            {
                **_prod(10, 1, "Ana", "2026-01-01T10:00:00.000Z"),
                "quantidadeapropriadas": 4,
            }
        ],
        colaboradores=[{"id": 1, "nome": "Ana"}],
    )
    assert len(state.production_launches) == 1
    assert state.production_launches[0].hours == 4.0
    assert state.colab_id_to_employee_id.get("1")