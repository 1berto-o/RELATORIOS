"""Indicadores gerenciais: regras de cálculo, consistência com os cards e API pública.

Somente dados sintéticos.
"""

from __future__ import annotations

from datetime import date
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.services.consultant_cards import build_consultant_cards
from app.services.management_indicators import (
    bucket_start,
    build_employee_indicators,
    build_management_indicators,
    granularity_for,
)
from app.services.sgt_sync import build_app_state_from_sgt
from app.services.simple_store import set_state
from test_hours_consistency import _launch
from test_sgt_sync import _atd

TODAY = date(2026, 3, 10)


def _state():
    """Quatro atendimentos elegíveis + um concluído (só entra na carga diária).

    1 micro  (execução 10/01 → vence 26/03, 16 dias)  B+P        Ana responsável
    2 pequena(execução 10/12 → vence 10/03, 0 dias)   B+P        Ana responsável
    3 grande (execução 01/11 → venceu 01/03, -9 dias) Construção Bruno responsável, meta excedida
    4 micro  (sem data de execução)                   Construção sem consultor, sem apropriação
    """
    atendimentos = [
        _atd(1, cnpj="11111111000111", razao="Alfa", data_execucao="2026-01-10T12:00:00.000Z"),
        _atd(
            2,
            cnpj="22222222000122",
            razao="Beta",
            porte="Pequena Empresa",
            data_execucao="2025-12-10T12:00:00.000Z",
        ),
        _atd(
            3,
            cnpj="33333333000133",
            razao="Gama",
            porte="Grande Porte",
            produto="CONSULTORIA EM CONSTRUÇÃO CIVIL",
            produto_id=15,
            data_execucao="2025-11-01T12:00:00.000Z",
        ),
        _atd(
            4,
            cnpj="44444444000144",
            razao="Delta",
            produto="CONSULTORIA EM CONSTRUÇÃO CIVIL",
            produto_id=15,
            data_execucao=None,
        ),
        _atd(5, status="Concluído", cnpj="55555555000155", razao="Épsilon"),
    ]
    producao = [
        _launch(11, 1, 2, "Bruno Costa", "2026-03-01T12:00:00Z", 2.0),
        _launch(12, 1, 1, "Ana Silva", "2026-03-02T12:00:00Z", 5.0),
        _launch(21, 2, 1, "Ana Silva", "2026-03-03T12:00:00Z", 3.5),
        _launch(22, 2, 1, "Ana Silva", "2026-03-03T15:00:00Z", 5.5),
        _launch(31, 3, 1, "Ana Silva", "2026-03-04T12:00:00Z", 1.5),
        _launch(32, 3, 2, "Bruno Costa", "2026-02-15T12:00:00Z", 120.0),
        _launch(33, 3, 2, "Bruno Costa", "2026-03-05T12:00:00Z", 4.0),
        _launch(33, 3, 2, "Bruno Costa", "2026-03-05T12:00:00Z", 4.0),  # duplicado
        _launch(51, 5, 1, "Ana Silva", "2026-03-04T15:00:00Z", 9.0),  # concluído: só carga
    ]
    return build_app_state_from_sgt(
        atendimentos=atendimentos,
        producao=producao,
        colaboradores=[{"id": 1, "nome": "Ana Silva"}, {"id": 2, "nome": "Bruno Costa"}],
    )


def _ind(state, *, groups=None, products=None, inicio=None, fim=None):
    return build_management_indicators(
        state,
        selected_group_ids=groups,
        selected_product_ids=products,
        inicio=inicio,
        fim=fim,
        today=TODAY,
    )


def _emp(payload, nome):
    return next(row for row in payload["funcionarios"] if row["nome"] == nome)


