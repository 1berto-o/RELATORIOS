"""Concorrência, atomicidade da importação e isolamento de filtros."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from openpyxl import Workbook

from app.services.simple_store import AppState, clear_state, get_state, set_state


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


def _xlsx(path: Path, product: str, atd_id: str = "A1", consultor: str = "Ana Silva") -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Atendimentos"
    ws.append(HEADERS)
    ws.append(
        [
            atd_id,
            "Aceito/Em execução",
            consultor,
            "12.345.678/0001-90",
            "Empresa Alpha",
            "Alpha",
            "Micro Empresa",
            None,
            product,
            "2026-01-01",
        ]
    )
    wb.save(path)


def _import_file(client, path: Path):
    with path.open("rb") as fh:
        return client.post(
            "/api/import",
            files={
                "file": (
                    path.name,
                    fh,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )


def test_two_clients_read_simultaneously(client, tmp_path: Path):
    path = tmp_path / "a.xlsx"
    _xlsx(path, "NOVO B+P MANUFATURA ENXUTA")
    assert _import_file(client, path).status_code == 200

    results = []

    def read():
        results.append(client.get("/api/funcionarios").status_code)

    threads = [threading.Thread(target=read) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results == [200] * 8


def test_clients_apply_different_filters(client, tmp_path: Path):
    wb = Workbook()
    ws = wb.active
    ws.title = "Atendimentos"
    ws.append(HEADERS)
    ws.append(
        [
            "M1",
            "Aceito/Em execução",
            "Ana Silva",
            "12.345.678/0001-90",
            "Empresa Alpha",
            "Alpha",
            "Micro Empresa",
            None,
            "NOVO B+P MANUFATURA ENXUTA",
            "2026-01-01",
        ]
    )
    ws.append(
        [
            "S1",
            "Aceito/Em execução",
            "Ana Silva",
            "12.345.678/0001-90",
            "Empresa Alpha",
            "Alpha",
            "Micro Empresa",
            None,
            "NOVO B+P SMART FACTORY",
            "2026-02-01",
        ]
    )
    path = tmp_path / "mix.xlsx"
    wb.save(path)
    assert _import_file(client, path).status_code == 200
    catalog = {p["nome"]: p["id"] for p in client.get("/api/produtos").json()["items"]}
    mid = catalog["NOVO B+P MANUFATURA ENXUTA"]
    sid = catalog["NOVO B+P SMART FACTORY"]

    out: dict[str, set[str]] = {}

    def filt(key: str, pid: str):
        ana = client.get("/api/funcionarios").json()["items"][0]
        empresas = client.get(
            f"/api/funcionarios/{ana['id']}/empresas",
            params=[("produto", pid)],
        ).json()["items"]
        out[key] = {a["atendimento_id"] for e in empresas for a in e["atendimentos"]}

    t1 = threading.Thread(target=filt, args=("a", mid))
    t2 = threading.Thread(target=filt, args=("b", sid))
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    assert out["a"] == {"M1"}
    assert out["b"] == {"S1"}
    # Estado global continua com ambos
    all_items = client.get("/api/funcionarios").json()["items"]
    assert all_items[0]["empresas_count"] == 1


def test_reads_during_import(client, tmp_path: Path):
    path1 = tmp_path / "old.xlsx"
    _xlsx(path1, "NOVO B+P MANUFATURA ENXUTA", atd_id="OLD")
    assert _import_file(client, path1).status_code == 200
    before = client.get("/api/status").json()["source_filename"]

    path2 = tmp_path / "new.xlsx"
    _xlsx(path2, "NOVO B+P SMART FACTORY", atd_id="NEW", consultor="Bruno Costa")

    barrier = threading.Barrier(2)
    statuses: list[int] = []

    def reader():
        barrier.wait()
        for _ in range(20):
            statuses.append(client.get("/api/funcionarios").status_code)

    def writer():
        barrier.wait()
        _import_file(client, path2)

    t_r = threading.Thread(target=reader)
    t_w = threading.Thread(target=writer)
    t_r.start()
    t_w.start()
    t_r.join()
    t_w.join()
    assert all(s == 200 for s in statuses)
    assert client.get("/api/status").json()["source_filename"] == "new.xlsx"
    assert before == "old.xlsx"


def test_two_simultaneous_imports(client, tmp_path: Path):
    p1 = tmp_path / "i1.xlsx"
    p2 = tmp_path / "i2.xlsx"
    _xlsx(p1, "NOVO B+P MANUFATURA ENXUTA", atd_id="1")
    _xlsx(p2, "NOVO B+P SMART FACTORY", atd_id="2", consultor="Bruno Costa")

    codes: list[int] = []
    lock = threading.Lock()

    def do_import(path: Path):
        resp = _import_file(client, path)
        with lock:
            codes.append(resp.status_code)

    t1 = threading.Thread(target=do_import, args=(p1,))
    t2 = threading.Thread(target=do_import, args=(p2,))
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    assert 200 in codes
    assert 409 in codes or codes.count(200) == 2  # se sequenciais no TestClient
    # Estado final coerente (um dos ficheiros)
    assert client.get("/api/status").json()["loaded"] is True


def test_failed_import_preserves_previous_state(client, tmp_path: Path):
    path = tmp_path / "ok.xlsx"
    _xlsx(path, "NOVO B+P MANUFATURA ENXUTA")
    assert _import_file(client, path).status_code == 200
    before = client.get("/api/funcionarios").json()["items"]

    # Ficheiro com magic .xlsx mas conteúdo inválido → falha após begin_import
    bad = tmp_path / "bad.xlsx"
    bad.write_bytes(b"PK\x03\x04" + b"\x00" * 64)
    resp = _import_file(client, bad)
    assert resp.status_code == 400

    after = client.get("/api/funcionarios").json()["items"]
    assert after == before
    st = client.get("/api/status").json()
    assert st["loaded"] is True
    assert st["source_filename"] == "ok.xlsx"
    assert st.get("sync_running") is False


def test_status_polling_concurrent(client, tmp_path: Path):
    path = tmp_path / "a.xlsx"
    _xlsx(path, "NOVO B+P MANUFATURA ENXUTA")
    assert _import_file(client, path).status_code == 200

    def poll(_):
        return client.get("/api/status").json()["loaded"]

    with ThreadPoolExecutor(max_workers=12) as pool:
        futures = [pool.submit(poll, i) for i in range(40)]
        results = [f.result() for f in as_completed(futures)]
    assert all(results)


def test_concurrent_reads(client, tmp_path: Path):
    path = tmp_path / "a.xlsx"
    _xlsx(path, "NOVO B+P MANUFATURA ENXUTA")
    assert _import_file(client, path).status_code == 200

    def read(_):
        r = client.get("/api/funcionarios")
        return r.status_code, len(r.json()["items"])

    with ThreadPoolExecutor(max_workers=16) as pool:
        futures = [pool.submit(read, i) for i in range(50)]
        results = [f.result() for f in as_completed(futures)]
    assert all(code == 200 and n == 1 for code, n in results)


def test_atomic_state_publish():
    clear_state()
    a = AppState(source_filename="a.xlsx", stats={"n": 1})
    b = AppState(source_filename="b.xlsx", stats={"n": 2})
    set_state(a)
    ref = get_state()
    set_state(b)
    assert ref.source_filename == "a.xlsx"
    assert get_state().source_filename == "b.xlsx"


def test_sync_guard_blocks_while_held():
    from app.services.sync_guard import SyncGuard

    guard = SyncGuard(max_age_seconds=60.0)
    assert guard.try_acquire(progress="one") is True
    assert guard.try_acquire(progress="two") is False
    guard.heartbeat("alive")
    assert guard.try_acquire(progress="three") is False
    guard.release()
    assert guard.try_acquire(progress="four") is True
    guard.release()


def test_user_filter_does_not_mutate_global(client, tmp_path: Path):
    wb = Workbook()
    ws = wb.active
    ws.title = "Atendimentos"
    ws.append(HEADERS)
    for atd_id, product in (
        ("M1", "NOVO B+P MANUFATURA ENXUTA"),
        ("S1", "NOVO B+P SMART FACTORY"),
    ):
        ws.append(
            [
                atd_id,
                "Aceito/Em execução",
                "Ana Silva",
                "12.345.678/0001-90",
                "Empresa Alpha",
                "Alpha",
                "Micro Empresa",
                None,
                product,
                "2026-01-01",
            ]
        )
    path = tmp_path / "g.xlsx"
    wb.save(path)
    assert _import_file(client, path).status_code == 200
    catalog = {p["nome"]: p["id"] for p in client.get("/api/produtos").json()["items"]}
    mid = catalog["NOVO B+P MANUFATURA ENXUTA"]

    filtered = client.get("/api/funcionarios", params=[("produto", mid)]).json()["items"]
    unfiltered = client.get("/api/funcionarios").json()["items"]
    assert filtered[0]["empresas_count"] == 1
    assert unfiltered[0]["empresas_count"] == 1
    # Catálogo global intacto
    assert len(client.get("/api/produtos").json()["items"]) == 2
