-- GESTOR B+P — área Financeiro (aditiva; não altera as tabelas existentes).
-- Dados financeiros do SGT gravados no mesmo snapshot (sync_run_id) da sincronização.

-- Atendimentos dos CRs (todos os status) com os valores informados pelo SGT.
CREATE TABLE fin_atendimentos (
    sync_run_id      BIGINT  NOT NULL REFERENCES sync_runs (id) ON DELETE CASCADE,
    atendimento_id   BIGINT  NOT NULL,
    status           TEXT,
    produto_id       TEXT,
    produto_nome     TEXT,
    titulo           TEXT,
    empresa_key      TEXT,
    empresa_nome     TEXT,
    data_aceitacao   DATE,
    data_conclusao   DATE,
    vlr_financeiro   DOUBLE PRECISION,
    vlr_economico    DOUBLE PRECISION,
    receita_estimada DOUBLE PRECISION,
    valor_hora       BOOLEAN,
    PRIMARY KEY (sync_run_id, atendimento_id)
);

-- Registros de receita/faturamento (GET /integracao-receita-faturamento).
CREATE TABLE fin_receitas (
    sync_run_id         BIGINT  NOT NULL REFERENCES sync_runs (id) ON DELETE CASCADE,
    receita_id          BIGINT  NOT NULL,
    atendimento_id      BIGINT  NOT NULL,
    data                DATE,
    valor               DOUBLE PRECISION,
    condicao_pagamento  TEXT,
    origem              TEXT,
    PRIMARY KEY (sync_run_id, receita_id)
);

CREATE INDEX fin_receitas_atendimento ON fin_receitas (sync_run_id, atendimento_id);

-- Diagnóstico das fontes financeiras da execução (estado, contagens e campos observados).
CREATE TABLE fin_fontes (
    sync_run_id  BIGINT  PRIMARY KEY REFERENCES sync_runs (id) ON DELETE CASCADE,
    fontes       JSONB   NOT NULL DEFAULT '{}'::jsonb
);
