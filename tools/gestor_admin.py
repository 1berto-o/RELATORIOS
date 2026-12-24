#!/usr/bin/env python3
"""Ferramenta administrativa local do GESTOR B+P (somente biblioteca padrão).

O segredo administrativo é lido da variável de ambiente local GESTOR_ADMIN_TOKEN e
enviado apenas no cabeçalho X-Admin-Token, via HTTPS. Ele nunca é exibido, registrado
ou gravado em arquivo por esta ferramenta.

Variáveis de ambiente:
  GESTOR_ADMIN_TOKEN  segredo administrativo (obrigatório para operações administrativas)
  GESTOR_API_URL      base da API (padrão: https://gestor-bp-api.onrender.com/api)

Exemplos:
  python tools/gestor_admin.py status
  python tools/gestor_admin.py sync --wait
  python tools/gestor_admin.py sync --wait --skip-if-running   (rotina programada)
  python tools/gestor_admin.py import planilha.xlsx
  python tools/gestor_admin.py runs
  python tools/gestor_admin.py activate 12 --yes
  python tools/gestor_admin.py backup --out backups --keep 14
  python tools/gestor_admin.py verify backups/20261221-101500-gestor-bp-snapshot-12.json.gz
  python tools/gestor_admin.py restore backups/gestor-bp-snapshot-12.json.gz --yes
  python tools/gestor_admin.py clear --yes
  python tools/gestor_admin.py db
"""

from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_API = "https://gestor-bp-api.onrender.com/api"
TIMEOUT = 120
STATUS_POLL_MAX_FAILURES = 6
BACKUP_FORMAT = "gestor-bp-backup"
BACKUP_TABLES = (
    "produtos",
    "colaboradores",
    "clientes",
    "atendimentos",
    "producao_apropriada",
    "responsaveis_estimados",
)
BACKUP_FIN_TABLES = ("fin_atendimentos", "fin_receitas")


class AdminError(RuntimeError):
    pass


def _base_url() -> str:
    url = os.environ.get("GESTOR_API_URL", DEFAULT_API).rstrip("/")
    parsed = urllib.parse.urlparse(url)
    local = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    if parsed.scheme != "https" and not local:
        raise AdminError("GESTOR_API_URL deve usar HTTPS (o segredo não trafega sem criptografia).")
    return url


def _token() -> str:
    token = os.environ.get("GESTOR_ADMIN_TOKEN", "").strip()
    if not token:
        raise AdminError(
            "Defina a variável de ambiente local GESTOR_ADMIN_TOKEN (o valor não é exibido)."
        )
    return token


def _request(
    method: str,
    path: str,
    *,
    body: bytes | None = None,
    content_type: str | None = None,
    admin: bool = True,
    raw: bool = False,
):
    headers = {"Accept": "application/json", "User-Agent": "gestor-admin/1.0"}
    if admin:
        headers["X-Admin-Token"] = _token()
    if content_type:
        headers["Content-Type"] = content_type
    req = urllib.request.Request(_base_url() + path, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            data = resp.read()
            if raw:
                return data, {k.lower(): v for k, v in resp.headers.items()}
            return json.loads(data.decode("utf-8")) if data else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        try:
            detail = json.loads(detail).get("detail", detail)
        except (ValueError, AttributeError):
            pass
        raise AdminError(f"HTTP {exc.code}: {detail}") from None
    except urllib.error.URLError as exc:
        raise AdminError(f"Falha de conexão com a API: {exc.reason}") from None


def _wake() -> None:
    """Acorda o serviço gratuito do Render (uma chamada sob demanda, sem polling contínuo)."""
    last: Exception | None = None
    for _ in range(6):
        try:
            _request("GET", "/health", admin=False)
            return
        except AdminError as exc:
            last = exc
            time.sleep(10)
    raise AdminError(f"API não respondeu ao health check: {last}")


def _multipart(field: str, filename: str, content: bytes, mime: str) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'
        f"Content-Type: {mime}\r\n\r\n"
    ).encode("utf-8")
    tail = f"\r\n--{boundary}--\r\n".encode("utf-8")
    return head + content + tail, f"multipart/form-data; boundary={boundary}"