def test_indicadores_gerais_prazo_meta_e_horas():
    payload = _ind(_state())
    geral = payload["geral"]
    assert geral["atendimentos"] == 4
    assert geral["empresas"] == 4
    assert geral["sem_consultor"] == 1
    assert geral["prazo"]["no_prazo"] == 1
    assert geral["prazo"]["proximo"] == 1
    assert geral["prazo"]["atrasado"] == 1
    assert geral["prazo"]["sem_data"] == 1
    assert geral["prazo"]["calculaveis"] == 3
    assert geral["prazo"]["pct_dentro_prazo"] == pytest.approx(66.7)
    assert geral["meta"]["dentro"] == 2
    assert geral["meta"]["excedido"] == 1
    assert geral["meta"]["sem_apropriacao"] == 1
    assert geral["meta"]["avaliaveis"] == 3  # sem apropriação fora da base
    assert geral["meta"]["pct_dentro_meta"] == pytest.approx(66.7)
    # 2 + 5 + 3,5 + 5,5 + 1,5 + 120 + 4 (duplicado e concluído fora)
    assert geral["horas_periodo"] == pytest.approx(141.5)
    assert geral["horas_responsavel"] + geral["horas_participante"] == pytest.approx(141.5)
    assert geral["horas_previstas"] == pytest.approx(76 + 96 + 120 + 76)
    assert payload["disponibilidade"]["concluidos_disponiveis"] is False


def test_responsavel_participante_sem_duplicidade_por_funcionario():
    payload = _ind(_state())
    ana = _emp(payload, "Ana Silva")
    bruno = _emp(payload, "Bruno Costa")
    assert ana["horas_responsavel"] == pytest.approx(14.0)
    assert ana["horas_participante"] == pytest.approx(1.5)
    assert ana["horas_total"] == pytest.approx(15.5)
    assert bruno["horas_responsavel"] == pytest.approx(124.0)
    assert bruno["horas_participante"] == pytest.approx(2.0)
    assert ana["atendimentos_responsavel"] == 2
    assert bruno["atendimentos_responsavel"] == 1
    assert bruno["meta"]["excedido"] == 1
    assert bruno["prazo"]["atrasado"] == 1
    total = sum(row["horas_total"] for row in payload["funcionarios"])
    assert total == pytest.approx(payload["geral"]["horas_periodo"])


@pytest.mark.parametrize(
    "groups,products",
    [(None, None), ({"bp"}, None), ({"construcao"}, None), ({"cpp"}, None), (None, {"15"}), (set(), None)],
)
def test_consistencia_com_cards_existentes(groups, products):
    state = _state()
    payload = _ind(state, groups=groups, products=products)
    cards = build_consultant_cards(
        state, selected_group_ids=groups, selected_product_ids=products, query=None
    )
    summary = cards["summary"]
    assert payload["geral"]["atendimentos"] == summary["atendimentos_elegiveis"]
    assert payload["geral"]["horas_periodo"] == pytest.approx(summary["horas_envolvidas_escopo"] or 0.0)
    by_id = {row["employee_id"]: row for row in payload["funcionarios"]}
    for card in cards["items"]:
        if card["sem_consultor"]:
            continue
        row = by_id[card["employee_id"]]
        assert row["horas_responsavel"] == pytest.approx(card["horas_responsavel"] or 0.0)
        assert row["horas_participante"] == pytest.approx(card["horas_participante"] or 0.0)
        assert row["atendimentos_responsavel"] == card["atendimentos_count"]


def test_grupos_e_projetos_coincidem_com_catalogo(client: TestClient):
    set_state(_state())
    grupos = {g["id"]: g["atendimentos_count"] for g in client.get("/api/grupos").json()["items"]}
    with patch("app.api.simple_routes.today_sao_paulo", return_value=TODAY):
        payload = client.get("/api/indicadores").json()
    for row in payload["grupos"]:
        assert row["atendimentos"] == grupos[row["id"]], row["id"]
    by_project = {row["id"]: row for row in payload["projetos"]}
    assert by_project["869"]["atendimentos"] == 2
    assert by_project["15"]["atendimentos"] == 2
    assert by_project["15"]["prazo"]["atrasado"] == 1
    assert by_project["869"]["horas_periodo"] == pytest.approx(16.0)
    assert by_project["15"]["horas_periodo"] == pytest.approx(125.5)


