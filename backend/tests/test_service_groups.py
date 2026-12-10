"""Filtros dos nove grupos de serviços + combinação com produtos."""

from __future__ import annotations

from pathlib import Path

from openpyxl import Workbook

from app.services.product_catalog import excel_product_id
from app.services.service_groups import (
    SERVICE_GROUPS,
    attendance_matches_group,
    filter_companies_by_groups_and_products,
)
from app.services.simple_store import AppState, AttendanceDetail, CompanyCard, set_state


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
SMART = "NOVO B+P SMART FACTORY"
POT = "POTENCIALIZEE NACIONAL"
ENSAIOS = "ENSAIOS MECÂNICOS"
EE = "EFICIÊNCIA ENERGÉTICA"
PDI = "DESENVOLVIMENTO DE PRODUTOS"


def _save(path: Path, rows: list[list]) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Atendimentos"
    ws.append(HEADERS)
    for row in rows:
        ws.append(row)
    wb.save(path)


def _row(aid, produto, consultor, titulo="", cnpj="12.345.678/0001-90", emp="Empresa X"):
    return [
        aid,
        "Aceito/Em execução",
        consultor,
        cnpj,
        emp,
        emp,
        "Micro Empresa",
        None,
        produto,
        "2026-01-01",
        titulo,
    ]


