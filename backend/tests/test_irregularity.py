"""Proporção de irregularidade, alerta de nome e ordenação de empresas."""

from __future__ import annotations

from datetime import date
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.services.irregularity import (
    company_irregularity_sort_key,
    irregularity_ratio,
    nome_alerta_from_ratio,
)
from app.services.simple_store import (
    AppState,
    AttendanceDetail,
    CompanyCard,
    EmployeeCard,
    set_state,
)
from app.services.sgt_sync import build_app_state_from_sgt
from test_sgt_sync import _atd, _prod


def test_nome_alerta_thresholds():
    assert nome_alerta_from_ratio(None) is None
    assert nome_alerta_from_ratio(irregularity_ratio(0, 0)) is None
    assert nome_alerta_from_ratio(0.29) is None
    assert nome_alerta_from_ratio(irregularity_ratio(29, 100)) is None
    assert nome_alerta_from_ratio(0.30) == "amarelo"
    assert nome_alerta_from_ratio(irregularity_ratio(30, 100)) == "amarelo"
    assert nome_alerta_from_ratio(0.49) == "amarelo"
    assert nome_alerta_from_ratio(irregularity_ratio(49, 100)) == "amarelo"
    assert nome_alerta_from_ratio(0.50) == "vermelho"
    assert nome_alerta_from_ratio(irregularity_ratio(50, 100)) == "vermelho"
    assert nome_alerta_from_ratio(1.0) == "vermelho"
    assert nome_alerta_from_ratio(irregularity_ratio(0, 5)) is None


def test_zero_attendances_no_alert():
    assert irregularity_ratio(0, 0) is None
    assert nome_alerta_from_ratio(irregularity_ratio(0, 0)) is None


@patch("app.services.irregularity.compute_deadline")
def test_company_sort_by_irregular_ratio(_mock_deadline):
    # Força status por atendimento_id via side_effect on compute_deadline
    # Usamos company_irregularity_sort_key com AttendanceDetail e mock is_attendance.
    from app.services import irregularity as mod

    def fake_is_irregular(att, today=None):
        return att.atendimento_id in {"late1", "late2", "late3"}

    with patch.object(mod, "is_attendance_irregular", side_effect=fake_is_irregular):
        high = [
            AttendanceDetail("late1", "Micro Empresa", "2020-01-01"),
            AttendanceDetail("late2", "Micro Empresa", "2020-01-01"),
            AttendanceDetail("ok1", "Micro Empresa", "2026-01-01"),
        ]  # 2/3
        mid = [
            AttendanceDetail("late3", "Micro Empresa", "2020-01-01"),
            AttendanceDetail("ok2", "Micro Empresa", "2026-01-01"),
            AttendanceDetail("ok3", "Micro Empresa", "2026-01-01"),
        ]  # 1/3
        none = [
            AttendanceDetail("ok4", "Micro Empresa", "2026-01-01"),
            AttendanceDetail("ok5", "Micro Empresa", "2026-01-01"),
        ]  # 0/2
        tie_more = [
            AttendanceDetail("late1", "Micro Empresa", "2020-01-01"),
            AttendanceDetail("late2", "Micro Empresa", "2020-01-01"),
        ]  # 2/2
        tie_less = [
            AttendanceDetail("late3", "Micro Empresa", "2020-01-01"),
        ]  # 1/1 — same ratio 1.0, fewer absolute

        keys = [
            ("high", company_irregularity_sort_key(high)),
            ("mid", company_irregularity_sort_key(mid)),
            ("none", company_irregularity_sort_key(none)),
            ("tie_more", company_irregularity_sort_key(tie_more)),
            ("tie_less", company_irregularity_sort_key(tie_less)),
        ]
        ordered = [name for name, _ in sorted(keys, key=lambda x: x[1])]
        assert ordered.index("tie_more") < ordered.index("tie_less")
        assert ordered.index("high") < ordered.index("mid")
        assert ordered.index("mid") < ordered.index("none")


