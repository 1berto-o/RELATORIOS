"""Carga controlada local — leituras concorrentes e latência."""

from __future__ import annotations

import statistics
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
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


def _seed(client, tmp_path: Path) -> str:
    wb = Workbook()
    ws = wb.active
    ws.title = "Atendimentos"
    ws.append(HEADERS)
    for i in range(30):
        ws.append(
            [
                f"A{i}",
                "Aceito/Em execução",
                f"Consultor {i % 5}",
                f"12.345.678/0001-{i:02d}",
                f"Empresa {i}",
                f"E{i}",
                "Micro Empresa",
                None,
                "NOVO B+P MANUFATURA ENXUTA" if i % 2 == 0 else "NOVO B+P SMART FACTORY",
                "2026-01-01",
            ]
        )
    path = tmp_path / "load.xlsx"
    wb.save(path)
    with path.open("rb") as fh:
        resp = client.post(
            "/api/import",
            files={
                "file": (
                    "load.xlsx",
                    fh,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
    assert resp.status_code == 200
    return client.get("/api/produtos").json()["items"][0]["id"]


def test_read_latency_under_concurrency(client, tmp_path: Path):
    pid = _seed(client, tmp_path)
    latencies: list[float] = []

    def one(_):
        t0 = time.perf_counter()
        r = client.get("/api/funcionarios", params=[("produto", pid)])
        elapsed = (time.perf_counter() - t0) * 1000
        assert r.status_code == 200
        return elapsed

    with ThreadPoolExecutor(max_workers=20) as pool:
        futures = [pool.submit(one, i) for i in range(60)]
        for f in as_completed(futures):
            latencies.append(f.result())

    p95 = statistics.quantiles(latencies, n=20)[18]  # approx 95th
    mean = statistics.mean(latencies)
    # Ambiente local / TestClient: limiar generoso, mas falha se regressão grave
    assert mean < 200, f"latência média alta: {mean:.1f} ms"
    assert p95 < 500, f"p95 alto: {p95:.1f} ms"
    assert max(latencies) < 1500
