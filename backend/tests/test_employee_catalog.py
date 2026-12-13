"""Catálogo de funcionários independente de grupo/projeto."""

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
    "TÍTULO",
]

MANUFATURA = "NOVO B+P MANUFATURA ENXUTA"
EFICIENCIA = "NOVO B+P EFICIÊNCIA ENERGÉTICA"
POT = "POTENCIALIZEE NACIONAL"


def _import(client, tmp_path: Path) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Atendimentos"
    ws.append(HEADERS)
    rows = [
        ["A1", "Aceito/Em execução", "Ana Silva", "11.111.111/0001-11", "Empresa Alfa", "Alfa", "Micro Empresa", None, MANUFATURA, "2026-01-01", "Manufatura Alfa"],
        ["A2", "Aceito/Em execução", "Ana Silva", "22.222.222/0001-22", "Empresa Beta", "Beta", "Pequena Empresa", None, EFICIENCIA, "2026-01-02", "Energia Beta"],
        ["B1", "Aceito/Em execução", "Bruno Costa", "33.333.333/0001-33", "Empresa Gama", "Gama", "Micro Empresa", None, POT, "2026-01-03", "Potencial Gama"],
        ["C1", "Concluído", "Carlos Sem Elegivel", "44.444.444/0001-44", "Empresa Delta", "Delta", "Micro Empresa", None, MANUFATURA, "2026-01-04", "Fora"],
    ]
    for row in rows:
        ws.append(row)
    path = tmp_path / "catalogo.xlsx"
    wb.save(path)
    with path.open("rb") as fh:
        resp = client.post(
            "/api/import",
            files={
                "file": (
                    "catalogo.xlsx",
                    fh,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
    assert resp.status_code == 200


def test_catalog_lists_eligible_employees_without_group(client, tmp_path: Path):
    _import(client, tmp_path)
    catalog = client.get("/api/funcionarios/catalogo").json()["items"]
    names = [i["nome"] for i in catalog]
    assert names == ["Ana Silva", "Bruno Costa"]
    assert "Carlos Sem Elegivel" not in names
    assert len({i["id"] for i in catalog}) == 2
    blocked = client.get("/api/funcionarios", params=[("grupo", "")]).json()["items"]
    assert blocked == []


def test_employee_keeps_attendances_across_groups_and_projects(client, tmp_path: Path):
    _import(client, tmp_path)
    catalog = {i["nome"]: i for i in client.get("/api/funcionarios/catalogo").json()["items"]}
    ana = catalog["Ana Silva"]
    empresas = client.get(f"/api/funcionarios/{ana['id']}/empresas").json()["items"]
    ids = {a["atendimento_id"] for e in empresas for a in e["atendimentos"]}
    assert ids == {"A1", "A2"}
    assert ana["empresas_count"] == 2


def test_employee_intersects_group_and_project(client, tmp_path: Path):
    _import(client, tmp_path)
    catalog = {i["nome"]: i for i in client.get("/api/funcionarios/catalogo").json()["items"]}
    ana_id = catalog["Ana Silva"]["id"]
    products = {p["nome"]: p["id"] for p in client.get("/api/produtos").json()["items"]}
    only_me = client.get(
        f"/api/funcionarios/{ana_id}/empresas",
        params=[("grupo", "bp"), ("produto", products[MANUFATURA])],
    ).json()["items"]
    ids = {a["atendimento_id"] for e in only_me for a in e["atendimentos"]}
    assert ids == {"A1"}
    scoped = client.get(
        "/api/funcionarios",
        params=[("grupo", "bp"), ("produto", products[MANUFATURA])],
    ).json()["items"]
    assert [i["nome"] for i in scoped] == ["Ana Silva"]
    assert scoped[0]["empresas_count"] == 1


def test_employee_name_search_does_not_change_official_count(client, tmp_path: Path):
    _import(client, tmp_path)
    ana = next(i for i in client.get("/api/funcionarios/catalogo").json()["items"] if i["nome"] == "Ana Silva")
    hit = client.get(
        f"/api/funcionarios/{ana['id']}/empresas",
        params={"q": "beta"},
    ).json()
    assert hit["funcionario"]["empresas_count"] == 2
    assert {a["atendimento_id"] for e in hit["items"] for a in e["atendimentos"]} == {"A2"}


def test_same_consultant_is_not_duplicated(client, tmp_path: Path):
    _import(client, tmp_path)
    anas = [i for i in client.get("/api/funcionarios/catalogo").json()["items"] if i["nome"] == "Ana Silva"]
    assert len(anas) == 1