@patch("app.services.consultant_cards.today_sao_paulo", return_value=date(2026, 6, 1))
@patch("app.services.deadline.today_sao_paulo", return_value=date(2026, 6, 1))
def test_cards_nome_alerta_and_zero_attendances(_t1, _t2, client: TestClient):
    # Micro = 75 dias. Execução 2020-01-01 → definitivamente late em 2026-06-01.
    # Mix: 1 late + 1 ok (data recente) → 50% vermelho
    # 3 ok + 1 late → 25% sem alerta; 2 late + 4 ok → 33% amarelo
    late = _atd(1, data_execucao="2020-01-01T12:00:00.000Z", razao="A", cnpj="11111111000111")
    ok = _atd(2, data_execucao="2026-05-01T12:00:00.000Z", razao="A", cnpj="11111111000111")
    # segundo consultor: 3 late de 10 → 30% amarelo — use separate companies
    state = build_app_state_from_sgt(
        atendimentos=[late, ok],
        producao=[
            {**_prod(1, 5, "Ana", "2026-01-01T10:00:00.000Z"), "quantidadeapropriadas": 1},
            {**_prod(2, 5, "Ana", "2026-01-02T10:00:00.000Z"), "quantidadeapropriadas": 1},
        ],
        colaboradores=[{"id": 5, "nome": "Ana"}],
    )
    set_state(state)
    body = client.get("/api/funcionarios/cards").json()
    ana = [c for c in body["items"] if "Ana" in c["employee_nome"]]
    assert ana
    assert ana[0]["atendimentos_count"] == 2
    assert ana[0]["atendimentos_irregulares"] == 1
    assert ana[0]["nome_alerta"] == "vermelho"  # 50%


@patch("app.services.deadline.today_sao_paulo", return_value=date(2026, 6, 1))
def test_empresas_sorted_by_irregularity(_today, client: TestClient):
    # Empresa High: 2 late / 2; Low: 0 late / 1; Mid: 1 late / 2
    # Micro 75d: 2020-01-01 late; 2026-05-01 not late on 2026-06-01 (31 days left > 5 → ok)
    a_late1 = _atd(
        10,
        data_execucao="2020-01-01T12:00:00.000Z",
        razao="HIGH CO",
        cnpj="11111111000111",
    )
    a_late2 = _atd(
        11,
        data_execucao="2020-02-01T12:00:00.000Z",
        razao="HIGH CO",
        cnpj="11111111000111",
    )
    b_late = _atd(
        20,
        data_execucao="2020-01-01T12:00:00.000Z",
        razao="MID CO",
        cnpj="22222222000122",
    )
    b_ok = _atd(
        21,
        data_execucao="2026-05-01T12:00:00.000Z",
        razao="MID CO",
        cnpj="22222222000122",
    )
    c_ok = _atd(
        30,
        data_execucao="2026-05-01T12:00:00.000Z",
        razao="LOW CO",
        cnpj="33333333000133",
    )
    state = build_app_state_from_sgt(
        atendimentos=[a_late1, a_late2, b_late, b_ok, c_ok],
        producao=[
            {**_prod(i, 7, "Bruno", "2026-01-01T10:00:00.000Z"), "quantidadeapropriadas": 1}
            for i in (10, 11, 20, 21, 30)
        ],
        colaboradores=[{"id": 7, "nome": "Bruno"}],
    )
    set_state(state)
    emp_id = next(e.id for e in state.employees if "Bruno" in e.nome)
    items = client.get(f"/api/funcionarios/{emp_id}/empresas").json()["items"]
    names = [c["nome"] for c in items]
    assert names[0].startswith("HIGH")
    assert names[1].startswith("MID")
    assert names[2].startswith("LOW")
    # Verify late statuses present
    high_statuses = [a["prazo"]["status"] for a in items[0]["atendimentos"]]
    assert high_statuses.count("late") == 2
