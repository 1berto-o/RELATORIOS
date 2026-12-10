"""Filtro dinâmico de produtos na API de leitura."""

from __future__ import annotations

from pathlib import Path

from openpyxl import Workbook

from app.services.product_catalog import excel_product_id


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

MANUFATURA = "NOVO B+P MANUFATURA ENXUTA"
EFICIENCIA = "NOVO B+P EFICIÊNCIA ENERGÉTICA"
SMART = "NOVO B+P SMART FACTORY"


def _save(path: Path, rows: list[list]) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Atendimentos"
    ws.append(HEADERS)
    for row in rows:
        ws.append(row)
    wb.save(path)


def _fixture_rows() -> list[list]:
    return [
        [
            "M1",
            "Aceito/Em execução",
            "Ana Silva; Bruno Costa",
            "12.345.678/0001-90",
            "Empresa Alpha Ltda",
            "Alpha",
            "Micro Empresa",
            None,
            MANUFATURA,
            "2026-01-01",
        ],
        [
            "E1",
            "Aceito/Em execução",
            "Ana Silva",
            "12.345.678/0001-90",
            "Empresa Alpha Ltda",
            "Alpha",
            "Pequeno Porte",
            None,
            EFICIENCIA,
            "2026-02-01",
        ],
        [
            "S1",
            "Aceito/Em execução",
            "Ana Silva",
            "98.765.432/0001-10",
            "Empresa Smart",
            "Smart",
            "Demais",
            None,
            SMART,
            "2026-03-01",
        ],
        [
            "S2",
            "Aceito/Em execução",
            "Carla Dias",
            "11.111.111/0001-11",
            "Empresa Só Smart",
            "SoSmart",
            "Demais",
            None,
            SMART,
            "2026-04-01",
        ],
    ]


