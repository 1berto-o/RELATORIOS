"""Carga diária de horas apropriadas."""

from __future__ import annotations

from datetime import date
from unittest.mock import patch

from app.services.producao_hours import (
    ProductionLaunch,
    build_production_launches,
    classify_daily_load,
    daily_hours_by_employee,
    carga_diaria_payload,
)
from app.services.consultant_cards import build_consultant_cards
from app.services.sgt_sync import build_app_state_from_sgt
from test_sgt_sync import _atd, _prod


def test_classify_daily_thresholds():
    assert classify_daily_load(0) == "normal"
    assert classify_daily_load(8) == "normal"
    assert classify_daily_load(8.01) == "atencao"
    assert classify_daily_load(10) == "atencao"
    assert classify_daily_load(10.01) == "excesso"
    assert classify_daily_load(12) == "excesso"


def test_daily_hours_by_date_not_accumulated():
    launches = build_production_launches(
        [
            {
                **_prod(1, 1, "Ana", "2026-01-01T12:00:00.000Z"),
                "id": 101,
                "quantidadeapropriadas": 5,
            },
            {
                **_prod(1, 1, "Ana", "2026-01-02T12:00:00.000Z"),
                "id": 102,
                "quantidadeapropriadas": 7,
            },
        ]
    )
    totals = daily_hours_by_employee(
        launches,
        eligible_atendimento_ids={"1"},
        colab_to_employee={"1": "ana"},
    )
    assert totals[("ana", "2026-01-01")] == 5
    assert totals[("ana", "2026-01-02")] == 7


def test_dedup_before_daily_sum():
    rows = [
        {
            "id": 1,
            "idatendimento": 1,
            "idcolaborador": 1,
            "datadeapropriacao": "2026-01-01T10:00:00.000Z",
            "quantidadeapropriadas": 4,
            "idcolaborador2": {"id": 1, "nome": "Ana"},
        },
        {
            "id": 1,
            "idatendimento": 1,
            "idcolaborador": 1,
            "datadeapropriacao": "2026-01-01T18:00:00.000Z",
            "quantidadeapropriadas": 9,
            "idcolaborador2": {"id": 1, "nome": "Ana"},
        },
    ]
    launches = build_production_launches(rows)
    totals = daily_hours_by_employee(
        launches,
        eligible_atendimento_ids={"1"},
        colab_to_employee={"1": "ana"},
    )
    assert totals[("ana", "2026-01-01")] == 4


def test_skip_launch_without_date_or_colab():
    launch = ProductionLaunch(
        launch_id="x",
        atendimento_id="1",
        colaborador_id="99",
        hours=3.0,
        apropriacao_date=None,
    )
    totals = daily_hours_by_employee(
        [launch],
        eligible_atendimento_ids={"1"},
        colab_to_employee={"1": "ana"},
    )
    assert totals == {}


@patch("app.services.producao_hours.today_sao_paulo", return_value=date(2026, 1, 1))
def test_carga_diaria_payload_attention(_mock_today):
    payload = carga_diaria_payload(
        employee_id="joao",
        reference_date=None,
        daily_totals={("joao", "2026-01-01"): 9.0},
    )
    assert payload is not None
    assert payload["situacao"] == "atencao"
    assert "atenção" in payload["label"]


@patch("app.services.producao_hours.today_sao_paulo", return_value=date(2026, 1, 1))
def test_cards_daily_load_on_consolidated_card(_mock_today):
    atd_a = _atd(1, produto_id=869)
    atd_b = _atd(2, produto_id=870, cnpj="98765432000111", razao="B")
    state = build_app_state_from_sgt(
        atendimentos=[atd_a, atd_b],
        producao=[
            {
                **_prod(1, 5, "João", "2026-01-01T08:00:00.000Z"),
                "quantidadeapropriadas": 4,
            },
            {
                **_prod(2, 5, "João", "2026-01-01T09:00:00.000Z"),
                "quantidadeapropriadas": 5,
            },
        ],
        colaboradores=[{"id": 5, "nome": "João"}],
    )
    cards = build_consultant_cards(
        state, selected_group_ids=None, selected_product_ids=None, query=None
    )["items"]
    joao = [c for c in cards if "João" in c["employee_nome"]]
    assert len(joao) == 1
    assert joao[0]["carga_diaria"]["horas"] == 9.0
    assert joao[0]["carga_diaria"]["situacao"] == "atencao"
    assert joao[0]["horas_apropriadas"] == 9.0