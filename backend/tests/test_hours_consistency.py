"""Consistência de horas (responsável/participante/total) e carga diária global.

Somente dados sintéticos.
"""

from __future__ import annotations

from datetime import date
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.services.consultant_cards import build_consultant_cards
from app.services.hours_ledger import HoursLedger
from app.services.producao_hours import (
    build_production_launches,
    carga_diaria_payload,
    daily_load_entries,
    format_horas_br,
)
from app.services.sgt_sync import build_app_state_from_sgt
from app.services.simple_store import UNASSIGNED_EMPLOYEE_ID, clear_state, set_state
from test_sgt_sync import _atd

TODAY = date(2026, 3, 10)


def _launch(lid: int, atd: int, colab: int, nome: str, when: str, horas: float | None) -> dict:
    row = {
        "id": lid,
        "idatendimento": atd,
        "idcolaborador": colab,
        "datadeapropriacao": when,
        "idcolaborador2": {"id": colab, "nome": nome},
    }
    if horas is not None:
        row["quantidadeapropriadas"] = horas
    return row


def _shared_state():
    """Ana responsável por 1 e 2; Bruno responsável por 3; ambos participam de outros."""
    atendimentos = [
        _atd(1, cnpj="11111111000111", razao="Alfa"),
        _atd(2, cnpj="22222222000122", razao="Beta"),
        _atd(3, cnpj="33333333000133", razao="Gama"),
    ]
    producao = [
        # Atendimento 1: Bruno participa antes; Ana lança por último (responsável).
        _launch(11, 1, 2, "Bruno Costa", "2026-03-01T12:00:00Z", 2.0),
        _launch(12, 1, 1, "Ana Silva", "2026-03-02T12:00:00Z", 5.0),
        # Atendimento 2: só Ana.
        _launch(21, 2, 1, "Ana Silva", "2026-03-03T12:00:00Z", 3.5),
        # Atendimento 3: Ana participa; Bruno é o responsável.
        _launch(31, 3, 1, "Ana Silva", "2026-03-04T12:00:00Z", 1.5),
        _launch(32, 3, 2, "Bruno Costa", "2026-03-05T12:00:00Z", 4.0),
        # Duplicado (mesmo id SGT) não pode somar duas vezes.
        _launch(32, 3, 2, "Bruno Costa", "2026-03-05T12:00:00Z", 4.0),
    ]
    return build_app_state_from_sgt(
        atendimentos=atendimentos,
        producao=producao,
        colaboradores=[{"id": 1, "nome": "Ana Silva"}, {"id": 2, "nome": "Bruno Costa"}],
    )


def _cards(state, **kw):
    return build_consultant_cards(
        state,
        selected_group_ids=kw.get("groups"),
        selected_product_ids=kw.get("products"),
        query=kw.get("q"),
    )


def test_responsavel_participante_total_sem_duplicidade():
    state = _shared_state()
    payload = _cards(state)
    by_name = {c["employee_nome"]: c for c in payload["items"]}
    ana = by_name["Ana Silva"]
    bruno = by_name["Bruno Costa"]

    assert ana["horas_responsavel"] == pytest.approx(8.5)  # 5 + 3,5
    assert ana["horas_participante"] == pytest.approx(1.5)
    assert ana["horas_total_envolvido"] == pytest.approx(10.0)
    assert ana["horas_apropriadas"] == ana["horas_total_envolvido"]

    assert bruno["horas_responsavel"] == pytest.approx(4.0)  # duplicado ignorado
    assert bruno["horas_participante"] == pytest.approx(2.0)
    assert bruno["horas_total_envolvido"] == pytest.approx(6.0)

    for card in (ana, bruno):
        assert card["horas_total_envolvido"] == pytest.approx(
            card["horas_responsavel"] + card["horas_participante"]
        )


