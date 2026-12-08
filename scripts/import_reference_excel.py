"""Importa a planilha de referência local para o banco (uso local)."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.db.session import SessionLocal, init_db
from app.services.excel_importer import ExcelImportService


def main() -> None:
    xlsx = ROOT / "relatorio_bmp_2026-12-08 (1).xlsx"
    if not xlsx.exists():
        raise SystemExit(f"Planilha não encontrada: {xlsx}")
    init_db()
    db = SessionLocal()
    try:
        service = ExcelImportService(db)
        preview = service.preview(xlsx, xlsx.name)
        print("can_commit=", preview.summary.get("can_commit"))
        print("rows=", preview.rows_found, "issues=", len(preview.issues))
        for issue in preview.issues:
            print(f" - [{issue.severity}] {issue.code}: {issue.message}")
        if not preview.summary.get("can_commit"):
            raise SystemExit("Pré-visualização bloqueada.")
        batch = service.commit(preview, force_duplicate_hash=True)
        print("imported batch", batch.id, batch.uuid, "hash", batch.file_hash_sha256[:12])
    finally:
        db.close()


if __name__ == "__main__":
    main()
