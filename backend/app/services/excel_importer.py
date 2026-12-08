from __future__ import annotations

import shutil
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.entities import (
    Atendimento,
    AtendimentoConsultor,
    AtendimentoSnapshot,
    Consultor,
    DataQualityIssue,
    Empresa,
    ImportBatch,
    ImportDiff,
    IndicadorRegistro,
    InputRegistro,
    Produto,
    RawSheetRow,
    StatusCatalog,
    Unidade,
)
from app.services.parsing import (
    normalize_name,
    only_digits,
    row_to_dict,
    sha256_file,
    sha256_text,
    split_consultores,
    to_date,
    to_float,
    to_str,
)
from app.services.status_rules import STATUS_GROUP, is_active

EXPECTED_SHEETS = {
    "Atendimentos",
    "Clientes",
    "Indicadores",
    "Inputs",
    "Consultores",
    "SmartFactory",
    "Produtos",
    "Dicionario",
}

REQUIRED_ATENDIMENTO_COLS = {
    "ID",
    "STATUS",
    "DATA DE EMISSÃO",
    "PRODUTO NACIONAL",
    "CONSULTORES",
    "RECEITA PREVISTA",
    "PRODUÇÃO PREVISTA",
    "RECEITA APROPRIADA",
    "PRODUÇÃO APROPRIADA",
}

# Columns intentionally ignored from Clientes (PII / unnecessary)
CLIENTES_ANALYTICAL_FORBIDDEN = {
    "CPF DO(S) CONTATO(S)",
    "TELEFONE DO(S) CONTATO(S)",
    "EMAIL DO(S) CONTATO(S)",
    "LOGRADOURO",
    "NUMERO",
    "CEP",
    "NOME DO(S) CONTATO(S)",
    "CARGO DO(S) CONTATO(S)",
}


@dataclass
class PreviewIssue:
    severity: str
    code: str
    message: str
    entity_key: str | None = None
    field_name: str | None = None
    recommendation: str | None = None


@dataclass
class ImportPreview:
    temp_path: str
    original_filename: str
    file_hash: str
    identical_hash_seen_before: bool
    sheets_found: list[str]
    missing_sheets: list[str]
    rows_found: int
    rows_valid: int
    rows_invalid: int
    issues: list[PreviewIssue] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)


