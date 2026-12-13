"""Cards de consultores: segmentação, horas e deduplicação."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.services.consultant_cards import build_consultant_cards
from app.services.simple_store import AppState, set_state
from test_sgt_sync import _atd, _prod


def _state_two_products_same_consultant():
    atd_a = _atd(1, produto="NOVO B+P MANUFATURA ENXUTA", produto_id=869, razao="Empresa A")
    atd_b = _atd(
        2,
        produto="NOVO B+P EFICIÊNCIA ENERGÉTICA",
        produto_id=870,
        razao="Empresa B",
        cnpj="98765432000111",
    )
    from app.services.sgt_sync import build_app_state_from_sgt

    return build_app_state_from_sgt(
        atendimentos=[atd_a, atd_b],
        producao=[
            {
                **_prod(1, 5, "João Silva", "2026-01-01T10:00:00.000Z"),
                "quantidadeapropriadas": 3,
            },
            {
                **_prod(2, 5, "João Silva", "2026-01-02T10:00:00.000Z"),
                "quantidadeapropriadas": 5,
            },
        ],
        colaboradores=[{"id": 5, "nome": "João Silva"}],
    )


def test_segmentation_two_cards_same_person():
    state = _state_two_products_same_consultant()
    set_state(state)
    payload = build_consultant_cards(
        state,
        selected_group_ids=None,
        selected_product_ids=None,
        query=None,
    )
    joao = [c for c in payload["items"] if c["employee_nome"] == "João Silva"]
    assert len(joao) == 2
    assert joao[0]["segment_total"] == 2
    assert joao[0]["segment_index"] == 1
    assert joao[1]["segment_index"] == 2
    assert joao[0]["carga_diaria"] is not None
    hours = sorted(c["horas_apropriadas"] for c in joao)
    assert hours == [3.0, 5.0]


def test_summary_hours_no_double_count_across_segments():
    state = _state_two_products_same_consultant()
    payload = build_consultant_cards(
        state,
        selected_group_ids=None,
        selected_product_ids=None,
        query=None,
    )
    assert payload["summary"]["horas_apropriadas_total"] == 8.0
    assert payload["summary"]["horas_status"] == "calculated"


def test_excel_source_hours_unavailable():
    state = _state_two_products_same_consultant()
    state = AppState(
        source_filename="x.xlsx",
        source_kind="excel",
        employees=state.employees,
        companies_by_employee=state.companies_by_employee,
        company_index=state.company_index,
        products=state.products,
        production_launches=[],
    )
    payload = build_consultant_cards(
        state,
        selected_group_ids=None,
        selected_product_ids=None,
        query=None,
    )
    assert payload["items"]
    assert all(i["horas_status"] == "unavailable" for i in payload["items"])
    assert payload["summary"]["horas_status"] == "unavailable"


def test_api_meta_lists_features(client: TestClient):
    res = client.get("/api/meta")
    assert res.status_code == 200
    body = res.json()
    assert body["features"]["funcionarios_cards"] is True
    assert body["features"]["carga_diaria"] is True


def test_api_funcionarios_cards(client: TestClient):
    state = _state_two_products_same_consultant()
    set_state(state)
    res = client.get("/api/funcionarios/cards")
    assert res.status_code == 200
    body = res.json()
    assert body["loaded"] is True
    assert body["summary"]["cards"] >= 2