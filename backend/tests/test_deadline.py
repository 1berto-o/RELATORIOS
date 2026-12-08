from __future__ import annotations

from datetime import date, timedelta

from app.services.deadline import (
    classify_porte,
    compute_deadline,
    countdown_label,
    status_from_remaining,
    today_sao_paulo,
)


def test_classify_porte_variations():
    assert classify_porte("Micro Empresa")[0] == "micro"
    assert classify_porte("microempresa")[1] == 75
    assert classify_porte("Pequeno Porte")[0] == "pequena"
    assert classify_porte("Pequeno Porte")[1] == 90
    assert classify_porte("Demais")[0] == "demais"
    assert classify_porte("Demais")[1] == 120
    cat, dias, _ = classify_porte("Porte Especial XYZ")
    assert cat is None and dias is None
    assert classify_porte(None)[0] is None


def test_countdown_labels():
    assert countdown_label(45) == "Faltam 45 dias"
    assert countdown_label(12) == "Faltam 12 dias"
    assert countdown_label(4) == "Faltam 4 dias"
    assert countdown_label(1) == "Falta 1 dia"
    assert countdown_label(0) == "Vence hoje"
    assert countdown_label(-3) == "Atrasado há 3 dias"
    assert countdown_label(-1) == "Atrasado há 1 dia"


def test_status_boundaries():
    assert status_from_remaining(5) == "ok"
    assert status_from_remaining(6) == "ok"
    assert status_from_remaining(4) == "warn"
    assert status_from_remaining(0) == "warn"
    assert status_from_remaining(-1) == "late"


def test_deadline_green_yellow_red_boundaries():
    today = date(2026, 3, 10)
    prazo = 75

    exec5 = (today + timedelta(days=5) - timedelta(days=prazo)).isoformat()
    r5 = compute_deadline(exec5, "Micro Empresa", today=today)
    assert r5["status"] == "ok"
    assert r5["dias_restantes"] == 5
    assert r5["contagem"] == "Faltam 5 dias"

    exec4 = (today + timedelta(days=4) - timedelta(days=prazo)).isoformat()
    r4 = compute_deadline(exec4, "Micro Empresa", today=today)
    assert r4["status"] == "warn"
    assert r4["contagem"] == "Faltam 4 dias"

    exec0 = (today - timedelta(days=prazo)).isoformat()
    r0 = compute_deadline(exec0, "Micro Empresa", today=today)
    assert r0["status"] == "warn"
    assert r0["contagem"] == "Vence hoje"

    exec_late = (today - timedelta(days=prazo + 8)).isoformat()
    rl = compute_deadline(exec_late, "Micro Empresa", today=today)
    assert rl["status"] == "late"
    assert rl["contagem"] == "Atrasado há 8 dias"


def test_deadline_durations_and_month_year_rollover():
    today = date(2026, 6, 1)

    micro = compute_deadline("2025-12-01", "Micro Empresa", today=today)
    assert micro["prazo_dias"] == 75
    assert micro["data_final_prevista"] == "2026-02-14"

    pequena = compute_deadline("2025-12-01", "Pequeno Porte", today=today)
    assert pequena["prazo_dias"] == 90
    assert pequena["data_final_prevista"] == "2026-03-01"

    demais = compute_deadline("2025-12-01", "Demais", today=today)
    assert demais["prazo_dias"] == 120
    assert demais["data_final_prevista"] == "2026-03-31"


def test_no_execution_and_unknown_porte():
    today = date(2026, 3, 10)
    none = compute_deadline(None, "Micro Empresa", today=today)
    assert none["iniciada"] is False
    assert none["pode_calcular"] is False
    assert none["status"] == "none"
    assert none["data_final_prevista"] is None
    assert none["contagem"] is None
    assert none["status_label"] == "Não iniciada"

    unk = compute_deadline("2026-01-01", "Categoria Inventada", today=today)
    assert unk["iniciada"] is True
    assert unk["pode_calcular"] is False
    assert unk["data_final_prevista"] is None
    assert unk["contagem"] is None
    assert unk["status_label"] == "Porte não identificado"


def test_today_sao_paulo_is_date():
    assert isinstance(today_sao_paulo(), date)