class ExcelImportService:
    def __init__(self, db: Session):
        self.db = db
        self.settings = get_settings()

    def preview(self, upload_path: Path, original_filename: str) -> ImportPreview:
        file_hash = sha256_file(upload_path)
        seen = self.db.scalar(
            select(ImportBatch).where(
                ImportBatch.file_hash_sha256 == file_hash,
                ImportBatch.status == "committed",
            )
        )
        xls = pd.ExcelFile(upload_path, engine="openpyxl")
        sheets_found = list(xls.sheet_names)
        missing = sorted(EXPECTED_SHEETS - set(sheets_found))
        issues: list[PreviewIssue] = []

        if missing:
            issues.append(
                PreviewIssue(
                    "warning",
                    "missing_sheets",
                    f"Abas ausentes: {', '.join(missing)}",
                    recommendation="A importação pode continuar se Atendimentos estiver presente.",
                )
            )
        if "Atendimentos" not in sheets_found:
            issues.append(
                PreviewIssue(
                    "error",
                    "missing_atendimentos",
                    "Aba Atendimentos é obrigatória.",
                    recommendation="Exporte novamente a planilha do SGT incluindo Atendimentos.",
                )
            )
            return ImportPreview(
                temp_path=str(upload_path),
                original_filename=original_filename,
                file_hash=file_hash,
                identical_hash_seen_before=bool(seen),
                sheets_found=sheets_found,
                missing_sheets=missing,
                rows_found=0,
                rows_valid=0,
                rows_invalid=0,
                issues=issues,
                summary={"can_commit": False},
            )

        atd = pd.read_excel(xls, sheet_name="Atendimentos", dtype=object)
        atd.columns = [str(c).strip() for c in atd.columns]
        missing_cols = sorted(REQUIRED_ATENDIMENTO_COLS - set(atd.columns))
        if missing_cols:
            issues.append(
                PreviewIssue(
                    "error",
                    "missing_columns",
                    f"Colunas obrigatórias ausentes em Atendimentos: {', '.join(missing_cols)}",
                )
            )

        # drop empty rows
        mask = ~atd.apply(lambda r: all(pd.isna(v) or str(v).strip() == "" for v in r), axis=1)
        atd = atd.loc[mask].copy()
        rows_found = len(atd)

        ids = atd["ID"].map(to_str) if "ID" in atd.columns else pd.Series([None] * len(atd))
        null_ids = int(ids.isna().sum())
        dup_ids = int(ids.dropna().duplicated().sum())
        if null_ids:
            issues.append(
                PreviewIssue("error", "null_ids", f"{null_ids} atendimentos sem ID.")
            )
        if dup_ids:
            issues.append(
                PreviewIssue(
                    "error",
                    "duplicate_ids",
                    f"{dup_ids} IDs de atendimento duplicados na planilha.",
                )
            )

        known_consultores: set[str] = set()
        if "Consultores" in sheets_found:
            cons = pd.read_excel(xls, sheet_name="Consultores", dtype=object)
            if "NOME" in cons.columns:
                known_consultores = {
                    normalize_name(to_str(v)) for v in cons["NOME"] if to_str(v)
                }

        unrecognized = set()
        multi = 0
        inverted_neg_ace = 0
        future_real = 0
        today = date.today()

        for _, row in atd.iterrows():
            names = split_consultores(row.get("CONSULTORES"))
            if len(names) > 1:
                multi += 1
            for n in names:
                nn = normalize_name(n)
                if known_consultores and nn not in known_consultores:
                    unrecognized.add(n)
            d_neg = to_date(row.get("DATA DE NEGOCIAÇÃO"))
            d_ace = to_date(row.get("DATA DE ACEITAÇÃO"))
            if d_neg and d_ace and d_ace < d_neg:
                inverted_neg_ace += 1
            for col in [
                "DATA DE EMISSÃO",
                "DATA DE ACEITAÇÃO",
                "DATA DE EXECUÇÃO",
                "DATA DE CONCLUSÃO",
                "DATA DE ENCERRAMENTO TÉCNICO",
                "DATA DE CANCELAMENTO",
            ]:
                d = to_date(row.get(col))
                if d and d > today:
                    future_real += 1
                    break

        if unrecognized:
            issues.append(
                PreviewIssue(
                    "warning",
                    "unrecognized_consultores",
                    f"{len(unrecognized)} consultor(es) em Atendimentos não encontrados na aba Consultores.",
                    recommendation="Serão criados automaticamente com origem excel.",
                )
            )
        if multi:
            issues.append(
                PreviewIssue(
                    "info",
                    "multi_consultores",
                    f"{multi} atendimentos com múltiplos consultores (separador ';').",
                )
            )
        if inverted_neg_ace:
            issues.append(
                PreviewIssue(
                    "warning",
                    "inverted_negociacao_aceitacao",
                    f"{inverted_neg_ace} registros com aceitação anterior à negociação. "
                    "Esse par não é usado como KPI de eficiência.",
                    recommendation="Manter alerta de qualidade; não corrigir automaticamente.",
                )
            )
        if future_real:
            issues.append(
                PreviewIssue(
                    "warning",
                    "future_real_dates",
                    f"{future_real} atendimentos com data real futura indevida.",
                )
            )

        rows_invalid = null_ids + (1 if dup_ids else 0)
        rows_valid = max(rows_found - null_ids, 0)
        can_commit = not any(i.severity == "error" for i in issues)

        summary = {
            "can_commit": can_commit,
            "atendimentos": rows_found,
            "unique_ids": int(ids.dropna().nunique()),
            "multi_consultores": multi,
            "unrecognized_consultores": len(unrecognized),
            "inverted_negociacao_aceitacao": inverted_neg_ace,
            "status_distribution": atd["STATUS"].astype(str).value_counts().to_dict()
            if "STATUS" in atd.columns
            else {},
            "pii_policy": "Aba Clientes não é persistida na camada analítica (PII).",
        }
        return ImportPreview(
            temp_path=str(upload_path),
            original_filename=original_filename,
            file_hash=file_hash,
            identical_hash_seen_before=bool(seen),
            sheets_found=sheets_found,
            missing_sheets=missing,
            rows_found=rows_found,
            rows_valid=rows_valid,
            rows_invalid=rows_invalid,
            issues=issues,
            summary=summary,
        )

    def commit(self, preview: ImportPreview, force_duplicate_hash: bool = False) -> ImportBatch:
        if not preview.summary.get("can_commit"):
            raise ValueError("Pré-visualização contém erros bloqueantes; importação não confirmada.")
        if preview.identical_hash_seen_before and not force_duplicate_hash:
            raise ValueError(
                "Arquivo com mesmo hash já foi importado. "
                "Confirme force_duplicate_hash=true para reimportar deliberadamente."
            )

        dest_dir = self.settings.upload_dir / "committed"
        dest_dir.mkdir(parents=True, exist_ok=True)
        batch_uuid = str(uuid.uuid4())
        dest = dest_dir / f"{batch_uuid}_{Path(preview.original_filename).name}"
        shutil.copy2(preview.temp_path, dest)

        batch = ImportBatch(
            uuid=batch_uuid,
            original_filename=preview.original_filename,
            stored_path=str(dest),
            file_hash_sha256=preview.file_hash,
            imported_at=datetime.utcnow(),
            source="excel",
            status="committed",
            validation_summary={
                **preview.summary,
                "issues": [i.__dict__ for i in preview.issues],
                "sheets_found": preview.sheets_found,
                "missing_sheets": preview.missing_sheets,
            },
            rows_found=preview.rows_found,
            rows_valid=preview.rows_valid,
            rows_invalid=preview.rows_invalid,
            identical_hash_seen_before=preview.identical_hash_seen_before,
            is_current=False,
        )
        self.db.add(batch)
        self.db.flush()

        previous_current = self.db.scalar(select(ImportBatch).where(ImportBatch.is_current.is_(True)))

        try:
            self._persist_all(batch, Path(preview.temp_path), preview)
            self._compute_diffs(batch, previous_current)
            if previous_current:
                previous_current.is_current = False
            batch.is_current = True
            self.db.commit()
            self.db.refresh(batch)
            return batch
        except Exception:
            self.db.rollback()
            if dest.exists():
                dest.unlink(missing_ok=True)
            raise

    def _persist_all(self, batch: ImportBatch, path: Path, preview: ImportPreview) -> None:
        xls = pd.ExcelFile(path, engine="openpyxl")
        self._seed_status_catalog()

        # Produtos
        if "Produtos" in xls.sheet_names:
            prod = pd.read_excel(xls, "Produtos", dtype=object)
            for _, row in prod.iterrows():
                nome = to_str(row.get("NOME"))
                if not nome:
                    continue
                self.db.add(
                    RawSheetRow(
                        import_batch_id=batch.id,
                        sheet_name="Produtos",
                        row_number=int(_.item()) + 2 if hasattr(_, "item") else int(_) + 2,
                        payload=row_to_dict(row),
                    )
                )
                existing = self.db.scalar(select(Produto).where(Produto.nome == nome))
                if existing:
                    existing.cr = to_str(row.get("CR"))
                    existing.categoria = to_str(row.get("PRODUTO CATEGORIA"))
                    existing.codigo_dn = to_str(row.get("CÓDIGO DN"))
                else:
                    self.db.add(
                        Produto(
                            nome=nome,
                            cr=to_str(row.get("CR")),
                            categoria=to_str(row.get("PRODUTO CATEGORIA")),
                            codigo_dn=to_str(row.get("CÓDIGO DN")),
                        )
                    )

        # Consultores sheet
        known_norm: set[str] = set()
        if "Consultores" in xls.sheet_names:
            cons = pd.read_excel(xls, "Consultores", dtype=object)
            for idx, row in cons.iterrows():
                nome = to_str(row.get("NOME"))
                if not nome:
                    continue
                # Do NOT store CPF/EMAIL
                payload = row_to_dict(row)
                for forbidden in ("CPF", "EMAIL"):
                    payload.pop(forbidden, None)
                self.db.add(
                    RawSheetRow(
                        import_batch_id=batch.id,
                        sheet_name="Consultores",
                        row_number=int(idx) + 2,
                        payload=payload,
                    )
                )
                nn = normalize_name(nome)
                known_norm.add(nn)
                existing = self.db.scalar(select(Consultor).where(Consultor.nome_normalizado == nn))
                if existing:
                    existing.nome = nome
                    existing.status = to_str(row.get("STATUS"))
                    existing.regional = to_str(row.get("REGIONAL"))
                    existing.unidade = to_str(row.get("UNIDADE"))
                else:
                    self.db.add(
                        Consultor(
                            nome=nome,
                            nome_normalizado=nn,
                            status=to_str(row.get("STATUS")),
                            regional=to_str(row.get("REGIONAL")),
                            unidade=to_str(row.get("UNIDADE")),
                            source="excel",
                        )
                    )

        # Indicadores / Inputs coverage sets
        ind_ids: set[str] = set()
        inp_ids: set[str] = set()
        if "Indicadores" in xls.sheet_names:
            ind = pd.read_excel(xls, "Indicadores", dtype=object)
            for idx, row in ind.iterrows():
                eid = to_str(row.get("ID ATENDIMENTO"))
                if not eid:
                    continue
                ind_ids.add(eid)
                payload = row_to_dict(row)
                self.db.add(
                    RawSheetRow(
                        import_batch_id=batch.id,
                        sheet_name="Indicadores",
                        row_number=int(idx) + 2,
                        payload=payload,
                    )
                )
                self.db.add(
                    IndicadorRegistro(
                        import_batch_id=batch.id,
                        atendimento_external_id=eid,
                        payload=payload,
                    )
                )
        if "Inputs" in xls.sheet_names:
            inp = pd.read_excel(xls, "Inputs", dtype=object)
            for idx, row in inp.iterrows():
                eid = to_str(row.get("ID ATENDIMENTO"))
                if not eid:
                    continue
                inp_ids.add(eid)
                payload = row_to_dict(row)
                self.db.add(
                    RawSheetRow(
                        import_batch_id=batch.id,
                        sheet_name="Inputs",
                        row_number=int(idx) + 2,
                        payload=payload,
                    )
                )
                self.db.add(
                    InputRegistro(
                        import_batch_id=batch.id,
                        atendimento_external_id=eid,
                        payload=payload,
                    )
                )

        clientes_by_atd: dict[str, dict[str, Any]] = {}
        # Clientes: enrich empresas (sem PII de contatos/endereço)
        if "Clientes" in xls.sheet_names:
            cli = pd.read_excel(xls, "Clientes", dtype=object)
            for idx, row in cli.iterrows():
                payload = row_to_dict(row)
                for forbidden in CLIENTES_ANALYTICAL_FORBIDDEN:
                    payload.pop(forbidden, None)
                for k in list(payload.keys()):
                    lk = k.lower()
                    if any(x in lk for x in ("cpf", "email", "telefone", "logradouro", "cep", "contato", "numero")):
                        payload.pop(k, None)
                atd_id = to_str(row.get("ID ATENDIMENTO"))
                doc = only_digits(row.get("CNPJ"))
                safe_payload = {
                    "ID ATENDIMENTO": atd_id,
                    "CNPJ": doc,
                    "RAZAO_SOCIAL": to_str(row.get("RAZÃO SOCIAL")),
                    "NOME_FANTASIA": to_str(row.get("NOME FANTASIA")),
                    "SETOR": to_str(row.get("SETOR")),
                    "MUNICIPIO": to_str(row.get("MUNICIPIO")),
                    "UF": to_str(row.get("UF")),
                    "PORTE_RECEITA": to_str(row.get("PORTE RECEITA")),
                    "PORTE_CONTRATACAO": to_str(row.get("PORTE CONTRATAÇÃO")),
                }
                self.db.add(
                    RawSheetRow(
                        import_batch_id=batch.id,
                        sheet_name="Clientes",
                        row_number=int(idx) + 2,
                        payload=safe_payload,
                    )
                )
                if atd_id:
                    clientes_by_atd[atd_id] = safe_payload
                if doc:
                    self._upsert_empresa(
                        documento=doc,
                        nome=to_str(row.get("RAZÃO SOCIAL")) or to_str(row.get("NOME FANTASIA")) or f"Empresa {doc[-4:]}",
                        nome_fantasia=to_str(row.get("NOME FANTASIA")),
                        porte_receita=to_str(row.get("PORTE RECEITA")),
                        porte_contratacao=to_str(row.get("PORTE CONTRATAÇÃO")),
                        setor=to_str(row.get("SETOR")),
                        municipio=to_str(row.get("MUNICIPIO")),
                        uf=to_str(row.get("UF")),
                    )

        atd = pd.read_excel(xls, "Atendimentos", dtype=object)
        atd.columns = [str(c).strip() for c in atd.columns]
        mask = ~atd.apply(lambda r: all(pd.isna(v) or str(v).strip() == "" for v in r), axis=1)
        atd = atd.loc[mask].copy()

        seen_ids: set[str] = set()
        today = date.today()
        quality_rows: list[DataQualityIssue] = []

        for idx, row in atd.iterrows():
            payload = row_to_dict(row)
            # Keep operational company identifiers; strip nothing else sensitive here
            # (contacts live only in Clientes and are already sanitized there)
            self.db.add(
                RawSheetRow(
                    import_batch_id=batch.id,
                    sheet_name="Atendimentos",
                    row_number=int(idx) + 2,
                    payload={
                        k: v
                        for k, v in payload.items()
                        if not any(x in str(k).lower() for x in ("cpf", "email", "telefone", "contato"))
                    },
                )
            )
            external_id = to_str(row.get("ID"))
            if not external_id:
                quality_rows.append(
                    DataQualityIssue(
                        import_batch_id=batch.id,
                        severity="error",
                        code="null_id",
                        entity_type="atendimento",
                        message="Atendimento sem ID — ignorado.",
                        recommendation="Corrigir exportação.",
                    )
                )
                continue
            if external_id in seen_ids:
                quality_rows.append(
                    DataQualityIssue(
                        import_batch_id=batch.id,
                        severity="error",
                        code="duplicate_id",
                        entity_type="atendimento",
                        entity_key=external_id,
                        message="ID duplicado na planilha.",
                    )
                )
                continue
            seen_ids.add(external_id)

            status = to_str(row.get("STATUS")) or "Desconhecido"
            produto = to_str(row.get("PRODUTO NACIONAL"))
            regional = to_str(row.get("REGIONAL"))
            unidade = to_str(row.get("UNIDADE"))
            codigo_oba = to_str(row.get("CÓDIGO OBA"))
            if regional and unidade:
                exists_u = self.db.scalar(
                    select(Unidade).where(Unidade.regional == regional, Unidade.unidade == unidade)
                )
                if not exists_u:
                    self.db.add(Unidade(regional=regional, unidade=unidade, codigo_oba=codigo_oba))

            d_emissao = to_date(row.get("DATA DE EMISSÃO"))
            d_neg = to_date(row.get("DATA DE NEGOCIAÇÃO"))
            d_ace = to_date(row.get("DATA DE ACEITAÇÃO"))
            d_exe = to_date(row.get("DATA DE EXECUÇÃO"))
            d_enc = to_date(row.get("DATA DE ENCERRAMENTO TÉCNICO"))
            d_conc = to_date(row.get("DATA DE CONCLUSÃO"))
            d_canc = to_date(row.get("DATA DE CANCELAMENTO"))
            d_ini_p = to_date(row.get("DATA DE INÍCIO PREVISTA"))
            d_conc_p = to_date(row.get("DATA DE CONCLUSÃO PREVISTA"))

            if d_neg and d_ace and d_ace < d_neg:
                quality_rows.append(
                    DataQualityIssue(
                        import_batch_id=batch.id,
                        severity="warning",
                        code="inverted_negociacao_aceitacao",
                        entity_type="atendimento",
                        entity_key=external_id,
                        field_name="DATA DE ACEITAÇÃO",
                        message="Aceitação anterior à negociação.",
                        recommendation="Não usar este par como KPI de eficiência.",
                    )
                )
            for fname, dval in [
                ("DATA DE EMISSÃO", d_emissao),
                ("DATA DE ACEITAÇÃO", d_ace),
                ("DATA DE EXECUÇÃO", d_exe),
                ("DATA DE CONCLUSÃO", d_conc),
                ("DATA DE ENCERRAMENTO TÉCNICO", d_enc),
                ("DATA DE CANCELAMENTO", d_canc),
            ]:
                if dval and dval > today:
                    quality_rows.append(
                        DataQualityIssue(
                            import_batch_id=batch.id,
                            severity="warning",
                            code="future_real_date",
                            entity_type="atendimento",
                            entity_key=external_id,
                            field_name=fname,
                            message=f"Data real futura: {dval.isoformat()}",
                        )
                    )

            # Negative lead-time pairs used in KPIs
            for a, b, code in [
                (d_ace, d_exe, "inverted_aceitacao_execucao"),
                (d_exe, d_enc, "inverted_execucao_encerramento"),
                (d_ace, d_conc, "inverted_aceitacao_conclusao"),
                (d_enc, d_conc, "inverted_encerramento_conclusao"),
            ]:
                if a and b and b < a:
                    quality_rows.append(
                        DataQualityIssue(
                            import_batch_id=batch.id,
                            severity="warning",
                            code=code,
                            entity_type="atendimento",
                            entity_key=external_id,
                            message="Intervalo de prazo com diferença negativa.",
                            recommendation="Excluir do cálculo do intervalo e manter alerta.",
                        )
                    )

            consultores = split_consultores(row.get("CONSULTORES"))
            if len(consultores) > 1:
                quality_rows.append(
                    DataQualityIssue(
                        import_batch_id=batch.id,
                        severity="info",
                        code="multi_consultores",
                        entity_type="atendimento",
                        entity_key=external_id,
                        message=f"Múltiplos consultores ({len(consultores)}).",
                    )
                )
            for nome in consultores:
                nn = normalize_name(nome)
                if known_norm and nn not in known_norm:
                    quality_rows.append(
                        DataQualityIssue(
                            import_batch_id=batch.id,
                            severity="warning",
                            code="unrecognized_consultor",
                            entity_type="consultor",
                            entity_key=nome,
                            message="Consultor não listado na aba Consultores.",
                            recommendation="Criado automaticamente; validar cadastro.",
                        )
                    )

            # Resolve empresa
            doc = only_digits(row.get("CNPJ"))
            cli_meta = clientes_by_atd.get(external_id or "", {})
            if not doc:
                doc = cli_meta.get("CNPJ")
            nome_emp = (
                to_str(row.get("RAZÃO SOCIAL"))
                or to_str(row.get("CLIENTE"))
                or cli_meta.get("RAZAO_SOCIAL")
                or cli_meta.get("NOME_FANTASIA")
            )
            empresa_id = None
            if doc:
                empresa = self._upsert_empresa(
                    documento=doc,
                    nome=nome_emp or f"Empresa {doc[-4:]}",
                    nome_fantasia=cli_meta.get("NOME_FANTASIA") or to_str(row.get("CLIENTE")),
                    porte_receita=to_str(row.get("PORTE RECEITA")) or cli_meta.get("PORTE_RECEITA"),
                    porte_contratacao=to_str(row.get("PORTE CONTRATAÇÃO")) or cli_meta.get("PORTE_CONTRATACAO"),
                    setor=to_str(row.get("SETOR")) or cli_meta.get("SETOR"),
                    municipio=cli_meta.get("MUNICIPIO"),
                    uf=cli_meta.get("UF"),
                )
                empresa_id = empresa.id

            entity = self.db.scalar(select(Atendimento).where(Atendimento.external_id == external_id))
            fields = dict(
                empresa_id=empresa_id,
                proposta=to_str(row.get("PROPOSTA")),
                status=status,
                produto_nome=produto,
                regional=regional,
                unidade=unidade,
                codigo_oba=codigo_oba,
                numero=to_str(row.get("NÚMERO")),
                numero_projeto_sgf=to_str(row.get("NÚMERO PROJETO SGF")),
                setor=to_str(row.get("SETOR")),
                codigo_setor=to_str(row.get("CÓDIGO SETOR")),
                porte_receita=to_str(row.get("PORTE RECEITA")),
                porte_contratacao=to_str(row.get("PORTE CONTRATAÇÃO")),
                comentario=to_str(row.get("COMENTÁRIO")),
                status_auditoria_dr=to_str(row.get("STATUS AUDITORIA DR")),
                status_auditoria_dn=to_str(row.get("STATUS AUDITORIA DN")),
                qtd_ajustes=to_float(row.get("QUANTIDADE DE AJUSTES NO ATENDIMENTO")),
                data_inicio_prevista=d_ini_p,
                data_conclusao_prevista=d_conc_p,
                data_emissao=d_emissao,
                data_negociacao=d_neg,
                data_aceitacao=d_ace,
                data_execucao=d_exe,
                data_encerramento_tecnico=d_enc,
                data_conclusao=d_conc,
                data_cancelamento=d_canc,
                receita_prevista=to_float(row.get("RECEITA PREVISTA")),
                producao_prevista=to_float(row.get("PRODUÇÃO PREVISTA")),
                receita_apropriada=to_float(row.get("RECEITA APROPRIADA")),
                producao_apropriada=to_float(row.get("PRODUÇÃO APROPRIADA")),
                consultores_raw="; ".join(consultores) if consultores else None,
                has_multiple_consultores=len(consultores) > 1,
                has_indicadores=external_id in ind_ids,
                has_inputs=external_id in inp_ids,
                last_import_batch_id=batch.id,
                last_seen_import_batch_id=batch.id,
                missing_in_current_import=False,
            )
            if entity:
                for k, v in fields.items():
                    setattr(entity, k, v)
            else:
                entity = Atendimento(
                    external_id=external_id,
                    first_seen_import_batch_id=batch.id,
                    **fields,
                )
                self.db.add(entity)
            self.db.flush()

            # associations for this import
            n = max(len(consultores), 1)
            share = 1.0 / n if consultores else 1.0
            for nome in consultores:
                nn = normalize_name(nome)
                cons = self.db.scalar(select(Consultor).where(Consultor.nome_normalizado == nn))
                if not cons:
                    cons = Consultor(nome=nome, nome_normalizado=nn, source="excel_inferred")
                    self.db.add(cons)
                    self.db.flush()
                self.db.add(
                    AtendimentoConsultor(
                        atendimento_id=entity.id,
                        consultor_id=cons.id,
                        import_batch_id=batch.id,
                        share=share,
                    )
                )

            snap_payload = {
                "status": status,
                "produto_nome": produto,
                "consultores_raw": fields["consultores_raw"],
                "data_emissao": d_emissao.isoformat() if d_emissao else None,
                "data_aceitacao": d_ace.isoformat() if d_ace else None,
                "data_execucao": d_exe.isoformat() if d_exe else None,
                "data_conclusao": d_conc.isoformat() if d_conc else None,
                "data_conclusao_prevista": d_conc_p.isoformat() if d_conc_p else None,
                "receita_prevista": fields["receita_prevista"],
                "receita_apropriada": fields["receita_apropriada"],
                "producao_prevista": fields["producao_prevista"],
                "producao_apropriada": fields["producao_apropriada"],
            }
            state_hash = sha256_text(str(sorted(snap_payload.items())))
            self.db.add(
                AtendimentoSnapshot(
                    import_batch_id=batch.id,
                    atendimento_external_id=external_id,
                    status=status,
                    produto_nome=produto,
                    consultores_raw=fields["consultores_raw"],
                    data_emissao=d_emissao,
                    data_aceitacao=d_ace,
                    data_execucao=d_exe,
                    data_conclusao=d_conc,
                    data_conclusao_prevista=d_conc_p,
                    receita_prevista=fields["receita_prevista"],
                    receita_apropriada=fields["receita_apropriada"],
                    producao_prevista=fields["producao_prevista"],
                    producao_apropriada=fields["producao_apropriada"],
                    state_hash=state_hash,
                    payload=snap_payload,
                )
            )

        # mark missing from previous current
        if seen_ids:
            all_existing = self.db.scalars(select(Atendimento)).all()
            for entity in all_existing:
                if entity.external_id not in seen_ids:
                    entity.missing_in_current_import = True
                else:
                    entity.missing_in_current_import = False

        # coverage quality
        quality_rows.append(
            DataQualityIssue(
                import_batch_id=batch.id,
                severity="info",
                code="indicadores_coverage",
                entity_type="import",
                message=f"Cobertura Indicadores: {len(ind_ids)}/{len(seen_ids)} atendimentos.",
            )
        )
        quality_rows.append(
            DataQualityIssue(
                import_batch_id=batch.id,
                severity="info",
                code="inputs_coverage",
                entity_type="import",
                message=f"Cobertura Inputs: {len(inp_ids)}/{len(seen_ids)} atendimentos.",
            )
        )
        for issue in preview.issues:
            quality_rows.append(
                DataQualityIssue(
                    import_batch_id=batch.id,
                    severity=issue.severity,
                    code=issue.code,
                    entity_type="import",
                    entity_key=issue.entity_key,
                    field_name=issue.field_name,
                    message=issue.message,
                    recommendation=issue.recommendation,
                )
            )
        self.db.add_all(quality_rows)

    def _compute_diffs(self, batch: ImportBatch, previous: ImportBatch | None) -> None:
        if not previous:
            for snap in self.db.scalars(
                select(AtendimentoSnapshot).where(AtendimentoSnapshot.import_batch_id == batch.id)
            ):
                self.db.add(
                    ImportDiff(
                        import_batch_id=batch.id,
                        previous_import_batch_id=None,
                        atendimento_external_id=snap.atendimento_external_id,
                        change_type="new",
                        note="Primeira importação / atendimento observado. Mudança entre importações.",
                    )
                )
            return

        prev_snaps = {
            s.atendimento_external_id: s
            for s in self.db.scalars(
                select(AtendimentoSnapshot).where(AtendimentoSnapshot.import_batch_id == previous.id)
            )
        }
        curr_snaps = {
            s.atendimento_external_id: s
            for s in self.db.scalars(
                select(AtendimentoSnapshot).where(AtendimentoSnapshot.import_batch_id == batch.id)
            )
        }

        for eid, curr in curr_snaps.items():
            prev = prev_snaps.get(eid)
            if not prev:
                self.db.add(
                    ImportDiff(
                        import_batch_id=batch.id,
                        previous_import_batch_id=previous.id,
                        atendimento_external_id=eid,
                        change_type="new",
                    )
                )
                continue
            if prev.status != curr.status:
                self.db.add(
                    ImportDiff(
                        import_batch_id=batch.id,
                        previous_import_batch_id=previous.id,
                        atendimento_external_id=eid,
                        change_type="status_changed",
                        field_name="status",
                        old_value=prev.status,
                        new_value=curr.status,
                    )
                )
            for field in [
                "data_emissao",
                "data_aceitacao",
                "data_execucao",
                "data_conclusao",
                "data_conclusao_prevista",
            ]:
                if getattr(prev, field) != getattr(curr, field):
                    self.db.add(
                        ImportDiff(
                            import_batch_id=batch.id,
                            previous_import_batch_id=previous.id,
                            atendimento_external_id=eid,
                            change_type="dates_changed",
                            field_name=field,
                            old_value=str(getattr(prev, field)),
                            new_value=str(getattr(curr, field)),
                        )
                    )
            for field in [
                "receita_prevista",
                "receita_apropriada",
                "producao_prevista",
                "producao_apropriada",
            ]:
                if getattr(prev, field) != getattr(curr, field):
                    self.db.add(
                        ImportDiff(
                            import_batch_id=batch.id,
                            previous_import_batch_id=previous.id,
                            atendimento_external_id=eid,
                            change_type="values_changed",
                            field_name=field,
                            old_value=str(getattr(prev, field)),
                            new_value=str(getattr(curr, field)),
                        )
                    )
            if (prev.consultores_raw or "") != (curr.consultores_raw or ""):
                self.db.add(
                    ImportDiff(
                        import_batch_id=batch.id,
                        previous_import_batch_id=previous.id,
                        atendimento_external_id=eid,
                        change_type="consultores_changed",
                        field_name="consultores_raw",
                        old_value=prev.consultores_raw,
                        new_value=curr.consultores_raw,
                    )
                )

        for eid in prev_snaps.keys() - curr_snaps.keys():
            self.db.add(
                ImportDiff(
                    import_batch_id=batch.id,
                    previous_import_batch_id=previous.id,
                    atendimento_external_id=eid,
                    change_type="missing_in_export",
                    note=(
                        "Ausente nesta exportação. Não interpretar automaticamente como "
                        "exclusão no SGT (pode ser filtro). Mudança entre importações."
                    ),
                )
            )

    def _upsert_empresa(
        self,
        *,
        documento: str,
        nome: str,
        nome_fantasia: str | None = None,
        porte_receita: str | None = None,
        porte_contratacao: str | None = None,
        setor: str | None = None,
        municipio: str | None = None,
        uf: str | None = None,
    ) -> Empresa:
        empresa = self.db.scalar(select(Empresa).where(Empresa.documento == documento))
        if empresa:
            if nome:
                empresa.nome = nome
            if nome_fantasia:
                empresa.nome_fantasia = nome_fantasia
            if porte_receita:
                empresa.porte_receita = porte_receita
            if porte_contratacao:
                empresa.porte_contratacao = porte_contratacao
            if setor:
                empresa.setor = setor
            if municipio:
                empresa.municipio = municipio
            if uf:
                empresa.uf = uf
            self.db.flush()
            return empresa
        empresa = Empresa(
            documento=documento,
            nome=nome,
            nome_fantasia=nome_fantasia,
            porte_receita=porte_receita,
            porte_contratacao=porte_contratacao,
            setor=setor,
            municipio=municipio,
            uf=uf,
            source="excel",
        )
        self.db.add(empresa)
        self.db.flush()
        return empresa

    def _seed_status_catalog(self) -> None:
        for nome, grupo in STATUS_GROUP.items():
            exists = self.db.scalar(select(StatusCatalog).where(StatusCatalog.nome == nome))
            if exists:
                continue
            self.db.add(
                StatusCatalog(
                    nome=nome,
                    grupo_gerencial=grupo,
                    is_active_portfolio=is_active(nome, self.settings.active_status_set),
                    is_negative_closure=grupo in {"cancelado", "arquivado"},
                )
            )
