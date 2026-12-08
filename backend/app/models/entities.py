from __future__ import annotations

from datetime import date, datetime
from typing import Any, Optional

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.session import Base


class ImportBatch(Base):
    __tablename__ = "import_batches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(36), unique=True, index=True)
    original_filename: Mapped[str] = mapped_column(String(512))
    stored_path: Mapped[str] = mapped_column(String(1024))
    file_hash_sha256: Mapped[str] = mapped_column(String(64), index=True)
    imported_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)
    source: Mapped[str] = mapped_column(String(64), default="excel")
    status: Mapped[str] = mapped_column(String(32), default="validated")  # preview|committed|failed
    validation_summary: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    rows_found: Mapped[int] = mapped_column(Integer, default=0)
    rows_valid: Mapped[int] = mapped_column(Integer, default=0)
    rows_invalid: Mapped[int] = mapped_column(Integer, default=0)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    identical_hash_seen_before: Mapped[bool] = mapped_column(Boolean, default=False)
    is_current: Mapped[bool] = mapped_column(Boolean, default=False, index=True)

    raw_rows: Mapped[list[RawSheetRow]] = relationship(back_populates="import_batch")
    quality_issues: Mapped[list[DataQualityIssue]] = relationship(back_populates="import_batch")
    diffs_as_new: Mapped[list[ImportDiff]] = relationship(
        back_populates="import_batch",
        foreign_keys="ImportDiff.import_batch_id",
    )


class RawSheetRow(Base):
    __tablename__ = "raw_sheet_rows"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    import_batch_id: Mapped[int] = mapped_column(ForeignKey("import_batches.id"), index=True)
    sheet_name: Mapped[str] = mapped_column(String(128), index=True)
    row_number: Mapped[int] = mapped_column(Integer)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)

    import_batch: Mapped[ImportBatch] = relationship(back_populates="raw_rows")


class Produto(Base):
    __tablename__ = "produtos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    nome: Mapped[str] = mapped_column(String(512), unique=True, index=True)
    cr: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    categoria: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    codigo_dn: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)


class StatusCatalog(Base):
    __tablename__ = "status_catalog"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    nome: Mapped[str] = mapped_column(String(128), unique=True)
    grupo_gerencial: Mapped[str] = mapped_column(String(64))
    # prospeccao|contratado|execucao|concluido|cancelado|arquivado|outro
    is_active_portfolio: Mapped[bool] = mapped_column(Boolean, default=False)
    is_negative_closure: Mapped[bool] = mapped_column(Boolean, default=False)


class Unidade(Base):
    __tablename__ = "unidades"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    regional: Mapped[str] = mapped_column(String(256))
    unidade: Mapped[str] = mapped_column(String(256))
    codigo_oba: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    __table_args__ = (UniqueConstraint("regional", "unidade", name="uq_unidade_regional"),)


class Consultor(Base):
    __tablename__ = "consultores"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    nome: Mapped[str] = mapped_column(String(256))
    nome_normalizado: Mapped[str] = mapped_column(String(256), unique=True, index=True)
    status: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    regional: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    unidade: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    # Future API fields
    external_colaborador_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    source: Mapped[str] = mapped_column(String(32), default="excel")


class Empresa(Base):
    """Empresa atendida — identificação operacional sem PII de contatos."""

    __tablename__ = "empresas"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    documento: Mapped[str] = mapped_column(String(32), unique=True, index=True)  # CNPJ só dígitos
    nome: Mapped[str] = mapped_column(String(512), index=True)
    nome_fantasia: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    porte_receita: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    porte_contratacao: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    setor: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    municipio: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    uf: Mapped[Optional[str]] = mapped_column(String(8), nullable=True)
    source: Mapped[str] = mapped_column(String(32), default="excel")


class Atendimento(Base):
    __tablename__ = "atendimentos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    external_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    empresa_id: Mapped[Optional[int]] = mapped_column(ForeignKey("empresas.id"), nullable=True, index=True)
    proposta: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    status: Mapped[str] = mapped_column(String(128), index=True)
    produto_nome: Mapped[Optional[str]] = mapped_column(String(512), index=True)
    regional: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    unidade: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    codigo_oba: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    numero: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    numero_projeto_sgf: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    setor: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    codigo_setor: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    porte_receita: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    porte_contratacao: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    comentario: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status_auditoria_dr: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    status_auditoria_dn: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    qtd_ajustes: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    data_inicio_prevista: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    data_conclusao_prevista: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    data_emissao: Mapped[Optional[date]] = mapped_column(Date, nullable=True, index=True)
    data_negociacao: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    data_aceitacao: Mapped[Optional[date]] = mapped_column(Date, nullable=True, index=True)
    data_execucao: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    data_encerramento_tecnico: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    data_conclusao: Mapped[Optional[date]] = mapped_column(Date, nullable=True, index=True)
    data_cancelamento: Mapped[Optional[date]] = mapped_column(Date, nullable=True)

    receita_prevista: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    producao_prevista: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    receita_apropriada: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    producao_apropriada: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    consultores_raw: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    has_multiple_consultores: Mapped[bool] = mapped_column(Boolean, default=False)
    has_indicadores: Mapped[bool] = mapped_column(Boolean, default=False)
    has_inputs: Mapped[bool] = mapped_column(Boolean, default=False)

    last_import_batch_id: Mapped[Optional[int]] = mapped_column(ForeignKey("import_batches.id"), nullable=True)
    first_seen_import_batch_id: Mapped[Optional[int]] = mapped_column(ForeignKey("import_batches.id"), nullable=True)
    last_seen_import_batch_id: Mapped[Optional[int]] = mapped_column(ForeignKey("import_batches.id"), nullable=True)
    missing_in_current_import: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    consultores: Mapped[list[AtendimentoConsultor]] = relationship(back_populates="atendimento")
    empresa: Mapped[Optional[Empresa]] = relationship()