def _import(client, tmp_path: Path, rows: list[list]):
    path = tmp_path / "grupos.xlsx"
    _save(path, rows)
    with path.open("rb") as fh:
        resp = client.post(
            "/api/import",
            files={
                "file": (
                    "grupos.xlsx",
                    fh,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
    assert resp.status_code == 200, resp.text
    return {p["nome"]: p["id"] for p in client.get("/api/produtos").json()["items"]}


def test_list_grupos_has_nine_named_groups(client, tmp_path: Path):
    _import(
        client,
        tmp_path,
        [_row("1", MANUFATURA, "Ana Silva")],
    )
    data = client.get("/api/grupos").json()
    assert len(data["items"]) == 9
    names = [g["nome"] for g in data["items"]]
    assert names == [g.nome for g in SERVICE_GROUPS]
    assert data["default_selected_ids"] == ["bp"]
    assert data["combinacao"]["grupos"] == "uniao"


def test_each_group_individually(client, tmp_path: Path):
    rows = [
        _row("BP1", MANUFATURA, "Ana Silva"),
        _row("SF1", SMART, "Ana Silva"),
        _row("POT1", POT, "Bruno Costa"),
        _row("EN1", ENSAIOS, "Carla Dias"),
        _row(
            "NEO1",
            EE,
            "Ana Silva",
            titulo="CONSULTORIA EM EFICIENCIA ENERGETICA - NEOENERGIA",
        ),
        _row(
            "ALI1",
            PDI,
            "Ana Silva",
            titulo="ALIANÇA EDUCACIONAL - U4HERO",
        ),
        _row(
            "CAD1",
            "MODELAGEM CAD",
            "Ana Silva",
            titulo="CAMISETAS NEOENERGIA MODELAGEM",
        ),
    ]
    catalog = _import(client, tmp_path, rows)

    def atds(grupo: str) -> set[str]:
        funcs = client.get("/api/funcionarios", params=[("grupo", grupo)]).json()["items"]
        found: set[str] = set()
        for f in funcs:
            empresas = client.get(
                f"/api/funcionarios/{f['id']}/empresas",
                params=[("grupo", grupo)],
            ).json()["items"]
            for e in empresas:
                for a in e["atendimentos"]:
                    found.add(a["atendimento_id"])
        return found

    assert atds("bp") == {"BP1"}
    assert atds("smart_factory") == {"SF1"}
    assert atds("potencializee") == {"POT1"}
    assert atds("ensaios") == {"EN1"}
    assert atds("neoenergia_cimatec") == {"NEO1"}
    assert atds("alianca_educacional") == {"ALI1"}
    # Menção Neoenergia em MODELAGEM CAD não entra no grupo EE/Cimatec.
    assert "CAD1" not in atds("neoenergia_cimatec")
    assert catalog[MANUFATURA]


def test_union_multiple_groups_dedupes(client, tmp_path: Path):
    rows = [
        _row("BP1", MANUFATURA, "Ana Silva"),
        _row("SF1", SMART, "Ana Silva"),
    ]
    _import(client, tmp_path, rows)
    params = [("grupo", "bp"), ("grupo", "smart_factory")]
    ana = next(
        f
        for f in client.get("/api/funcionarios", params=params).json()["items"]
        if f["nome"] == "Ana Silva"
    )
    empresas = client.get(
        f"/api/funcionarios/{ana['id']}/empresas", params=params
    ).json()["items"]
    ids = [a["atendimento_id"] for e in empresas for a in e["atendimentos"]]
    assert sorted(ids) == ["BP1", "SF1"]
    assert len(ids) == len(set(ids))


def test_empty_group_selection_returns_none(client, tmp_path: Path):
    _import(client, tmp_path, [_row("BP1", MANUFATURA, "Ana Silva")])
    funcs = client.get("/api/funcionarios", params=[("grupo", "")]).json()["items"]
    assert funcs == []


def test_empty_group_still_listed_with_zero(client, tmp_path: Path):
    _import(client, tmp_path, [_row("BP1", MANUFATURA, "Ana Silva")])
    items = {g["id"]: g for g in client.get("/api/grupos").json()["items"]}
    assert items["potencializee"]["atendimentos_count"] == 0
    assert items["bp"]["atendimentos_count"] == 1


def test_group_product_intersection(client, tmp_path: Path):
    rows = [
        _row("BP1", MANUFATURA, "Ana Silva"),
        _row("BP2", EFICIENCIA, "Ana Silva"),
        _row("SF1", SMART, "Ana Silva"),
    ]
    catalog = _import(client, tmp_path, rows)
    mid = catalog[MANUFATURA]
    params = [("grupo", "bp"), ("produto", mid)]
    ana = next(
        f
        for f in client.get("/api/funcionarios", params=params).json()["items"]
        if f["nome"] == "Ana Silva"
    )
    empresas = client.get(
        f"/api/funcionarios/{ana['id']}/empresas", params=params
    ).json()["items"]
    ids = {a["atendimento_id"] for e in empresas for a in e["atendimentos"]}
    assert ids == {"BP1"}


def test_invalid_group_id(client, tmp_path: Path):
    _import(client, tmp_path, [_row("BP1", MANUFATURA, "Ana Silva")])
    resp = client.get("/api/funcionarios", params=[("grupo", "nao-existe")])
    assert resp.status_code == 400


def test_unassigned_consultant_kept_in_group():
    detail = AttendanceDetail(
        atendimento_id="X1",
        porte="Micro",
        data_execucao="2026-01-01",
        produto_nacional=MANUFATURA,
        produto_id=excel_product_id(MANUFATURA),
        sem_consultor=True,
    )
    group = next(g for g in SERVICE_GROUPS if g.id == "bp")
    assert attendance_matches_group(detail, group)


def test_overlap_counts_independent():
    """Mesmo atendimento em CPP e B+P conta em ambos; união não duplica."""
    pid = "869"
    detail = AttendanceDetail(
        atendimento_id="O1",
        porte="Micro",
        data_execucao="2026-01-01",
        produto_nacional=MANUFATURA,
        produto_id=pid,
    )
    company = CompanyCard(
        company_key="c1",
        nome="Emp",
        porte="Micro",
        shared=False,
        atendimentos=[detail],
    )
    bp = filter_companies_by_groups_and_products(
        [company], selected_group_ids={"bp"}, selected_product_ids=None
    )
    cpp = filter_companies_by_groups_and_products(
        [company], selected_group_ids={"cpp"}, selected_product_ids=None
    )
    both = filter_companies_by_groups_and_products(
        [company], selected_group_ids={"bp", "cpp"}, selected_product_ids=None
    )
    assert len(bp[0].atendimentos) == 1
    assert len(cpp[0].atendimentos) == 1
    assert len(both[0].atendimentos) == 1


def test_product_filter_without_loaded_state_is_empty(client):
    set_state(AppState())
    resp = client.get(
        "/api/funcionarios",
        params=[("produto", "869"), ("produto", "870")],
    )
    assert resp.status_code == 200
    assert resp.json()["items"] == []


def test_produtos_hide_zero_attendances_and_expose_groups(client):
    from app.services.product_catalog import ProductInfo
    from app.services.simple_store import EmployeeCard

    manuf = ProductInfo(
        id="869",
        nome=MANUFATURA,
        categoria="CONSULTORIA EM PROCESSOS PRODUTIVOS",
        atendimentos_count=2,
        source="sgt",
        isativo=True,
    )
    orphan = ProductInfo(
        id="9999",
        nome="PRODUTO SEM ATENDIMENTO ELEGIVEL",
        atendimentos_count=0,
        source="sgt",
        isativo=True,
    )
    detail = AttendanceDetail(
        atendimento_id="A1",
        porte="Micro Empresa",
        data_execucao="2026-01-01",
        produto_nacional=MANUFATURA,
        produto_id="869",
    )
    company = CompanyCard(
        company_key="c1",
        nome="Empresa X",
        porte="Micro Empresa",
        shared=False,
        atendimentos=[detail],
    )
    set_state(
        AppState(
            source_filename="sgt-sync",
            source_kind="sgt",
            employees=[EmployeeCard(id="1", nome="Ana Silva")],
            companies_by_employee={"1": [company]},
            products=[manuf, orphan],
        )
    )
    data = client.get("/api/produtos").json()
    ids = {p["id"] for p in data["items"]}
    assert "869" in ids
    assert "9999" not in ids
    assert all(p["atendimentos_count"] > 0 for p in data["items"])
    item = next(p for p in data["items"] if p["id"] == "869")
    assert item["nome"] == MANUFATURA
    group_ids = {g["id"] for g in item["grupos"]}
    group_names = {g["nome"] for g in item["grupos"]}
    assert "bp" in group_ids
    assert "cpp" in group_ids
    assert "B+P (Cons. Processo Produtivo)" in group_names
    assert "Consultoria em processo produtivos" in group_names
    # Grupos oficiais vazios continuam listados no filtro de grupos.
    grupos = {g["id"]: g for g in client.get("/api/grupos").json()["items"]}
    assert len(grupos) == 9
    assert grupos["potencializee"]["atendimentos_count"] == 0


def test_imported_product_keeps_original_name_and_groups(client, tmp_path: Path):
    catalog = _import(client, tmp_path, [_row("BP1", MANUFATURA, "Ana Silva")])
    items = client.get("/api/produtos").json()["items"]
    item = next(p for p in items if p["id"] == catalog[MANUFATURA])
    assert item["nome"] == MANUFATURA
    assert {g["id"] for g in item["grupos"]} >= {"bp", "cpp"}


def test_grupos_expose_projects_hierarchy_and_unclassified(client, tmp_path: Path):
    rows = [
        _row("BP1", MANUFATURA, "Ana Silva"),
        _row("OUT1", "PRODUTO FORA DOS NOVE GRUPOS", "Ana Silva"),
    ]
    _import(client, tmp_path, rows)
    data = client.get("/api/grupos").json()
    assert data["hierarquia"].startswith("grupo > projeto")
    assert data["atendimentos_nao_classificados"] >= 1
    bp = next(g for g in data["items"] if g["id"] == "bp")
    assert bp["papel"] == "especifico"
    assert bp["parent_id"] == "cpp"
    assert any(p["nome"] == MANUFATURA for p in bp["produtos"])
    cpp = next(g for g in data["items"] if g["id"] == "cpp")
    assert cpp["papel"] == "guarda_chuva"
    assert cpp["parent_id"] is None


def test_attendance_exposes_grupos_and_nao_classificado(client, tmp_path: Path):
    rows = [
        _row("BP1", MANUFATURA, "Ana Silva"),
        _row("OUT1", "PRODUTO FORA DOS NOVE GRUPOS", "Bruno Costa"),
    ]
    catalog = _import(client, tmp_path, rows)
    # Sem filtro de grupo: inclui também o não classificado.
    ana = next(
        f
        for f in client.get("/api/funcionarios").json()["items"]
        if f["nome"] == "Ana Silva"
    )
    empresas = client.get(f"/api/funcionarios/{ana['id']}/empresas").json()["items"]
    bp_atd = next(
        a
        for e in empresas
        for a in e["atendimentos"]
        if a["atendimento_id"] == "BP1"
    )
    assert {g["id"] for g in bp_atd["grupos"]} >= {"bp", "cpp"}
    assert bp_atd["nao_classificado"] is False

    bruno = next(
        f
        for f in client.get("/api/funcionarios").json()["items"]
        if f["nome"] == "Bruno Costa"
    )
    empresas_b = client.get(f"/api/funcionarios/{bruno['id']}/empresas").json()["items"]
    out_atd = next(
        a
        for e in empresas_b
        for a in e["atendimentos"]
        if a["atendimento_id"] == "OUT1"
    )
    assert out_atd["grupos"] == []
    assert out_atd["nao_classificado"] is True
    assert catalog[MANUFATURA]


def test_produtos_filter_by_grupo_uses_attendance_criteria(client, tmp_path: Path):
    rows = [
        _row("BP1", MANUFATURA, "Ana Silva"),
        _row("SF1", SMART, "Ana Silva"),
        _row(
            "NEO1",
            EE,
            "Ana Silva",
            titulo="CONSULTORIA EM EFICIENCIA ENERGETICA - CIMATEC NEOENERGIA",
        ),
    ]
    catalog = _import(client, tmp_path, rows)
    bp_items = client.get("/api/produtos", params=[("grupo", "bp")]).json()["items"]
    bp_ids = {p["id"] for p in bp_items}
    assert catalog[MANUFATURA] in bp_ids
    assert catalog[SMART] not in bp_ids
    neo_items = client.get(
        "/api/produtos", params=[("grupo", "neoenergia_cimatec")]
    ).json()["items"]
    assert {p["id"] for p in neo_items} == {catalog[EE]}


def test_status_reports_hierarchy_and_unclassified(client, tmp_path: Path):
    _import(
        client,
        tmp_path,
        [
            _row("BP1", MANUFATURA, "Ana Silva"),
            _row("OUT1", "PRODUTO FORA DOS NOVE GRUPOS", "Ana Silva"),
        ],
    )
    st = client.get("/api/status").json()
    assert st["hierarquia"].startswith("grupo > projeto")
    assert st["atendimentos_nao_classificados"] >= 1
    assert st["produtos_com_atendimento"] >= 1


def _list_attendance_ids(client, params: list[tuple[str, str]]) -> set[str]:
    found: set[str] = set()
    for f in client.get("/api/funcionarios", params=params).json()["items"]:
        empresas = client.get(
            f"/api/funcionarios/{f['id']}/empresas", params=params
        ).json()["items"]
        for e in empresas:
            for a in e["atendimentos"]:
                found.add(a["atendimento_id"])
    return found


def test_group_and_project_counts_match_listing(client, tmp_path: Path):
    """Contagem do grupo/projeto = atendimentos retornados pelos mesmos filtros."""
    rows = [
        _row("BP1", MANUFATURA, "Ana Silva"),
        _row("BP2", EFICIENCIA, "Ana Silva"),
        _row("BP3", MANUFATURA, "Bruno Costa"),
        _row("SF1", SMART, "Carla Dias"),
        _row("EN1", ENSAIOS, "Ana Silva"),
    ]
    catalog = _import(client, tmp_path, rows)
    mid = catalog[MANUFATURA]
    eid = catalog[EFICIENCIA]

    grupos = {g["id"]: g for g in client.get("/api/grupos").json()["items"]}
    assert grupos["bp"]["atendimentos_count"] == 3
    bp_products = {p["id"]: p for p in grupos["bp"]["produtos"]}
    assert bp_products[mid]["atendimentos_count"] == 2
    assert bp_products[eid]["atendimentos_count"] == 1

    assert _list_attendance_ids(client, [("grupo", "bp")]) == {"BP1", "BP2", "BP3"}
    assert _list_attendance_ids(client, [("grupo", "bp"), ("produto", mid)]) == {
        "BP1",
        "BP3",
    }
    assert _list_attendance_ids(client, [("grupo", "bp"), ("produto", eid)]) == {"BP2"}

    # /produtos?grupo= usa a mesma contagem elegível da listagem.
    scoped = {
        p["id"]: p
        for p in client.get("/api/produtos", params=[("grupo", "bp")]).json()["items"]
    }
    assert scoped[mid]["atendimentos_count"] == 2
    assert scoped[eid]["atendimentos_count"] == 1
    assert catalog[SMART] not in scoped

    # Projeto multi-grupo: CPP e B+P contam o mesmo atendimento; união não duplica.
    assert mid in {p["id"] for p in grupos["cpp"]["produtos"]}
    union = _list_attendance_ids(
        client, [("grupo", "bp"), ("grupo", "cpp"), ("produto", mid)]
    )
    assert union == {"BP1", "BP3"}

    # Grupo vazio.
    assert grupos["potencializee"]["atendimentos_count"] == 0
    assert _list_attendance_ids(client, [("grupo", "potencializee")]) == set()

    # Combinação incompatível grupo×produto → zero (não mascara contagem positiva).
    assert (
        _list_attendance_ids(client, [("grupo", "bp"), ("produto", catalog[SMART])])
        == set()
    )


def test_eligible_helper_matches_filter_and_counts():
    from app.services.service_groups import (
        count_eligible_attendances,
        filter_companies_by_groups_and_products,
        product_counts_for_scope,
    )

    detail_bp = AttendanceDetail(
        atendimento_id="A1",
        porte="Micro",
        data_execucao="2026-01-01",
        produto_nacional=MANUFATURA,
        produto_id="869",
    )
    detail_sf = AttendanceDetail(
        atendimento_id="A2",
        porte="Micro",
        data_execucao="2026-01-01",
        produto_nacional=SMART,
        produto_id="874",
    )
    company = CompanyCard(
        company_key="c1",
        nome="Emp",
        porte="Micro",
        shared=False,
        atendimentos=[detail_bp, detail_sf],
    )
    state = {"1": [company]}
    assert count_eligible_attendances(state, selected_group_ids={"bp"}) == 1
    assert product_counts_for_scope(state, selected_group_ids={"bp"}) == {"869": 1}
    filtered = filter_companies_by_groups_and_products(
        [company],
        selected_group_ids={"bp"},
        selected_product_ids={"869"},
    )
    assert [a.atendimento_id for a in filtered[0].atendimentos] == ["A1"]
    assert (
        count_eligible_attendances(
            state, selected_group_ids={"bp"}, selected_product_ids={"869"}
        )
        == 1
    )
