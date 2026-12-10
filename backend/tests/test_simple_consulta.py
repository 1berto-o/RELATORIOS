from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pandas as pd
from openpyxl import Workbook

from app.services.deadline import compute_deadline


def _write_sample(path: Path) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Atendimentos"
    headers = [
        "ID",
        "STATUS",
        "CONSULTORES",
        "CNPJ",
        "RAZÃO SOCIAL",
        "CLIENTE",
        "PORTE RECEITA",
        "PORTE CONTRATAÇÃO",
        "PRODUTO NACIONAL",
        "DATA DE EXECUÇÃO",
        "DATA DE EMISSÃO",
        "DATA DE NEGOCIAÇÃO",
        "DATA DE ACEITAÇÃO",
    ]
    ws.append(headers)
    ws.append(
        [
            "A1",
            "Aceito/Em execução",
            "Ana Silva; Bruno Costa",
            "12.345.678/0001-90",
            "Empresa Alpha Ltda",
            "Alpha",
            "Micro Empresa",
            "Micro Empresa",
            "NOVO B+P MANUFATURA ENXUTA",
            "2026-01-01",
            "2024-06-10",
            "2024-08-01",
            "2024-05-20",
        ]
    )
    ws.append(
        [
            "A2",
            "Aceito/Em execução",
            "Ana Silva",
            "12.345.678/0001-90",
            "Empresa Alpha Ltda",
            "Alpha",
            "Pequeno Porte",
            None,
            "NOVO B+P EFICIÊNCIA ENERGÉTICA",
            "2026-02-01",
            "2025-01-02",
            "2025-01-10",
            "2025-01-15",
        ]
    )
    ws.append(
        [
            "B1",
            "Aceito/Contratado",
            "Ana Silva",
            "98.765.432/0001-10",
            "Empresa Beta SA",
            "Beta",
            "Demais",
            "Demais",
            "NOVO B+P MANUFATURA ENXUTA",
            "2024-01-01",
            "2024-01-01",
            "2024-01-02",
            "2024-01-03",
        ]
    )
    ws.append(
        [
            "C1",
            "Concluído",
            "Bruno Costa",
            "11.111.111/0001-11",
            "Empresa Gamma",
            "Gamma",
            "Pequeno Porte",
            None,
            "NOVO B+P MANUFATURA ENXUTA",
            "2023-01-01",
            "2023-01-01",
            "2023-01-02",
            "2023-01-03",
        ]
    )
    ws.append(
        [
            "D1",
            "Aceito/Em execução",
            "Bruno Costa",
            "22.222.222/0001-22",
            "Empresa Delta",
            "Delta",
            "Demais",
            "Demais",
            "NOVO B+P MANUFATURA ENXUTA",
            None,
            None,
            "2024-03-01",
            "2024-03-05",
        ]
    )
    wb.save(path)