class AtendimentoConsultor(Base):
    __tablename__ = "atendimento_consultores"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    atendimento_id: Mapped[int] = mapped_column(ForeignKey("atendimentos.id"), index=True)
    consultor_id: Mapped[int] = mapped_column(ForeignKey("consultores.id"), index=True)
    import_batch_id: Mapped[int] = mapped_column(ForeignKey("import_batches.id"), index=True)
    share: Mapped[float] = mapped_column(Float, default=1.0)

    __table_args__ = (
        UniqueConstraint("atendimento_id", "consultor_id", "import_batch_id", name="uq_atd_cons_imp"),
    )

    atendimento: Mapped[Atendimento] = relationship(back_populates="consultores")
    consultor: Mapped[Consultor] = relationship()


class IndicadorRegistro(Base):
    __tablename__ = "indicadores_registros"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    import_batch_id: Mapped[int] = mapped_column(ForeignKey("import_batches.id"), index=True)
    atendimento_external_id: Mapped[str] = mapped_column(String(64), index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)


class InputRegistro(Base):
    __tablename__ = "inputs_registros"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    import_batch_id: Mapped[int] = mapped_column(ForeignKey("import_batches.id"), index=True)
    atendimento_external_id: Mapped[str] = mapped_column(String(64), index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)


class AtendimentoSnapshot(Base):
    __tablename__ = "atendimento_snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    import_batch_id: Mapped[int] = mapped_column(ForeignKey("import_batches.id"), index=True)
    atendimento_external_id: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    produto_nome: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    consultores_raw: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    data_emissao: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    data_aceitacao: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    data_execucao: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    data_conclusao: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    data_conclusao_prevista: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    receita_prevista: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    receita_apropriada: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    producao_prevista: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    producao_apropriada: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    state_hash: Mapped[str] = mapped_column(String(64), index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)

    __table_args__ = (
        UniqueConstraint("import_batch_id", "atendimento_external_id", name="uq_snap_imp_atd"),
    )


class ImportDiff(Base):
    __tablename__ = "import_diffs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    import_batch_id: Mapped[int] = mapped_column(ForeignKey("import_batches.id"), index=True)
    previous_import_batch_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("import_batches.id"), nullable=True
    )
    atendimento_external_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    change_type: Mapped[str] = mapped_column(String(64), index=True)
    # new|missing_in_export|status_changed|dates_changed|values_changed|consultores_changed|other
    field_name: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    old_value: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    new_value: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    note: Mapped[str] = mapped_column(
        Text,
        default="Mudança entre importações (não constitui histórico real de eventos do SGT).",
    )

    import_batch: Mapped[ImportBatch] = relationship(
        back_populates="diffs_as_new",
        foreign_keys=[import_batch_id],
    )


class DataQualityIssue(Base):
    __tablename__ = "data_quality_issues"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    import_batch_id: Mapped[int] = mapped_column(ForeignKey("import_batches.id"), index=True)
    severity: Mapped[str] = mapped_column(String(32), index=True)  # info|warning|error
    code: Mapped[str] = mapped_column(String(64), index=True)
    entity_type: Mapped[str] = mapped_column(String(64))
    entity_key: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    field_name: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    message: Mapped[str] = mapped_column(Text)
    recommendation: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    import_batch: Mapped[ImportBatch] = relationship(back_populates="quality_issues")


class MetricDefinition(Base):
    __tablename__ = "metric_definitions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(256))
    description: Mapped[str] = mapped_column(Text)
    formula: Mapped[str] = mapped_column(Text)
    unit: Mapped[str] = mapped_column(String(64))
    version: Mapped[str] = mapped_column(String(32), default="1.0.0")
    priority: Mapped[str] = mapped_column(String(8), default="P1")
    limitations: Mapped[str] = mapped_column(Text, default="")
    inclusion_rules: Mapped[str] = mapped_column(Text, default="")
    exclusion_rules: Mapped[str] = mapped_column(Text, default="")
