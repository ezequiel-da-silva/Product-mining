-- Contador de avistamentos no ON CONFLICT (url_destino) sem tabela filha.

ALTER TABLE ofertas
    ADD COLUMN IF NOT EXISTS vezes_visto INTEGER NOT NULL DEFAULT 1;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pipeline_writer') THEN
        GRANT UPDATE (vezes_visto) ON TABLE ofertas TO pipeline_writer;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'streamlit_readonly') THEN
        GRANT SELECT (vezes_visto) ON TABLE ofertas TO streamlit_readonly;
    END IF;
END $$;
