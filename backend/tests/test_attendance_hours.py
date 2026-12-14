"""Horas previstas/consumidas/saldo por atendimento."""

from __future__ import annotations

from app.services.attendance_hours import (
    META_HORAS_DEMAIS,
    META_HORAS_MICRO,
    META_HORAS_PEQUENA,
    build_attendance_hours_payload,
    hours_consumed_by_attendance,
    meta_horas_for_porte,
)
from app.services.producao_hours import ProductionLaunch, build_production_launches
from app.services.simple_store import (
    AppState,
    AttendanceDetail,
    CompanyCard,
    EmployeeCard,
    set_state,
)


def test_metas_by_porte():
    assert meta_horas_for_porte("Micro Empresa")[0] == META_HORAS_MICRO
    assert meta_horas_for_porte("Pequeno Porte")[0] == META_HORAS_PEQUENA
    assert meta_horas_for_porte("Demais")[0] == META_HORAS_DEMAIS
    meta, cat, label = meta_horas_for_porte("Porte Especial XYZ")
    assert meta is None and cat is None and label == "Porte Especial XYZ"
    assert meta_horas_for_porte(None)[0] is None


def test_sem_apropriacao_and_partial_and_exact_and_over():
    none_payload = build_attendance_hours_payload(
        "Micro Empresa", consumidas=0.0, hours_status="no_launches", source_kind="sgt"
    )
    assert none_payload["horas_previstas"] == 76
    assert none_payload["horas_consumidas"] == 0
    assert none_payload["horas_restantes"] == 76
    assert none_payload["situacao"] == "sem_apropriacao"

    partial = build_attendance_hours_payload(
        "Pequeno Porte", consumidas=40.0, hours_status="calculated", source_kind="sgt"
    )
    assert partial["horas_previstas"] == 96
    assert partial["horas_restantes"] == 56
    assert partial["situacao"] == "dentro"

    near = build_attendance_hours_payload(
        "Demais", consumidas=110.0, hours_status="calculated", source_kind="sgt"
    )
    assert near["horas_previstas"] == 120
    assert near["situacao"] == "proximo"

    exact = build_attendance_hours_payload(
        "Micro Empresa", consumidas=76.0, hours_status="calculated", source_kind="sgt"
    )
    assert exact["horas_restantes"] == 0
    assert exact["situacao"] == "na_meta"

    over = build_attendance_hours_payload(
        "Micro Empresa", consumidas=80.0, hours_status="calculated", source_kind="sgt"
    )
    assert over["horas_restantes"] == -4
    assert over["situacao"] == "excedido"
    assert over["percentual_consumido"] > 100


def test_porte_desconhecido_nao_atribui_meta():
    payload = build_attendance_hours_payload(
        "Categoria Inventada", consumidas=10.0, hours_status="calculated", source_kind="sgt"
    )
    assert payload["horas_previstas"] is None
    assert payload["porte_pendente"] is True
    assert payload["situacao"] == "porte_pendente"
    assert payload["horas_restantes"] is None


def test_multi_consultores_same_attendance_dedup():
    rows = [
        {
            "id": 1,
            "idatendimento": 100,
            "idcolaborador": 1,
            "quantidadeapropriadas": 10,
            "datadeapropriacao": "2026-01-01T12:00:00Z",
        },
        {
            "id": 2,
            "idatendimento": 100,
            "idcolaborador": 2,
            "quantidadeapropriadas": 15,
            "datadeapropriacao": "2026-01-01T13:00:00Z",
        },
        {
            "id": 1,
            "idatendimento": 100,
            "idcolaborador": 1,
            "quantidadeapropriadas": 99,
            "datadeapropriacao": "2026-01-01T12:00:00Z",
        },
    ]
    launches = build_production_launches(rows)
    by_atd = hours_consumed_by_attendance(launches, atendimento_ids={"100"})
    hours, status = by_atd["100"]
    assert hours == 25.0
    assert status == "calculated"


def test_one_consultant_multiple_attendances_isolated():
    launches = [
        ProductionLaunch("id:1", "10", "1", 5.0, "2026-01-01"),
        ProductionLaunch("id:2", "20", "1", 7.0, "2026-01-01"),
    ]
    by_atd = hours_consumed_by_attendance(launches)
    assert by_atd["10"][0] == 5.0
    assert by_atd["20"][0] == 7.0


