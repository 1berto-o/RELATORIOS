"""Cards de consultores: consolidação por pessoa, horas e deduplicação."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.services.consultant_cards import build_consultant_cards
from app.services.simple_store import AppState, set_state
from app.services.sgt_sync import build_app_state_from_sgt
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


def _state_same_company_two_products():
    """Mesma empresa em dois projetos → empresas_count consolidado = 1."""
    atd_a = _atd(
        1,
        produto="NOVO B+P MANUFATURA ENXUTA",
        produto_id=869,
        razao="Empresa Unica",
        cnpj="11111111000111",
    )
    atd_b = _atd(
        2,
        produto="NOVO B+P EFICIÊNCIA ENERGÉTICA",
        produto_id=870,
        razao="Empresa Unica",
        cnpj="11111111000111",
    )
    return build_app_state_from_sgt(
        atendimentos=[atd_a, atd_b],
        producao=[
            {**_prod(1, 5, "Maria", "2026-01-01T10:00:00.000Z"), "quantidadeapropriadas": 2},
            {**_prod(2, 5, "Maria", "2026-01-02T10:00:00.000Z"), "quantidadeapropriadas": 4},
        ],
        colaboradores=[{"id": 5, "nome": "Maria"}],
    )


def _state_two_people_similar_names():
    atd_a = _atd(1, produto_id=869, razao="A", cnpj="11111111000111")
    atd_b = _atd(2, produto_id=870, razao="B", cnpj="22222222000122")
    return build_app_state_from_sgt(
        atendimentos=[atd_a, atd_b],
        producao=[
            {**_prod(1, 5, "Ana Silva", "2026-01-01T10:00:00.000Z"), "quantidadeapropriadas": 1},
            {**_prod(2, 6, "Ana Silvia", "2026-01-01T10:00:00.000Z"), "quantidadeapropriadas": 1},
        ],
        colaboradores=[{"id": 5, "nome": "Ana Silva"}, {"id": 6, "nome": "Ana Silvia"}],
    )


def test_same_person_multiple_products_one_card():
    state = _state_two_products_same_consultant()
    set_state(state)
    payload = build_consultant_cards(
        state,
        selected_group_ids=None,
        selected_product_ids=None,
        query=None,
    )
    joao = [c for c in payload["items"] if c["employee_nome"] == "João Silva"]
    assert len(joao) == 1
    card = joao[0]
    assert card["segment_total"] is None
    assert card["segment_index"] is None
    assert card["segment_id"] is None
    assert card["segment_label"] == "Visão geral"
    assert card["atendimentos_count"] == 2
    assert card["empresas_count"] == 2
    assert card["horas_apropriadas"] == 8.0
    assert card["card_id"] == card["employee_id"]
    assert payload["summary"]["cards"] == payload["summary"]["pessoas"]


def test_summary_hours_no_double_count_across_products():
    state = _state_two_products_same_consultant()
    payload = build_consultant_cards(
        state,
        selected_group_ids=None,
        selected_product_ids=None,
        query=None,
    )
    assert payload["summary"]["horas_apropriadas_total"] == 8.0
    assert payload["summary"]["horas_status"] == "calculated"


def test_filter_single_product_keeps_scoped_counts():
    state = _state_two_products_same_consultant()
    payload = build_consultant_cards(
        state,
        selected_group_ids=None,
        selected_product_ids={"869"},
        query=None,
    )
    joao = [c for c in payload["items"] if c["employee_nome"] == "João Silva"]
    assert len(joao) == 1
    assert joao[0]["atendimentos_count"] == 1
    assert joao[0]["horas_apropriadas"] == 3.0
    assert joao[0]["segment_id"] == "869"
    assert joao[0]["segment_total"] is None


def test_same_company_across_products_deduped():
    state = _state_same_company_two_products()
    payload = build_consultant_cards(
        state,
        selected_group_ids=None,
        selected_product_ids=None,
        query=None,
    )
    maria = [c for c in payload["items"] if c["employee_nome"] == "Maria"]
    assert len(maria) == 1
    assert maria[0]["atendimentos_count"] == 2
    assert maria[0]["empresas_count"] == 1
    assert maria[0]["horas_apropriadas"] == 6.0


def test_similar_names_remain_distinct_people():
    state = _state_two_people_similar_names()
    payload = build_consultant_cards(
        state,
        selected_group_ids=None,
        selected_product_ids=None,
        query=None,
    )
    names = sorted(c["employee_nome"] for c in payload["items"])
    assert names == ["Ana Silva", "Ana Silvia"]
    assert len({c["employee_id"] for c in payload["items"]}) == 2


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


def test_api_funcionarios_cards_consolidated(client: TestClient):
    state = _state_two_products_same_consultant()
    set_state(state)
    res = client.get("/api/funcionarios/cards")
    assert res.status_code == 200
    body = res.json()
    assert body["loaded"] is True
    joao = [c for c in body["items"] if c["employee_nome"] == "João Silva"]
    assert len(joao) == 1
    assert body["summary"]["cards"] == body["summary"]["pessoas"]
    assert "Recorte" not in str(joao[0])