def test_resumo_igual_soma_dos_cards():
    state = _shared_state()
    payload = _cards(state)
    summary = payload["summary"]
    cards = [c for c in payload["items"] if not c["sem_consultor"]]
    assert summary["horas_apropriadas_total"] == pytest.approx(
        sum(c["horas_apropriadas"] or 0 for c in cards)
    )
    assert summary["horas_responsavel_total"] == pytest.approx(
        sum(c["horas_responsavel"] or 0 for c in cards)
    )
    assert summary["horas_participante_total"] == pytest.approx(
        sum(c["horas_participante"] or 0 for c in cards)
    )
    # Total do escopo = lançamentos únicos (2+5+3,5+1,5+4), sem horas fora dos cards.
    assert summary["horas_envolvidas_escopo"] == pytest.approx(16.0)
    assert summary["horas_fora_dos_cards"] == pytest.approx(0.0)
    assert summary["lancamentos_contabilizados"] == 5


def test_resumo_explicita_horas_de_quem_nao_tem_card():
    # Carla só participa (não é responsável por nada): não tem card.
    state = build_app_state_from_sgt(
        atendimentos=[_atd(1)],
        producao=[
            _launch(1, 1, 3, "Carla Dias", "2026-03-01T12:00:00Z", 2.0),
            _launch(2, 1, 1, "Ana Silva", "2026-03-02T12:00:00Z", 3.0),
        ],
        colaboradores=[{"id": 1, "nome": "Ana Silva"}, {"id": 3, "nome": "Carla Dias"}],
    )
    payload = _cards(state)
    names = {c["employee_nome"] for c in payload["items"]}
    assert names == {"Ana Silva"}
    s = payload["summary"]
    assert s["horas_apropriadas_total"] == pytest.approx(3.0)
    assert s["horas_fora_dos_cards"] == pytest.approx(2.0)
    assert s["horas_envolvidas_escopo"] == pytest.approx(5.0)
    assert s["lancamentos_fora_dos_cards"] == 1


def test_detalhe_igual_card_e_atendimentos(client: TestClient):
    state = _shared_state()
    clear_state()
    set_state(state)
    cards = client.get("/api/funcionarios/cards").json()["items"]
    ana_card = next(c for c in cards if c["employee_nome"] == "Ana Silva")
    detail = client.get(f"/api/funcionarios/{ana_card['employee_id']}/empresas").json()
    resumo = detail["funcionario"]["horas_resumo"]
    for key in ("horas_responsavel", "horas_participante", "horas_total_envolvido"):
        assert resumo[key] == pytest.approx(ana_card[key])

    atds = [a for c in detail["items"] for a in c["atendimentos"]]
    assert {a["atendimento_id"] for a in atds} == {"1", "2"}
    assert sum(a["horas"]["horas_responsavel"] for a in atds) == pytest.approx(
        ana_card["horas_responsavel"]
    )
    atd1 = next(a for a in atds if a["atendimento_id"] == "1")
    assert atd1["horas"]["horas_participantes"] == pytest.approx(2.0)
    assert atd1["horas"]["horas_consumidas"] == pytest.approx(7.0)
    assert atd1["horas"]["horas_consumidas"] == pytest.approx(
        atd1["horas"]["horas_responsavel"] + atd1["horas"]["horas_participantes"]
    )
    assert atd1["horas"]["horas_previstas"] == 76  # meta por porte inalterada
    papeis = {r["nome"]: r["papel"] for r in atd1["horas"]["lancamentos_por_colaborador"]}
    assert papeis == {"Ana Silva": "responsavel", "Bruno Costa": "participante"}


def test_colaboradores_diferentes_nao_se_misturam():
    state = _shared_state()
    ledger = HoursLedger(state, atendimento_ids=None)
    ana = next(e.id for e in state.employees if e.nome == "Ana Silva")
    bruno = next(e.id for e in state.employees if e.nome == "Bruno Costa")
    total = ledger.employee(ana).total.horas + ledger.employee(bruno).total.horas
    assert total == pytest.approx(16.0)
    assert ledger.unmapped.lancamentos == 0


