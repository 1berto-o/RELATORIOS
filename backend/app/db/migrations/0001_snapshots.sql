-- GESTOR B+P — esquema inicial de persistência (snapshots por execução de carga).
-- Cada sincronização/importação grava um snapshot completo sob um sync_run_id.
-- Somente um snapshot fica ativo; a troca é atômica e falhas não alteram o ativo.

CREATE TABLE sync_runs (
    id            BIGSERIAL PRIMARY KEY,
    source_kind   TEXT        NOT NULL CHECK (source_kind IN ('sgt', 'excel', 'restore')),
    source_label  TEXT,
    status        TEXT        NOT NULL CHECK (status IN ('running', 'succeeded', 'failed')),
    started_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at   TIMESTAMPTZ,
    synced_at     TIMESTAMPTZ,
    is_active     BOOLEAN     NOT NULL DEFAULT FALSE,
    activated_at  TIMESTAMPTZ,
    stats         JSONB       NOT NULL DEFAULT '{}'::jsonb,
    row_counts    JSONB       NOT NULL DEFAULT '{}'::jsonb,
    error         TEXT,
    app_build     TEXT,
    -- Origem lógica dos dados (sgt/excel) quando source_kind = 'restore'.
    data_kind     TEXT        NOT NULL DEFAULT 'sgt' CHECK (data_kind IN ('sgt', 'excel')),
    CONSTRAINT sync_runs_active_requires_success CHECK (NOT is_active OR status = 'succeeded')
);

CREATE UNIQUE INDEX sync_runs_single_active ON sync_runs (is_active) WHERE is_active;
CREATE INDEX sync_runs_status_started ON sync_runs (status, started_at DESC);

CREATE TABLE produtos (
    sync_run_id     BIGINT  NOT NULL REFERENCES sync_runs (id) ON DELETE CASCADE,
    produto_id      TEXT    NOT NULL,
    nome            TEXT    NOT NULL,
    isativo         BOOLEAN,
    isbasenacional  BOOLEAN,
    codigodn        TEXT,
    categoria       TEXT,
    PRIMARY KEY (sync_run_id, produto_id)
);

CREATE TABLE colaboradores (
    sync_run_id     BIGINT  NOT NULL REFERENCES sync_runs (id) ON DELETE CASCADE,
    colaborador_id  BIGINT  NOT NULL,
    nome            TEXT    NOT NULL,
    PRIMARY KEY (sync_run_id, colaborador_id)
);

CREATE TABLE clientes (
    sync_run_id   BIGINT  NOT NULL REFERENCES sync_runs (id) ON DELETE CASCADE,
    cliente_key   TEXT    NOT NULL,
    cliente_id    TEXT,
    cpfcnpj       TEXT,
    razaosocial   TEXT,
    nome          TEXT,
    PRIMARY KEY (sync_run_id, cliente_key)
);

-- Somente atendimentos elegíveis (Aceito/Em execução com produto nacional).
CREATE TABLE atendimentos (
    sync_run_id         BIGINT  NOT NULL REFERENCES sync_runs (id) ON DELETE CASCADE,
    atendimento_id      BIGINT  NOT NULL,
    status              TEXT    NOT NULL,
    produto_id          BIGINT,
    produto_descricao   TEXT,
    cliente_key         TEXT,
    porte               TEXT,
    data_execucao       DATE,
    data_emissao        DATE,
    data_negociacao     DATE,
    data_aceitacao      DATE,
    titulo              TEXT,
    PRIMARY KEY (sync_run_id, atendimento_id),
    FOREIGN KEY (sync_run_id, cliente_key) REFERENCES clientes (sync_run_id, cliente_key)
);

CREATE INDEX atendimentos_produto ON atendimentos (sync_run_id, produto_id);

-- Todos os lançamentos de produção apropriada com atendimento identificado (todos os status).
CREATE TABLE producao_apropriada (
    sync_run_id         BIGINT  NOT NULL REFERENCES sync_runs (id) ON DELETE CASCADE,
    ordinal             INTEGER NOT NULL,
    sgt_id              BIGINT,
    atendimento_id      BIGINT  NOT NULL,
    colaborador_id      BIGINT,
    apropriado_raw      TEXT,
    apropriado_data_sp  DATE,
    horas               DOUBLE PRECISION CHECK (horas IS NULL OR horas >= 0),
    PRIMARY KEY (sync_run_id, ordinal)
);

CREATE UNIQUE INDEX producao_sgt_id_unique
    ON producao_apropriada (sync_run_id, sgt_id) WHERE sgt_id IS NOT NULL;
CREATE INDEX producao_atendimento ON producao_apropriada (sync_run_id, atendimento_id);
CREATE INDEX producao_data ON producao_apropriada (sync_run_id, apropriado_data_sp);
CREATE INDEX producao_colaborador_data
    ON producao_apropriada (sync_run_id, colaborador_id, apropriado_data_sp);

-- Responsável estimado (colaborador do lançamento mais recente) de cada atendimento com lançamento.
CREATE TABLE responsaveis_estimados (
    sync_run_id     BIGINT  NOT NULL REFERENCES sync_runs (id) ON DELETE CASCADE,
    atendimento_id  BIGINT  NOT NULL,
    colaborador_id  BIGINT  NOT NULL,
    PRIMARY KEY (sync_run_id, atendimento_id)
);

-- Planilha original das cargas Excel (reprocessada na leitura).
CREATE TABLE excel_uploads (
    sync_run_id  BIGINT  PRIMARY KEY REFERENCES sync_runs (id) ON DELETE CASCADE,
    filename     TEXT    NOT NULL,
    sha256       TEXT    NOT NULL,
    size_bytes   INTEGER NOT NULL,
    content      BYTEA   NOT NULL
);