def test_grupos_exibidos_respeitam_selecao():
    state = _state()
    so_bp = _ind(state, groups={"bp"})
    assert [g["id"] for g in so_bp["grupos"]] == ["bp"]  # CPP não entra só por sobreposição
    guarda_chuva = {g["id"]: g for g in _ind(state, groups={"cpp"})["grupos"]}
    assert {"cpp", "bp", "construcao"} <= set(guarda_chuva)
    assert guarda_chuva["cpp"]["selecionado"] is True
    assert guarda_chuva["bp"]["selecionado"] is False


def test_periodos_parciais_sinalizados():
    payload = _ind(_state(), inicio=date(2026, 1, 7), fim=date(2026, 3, 10))
    serie = payload["evolucao"]["serie"]
    assert payload["evolucao"]["granularidade"] == "semana"
    assert serie[0]["parcial"] is True  # semana iniciada em 05/01
    assert serie[-1]["parcial"] is True  # semana de 09/03 cortada em 10/03
    assert not any(r["parcial"] for r in serie[1:-1])


def test_periodo_filtra_apenas_horas():
    payload = _ind(_state(), inicio=date(2026, 3, 1), fim=date(2026, 3, 10))
    geral = payload["geral"]
    assert geral["horas_periodo"] == pytest.approx(21.5)  # sem as 120 h de fevereiro
    assert geral["atendimentos"] == 4  # posição atual
    assert geral["meta"]["excedido"] == 1  # meta usa o consumo acumulado
    bruno = _emp(payload, "Bruno Costa")
    assert bruno["horas_total"] == pytest.approx(6.0)
    serie = payload["evolucao"]["serie"]
    assert payload["evolucao"]["granularidade"] == "dia"
    assert len(serie) == 10
    assert sum(r["horas"] for r in serie) == pytest.approx(21.5)
    for row in serie:
        assert row["horas_responsavel"] + row["horas_participante"] == pytest.approx(row["horas"])
    by_day = {r["periodo"]: r for r in serie}
    assert by_day["2026-03-03"]["horas"] == pytest.approx(9.0)
    assert by_day["2026-03-03"]["atendimentos_com_apropriacao"] == 1


def test_evolucao_sem_periodo_usa_intervalo_dos_lancamentos():
    payload = _ind(_state())
    evolucao = payload["evolucao"]
    assert evolucao["granularidade"] == "dia"  # 15/02 a 05/03
    assert evolucao["serie"][0]["periodo"] == "2026-02-15"
    assert evolucao["serie"][-1]["periodo"] == "2026-03-05"
    assert sum(r["horas"] for r in evolucao["serie"]) == pytest.approx(141.5)


def test_granularidade_automatica():
    assert granularity_for(date(2026, 1, 1), date(2026, 2, 14)) == "dia"
    assert granularity_for(date(2026, 1, 1), date(2026, 6, 30)) == "semana"
    assert granularity_for(date(2025, 1, 1), date(2026, 6, 30)) == "mes"
    assert bucket_start(date(2026, 3, 12), "semana") == date(2026, 3, 9)  # segunda-feira
    assert bucket_start(date(2026, 3, 12), "mes") == date(2026, 3, 1)


def test_carga_diaria_global_e_limites():
    payload = _ind(_state(), inicio=date(2026, 3, 1), fim=date(2026, 3, 10))
    carga = _emp(payload, "Ana Silva")["carga"]
    # 02/03: 5 h normal; 03/03: 9 h atenção; 04/03: 1,5 + 9 (concluído) = 10,5 h excesso.
    assert carga["dias_com_apropriacao"] == 3
    assert carga["dias_normal"] == 1
    assert carga["dias_atencao"] == 1
    assert carga["dias_excesso"] == 1
    assert carga["max_dia"] == {"data": "2026-03-04", "horas": pytest.approx(10.5)}
    assert carga["media_dia_com_apropriacao"] == pytest.approx(round(24.5 / 3, 2))
    excesso = payload["atencao"]["excesso_carga"]
    assert [(r["nome"], r["data"]) for r in excesso] == [("Ana Silva", "2026-03-04")]
    # Filtro de grupo não altera a carga diária (global).
    filtrado = _ind(_state(), groups={"construcao"}, inicio=date(2026, 3, 1), fim=date(2026, 3, 10))
    assert _emp(filtrado, "Ana Silva")["carga"] == carga