def test_import_filters_and_deadlines(client, tmp_path):
    path = tmp_path / "amostra.xlsx"
    _write_sample(path)

    with path.open("rb") as fh:
        resp = client.post(
            "/api/import",
            files={"file": ("amostra.xlsx", fh, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
    assert resp.status_code == 200, resp.text

    funcs = client.get("/api/funcionarios").json()["items"]
    nomes = {f["nome"] for f in funcs}
    assert nomes == {"Ana Silva", "Bruno Costa"}

    ana = next(f for f in funcs if f["nome"] == "Ana Silva")
    assert ana["empresas_count"] == 1
    ana_emp = client.get(f"/api/funcionarios/{ana['id']}/empresas").json()["items"]
    assert len(ana_emp) == ana["empresas_count"]
    assert ana_emp[0]["nome"] == "Empresa Alpha Ltda"
    assert ana_emp[0]["atendimentos_count"] == 2

    by_id = {a["atendimento_id"]: a for a in ana_emp[0]["atendimentos"]}
    assert by_id["A1"]["data_execucao"] == "2026-01-01"
    assert by_id["A1"]["prazo"]["prazo_dias"] == 75
    assert by_id["A1"]["prazo"]["data_final_prevista"] == "2026-03-17"
    assert by_id["A2"]["prazo"]["prazo_dias"] == 90
    assert by_id["A2"]["prazo"]["data_final_prevista"] == "2026-05-02"
    assert by_id["A1"]["porte"] == "Micro Empresa"
    assert by_id["A2"]["porte"] == "Pequeno Porte"

    bruno = next(f for f in funcs if f["nome"] == "Bruno Costa")
    assert bruno["empresas_count"] == 2
    bruno_emp = client.get(f"/api/funcionarios/{bruno['id']}/empresas").json()["items"]
    assert len(bruno_emp) == bruno["empresas_count"]
    nomes_b = {e["nome"] for e in bruno_emp}
    assert "Empresa Alpha Ltda" in nomes_b
    assert "Empresa Delta" in nomes_b
    assert "Empresa Beta SA" not in nomes_b

    delta = next(e for e in bruno_emp if e["nome"] == "Empresa Delta")
    d0 = delta["atendimentos"][0]
    assert d0["data_execucao"] is None
    assert d0["prazo"]["pode_calcular"] is False
    assert d0["prazo"]["status"] == "none"
    assert d0["prazo"]["status_label"] == "Não iniciada"

    detail = client.get(f"/api/funcionarios/{ana['id']}/empresas/{ana_emp[0]['company_key']}")
    assert detail.status_code == 404


def test_reference_workbook_em_execucao_only(client, reference_xlsx: Path):
    with reference_xlsx.open("rb") as fh:
        resp = client.post(
            "/api/import",
            files={
                "file": (
                    reference_xlsx.name,
                    fh,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
    assert resp.status_code == 200, resp.text
    stats = resp.json()["stats"]
    atd = pd.read_excel(reference_xlsx, sheet_name="Atendimentos", dtype=object)
    em = atd[atd["STATUS"].astype(str).str.strip() == "Aceito/Em execução"]
    em = em[
        em["PRODUTO NACIONAL"].notna()
        & (em["PRODUTO NACIONAL"].astype(str).str.strip() != "")
        & (em["PRODUTO NACIONAL"].astype(str).str.strip() != "nan")
    ]
    expected = int(len(em))
    assert stats["atendimentos_em_execucao"] == expected
    assert stats["funcionarios"] == 20
    assert stats["produtos"] == 3

    catalog = client.get("/api/produtos").json()
    assert len(catalog["default_selected_ids"]) == 2

    funcs = client.get("/api/funcionarios").json()["items"]
    assert len(funcs) == 20

    sample = funcs[0]
    empresas = client.get(f"/api/funcionarios/{sample['id']}/empresas").json()["items"]
    assert empresas

    for emp in empresas:
        assert len(emp["atendimentos"]) == emp["atendimentos_count"]
        for a in emp["atendimentos"]:
            if a["data_execucao"]:
                expected_due = compute_deadline(a["data_execucao"], a["porte"], today=date.today())
                assert a["prazo"]["data_final_prevista"] == expected_due["data_final_prevista"]
                assert a["prazo"]["status"] == expected_due["status"]
            else:
                assert a["prazo"]["pode_calcular"] is False


def test_replace_import(client, tmp_path):
    path1 = tmp_path / "a.xlsx"
    _write_sample(path1)
    with path1.open("rb") as fh:
        client.post(
            "/api/import",
            files={"file": ("a.xlsx", fh, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
    assert len(client.get("/api/funcionarios").json()["items"]) == 2

    wb = Workbook()
    ws = wb.active
    ws.title = "Atendimentos"
    ws.append(
        [
            "ID",
            "STATUS",
            "CONSULTORES",
            "CNPJ",
            "RAZÃO SOCIAL",
            "CLIENTE",
            "PORTE RECEITA",
            "PORTE CONTRATAÇÃO",
            "PRODUTO NACIONAL",
            "DATA DE EXECUÇÃO",
        ]
    )
    ws.append(
        [
            "Z1",
            "Aceito/Em execução",
            "Carla Dias",
            "33.333.333/0001-33",
            "Empresa Zeta",
            "Zeta",
            "Demais",
            None,
            "NOVO B+P MANUFATURA ENXUTA",
            (date.today() - timedelta(days=10)).isoformat(),
        ]
    )
    path2 = tmp_path / "b.xlsx"
    wb.save(path2)
    with path2.open("rb") as fh:
        resp = client.post(
            "/api/import",
            files={"file": ("b.xlsx", fh, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
    assert resp.status_code == 200
    items = client.get("/api/funcionarios").json()["items"]
    assert len(items) == 1
    assert items[0]["nome"] == "Carla Dias"