def test_sem_horas_artificiais():
    state = build_app_state_from_sgt(
        atendimentos=[_atd(1)],
        producao=[_launch(1, 1, 1, "Ana Silva", "2026-03-01T12:00:00Z", None)],
        colaboradores=[{"id": 1, "nome": "Ana Silva"}],
    )
    card = _cards(state)["items"][0]
    assert card["horas_apropriadas"] is None
    assert card["horas_status"] == "unavailable"
    assert card["horas_responsavel"] is None

    partial = build_app_state_from_sgt(
        atendimentos=[_atd(1)],
        producao=[
            _launch(1, 1, 1, "Ana Silva", "2026-03-01T12:00:00Z", None),
            _launch(2, 1, 1, "Ana Silva", "2026-03-02T12:00:00Z", 2.0),
        ],
        colaboradores=[{"id": 1, "nome": "Ana Silva"}],
    )
    card = _cards(partial)["items"][0]
    assert card["horas_apropriadas"] == pytest.approx(2.0)
    assert card["horas_status"] == "partial"


def test_sem_consultor_nao_recebe_horas():
    state = build_app_state_from_sgt(
        atendimentos=[_atd(9)],
        producao=[],
        colaboradores=[{"id": 1, "nome": "Ana Silva"}],
    )
    card = next(c for c in _cards(state)["items"] if c["employee_id"] == UNASSIGNED_EMPLOYEE_ID)
    assert card["horas_apropriadas"] is None
    assert card["carga_diaria"] is None


# ----------------------------------------------------------------- carga diária


def _carga_state(extra: list[dict] | None = None):
    """João: B+P 4 h + Construção 3 h + Smart Factory 6 h no mesmo dia (SP)."""
    atendimentos = [
        _atd(100, produto="NOVO B+P MANUFATURA ENXUTA", produto_id=869, cnpj="10000000000110"),
        _atd(
            200,
            produto="CONSULTORIA EM CONSTRUÇÃO CIVIL",
            produto_id=15,
            cnpj="20000000000120",
            razao="Obra",
        ),
        # Status fora do exibido: o atendimento não aparece, mas as horas contam na carga.
        _atd(
            300,
            status="Concluído",
            produto="SMART FACTORY",
            produto_id=873,
            cnpj="30000000000130",
            razao="Fábrica",
        ),
    ]
    producao = [
        _launch(1, 100, 5, "João Souza", "2026-03-10T12:00:00Z", 4.0),
        _launch(2, 200, 5, "João Souza", "2026-03-10T14:00:00Z", 3.0),
        _launch(3, 300, 5, "João Souza", "2026-03-10T16:00:00Z", 6.0),
        # Outro dia não entra no dia de referência.
        _launch(4, 100, 5, "João Souza", "2026-03-09T12:00:00Z", 7.0),
        # Outro colaborador no mesmo dia não entra na carga de João.
        _launch(5, 100, 6, "Maria Lima", "2026-03-10T11:00:00Z", 9.0),
        *(extra or []),
    ]
    return build_app_state_from_sgt(
        atendimentos=atendimentos,
        producao=producao,
        colaboradores=[{"id": 5, "nome": "João Souza"}, {"id": 6, "nome": "Maria Lima"}],
    )


@pytest.mark.parametrize(
    "groups,products",
    [
        (None, None),
        ({"bp"}, None),
        ({"construcao"}, None),
        ({"cpp"}, None),
        ({"bp", "construcao"}, None),
        (None, {"869"}),
        (None, {"15"}),
    ],
)
@patch("app.services.consultant_cards.today_sao_paulo", return_value=TODAY)
@patch("app.services.producao_hours.today_sao_paulo", return_value=TODAY)
def test_carga_diaria_13h_independe_de_filtros(_m1, _m2, groups, products):
    state = _carga_state()
    items = _cards(state, groups=groups, products=products)["items"]
    joao = [c for c in items if c["employee_nome"] == "João Souza"]
    assert len(joao) == 1, (groups, products, [c["employee_nome"] for c in items])
    carga = joao[0]["carga_diaria"]
    assert carga["horas"] == pytest.approx(13.0)
    assert carga["situacao"] == "excesso"
    assert carga["escopo"] == "global"
    assert carga["label"].startswith("13 h")
    assert carga["data"] == "2026-03-10"