def test_empresas_endpoint_exposes_attendance_hours(client):
    detail = AttendanceDetail(
        atendimento_id="9001",
        porte="Micro Empresa",
        data_execucao="2026-01-01",
        produto_nacional="NOVO B+P MANUFATURA ENXUTA",
        produto_id="869",
        responsavel_estimado_id="ana",
        responsavel_estimado_nome="Ana Silva",
    )
    company = CompanyCard(
        company_key="c1",
        nome="Empresa X",
        porte="Micro Empresa",
        shared=False,
        atendimentos=[detail],
        cnpj="12345678000199",
    )
    launches = build_production_launches(
        [
            {
                "id": 77,
                "idatendimento": 9001,
                "idcolaborador": 5,
                "quantidadeapropriadas": 20,
                "datadeapropriacao": "2026-01-02T10:00:00Z",
            }
        ]
    )
    set_state(
        AppState(
            source_filename="sgt-sync",
            source_kind="sgt",
            employees=[EmployeeCard(id="ana", nome="Ana Silva")],
            companies_by_employee={"ana": [company]},
            production_launches=launches,
            colab_id_to_employee_id={"5": "ana"},
        )
    )
    data = client.get("/api/funcionarios/ana/empresas").json()
    atd = data["items"][0]["atendimentos"][0]
    assert "horas" in atd
    assert atd["horas"]["horas_previstas"] == 76
    assert atd["horas"]["horas_consumidas"] == 20
    assert atd["horas"]["horas_restantes"] == 56
    assert atd["horas"]["situacao"] == "dentro"

    meta = client.get("/api/meta").json()
    assert meta["features"]["horas_por_atendimento"] is True
    assert meta["api_build"].startswith("2.5.0")


def test_excel_source_marks_hours_unavailable(client):
    detail = AttendanceDetail(
        atendimento_id="1",
        porte="Demais",
        data_execucao="2026-01-01",
        produto_nacional="X",
        produto_id="1",
    )
    company = CompanyCard(
        company_key="c1",
        nome="Emp",
        porte="Demais",
        shared=False,
        atendimentos=[detail],
    )
    set_state(
        AppState(
            source_filename="planilha.xlsx",
            source_kind="excel",
            employees=[EmployeeCard(id="ana", nome="Ana")],
            companies_by_employee={"ana": [company]},
            production_launches=[],
        )
    )
    atd = client.get("/api/funcionarios/ana/empresas").json()["items"][0]["atendimentos"][0]
    assert atd["horas"]["situacao"] == "indisponivel"
    assert atd["horas"]["horas_previstas"] == 120


def test_attendance_present_in_multiple_views_same_consumption(client):
    """Mesmo atendimento sob dois consultores: consumo idêntico (sem duplicar lançamento)."""
    detail = AttendanceDetail(
        atendimento_id="55",
        porte="Pequeno Porte",
        data_execucao="2026-01-01",
        produto_nacional="NOVO B+P MANUFATURA ENXUTA",
        produto_id="869",
        shared=True,
        responsavel_estimado_id="ana",
        responsavel_estimado_nome="Ana",
        participantes=[],
    )
    company = CompanyCard(
        company_key="c55",
        nome="Shared Co",
        porte="Pequeno Porte",
        shared=True,
        atendimentos=[detail],
        cnpj="11222333000144",
    )
    launches = build_production_launches(
        [
            {
                "id": 501,
                "idatendimento": 55,
                "idcolaborador": 1,
                "quantidadeapropriadas": 30,
                "datadeapropriacao": "2026-01-03T15:00:00Z",
            }
        ]
    )
    set_state(
        AppState(
            source_filename="sgt-sync",
            source_kind="sgt",
            employees=[
                EmployeeCard(id="ana", nome="Ana"),
                EmployeeCard(id="joao", nome="João"),
            ],
            companies_by_employee={"ana": [company], "joao": [company]},
            production_launches=launches,
            colab_id_to_employee_id={"1": "ana"},
        )
    )
    for emp in ("ana", "joao"):
        horas = client.get(f"/api/funcionarios/{emp}/empresas").json()["items"][0]["atendimentos"][0][
            "horas"
        ]
        assert horas["horas_previstas"] == 96
        assert horas["horas_consumidas"] == 30
        assert horas["horas_restantes"] == 66


def test_sao_paulo_date_boundary_for_apropriacao():
    """UTC perto da meia-noite vira dia anterior em America/Sao_Paulo."""
    from app.services.producao_hours import apropriacao_date_sp

    # 2026-01-02 02:30 UTC = 2026-01-01 23:30 SP
    assert apropriacao_date_sp("2026-01-02T02:30:00Z") == "2026-01-01"
    # 2026-01-02 03:30 UTC = 2026-01-02 00:30 SP
    assert apropriacao_date_sp("2026-01-02T03:30:00Z") == "2026-01-02"
