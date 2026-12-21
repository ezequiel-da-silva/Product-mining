-- Tabelas do conector Mercado Livre (MLB), desligado por padrao via ATIVAR_MERCADO_LIVRE=false.
-- ml_oauth_estado guarda tokens OAuth2 e NUNCA recebe GRANT para streamlit_readonly.

CREATE TABLE IF NOT EXISTS ml_oauth_estado (
    id SMALLINT PRIMARY KEY DEFAULT 1,
    access_token TEXT NULL,
    refresh_token TEXT NULL,
    expira_em TIMESTAMPTZ NULL,
    atualizado_em TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    status_integracao VARCHAR(32) NOT NULL DEFAULT 'reautorizacao_necessaria',
    CONSTRAINT ml_oauth_estado_singleton CHECK (id = 1),
    CONSTRAINT ml_oauth_estado_status_check
        CHECK (status_integracao IN ('ok', 'reautorizacao_necessaria'))
);

CREATE TABLE IF NOT EXISTS ml_tendencias (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    site_id VARCHAR(8) NOT NULL DEFAULT 'MLB',
    categoria_id VARCHAR(32) NOT NULL,
    termo_normalizado TEXT NOT NULL,
    termo_original TEXT NOT NULL,
    origem VARCHAR(16) NOT NULL,
    item_id_ml VARCHAR(32) NULL,
    posicao INTEGER NULL,
    coletado_dia DATE NOT NULL DEFAULT CURRENT_DATE,
    coletado_em TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT ml_tendencias_origem_check CHECK (origem IN ('trend', 'highlight')),
    CONSTRAINT ml_tendencias_dia_uidx
        UNIQUE (site_id, categoria_id, origem, termo_normalizado, coletado_dia)
);

CREATE INDEX IF NOT EXISTS idx_ml_tendencias_termo_normalizado
    ON ml_tendencias (termo_normalizado, coletado_dia DESC);

REVOKE ALL ON TABLE ml_oauth_estado FROM PUBLIC;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'streamlit_readonly') THEN
        REVOKE ALL ON TABLE ml_oauth_estado FROM streamlit_readonly;
        GRANT SELECT ON TABLE ml_tendencias TO streamlit_readonly;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pipeline_writer') THEN
        GRANT SELECT, INSERT, UPDATE ON TABLE ml_oauth_estado TO pipeline_writer;
        GRANT SELECT, INSERT, UPDATE ON TABLE ml_tendencias TO pipeline_writer;
        IF to_regclass('public.ml_tendencias_id_seq') IS NOT NULL THEN
            GRANT USAGE, SELECT ON SEQUENCE ml_tendencias_id_seq TO pipeline_writer;
        END IF;
    END IF;
END $$;