def _import(client, tmp_path: Path):
    path = tmp_path / "filtro.xlsx"
    _save(path, _fixture_rows())
    with path.open("rb") as fh:
        resp = client.post(
            "/api/import",
            files={
                "file": (
                    "filtro.xlsx",
                    fh,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
    assert resp.status_code == 200, resp.text
    catalog = {p["nome"]: p["id"] for p in client.get("/api/produtos").json()["items"]}
    return catalog


def test_filter_single_product(client, tmp_path: Path):
    catalog = _import(client, tmp_path)
    mid = catalog[MANUFATURA]
    funcs = client.get("/api/funcionarios", params=[("produto", mid)]).json()["items"]
    nomes = {f["nome"] for f in funcs}
    assert nomes == {"Ana Silva", "Bruno Costa"}
    assert "Carla Dias" not in nomes

    ana = next(f for f in funcs if f["nome"] == "Ana Silva")
    assert ana["empresas_count"] == 1
    empresas = client.get(
        f"/api/funcionarios/{ana['id']}/empresas",
        params=[("produto", mid)],
    ).json()["items"]
    assert len(empresas) == 1
    assert empresas[0]["atendimentos_count"] == 1
    assert empresas[0]["atendimentos"][0]["atendimento_id"] == "M1"
    assert empresas[0]["atendimentos"][0]["produto_id"] == mid


def test_filter_multiple_products(client, tmp_path: Path):
    catalog = _import(client, tmp_path)
    ids = [catalog[MANUFATURA], catalog[EFICIENCIA]]
    params = [("produto", i) for i in ids]
    funcs = client.get("/api/funcionarios", params=params).json()["items"]
    ana = next(f for f in funcs if f["nome"] == "Ana Silva")
    assert ana["empresas_count"] == 1
    empresas = client.get(f"/api/funcionarios/{ana['id']}/empresas", params=params).json()[
        "items"
    ]
    atd_ids = {a["atendimento_id"] for a in empresas[0]["atendimentos"]}
    assert atd_ids == {"M1", "E1"}
    assert "S1" not in atd_ids


def test_filter_all_products(client, tmp_path: Path):
    catalog = _import(client, tmp_path)
    params = [("produto", pid) for pid in catalog.values()]
    funcs = client.get("/api/funcionarios", params=params).json()["items"]
    assert {f["nome"] for f in funcs} == {"Ana Silva", "Bruno Costa", "Carla Dias"}
    ana = next(f for f in funcs if f["nome"] == "Ana Silva")
    assert ana["empresas_count"] == 2
    empresas = client.get(f"/api/funcionarios/{ana['id']}/empresas", params=params).json()[
        "items"
    ]
    assert sum(e["atendimentos_count"] for e in empresas) == 3


def test_filter_none_selected(client, tmp_path: Path):
    _import(client, tmp_path)
    # produto= sem valor → seleção vazia
    funcs = client.get("/api/funcionarios", params=[("produto", "")]).json()["items"]
    assert funcs == []


def test_filter_invalid_product_ids(client, tmp_path: Path):
    _import(client, tmp_path)
    resp = client.get("/api/funcionarios", params=[("produto", "id-inexistente")])
    assert resp.status_code == 400
    assert "inválido" in resp.json()["detail"].lower() or "inexistente" in resp.json()[
        "detail"
    ].lower()


def test_unselected_product_attendance_hidden(client, tmp_path: Path):
    catalog = _import(client, tmp_path)
    mid = catalog[MANUFATURA]
    ana_id = next(
        f["id"] for f in client.get("/api/funcionarios").json()["items"] if f["nome"] == "Ana Silva"
    )
    empresas = client.get(
        f"/api/funcionarios/{ana_id}/empresas",
        params=[("produto", mid)],
    ).json()["items"]
    ids = {a["atendimento_id"] for e in empresas for a in e["atendimentos"]}
    assert "S1" not in ids
    assert "E1" not in ids
    assert "M1" in ids


def test_selected_product_attendance_visible(client, tmp_path: Path):
    catalog = _import(client, tmp_path)
    sid = catalog[SMART]
    ana_id = next(
        f["id"] for f in client.get("/api/funcionarios").json()["items"] if f["nome"] == "Ana Silva"
    )
    empresas = client.get(
        f"/api/funcionarios/{ana_id}/empresas",
        params=[("produto", sid)],
    ).json()["items"]
    assert len(empresas) == 1
    assert empresas[0]["nome"] == "Empresa Smart"
    assert empresas[0]["atendimentos"][0]["produto_nacional"] == SMART


def test_company_with_mixed_products(client, tmp_path: Path):
    catalog = _import(client, tmp_path)
    params = [("produto", catalog[MANUFATURA]), ("produto", catalog[EFICIENCIA])]
    ana_id = next(
        f["id"] for f in client.get("/api/funcionarios").json()["items"] if f["nome"] == "Ana Silva"
    )
    empresas = client.get(f"/api/funcionarios/{ana_id}/empresas", params=params).json()["items"]
    alpha = next(e for e in empresas if e["nome"] == "Empresa Alpha Ltda")
    assert alpha["atendimentos_count"] == 2
    assert {a["atendimento_id"] for a in alpha["atendimentos"]} == {"M1", "E1"}


def test_company_without_eligible_attendance_hidden(client, tmp_path: Path):
    catalog = _import(client, tmp_path)
    mid = catalog[MANUFATURA]
    ana_id = next(
        f["id"] for f in client.get("/api/funcionarios").json()["items"] if f["nome"] == "Ana Silva"
    )
    empresas = client.get(
        f"/api/funcionarios/{ana_id}/empresas",
        params=[("produto", mid)],
    ).json()["items"]
    nomes = {e["nome"] for e in empresas}
    assert "Empresa Smart" not in nomes
    assert "Empresa Alpha Ltda" in nomes


def test_counts_without_duplication(client, tmp_path: Path):
    catalog = _import(client, tmp_path)
    params = [("produto", catalog[MANUFATURA])]
    funcs = client.get("/api/funcionarios", params=params).json()["items"]
    ana = next(f for f in funcs if f["nome"] == "Ana Silva")
    bruno = next(f for f in funcs if f["nome"] == "Bruno Costa")
    assert ana["empresas_count"] == 1
    assert bruno["empresas_count"] == 1
    # M1 aparece sob Ana e Bruno (participantes), sem duplicar na mesma empresa
    for f in (ana, bruno):
        empresas = client.get(
            f"/api/funcionarios/{f['id']}/empresas",
            params=params,
        ).json()["items"]
        assert len(empresas) == 1
        assert empresas[0]["atendimentos_count"] == 1


def test_hierarchy_consultor_empresa_atendimento(client, tmp_path: Path):
    catalog = _import(client, tmp_path)
    params = [("produto", catalog[SMART])]
    carla = next(
        f
        for f in client.get("/api/funcionarios", params=params).json()["items"]
        if f["nome"] == "Carla Dias"
    )
    empresas = client.get(
        f"/api/funcionarios/{carla['id']}/empresas",
        params=params,
    ).json()["items"]
    assert len(empresas) == 1
    assert empresas[0]["nome"] == "Empresa Só Smart"
    assert empresas[0]["atendimentos"][0]["atendimento_id"] == "S2"


def test_additional_participants_preserved(client, tmp_path: Path):
    catalog = _import(client, tmp_path)
    mid = catalog[MANUFATURA]
    funcs = client.get("/api/funcionarios", params=[("produto", mid)]).json()["items"]
    assert {f["nome"] for f in funcs} == {"Ana Silva", "Bruno Costa"}


def test_products_loaded_dynamically_from_catalog(client, tmp_path: Path):
    catalog = _import(client, tmp_path)
    assert set(catalog) == {MANUFATURA, EFICIENCIA, SMART}
    for nome, pid in catalog.items():
        assert pid == excel_product_id(nome)
    defaults = client.get("/api/produtos").json()["default_selected_ids"]
    assert set(defaults) == {catalog[MANUFATURA], catalog[EFICIENCIA]}