def verify_backup_bytes(data: bytes) -> dict:
    """Valida um backup localmente (sem rede): gzip, formato, tabelas e integridade."""
    try:
        raw = gzip.decompress(data) if data[:2] == b"\x1f\x8b" else data
        payload = json.loads(raw.decode("utf-8"))
    except (OSError, EOFError, ValueError, UnicodeDecodeError) as exc:
        raise AdminError(f"Backup ilegível ou corrompido ({exc.__class__.__name__}).") from None
    if not isinstance(payload, dict) or payload.get("format") != BACKUP_FORMAT:
        raise AdminError("Arquivo não é um backup GESTOR B+P.")
    run = payload.get("run") or {}
    summary = {
        "arquivo_sha256": hashlib.sha256(data).hexdigest(),
        "snapshot": run.get("id"),
        "tipo": run.get("data_kind"),
        "sincronizado_em": run.get("synced_at"),
        "exportado_em": payload.get("exported_at"),
    }
    if run.get("data_kind") == "excel":
        excel = payload.get("excel") or {}
        content = base64.b64decode(excel.get("content_b64") or "")
        if hashlib.sha256(content).hexdigest() != excel.get("sha256"):
            raise AdminError("Planilha do backup corrompida (sha256 divergente).")
        summary["planilha_bytes"] = len(content)
        summary["integridade"] = "verificada"
        return summary
    tables = payload.get("tables") or {}
    missing = [t for t in BACKUP_TABLES if not isinstance(tables.get(t), list)]
    if missing:
        raise AdminError(f"Backup incompleto: tabela(s) ausente(s): {', '.join(missing)}.")
    counts = {t: len(tables[t]) for t in BACKUP_TABLES}
    summary["linhas"] = counts
    integrity = payload.get("integrity")
    if integrity is None:
        summary["integridade"] = "ausente (backup de formato anterior)"
        return summary
    if not isinstance(integrity, dict):
        raise AdminError("Bloco de integridade do backup inválido.")
    canonical = json.dumps(tables, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    if integrity.get("row_counts") != counts:
        raise AdminError("Backup corrompido: contagem de linhas divergente.")
    if integrity.get("sha256") != hashlib.sha256(canonical.encode("utf-8")).hexdigest():
        raise AdminError("Backup corrompido: sha256 divergente.")
    if "financeiro" in payload:
        summary["financeiro_linhas"] = _verify_financeiro_block(payload["financeiro"])
    summary["integridade"] = "verificada"
    return summary


def _verify_financeiro_block(block: object) -> dict:
    """Bloco financeiro opcional: mesmas regras de integridade do servidor."""
    if not isinstance(block, dict) or not isinstance(block.get("tables"), dict):
        raise AdminError("Bloco financeiro do backup inválido.")
    tables = block["tables"]
    if any(not isinstance(tables.get(t), list) for t in BACKUP_FIN_TABLES):
        raise AdminError("Bloco financeiro do backup incompleto.")
    counts = {t: len(tables[t]) for t in BACKUP_FIN_TABLES}
    canonical = json.dumps(
        {"tables": tables, "fontes": block.get("fontes") or {}},
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    expected = {"row_counts": counts, "sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest()}
    if block.get("integrity") != expected:
        raise AdminError("Backup financeiro corrompido: integridade divergente.")
    return counts


def _print(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def _confirm(args, what: str) -> None:
    if not getattr(args, "yes", False):
        raise AdminError(f"Operação '{what}' exige confirmação explícita com --yes.")


# ---------------------------------------------------------------- comandos


def cmd_status(_args) -> None:
    _wake()
    st = _request("GET", "/status", admin=False)
    keys = (
        "loaded", "source_kind", "synced_at", "sync_running", "sync_progress",
        "sync_last_error", "sgt_configured", "admin_configured", "persistencia", "sync_run_id",
    )
    _print({k: st.get(k) for k in keys})


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _step_summary(lines: list[str]) -> None:
    """Resumo da execução no GitHub Actions (somente dados já públicos em /status)."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")


def _snapshot_label(st: dict) -> str:
    stats = st.get("stats") or {}
    parts = [f"snapshot {st.get('sync_run_id')}", f"sincronizado em {st.get('synced_at')}"]
    if stats.get("atendimentos_em_execucao") is not None:
        parts.append(f"{stats['atendimentos_em_execucao']} atendimentos")
    if stats.get("producao_lancamentos") is not None:
        parts.append(f"{stats['producao_lancamentos']} lançamentos")
    return " · ".join(parts)


def _run_sync(args) -> tuple[str, str]:
    """Dispara a sincronização oficial do backend e acompanha até o fim.

    Devolve (resultado, detalhe). Falhas levantam AdminError. O backend só substitui o
    snapshot ativo após a conclusão validada; em falha, os dados anteriores continuam ativos.
    """
    _wake()
    before = _request("GET", "/status", admin=False)
    try:
        resp = _request("POST", "/admin/sync/sgt")
    except AdminError as exc:
        if getattr(args, "skip_if_running", False) and str(exc).startswith("HTTP 409"):
            return "ignorada", f"Outra carga já está em andamento ({exc})."
        raise
    print(resp.get("message", "Sincronização iniciada."))
    if not args.wait:
        return "iniciada", "Execução em segundo plano no backend; acompanhe com 'status'."
    started = time.monotonic()
    last_progress = None
    failures = 0
    while time.monotonic() - started < args.timeout:
        time.sleep(5)
        try:
            st = _request("GET", "/status", admin=False)
        except AdminError as exc:
            failures += 1
            print(f"  … estado indisponível ({failures}/{STATUS_POLL_MAX_FAILURES}): {exc}")
            if failures >= STATUS_POLL_MAX_FAILURES:
                raise AdminError("A API deixou de responder durante a sincronização; consulte 'status'.") from None
            continue
        failures = 0
        if st.get("sync_progress") and st.get("sync_progress") != last_progress:
            last_progress = st["sync_progress"]
            print(f"  … {last_progress}")
        if not st.get("sync_running"):
            if st.get("sync_last_error"):
                raise AdminError(f"Sincronização falhou: {st['sync_last_error']} Dados anteriores preservados.")
            if not st.get("synced_at") or st.get("synced_at") == before.get("synced_at"):
                # Ex.: reinício do serviço durante a coleta (o estado em memória se perde).
                raise AdminError(
                    "A sincronização terminou sem publicar um novo snapshot. Dados anteriores preservados."
                )
            return "sucesso", _snapshot_label(st)
    raise AdminError("Tempo de espera esgotado; consulte 'status'.")


def cmd_sync(args) -> None:
    started_at = _utc_now()
    t0 = time.monotonic()
    print(f"Início: {started_at}")
    result, detail, error = "falha", "", None
    try:
        result, detail = _run_sync(args)
    except AdminError as exc:
        error = exc
        detail = str(exc)
    finished_at = _utc_now()
    duration = time.monotonic() - t0
    print(f"Término: {finished_at}")
    print(f"Duração: {duration:.0f} s")
    print(f"Resultado: {result} — {detail}")
    _step_summary(
        [
            "### Sincronização SGT",
            "",
            "| Início (UTC) | Término (UTC) | Duração | Resultado |",
            "|---|---|---|---|",
            f"| {started_at} | {finished_at} | {duration:.0f} s | {result} |",
            "",
            detail,
        ]
    )
    if error is not None:
        raise error


def cmd_import(args) -> None:
    path = Path(args.file)
    if path.suffix.lower() != ".xlsx":
        raise AdminError("Envie um arquivo .xlsx.")
    _wake()
    body, ctype = _multipart(
        "file", path.name, path.read_bytes(),
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    resp = _request("POST", "/admin/import", body=body, content_type=ctype)
    _print({k: resp.get(k) for k in ("message", "source_filename", "sync_run_id", "stats")})


def cmd_clear(args) -> None:
    _confirm(args, "clear")
    _wake()
    _print(_request("DELETE", "/admin/data"))


def cmd_runs(args) -> None:
    _wake()
    resp = _request("GET", f"/admin/runs?limit={int(args.limit)}")
    for run in resp.get("items", []):
        flag = "*" if run.get("is_active") else " "
        print(
            f"{flag} {run['id']:>5}  {run['status']:<9} {run['source_kind']:<7} "
            f"{run.get('finished_at') or run.get('started_at')}  {run.get('row_counts') or ''}"
            f"{'  erro: ' + run['error'] if run.get('error') else ''}"
        )


def cmd_activate(args) -> None:
    _confirm(args, "activate")
    _wake()
    _print(_request("POST", f"/admin/runs/{int(args.run_id)}/activate"))


def cmd_db(_args) -> None:
    _wake()
    resp = _request("GET", "/admin/db")
    uso = resp.get("uso", {})
    total = uso.get("database_bytes", 0)
    limit = uso.get("limite_neon_free_bytes") or 1
    print(f"Banco: {total / 1024**2:.1f} MiB de {limit / 1024**3:.1f} GiB ({100 * total / limit:.1f}%)")
    for name, size in sorted(uso.get("tables_bytes", {}).items(), key=lambda kv: -kv[1]):
        print(f"  {name:<26} {size / 1024**2:8.2f} MiB")


def cmd_backup(args) -> None:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    _wake()
    query = f"?run_id={int(args.run_id)}" if args.run_id else ""
    data, headers = _request("GET", f"/admin/backup{query}", raw=True)
    disposition = headers.get("content-disposition", "")
    name = "gestor-bp-snapshot.json.gz"
    if "filename=" in disposition:
        name = disposition.split("filename=", 1)[1].strip('"; ')
    summary = verify_backup_bytes(data)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = out / f"{stamp}-{Path(name).name}"
    target.write_bytes(data)
    print(f"Backup salvo e verificado: {target} ({len(data) / 1024:.1f} KiB)")
    print(f"  sha256 do arquivo: {summary['arquivo_sha256']}")
    if args.keep:
        files = sorted(out.glob("*-gestor-bp-snapshot-*.json.gz"))
        for old in files[: max(0, len(files) - int(args.keep))]:
            old.unlink()
            print(f"Removido (retenção): {old.name}")


def cmd_verify(args) -> None:
    _print(verify_backup_bytes(Path(args.file).read_bytes()))


def cmd_restore(args) -> None:
    _confirm(args, "restore")
    path = Path(args.file)
    verify_backup_bytes(path.read_bytes())
    _wake()
    body, ctype = _multipart("file", path.name, path.read_bytes(), "application/gzip")
    _print(_request("POST", "/admin/restore", body=body, content_type=ctype))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Administração do GESTOR B+P")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="estado público da API").set_defaults(fn=cmd_status)
    p = sub.add_parser("sync", help="inicia sincronização SGT")
    p.add_argument("--wait", action="store_true")
    p.add_argument("--timeout", type=int, default=1200)
    p.add_argument(
        "--skip-if-running",
        action="store_true",
        help="encerra sem erro se outra sincronização ou importação já estiver em andamento",
    )
    p.set_defaults(fn=cmd_sync)
    p = sub.add_parser("import", help="importa planilha .xlsx")
    p.add_argument("file")
    p.set_defaults(fn=cmd_import)
    p = sub.add_parser("clear", help="retira o snapshot ativo da consulta (reversível)")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(fn=cmd_clear)
    p = sub.add_parser("runs", help="lista execuções/snapshots")
    p.add_argument("--limit", type=int, default=20)
    p.set_defaults(fn=cmd_runs)
    p = sub.add_parser("activate", help="reativa um snapshot concluído")
    p.add_argument("run_id", type=int)
    p.add_argument("--yes", action="store_true")
    p.set_defaults(fn=cmd_activate)
    sub.add_parser("db", help="uso do banco versus limite gratuito").set_defaults(fn=cmd_db)
    p = sub.add_parser("backup", help="baixa backup lógico do snapshot ativo")
    p.add_argument("--out", default="backups")
    p.add_argument("--keep", type=int, default=0, help="mantém apenas os N mais recentes")
    p.add_argument("--run-id", type=int, default=None)
    p.set_defaults(fn=cmd_backup)
    p = sub.add_parser("verify", help="verifica a integridade de um backup local (sem rede)")
    p.add_argument("file")
    p.set_defaults(fn=cmd_verify)
    p = sub.add_parser("restore", help="restaura backup como novo snapshot ativo")
    p.add_argument("file")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(fn=cmd_restore)

    args = parser.parse_args(argv)
    try:
        args.fn(args)
    except AdminError as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