@patch("app.services.consultant_cards.today_sao_paulo", return_value=TODAY)
@patch("app.services.producao_hours.today_sao_paulo", return_value=TODAY)
def test_carga_diaria_via_api_com_filtros(_m1, _m2, client: TestClient):
    clear_state()
    set_state(_carga_state())
    for params in ({}, {"grupo": "bp"}, {"grupo": "construcao"}, {"produto": "869"}):
        items = client.get("/api/funcionarios/cards", params=params).json()["items"]
        joao = next(c for c in items if c["employee_nome"] == "João Souza")
        assert joao["carga_diaria"]["horas"] == pytest.approx(13.0), params


def test_carga_diaria_lancamentos_repetidos_e_colaboradores():
    state = _carga_state(
        extra=[_launch(1, 100, 5, "João Souza", "2026-03-10T12:00:00Z", 4.0)]
    )
    entries = daily_load_entries(
        state.production_launches,
        colab_to_employee=state.colab_id_to_employee_id,
        owner_colab_by_attendance=state.attendance_owner_colab,
    )
    joao = state.colab_id_to_employee_id["5"]
    maria = state.colab_id_to_employee_id["6"]
    assert entries[(joao, "2026-03-10")].horas == pytest.approx(13.0)
    assert entries[(joao, "2026-03-10")].lancamentos == 3
    assert entries[(joao, "2026-03-09")].horas == pytest.approx(7.0)
    assert entries[(maria, "2026-03-10")].horas == pytest.approx(9.0)


def test_carga_diaria_fronteira_meia_noite_sao_paulo():
    # 02:30Z = 23:30 do dia anterior em São Paulo (UTC-3); 03:30Z = 00:30 do dia.
    launches = build_production_launches(
        [
            _launch(1, 1, 1, "Ana", "2026-03-11T02:30:00Z", 2.0),
            _launch(2, 1, 1, "Ana", "2026-03-11T03:30:00Z", 5.0),
        ]
    )
    entries = daily_load_entries(launches, colab_to_employee={"1": "ana"})
    assert entries[("ana", "2026-03-10")].horas == pytest.approx(2.0)
    assert entries[("ana", "2026-03-11")].horas == pytest.approx(5.0)


def test_carga_diaria_divide_responsavel_participante():
    # Maria lança por último no atendimento 200 → João passa a participante nele.
    state = _carga_state(
        extra=[_launch(6, 200, 6, "Maria Lima", "2026-03-10T20:00:00Z", 1.0)]
    )
    entries = daily_load_entries(
        state.production_launches,
        colab_to_employee=state.colab_id_to_employee_id,
        owner_colab_by_attendance=state.attendance_owner_colab,
    )
    joao = state.colab_id_to_employee_id["5"]
    entry = entries[(joao, "2026-03-10")]
    assert entry.horas == pytest.approx(13.0)
    assert entry.horas_participante == pytest.approx(3.0)
    assert entry.horas_responsavel == pytest.approx(10.0)
    assert entry.horas_responsavel + entry.horas_participante == pytest.approx(entry.horas)


@pytest.mark.parametrize(
    "horas,situacao",
    [(8.0, "normal"), (8.5, "atencao"), (10.0, "atencao"), (10.25, "excesso")],
)
def test_limites_carga_diaria(horas, situacao):
    payload = carga_diaria_payload(
        employee_id="x",
        reference_date=TODAY,
        daily_totals={("x", TODAY.isoformat()): horas},
    )
    assert payload["situacao"] == situacao


def test_formatacao_horas_br():
    assert format_horas_br(13.0) == "13"
    assert format_horas_br(10.5) == "10,5"
    assert format_horas_br(8.75) == "8,75"
    assert format_horas_br(8.756) == "8,76"
