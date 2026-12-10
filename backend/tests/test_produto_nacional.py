"""Filtro obrigatório por PRODUTO NACIONAL (dois produtos autorizados)."""

from __future__ import annotations

from pathlib import Path

from openpyxl import Workbook

from app.services.simple_excel import (
    AUTHORIZED_PRODUCTS,
    _is_authorized_product,
    _norm_product,
    load_workbook_bytes,
)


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


def _save(path: Path, rows: list[list]) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Atendimentos"
    ws.append(HEADERS)
    for row in rows:
        ws.append(row)
    wb.save(path)


def test_norm_product_collapses_whitespace_and_case():
    assert _norm_product("  NOVO   B+P   MANUFATURA  ENXUTA  ") == _norm_product(
        AUTHORIZED_PRODUCTS[0]
    )
    assert _norm_product("novo b+p eficiência energética") == _norm_product(
        AUTHORIZED_PRODUCTS[1]
    )
    assert _norm_product("NOVO B+P\nEFICIÊNCIA\tENERGÉTICA") == _norm_product(
        AUTHORIZED_PRODUCTS[1]
    )


def test_authorized_products_exact_only():
    assert _is_authorized_product("NOVO B+P MANUFATURA ENXUTA")
    assert _is_authorized_product("NOVO B+P EFICIÊNCIA ENERGÉTICA")
    assert _is_authorized_product("  novo  b+p  manufatura  enxuta ")
    assert not _is_authorized_product("NOVO B+P SMART FACTORY")
    assert not _is_authorized_product("NOVO B+P MANUFATURA")
    assert not _is_authorized_product("MANUFATURA ENXUTA")
    assert not _is_authorized_product("NOVO B+P EFICIÊNCIA")
    assert not _is_authorized_product("")
    assert not _is_authorized_product(None)


def test_import_loads_all_products_and_filters_on_read(client, tmp_path: Path):
    path = tmp_path / "produtos.xlsx"
    _save(
        path,
        [
            [
                "M1",
                "Aceito/Em execução",
                "Ana Silva; Bruno Costa",
                "12.345.678/0001-90",
                "Empresa Alpha Ltda",
                "Alpha",
                "Micro Empresa",
                "Micro Empresa",
                "  NOVO  B+P  MANUFATURA  ENXUTA ",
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
                "novo b+p eficiência energética",
                "2026-02-01",
            ],
            [
                "S1",
                "Aceito/Em execução",
                "Carla Dias",
                "98.765.432/0001-10",
                "Empresa Smart",
                "Smart",
                "Demais",
                "Demais",
                "NOVO B+P SMART FACTORY",
                "2026-03-01",
            ],
            [
                "P1",
                "Aceito/Em execução",
                "Diego Alves",
                "11.111.111/0001-11",
                "Empresa Parcial",
                "Parcial",
                "Demais",
                None,
                "NOVO B+P MANUFATURA",
                "2026-04-01",
            ],
            [
                "X1",
                "Aceito/Contratado",
                "Ana Silva",
                "22.222.222/0001-22",
                "Empresa Outro Status",
                "Outro",
                "Demais",
                None,
                "NOVO B+P MANUFATURA ENXUTA",
                "2026-05-01",
            ],
        ],
    )

    with path.open("rb") as fh:
        resp = client.post(
            "/api/import",
            files={
                "file": (
                    "produtos.xlsx",
                    fh,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
    assert resp.status_code == 200, resp.text
    stats = resp.json()["stats"]
    assert stats["atendimentos_em_execucao"] == 4
    assert stats["produtos"] == 4

    catalog = client.get("/api/produtos").json()
    assert catalog["loaded"] is True
    assert len(catalog["default_selected_ids"]) == 2

    # Sem filtro: todos os funcionários
    funcs = client.get("/api/funcionarios").json()["items"]
    assert {f["nome"] for f in funcs} == {
        "Ana Silva",
        "Bruno Costa",
        "Carla Dias",
        "Diego Alves",
    }

    # Filtro histórico (dois produtos default)
    params = [("produto", pid) for pid in catalog["default_selected_ids"]]
    funcs = client.get("/api/funcionarios", params=params).json()["items"]
    nomes = {f["nome"] for f in funcs}
    assert nomes == {"Ana Silva", "Bruno Costa"}
    assert "Carla Dias" not in nomes

    ana = next(f for f in funcs if f["nome"] == "Ana Silva")
    assert ana["empresas_count"] == 1
    empresas = client.get(
        f"/api/funcionarios/{ana['id']}/empresas",
        params=params,
    ).json()["items"]
    assert empresas[0]["atendimentos_count"] == 2
    assert {a["atendimento_id"] for a in empresas[0]["atendimentos"]} == {"M1", "E1"}


def test_missing_produto_nacional_column_rejects(client, tmp_path: Path):
    path = tmp_path / "sem_produto.xlsx"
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
            "DATA DE EXECUÇÃO",
        ]
    )
    ws.append(
        [
            "1",
            "Aceito/Em execução",
            "Ana Silva",
            "12.345.678/0001-90",
            "Empresa Alpha",
            "2026-01-01",
        ]
    )
    wb.save(path)

    with path.open("rb") as fh:
        resp = client.post(
            "/api/import",
            files={
                "file": (
                    "sem_produto.xlsx",
                    fh,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert "PRODUTO NACIONAL" in detail


def test_empty_produto_nacional_ignored(tmp_path: Path):
    path = tmp_path / "vazio.xlsx"
    _save(
        path,
        [
            [
                "1",
                "Aceito/Em execução",
                "Ana Silva",
                "12.345.678/0001-90",
                "Empresa Alpha",
                "Alpha",
                "Micro Empresa",
                None,
                None,
                "2026-01-01",
            ],
            [
                "2",
                "Aceito/Em execução",
                "Ana Silva",
                "12.345.678/0001-90",
                "Empresa Alpha",
                "Alpha",
                "Micro Empresa",
                None,
                "NOVO B+P MANUFATURA ENXUTA",
                "2026-02-01",
            ],
        ],
    )
    state = load_workbook_bytes(path.read_bytes(), path.name)
    assert state.stats["atendimentos_em_execucao"] == 1
    assert len(state.employees) == 1
    cards = state.companies_by_employee[state.employees[0].id]
    assert len(cards[0].atendimentos) == 1
    assert cards[0].atendimentos[0].atendimento_id == "2"