def test_carga_diaria_respeita_cobertura_dos_dados():
    state = _state()
    state.launch_coverage_start = "2026-03-03"
    payload = _ind(state)
    carga = _emp(payload, "Ana Silva")["carga"]
    assert carga["dias_com_apropriacao"] == 2
    assert payload["disponibilidade"]["carga_diaria_desde"] == "2026-03-03"
    assert any("Carga diária completa" in obs for obs in payload["observacoes"])


def test_pontos_de_atencao():
    atencao = _ind(_state())["atencao"]
    assert atencao["atrasados_total"] == 1
    late = atencao["atrasados"][0]
    assert late["atendimento_id"] == "3"
    assert late["dias_restantes"] == -9
    assert late["responsavel_nome"] == "Bruno Costa"
    assert atencao["metas_excedidas_total"] == 1
    assert atencao["metas_excedidas"][0]["horas_consumidas"] == pytest.approx(125.5)


def test_detalhe_do_funcionario():
    state = _state()
    ana_id = state.colab_id_to_employee_id["1"]
    detail = build_employee_indicators(
        state,
        ana_id,
        selected_group_ids=None,
        selected_product_ids=None,
        inicio=date(2026, 3, 1),
        fim=date(2026, 3, 10),
        today=TODAY,
    )
    assert detail["found"] is True
    assert detail["horas_total"] == pytest.approx(15.5)
    assert [a["atendimento_id"] for a in detail["atendimentos"]] == ["2", "1"]  # próximo antes
    assert [r["data"] for r in detail["carga_serie"]] == ["2026-03-02", "2026-03-03", "2026-03-04"]
    assert detail["carga_serie"][-1]["situacao"] == "excesso"
    assert sum(r["horas"] for r in detail["evolucao"]["serie"]) == pytest.approx(15.5)


def test_fonte_sem_horas_indica_indisponibilidade():
    state = _state()
    state.source_kind = "excel"
    payload = _ind(state)
    geral = payload["geral"]
    assert geral["horas_periodo"] is None
    assert geral["meta"]["pct_dentro_meta"] is None
    assert geral["prazo"]["calculaveis"] == 3
    assert payload["evolucao"]["serie"] == []
    assert _emp(payload, "Ana Silva")["carga"] == {"disponivel": False}
    assert payload["disponibilidade"]["horas"] is False


def test_estado_vazio(public_client: TestClient):
    payload = public_client.get("/api/indicadores").json()
    assert payload["loaded"] is False
    assert payload["geral"]["atendimentos"] == 0
    assert payload["funcionarios"] == []
    assert payload["evolucao"]["serie"] == []


def test_api_publica_e_validacao(public_client: TestClient):
    set_state(_state())
    with patch("app.api.simple_routes.today_sao_paulo", return_value=TODAY):
        ok = public_client.get(
            "/api/indicadores", params={"grupo": "bp", "inicio": "2026-03-01", "fim": "2026-03-10"}
        )
        assert ok.status_code == 200
        body = ok.json()
        assert body["grupo_ids"] == ["bp"]
        assert body["geral"]["atendimentos"] == 2
        assert "token" not in ok.text.lower()
        ana_id = _emp(body, "Ana Silva")["employee_id"]
        detail = public_client.get(f"/api/indicadores/funcionarios/{ana_id}")
        assert detail.status_code == 200
        assert detail.json()["atendimentos_total"] == 2
    for params in (
        {"inicio": "2026-13-01"},
        {"fim": "ontem"},
        {"inicio": "2026-03-10", "fim": "2026-03-01"},
        {"inicio": "2020-01-01", "fim": "2026-03-01"},
        {"grupo": "inexistente"},
    ):
        assert public_client.get("/api/indicadores", params=params).status_code == 400, params
    assert public_client.get("/api/indicadores/funcionarios/ninguem").status_code == 404


def test_meta_anuncia_indicadores(public_client: TestClient):
    features = public_client.get("/api/meta").json()["features"]
    assert features["indicadores_gerenciais"] is True


def test_cache_por_estado_publicado():
    state = _state()
    first = _ind(state)
    assert _ind(state) is first
    assert _ind(_state()) is not first
