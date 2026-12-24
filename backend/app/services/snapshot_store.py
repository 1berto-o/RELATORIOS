"""Persistência PostgreSQL dos dados sincronizados (snapshots por execução).

Fluxo de gravação:
1. `begin_run` registra a execução (status running) em transação própria.
2. `save_*_snapshot` grava todas as linhas, valida contagens e ativa o snapshot em
   UMA transação. Qualquer falha faz rollback: nenhuma linha parcial fica gravada e o
   snapshot ativo anterior permanece intacto.
3. `fail_run` marca a execução como falha (sem tocar no snapshot ativo).

Leitura: `load_active_state` lê somente o snapshot ativo e somente o necessário
(atendimentos elegíveis, seus lançamentos e a janela recente para a carga diária) e
remonta o AppState com as mesmas funções da sincronização.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable

import psycopg
from psycopg.types.json import Jsonb

from app.services.deadline import today_sao_paulo
from app.services.financeiro import FinanceiroSnapshot, FinAtendimento, FinReceita
from app.services.producao_hours import (
    apropriacao_date_sp,
    atendimento_id_from_row,
    colaborador_id_from_row,
    hours_from_producao_row,
)
from app.services.product_catalog import ProductInfo
from app.services.sgt_sync import (
    SgtRawData,
    _company_from_attendance,
    _iso_date,
    _produto_nacional,
    _status_descricao,
    _text,
    build_app_state_from_sgt,
    is_eligible_attendance,
)
from app.services.simple_store import AppState

logger = logging.getLogger(__name__)

BACKUP_FORMAT = "gestor-bp-backup"
BACKUP_VERSION = 1
_SNAPSHOT_LOCK_KEY = 4_242_002


class SnapshotValidationError(Exception):
    """Carga incompleta ou inconsistente: não pode substituir o snapshot ativo."""


@dataclass
class SnapshotRows:
    produtos: list[tuple]
    colaboradores: list[tuple]
    clientes: list[tuple]
    atendimentos: list[tuple]
    producao: list[tuple]
    responsaveis: list[tuple]

    def counts(self) -> dict[str, int]:
        return {
            "produtos": len(self.produtos),
            "colaboradores": len(self.colaboradores),
            "clientes": len(self.clientes),
            "atendimentos": len(self.atendimentos),
            "producao_apropriada": len(self.producao),
            "responsaveis_estimados": len(self.responsaveis),
        }


_COLUMNS: dict[str, tuple[str, ...]] = {
    "produtos": ("produto_id", "nome", "isativo", "isbasenacional", "codigodn", "categoria"),
    "colaboradores": ("colaborador_id", "nome"),
    "clientes": ("cliente_key", "cliente_id", "cpfcnpj", "razaosocial", "nome"),
    "atendimentos": (
        "atendimento_id",
        "status",
        "produto_id",
        "produto_descricao",
        "cliente_key",
        "porte",
        "data_execucao",
        "data_emissao",
        "data_negociacao",
        "data_aceitacao",
        "titulo",
    ),
    "producao_apropriada": (
        "ordinal",
        "sgt_id",
        "atendimento_id",
        "colaborador_id",
        "apropriado_raw",
        "apropriado_data_sp",
        "horas",
    ),
    "responsaveis_estimados": ("atendimento_id", "colaborador_id"),
}

_ROW_ATTR = {
    "produtos": "produtos",
    "colaboradores": "colaboradores",
    "clientes": "clientes",
    "atendimentos": "atendimentos",
    "producao_apropriada": "producao",
    "responsaveis_estimados": "responsaveis",
}

# Tabelas financeiras (opcionais): fora de _COLUMNS para não alterar o contrato do backup.
_FIN_COLUMNS: dict[str, tuple[str, ...]] = {
    "fin_atendimentos": (
        "atendimento_id",
        "status",
        "produto_id",
        "produto_nome",
        "titulo",
        "empresa_key",
        "empresa_nome",
        "data_aceitacao",
        "data_conclusao",
        "vlr_financeiro",
        "vlr_economico",
        "receita_estimada",
        "valor_hora",
    ),
    "fin_receitas": ("receita_id", "atendimento_id", "data", "valor", "condicao_pagamento", "origem"),
}
_FIN_DATE_COLUMNS = frozenset({"data_aceitacao", "data_conclusao", "data"})


def _as_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def snapshot_rows_from_raw(raw: SgtRawData, state: AppState) -> SnapshotRows:
    """Normaliza os dados coletados nas tabelas do snapshot."""
    produtos = [
        (p.id, p.nome, p.isativo, p.isbasenacional, p.codigodn, p.categoria)
        for p in raw.api_products
    ]
    clientes: dict[str, tuple] = {}
    atendimentos: list[tuple] = []
    seen_atd: set[int] = set()
    for atd in raw.atendimentos:
        if not isinstance(atd, dict) or not is_eligible_attendance(atd):
            continue
        atd_id = _as_int(atd.get("id"))
        if atd_id is None or atd_id in seen_atd:
            continue
        seen_atd.add(atd_id)
        company_key, _nome, porte, cnpj, cliente_id = _company_from_attendance(atd)
        cliente = atd.get("cliente") if isinstance(atd.get("cliente"), dict) else {}
        cliente_key: str | None = None
        if cliente:
            cliente_key = company_key
            clientes.setdefault(
                company_key,
                (
                    company_key,
                    cliente_id,
                    cnpj,
                    _text(cliente.get("razaosocial")),
                    _text(cliente.get("nome")),
                ),
            )
        produto_desc, produto_id = _produto_nacional(atd)
        atendimentos.append(
            (
                atd_id,
                _status_descricao(atd),
                produto_id,
                produto_desc,
                cliente_key,
                porte,
                _as_date(_iso_date(atd.get("dataexecucao"))),
                _as_date(_iso_date(atd.get("dataemissao"))),
                _as_date(_iso_date(atd.get("datanegociacao"))),
                _as_date(_iso_date(atd.get("dataaceitacao"))),
                _text(atd.get("titulo")),
            )
        )

    producao: list[tuple] = []
    seen_sgt_ids: set[int] = set()
    for ordinal, row in enumerate(raw.producao):
        if not isinstance(row, dict):
            continue
        atd_id = atendimento_id_from_row(row)
        if atd_id is None:
            continue
        sgt_id = _as_int(row.get("id"))
        if sgt_id is not None:
            if sgt_id in seen_sgt_ids:
                continue
            seen_sgt_ids.add(sgt_id)
        colab = colaborador_id_from_row(row)
        raw_ts = row.get("datadeapropriacao") or row.get("data_apropriacao")
        raw_text = None if raw_ts is None else str(raw_ts)
        day = apropriacao_date_sp(raw_ts)
        producao.append(
            (
                ordinal,
                sgt_id,
                int(atd_id),
                int(colab) if colab is not None else None,
                raw_text,
                _as_date(day),
                hours_from_producao_row(row),
            )
        )

    colaboradores = [(int(cid), nome) for cid, nome in state.colab_names.items()]
    responsaveis = [(int(a), int(c)) for a, c in state.attendance_owner_colab.items()]
    return SnapshotRows(
        produtos=produtos,
        colaboradores=colaboradores,
        clientes=list(clientes.values()),
        atendimentos=atendimentos,
        producao=producao,
        responsaveis=responsaveis,
    )


def validate_sgt_rows(rows: SnapshotRows) -> None:
    if not rows.atendimentos:
        raise SnapshotValidationError(
            "Carga SGT sem atendimentos elegíveis; o snapshot ativo foi preservado."
        )
    if not rows.producao:
        raise SnapshotValidationError(
            "Carga SGT sem lançamentos de produção apropriada; o snapshot ativo foi preservado."
        )


def _copy_rows(cur: psycopg.Cursor, table: str, run_id: int, rows: Iterable[tuple]) -> int:
    cols = ("sync_run_id",) + (_COLUMNS.get(table) or _FIN_COLUMNS[table])
    count = 0
    with cur.copy(f"COPY {table} ({', '.join(cols)}) FROM STDIN") as copy:
        for row in rows:
            copy.write_row((run_id, *row))
            count += 1
    return count


def financeiro_rows(fin: FinanceiroSnapshot) -> dict[str, list[tuple]]:
    """Linhas das tabelas financeiras (datas como `date`)."""
    atendimentos = [
        (
            a.atendimento_id,
            a.status,
            a.produto_id,
            a.produto_nome,
            a.titulo,
            a.empresa_key,
            a.empresa_nome,
            _as_date(a.data_aceitacao),
            _as_date(a.data_conclusao),
            a.vlr_financeiro,
            a.vlr_economico,
            a.receita_estimada,
            a.valor_hora,
        )
        for a in fin.atendimentos
    ]
    receitas = [
        (r.receita_id, r.atendimento_id, _as_date(r.data), r.valor, r.condicao_pagamento, r.origem)
        for r in fin.receitas
    ]
    return {"fin_atendimentos": atendimentos, "fin_receitas": receitas}


def _iso(value: Any) -> str | None:
    return value.isoformat() if isinstance(value, date) else value


def financeiro_from_rows(
    tables: dict[str, list[Any]], fontes: dict[str, Any]
) -> FinanceiroSnapshot:
    atendimentos = [
        FinAtendimento(
            atendimento_id=int(r[0]),
            status=r[1],
            produto_id=r[2],
            produto_nome=r[3],
            titulo=r[4],
            empresa_key=r[5],
            empresa_nome=r[6],
            data_aceitacao=_iso(r[7]),
            data_conclusao=_iso(r[8]),
            vlr_financeiro=r[9],
            vlr_economico=r[10],
            receita_estimada=r[11],
            valor_hora=r[12],
        )
        for r in tables.get("fin_atendimentos") or []
    ]
    receitas = [
        FinReceita(
            receita_id=int(r[0]),
            atendimento_id=int(r[1]),
            data=_iso(r[2]),
            valor=r[3],
            condicao_pagamento=r[4],
            origem=r[5],
        )
        for r in tables.get("fin_receitas") or []
    ]
    return FinanceiroSnapshot(atendimentos=atendimentos, receitas=receitas, fontes=dict(fontes or {}))


def financeiro_integrity(block: dict[str, Any]) -> dict[str, Any]:
    tables = block.get("tables") or {}
    canonical = json.dumps(
        {"tables": tables, "fontes": block.get("fontes") or {}},
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    return {
        "row_counts": {t: len(tables.get(t) or []) for t in _FIN_COLUMNS},
        "sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
    }


def _financeiro_from_backup(block: Any) -> FinanceiroSnapshot:
    if not isinstance(block, dict) or not isinstance(block.get("tables"), dict):
        raise SnapshotValidationError("Bloco financeiro do backup inválido.")
    tables = block["tables"]
    for table, cols in _FIN_COLUMNS.items():
        rows = tables.get(table)
        if not isinstance(rows, list) or any(not isinstance(r, list) or len(r) != len(cols) for r in rows):
            raise SnapshotValidationError(f"Backup financeiro inválido: {table}.")
    if block.get("integrity") != financeiro_integrity(block):
        raise SnapshotValidationError("Backup financeiro corrompido: integridade divergente.")
    fontes = block.get("fontes")
    return financeiro_from_rows(tables, fontes if isinstance(fontes, dict) else {})


def _utc(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


class SnapshotStore:
    def __init__(self, *, retention: int = 3, daily_window_days: int = 3, app_build: str = "") -> None:
        self.retention = max(1, int(retention))
        self.daily_window_days = max(1, int(daily_window_days))
        self.app_build = app_build

    # ------------------------------------------------------------------ execução
    def begin_run(self, conn: psycopg.Connection, *, source_kind: str, source_label: str | None) -> int:
        with conn.transaction():
            row = conn.execute(
                """
                INSERT INTO sync_runs (source_kind, source_label, status, app_build, data_kind)
                VALUES (%s, %s, 'running', %s, %s)
                RETURNING id
                """,
                (
                    source_kind,
                    source_label,
                    self.app_build,
                    "excel" if source_kind == "excel" else "sgt",
                ),
            ).fetchone()
        return int(row[0])

    def fail_run(self, conn: psycopg.Connection, run_id: int, error: str) -> None:
        with conn.transaction():
            conn.execute(
                """
                UPDATE sync_runs
                   SET status = 'failed', finished_at = now(), error = %s
                 WHERE id = %s AND status = 'running'
                """,
                (error[:2000], run_id),
            )

    def mark_interrupted(self, conn: psycopg.Connection, *, older_than_seconds: float) -> int:
        with conn.transaction():
            cur = conn.execute(
                """
                UPDATE sync_runs
                   SET status = 'failed', finished_at = now(),
                       error = 'Execução interrompida (processo reiniciado ou sem conclusão).'
                 WHERE status = 'running'
                   AND started_at < now() - make_interval(secs => %s)
                """,
                (float(older_than_seconds),),
            )
            return cur.rowcount or 0

    def _activate(self, conn: psycopg.Connection, run_id: int, *, stats: dict, counts: dict, synced_at: str | None) -> None:
        conn.execute("UPDATE sync_runs SET is_active = FALSE WHERE is_active")
        cur = conn.execute(
            """
            UPDATE sync_runs
               SET status = 'succeeded', finished_at = now(), is_active = TRUE,
                   activated_at = now(), stats = %s, row_counts = %s,
                   synced_at = COALESCE(%s, now()), error = NULL
             WHERE id = %s AND status = 'running'
            """,
            (Jsonb(stats), Jsonb(counts), _utc(synced_at), run_id),
        )
        if cur.rowcount != 1:
            raise SnapshotValidationError(
                "Execução não está mais em andamento (interrompida ou substituída); ativação cancelada."
            )

    def save_sgt_snapshot(self, conn: psycopg.Connection, run_id: int, raw: SgtRawData, state: AppState) -> dict[str, int]:
        rows = snapshot_rows_from_raw(raw, state)
        validate_sgt_rows(rows)
        expected = rows.counts()
        with conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (_SNAPSHOT_LOCK_KEY,))
            written = self._write_rows(conn, run_id, rows)
            if written != expected:
                raise SnapshotValidationError(f"Contagem divergente na gravação: {written} != {expected}.")
            counts = {**written, **self._write_financeiro_isolated(conn, run_id, raw.financeiro)}
            self._activate(conn, run_id, stats=state.stats, counts=counts, synced_at=state.synced_at)
        self._apply_retention(conn)
        return counts

    def _write_financeiro(self, conn: psycopg.Connection, run_id: int, fin: FinanceiroSnapshot) -> dict[str, int]:
        rows = financeiro_rows(fin)
        written: dict[str, int] = {}
        with conn.cursor() as cur:
            for table in _FIN_COLUMNS:
                written[table] = _copy_rows(cur, table, run_id, rows[table])
        if written != {t: len(r) for t, r in rows.items()}:
            raise SnapshotValidationError("Contagem divergente na gravação financeira.")
        conn.execute(
            "INSERT INTO fin_fontes (sync_run_id, fontes) VALUES (%s, %s)",
            (run_id, Jsonb(fin.fontes or {})),
        )
        return written

    def _write_financeiro_isolated(self, conn: psycopg.Connection, run_id: int, fin: Any) -> dict[str, int]:
        """Grava o financeiro em savepoint: uma falha aqui não impede a ativação do snapshot."""
        if not isinstance(fin, FinanceiroSnapshot):
            return {}
        try:
            with conn.transaction():
                return self._write_financeiro(conn, run_id, fin)
        except (psycopg.Error, SnapshotValidationError, TypeError, ValueError) as exc:
            logger.exception("Falha ao gravar dados financeiros (snapshot principal preservado)")
            # Mesmo objeto do estado em memória: a consulta pública também deixa de exibi-lo.
            fin.fontes["gravacao"] = {"estado": "erro", "detalhe": f"Falha ao gravar ({exc.__class__.__name__})."}
        try:
            with conn.transaction():
                conn.execute(
                    "INSERT INTO fin_fontes (sync_run_id, fontes) VALUES (%s, %s)",
                    (run_id, Jsonb(fin.fontes)),
                )
        except psycopg.Error:
            logger.exception("Falha ao registrar o diagnóstico financeiro")
        return {}

    def _write_rows(self, conn: psycopg.Connection, run_id: int, rows: SnapshotRows) -> dict[str, int]:
        written: dict[str, int] = {}
        with conn.cursor() as cur:
            # Ordem respeita as chaves estrangeiras (clientes antes de atendimentos).
            for table in (
                "produtos",
                "colaboradores",
                "clientes",
                "atendimentos",
                "producao_apropriada",
                "responsaveis_estimados",
            ):
                written[table] = _copy_rows(cur, table, run_id, getattr(rows, _ROW_ATTR[table]))
        return written

    def save_excel_snapshot(
        self,
        conn: psycopg.Connection,
        run_id: int,
        *,
        filename: str,
        content: bytes,
        state: AppState,
    ) -> dict[str, int]:
        counts = {"excel_bytes": len(content)}
        with conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (_SNAPSHOT_LOCK_KEY,))
            conn.execute(
                """
                INSERT INTO excel_uploads (sync_run_id, filename, sha256, size_bytes, content)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (run_id, filename, hashlib.sha256(content).hexdigest(), len(content), content),
            )
            self._activate(conn, run_id, stats=state.stats, counts=counts, synced_at=None)
        self._apply_retention(conn)
        return counts

    def _apply_retention(self, conn: psycopg.Connection) -> None:
        """Mantém os N snapshots bem-sucedidos mais recentes (o ativo nunca é removido)."""
        try:
            with conn.transaction():
                conn.execute(
                    """
                    DELETE FROM sync_runs
                     WHERE status = 'succeeded' AND NOT is_active
                       AND id NOT IN (
                           SELECT id FROM sync_runs
                            WHERE status = 'succeeded'
                            ORDER BY finished_at DESC NULLS LAST, id DESC
                            LIMIT %s)
                    """,
                    (self.retention,),
                )
                conn.execute(
                    """
                    DELETE FROM sync_runs
                     WHERE status = 'failed' AND started_at < now() - interval '30 days'
                    """
                )
        except psycopg.Error:
            logger.exception("Falha ao aplicar retenção de snapshots (dados ativos preservados)")

    # ------------------------------------------------------------- administração
    def active_run(self, conn: psycopg.Connection) -> dict[str, Any] | None:
        row = conn.execute(
            """
            SELECT id, source_kind, source_label, synced_at, stats, data_kind, finished_at
              FROM sync_runs WHERE is_active
            """
        ).fetchone()
        if not row:
            return None
        return {
            "id": int(row[0]),
            "source_kind": row[1],
            "source_label": row[2],
            "synced_at": row[3].isoformat() if row[3] else None,
            "stats": dict(row[4] or {}),
            "data_kind": row[5],
            "finished_at": row[6].isoformat() if row[6] else None,
        }

    def deactivate(self, conn: psycopg.Connection) -> int | None:
        """Remove o snapshot ativo da consulta sem apagar dados (reversível)."""
        with conn.transaction():
            row = conn.execute(
                "UPDATE sync_runs SET is_active = FALSE WHERE is_active RETURNING id"
            ).fetchone()
        return int(row[0]) if row else None

    def activate_existing(self, conn: psycopg.Connection, run_id: int) -> None:
        with conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (_SNAPSHOT_LOCK_KEY,))
            row = conn.execute("SELECT status FROM sync_runs WHERE id = %s", (run_id,)).fetchone()
            if not row:
                raise SnapshotValidationError(f"Snapshot {run_id} não encontrado.")
            if row[0] != "succeeded":
                raise SnapshotValidationError(f"Snapshot {run_id} não foi concluído com sucesso.")
            conn.execute("UPDATE sync_runs SET is_active = FALSE WHERE is_active")
            conn.execute(
                "UPDATE sync_runs SET is_active = TRUE, activated_at = now() WHERE id = %s",
                (run_id,),
            )

    def list_runs(self, conn: psycopg.Connection, *, limit: int = 20) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT id, source_kind, data_kind, source_label, status, started_at, finished_at,
                   synced_at, is_active, row_counts, error, app_build
              FROM sync_runs ORDER BY id DESC LIMIT %s
            """,
            (max(1, min(int(limit), 200)),),
        ).fetchall()
        return [
            {
                "id": int(r[0]),
                "source_kind": r[1],
                "data_kind": r[2],
                "source_label": r[3],
                "status": r[4],
                "started_at": r[5].isoformat() if r[5] else None,
                "finished_at": r[6].isoformat() if r[6] else None,
                "synced_at": r[7].isoformat() if r[7] else None,
                "is_active": bool(r[8]),
                "row_counts": dict(r[9] or {}),
                "error": r[10],
                "app_build": r[11],
            }
            for r in rows
        ]

    def db_usage(self, conn: psycopg.Connection) -> dict[str, Any]:
        size = conn.execute("SELECT pg_database_size(current_database())").fetchone()[0]
        tables = conn.execute(
            """
            SELECT c.relname, pg_total_relation_size(c.oid)
              FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
             WHERE n.nspname = 'public' AND c.relkind = 'r'
             ORDER BY 2 DESC
            """
        ).fetchall()
        return {
            "database_bytes": int(size),
            "tables_bytes": {name: int(b) for name, b in tables},
            "limite_neon_free_bytes": 1024**3,
        }

    # ------------------------------------------------------------------ leitura
    def load_active_state(self, conn: psycopg.Connection) -> AppState:
        active = self.active_run(conn)
        if active is None:
            return AppState()
        if active["data_kind"] == "excel":
            return self._load_excel(conn, active)
        return self._load_sgt(conn, active)

    def _load_excel(self, conn: psycopg.Connection, active: dict[str, Any]) -> AppState:
        from app.services.simple_excel import load_workbook_bytes

        row = conn.execute(
            "SELECT filename, content FROM excel_uploads WHERE sync_run_id = %s",
            (active["id"],),
        ).fetchone()
        if not row:
            raise SnapshotValidationError(f"Snapshot Excel {active['id']} sem planilha armazenada.")
        state = load_workbook_bytes(bytes(row[1]), row[0])
        state.sync_run_id = active["id"]
        return state

    def _load_sgt(self, conn: psycopg.Connection, active: dict[str, Any]) -> AppState:
        run_id = active["id"]
        window_start = today_sao_paulo() - timedelta(days=self.daily_window_days)
        products = [
            ProductInfo(
                id=r[0], nome=r[1], isativo=r[2], isbasenacional=r[3], codigodn=r[4], categoria=r[5]
            )
            for r in conn.execute(
                """
                SELECT produto_id, nome, isativo, isbasenacional, codigodn, categoria
                  FROM produtos WHERE sync_run_id = %s
                """,
                (run_id,),
            )
        ]
        colab_names = {
            int(r[0]): r[1]
            for r in conn.execute(
                "SELECT colaborador_id, nome FROM colaboradores WHERE sync_run_id = %s", (run_id,)
            )
        }
        atendimentos = [
            _attendance_dict(r)
            for r in conn.execute(
                """
                SELECT a.atendimento_id, a.status, a.produto_id, a.produto_descricao, a.porte,
                       a.data_execucao, a.data_emissao, a.data_negociacao, a.data_aceitacao,
                       a.titulo, c.cliente_id, c.cpfcnpj, c.razaosocial, c.nome, a.cliente_key
                  FROM atendimentos a
                  LEFT JOIN clientes c
                    ON c.sync_run_id = a.sync_run_id AND c.cliente_key = a.cliente_key
                 WHERE a.sync_run_id = %s
                 ORDER BY a.atendimento_id
                """,
                (run_id,),
            )
        ]
        # Lançamentos dos atendimentos elegíveis + janela recente (carga diária global).
        producao = [
            _producao_dict(r, colab_names)
            for r in conn.execute(
                """
                SELECT p.sgt_id, p.atendimento_id, p.colaborador_id, p.apropriado_raw, p.horas
                  FROM producao_apropriada p
                 WHERE p.sync_run_id = %s
                   AND (p.apropriado_data_sp >= %s
                        OR EXISTS (SELECT 1 FROM atendimentos a
                                    WHERE a.sync_run_id = p.sync_run_id
                                      AND a.atendimento_id = p.atendimento_id))
                 ORDER BY p.ordinal
                """,
                (run_id, window_start),
            )
        ]
        owners = {
            str(r[0]): str(r[1])
            for r in conn.execute(
                """
                SELECT r.atendimento_id, r.colaborador_id
                  FROM responsaveis_estimados r
                 WHERE r.sync_run_id = %s
                   AND (EXISTS (SELECT 1 FROM atendimentos a
                                 WHERE a.sync_run_id = r.sync_run_id
                                   AND a.atendimento_id = r.atendimento_id)
                        OR EXISTS (SELECT 1 FROM producao_apropriada p
                                    WHERE p.sync_run_id = r.sync_run_id
                                      AND p.atendimento_id = r.atendimento_id
                                      AND p.apropriado_data_sp >= %s))
                """,
                (run_id, window_start),
            )
        }
        state = build_app_state_from_sgt(
            atendimentos=atendimentos,
            producao=producao,
            colaboradores=[{"id": cid, "nome": nome} for cid, nome in colab_names.items()],
            source_label=active["source_label"] or "SGT API",
            api_products=products,
        )
        # Responsáveis calculados na sincronização sobre todos os lançamentos.
        state.attendance_owner_colab.update(owners)
        state.stats = dict(active["stats"])
        state.synced_at = active["synced_at"]
        state.sync_run_id = run_id
        state.launch_coverage_start = window_start.isoformat()
        state.financeiro = self._load_financeiro(conn, run_id)
        return state

    def _load_financeiro(self, conn: psycopg.Connection, run_id: int) -> FinanceiroSnapshot | None:
        """Financeiro do snapshot; None quando a execução não tem coleta financeira."""
        try:
            with conn.transaction():
                if conn.execute("SELECT to_regclass('public.fin_fontes')").fetchone()[0] is None:
                    return None
                row = conn.execute(
                    "SELECT fontes FROM fin_fontes WHERE sync_run_id = %s", (run_id,)
                ).fetchone()
                if row is None:
                    return None
                tables = {
                    table: conn.execute(
                        f"SELECT {', '.join(cols)} FROM {table} WHERE sync_run_id = %s ORDER BY {cols[0]}",
                        (run_id,),
                    ).fetchall()
                    for table, cols in _FIN_COLUMNS.items()
                }
        except psycopg.Error:
            logger.exception("Falha ao carregar dados financeiros (demais dados preservados)")
            return None
        return financeiro_from_rows(tables, dict(row[0] or {}))

    # ------------------------------------------------------------ backup lógico
    def export_run(self, conn: psycopg.Connection, run_id: int | None = None) -> dict[str, Any]:
        if run_id is None:
            active = self.active_run(conn)
            if active is None:
                raise SnapshotValidationError("Não há snapshot ativo para exportar.")
            run_id = active["id"]
        meta = conn.execute(
            """
            SELECT id, source_kind, data_kind, source_label, synced_at, stats, status
              FROM sync_runs WHERE id = %s
            """,
            (run_id,),
        ).fetchone()
        if not meta:
            raise SnapshotValidationError(f"Snapshot {run_id} não encontrado.")
        if meta[6] != "succeeded":
            raise SnapshotValidationError(f"Snapshot {run_id} não foi concluído com sucesso.")
        payload: dict[str, Any] = {
            "format": BACKUP_FORMAT,
            "version": BACKUP_VERSION,
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "run": {
                "id": int(meta[0]),
                "source_kind": meta[1],
                "data_kind": meta[2],
                "source_label": meta[3],
                "synced_at": meta[4].isoformat() if meta[4] else None,
                "stats": dict(meta[5] or {}),
            },
            "tables": {},
        }
        if meta[2] == "excel":
            row = conn.execute(
                "SELECT filename, sha256, content FROM excel_uploads WHERE sync_run_id = %s",
                (run_id,),
            ).fetchone()
            payload["excel"] = {
                "filename": row[0],
                "sha256": row[1],
                "content_b64": base64.b64encode(bytes(row[2])).decode("ascii"),
            }
            return payload
        for table, cols in _COLUMNS.items():
            order = "ordinal" if table == "producao_apropriada" else cols[0]
            rows = conn.execute(
                f"SELECT {', '.join(cols)} FROM {table} WHERE sync_run_id = %s ORDER BY {order}",
                (run_id,),
            ).fetchall()
            payload["tables"][table] = [
                [v.isoformat() if isinstance(v, date) else v for v in r] for r in rows
            ]
        payload["integrity"] = tables_integrity(payload["tables"])
        fin = self._load_financeiro(conn, run_id)
        if fin is not None:
            block: dict[str, Any] = {
                "tables": {
                    table: [[_iso(v) for v in r] for r in rows]
                    for table, rows in financeiro_rows(fin).items()
                },
                "fontes": fin.fontes,
            }
            block["integrity"] = financeiro_integrity(block)
            payload["financeiro"] = block
        return payload

    def restore_backup(self, conn: psycopg.Connection, payload: dict[str, Any]) -> int:
        """Grava o backup como novo snapshot e o ativa (transação única)."""
        if payload.get("format") != BACKUP_FORMAT or payload.get("version") != BACKUP_VERSION:
            raise SnapshotValidationError("Arquivo não é um backup GESTOR B+P compatível.")
        run = payload.get("run") or {}
        data_kind = run.get("data_kind")
        if data_kind not in {"sgt", "excel"}:
            raise SnapshotValidationError("Backup sem tipo de dados reconhecido.")
        label = f"Restauração do snapshot {run.get('id')} ({run.get('source_label') or data_kind})"
        with conn.transaction():
            row = conn.execute(
                """
                INSERT INTO sync_runs (source_kind, source_label, status, app_build, data_kind)
                VALUES ('restore', %s, 'running', %s, %s) RETURNING id
                """,
                (label, self.app_build, data_kind),
            ).fetchone()
        run_id = int(row[0])
        try:
            with conn.transaction():
                conn.execute("SELECT pg_advisory_xact_lock(%s)", (_SNAPSHOT_LOCK_KEY,))
                if data_kind == "excel":
                    excel = payload.get("excel") or {}
                    content = base64.b64decode(excel.get("content_b64") or "")
                    if hashlib.sha256(content).hexdigest() != excel.get("sha256"):
                        raise SnapshotValidationError("Planilha do backup corrompida (sha256 divergente).")
                    conn.execute(
                        """
                        INSERT INTO excel_uploads (sync_run_id, filename, sha256, size_bytes, content)
                        VALUES (%s, %s, %s, %s, %s)
                        """,
                        (run_id, excel.get("filename") or "backup.xlsx", excel["sha256"], len(content), content),
                    )
                    counts = {"excel_bytes": len(content)}
                else:
                    tables = payload.get("tables") or {}
                    verify_tables_integrity(tables, payload.get("integrity"))
                    rows = _rows_from_backup(tables)
                    validate_sgt_rows(rows)
                    fin = _financeiro_from_backup(payload["financeiro"]) if "financeiro" in payload else None
                    counts = self._write_rows(conn, run_id, rows)
                    if counts != rows.counts():
                        raise SnapshotValidationError("Contagem divergente na restauração.")
                    if fin is not None:
                        counts = {**counts, **self._write_financeiro(conn, run_id, fin)}
                self._activate(
                    conn,
                    run_id,
                    stats=dict(run.get("stats") or {}),
                    counts=counts,
                    synced_at=run.get("synced_at"),
                )
        except Exception as exc:
            self.fail_run(conn, run_id, f"Restauração falhou: {exc}")
            raise
        self._apply_retention(conn)
        return run_id


def tables_integrity(tables: dict[str, list[list[Any]]]) -> dict[str, Any]:
    """Contagem por tabela e SHA-256 do conteúdo canônico (JSON ordenado)."""
    canonical = json.dumps(tables, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return {
        "row_counts": {table: len(tables.get(table) or []) for table in _COLUMNS},
        "sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
    }


def verify_tables_integrity(tables: dict[str, list[list[Any]]], integrity: Any) -> None:
    missing = [t for t in _COLUMNS if not isinstance(tables.get(t), list)]
    if missing:
        raise SnapshotValidationError(f"Backup incompleto: tabela(s) ausente(s): {', '.join(missing)}.")
    if integrity is None:
        return  # backups anteriores à verificação de integridade
    if not isinstance(integrity, dict):
        raise SnapshotValidationError("Bloco de integridade do backup inválido.")
    expected = tables_integrity(tables)
    if integrity.get("row_counts") != expected["row_counts"]:
        raise SnapshotValidationError("Backup corrompido: contagem de linhas divergente.")
    if integrity.get("sha256") != expected["sha256"]:
        raise SnapshotValidationError("Backup corrompido: sha256 divergente.")


def _rows_from_backup(tables: dict[str, list[list[Any]]]) -> SnapshotRows:
    def typed(table: str, rows: list[list[Any]]) -> list[tuple]:
        cols = _COLUMNS[table]
        out = []
        for r in rows:
            if len(r) != len(cols):
                raise SnapshotValidationError(f"Linha inválida em {table}.")
            values = list(r)
            for i, col in enumerate(cols):
                if col.startswith("data_") or col == "apropriado_data_sp":
                    values[i] = _as_date(values[i])
            out.append(tuple(values))
        return out

    return SnapshotRows(
        **{attr: typed(table, tables.get(table) or []) for table, attr in _ROW_ATTR.items()}
    )


def _attendance_dict(r: tuple) -> dict[str, Any]:
    (
        atd_id, status, produto_id, produto_desc, porte, d_exec, d_emis, d_neg, d_acei,
        titulo, cliente_id, cpfcnpj, razaosocial, nome, cliente_key,
    ) = r
    cliente: dict[str, Any] = {}
    if cliente_key is not None:
        cliente = {"id": cliente_id, "cpfcnpj": cpfcnpj, "razaosocial": razaosocial, "nome": nome}
    if porte:
        # Porte já resolvido na gravação (descrição do porte do cliente ou fallbacks).
        cliente = {**cliente, "portecliente": {"descricao": porte}}
    produtonacional: dict[str, Any] = {"id": produto_id, "descricao": produto_desc}
    return {
        "id": int(atd_id),
        "atendimentostatus": {"descricao": status},
        "produtoregional": {"produtonacional": produtonacional},
        "cliente": cliente,
        "dataexecucao": d_exec.isoformat() if d_exec else None,
        "dataemissao": d_emis.isoformat() if d_emis else None,
        "datanegociacao": d_neg.isoformat() if d_neg else None,
        "dataaceitacao": d_acei.isoformat() if d_acei else None,
        "titulo": titulo,
    }


def _producao_dict(r: tuple, colab_names: dict[int, str]) -> dict[str, Any]:
    sgt_id, atd_id, colab_id, raw_ts, horas = r
    row: dict[str, Any] = {
        "idatendimento": int(atd_id),
        "datadeapropriacao": raw_ts,
        "quantidadeapropriadas": horas,
    }
    if sgt_id is not None:
        row["id"] = int(sgt_id)
    if colab_id is not None:
        cid = int(colab_id)
        row["idcolaborador"] = cid
        row["idcolaborador2"] = {"id": cid, "nome": colab_names.get(cid, f"Colaborador {cid}")}
    return row


def encode_backup(payload: dict[str, Any]) -> bytes:
    return gzip.compress(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


MAX_BACKUP_DECOMPRESSED_BYTES = 128 * 1024 * 1024


def _gunzip_limited(data: bytes, limit: int) -> bytes:
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as fh:
        raw = fh.read(limit + 1)
    if len(raw) > limit:
        raise SnapshotValidationError("Backup excede o tamanho máximo descompactado.")
    return raw


def decode_backup(data: bytes, *, max_bytes: int = MAX_BACKUP_DECOMPRESSED_BYTES) -> dict[str, Any]:
    try:
        raw = _gunzip_limited(data, max_bytes) if data[:2] == b"\x1f\x8b" else data
        payload = json.loads(raw.decode("utf-8"))
    except (OSError, EOFError, ValueError, UnicodeDecodeError) as exc:
        raise SnapshotValidationError("Arquivo de backup ilegível.") from exc
    if not isinstance(payload, dict):
        raise SnapshotValidationError("Arquivo de backup ilegível.")
    return payload
