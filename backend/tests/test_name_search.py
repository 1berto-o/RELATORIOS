"""Pesquisa por nome (acentos, parcial, empresa e atendimento)."""

from __future__ import annotations

from pathlib import Path

from openpyxl import Workbook


HEADERS = [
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


def _import(client, tmp_path: Path) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Atendimentos"
    ws.append(HEADERS)
    ws.append(
        [
            "A100",
            "Aceito/Em execução",
            "José da Silva",
            "12.345.678/0001-90",
            "Empresa Açúcar Ltda",
            "E1",
            "Micro Empresa",
            None,
            "NOVO B+P MANUFATURA ENXUTA",
            "2026-01-10",
        ]
    )
    ws.append(
        [
            "A200",
            "Aceito/Em execução",
            "Maria Souza",
            "98.765.432/0001-10",
            "Outra Empresa SA",
            "E2",
            "Pequena Empresa",
            None,
            "NOVO B+P EFICIÊNCIA ENERGÉTICA",
            "2026-01-11",
        ]
    )
    path = tmp_path / "name-search.xlsx"
    wb.save(path)
    with path.open("rb") as fh:
        resp = client.post(
            "/api/import",
            files={
                "file": (
                    "name-search.xlsx",
                    fh,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
    assert resp.status_code == 200


def test_search_consultant_partial_case_insensitive(client, tmp_path: Path):
    _import(client, tmp_path)
    items = client.get("/api/funcionarios", params={"q": "jose"}).json()["items"]
    assert [i["nome"] for i in items] == ["José da Silva"]


def test_search_accent_insensitive(client, tmp_path: Path):
    _import(client, tmp_path)
    items = client.get("/api/funcionarios", params={"q": "acucar"}).json()["items"]
    assert [i["nome"] for i in items] == ["José da Silva"]
    assert items[0]["empresas_count"] == 1


def test_search_company_respects_product_scope(client, tmp_path: Path):
    _import(client, tmp_path)
    catalog = {p["nome"]: p["id"] for p in client.get("/api/produtos").json()["items"]}
    ee = catalog["NOVO B+P EFICIÊNCIA ENERGÉTICA"]
    items = client.get(
        "/api/funcionarios",
        params=[("q", "acucar"), ("produto", ee)],
    ).json()["items"]
    assert items == []


def test_search_attendance_id(client, tmp_path: Path):
    _import(client, tmp_path)
    items = client.get("/api/funcionarios", params={"q": "A200"}).json()["items"]
    assert [i["nome"] for i in items] == ["Maria Souza"]


def test_empresas_name_filter_keeps_official_count(client, tmp_path: Path):
    _import(client, tmp_path)
    jose = next(
        i for i in client.get("/api/funcionarios").json()["items"] if "José" in i["nome"]
    )
    # Sem pesquisa: 1 empresa
    full = client.get(f"/api/funcionarios/{jose['id']}/empresas").json()
    assert full["funcionario"]["empresas_count"] == 1
    assert len(full["items"]) == 1

    miss = client.get(
        f"/api/funcionarios/{jose['id']}/empresas",
        params={"q": "inexistente"},
    ).json()
    assert miss["funcionario"]["empresas_count"] == 1  # contagem oficial intacta
    assert miss["items"] == []

    hit = client.get(
        f"/api/funcionarios/{jose['id']}/empresas",
        params={"q": "acucar"},
    ).json()
    assert hit["funcionario"]["empresas_count"] == 1
    assert len(hit["items"]) == 1
