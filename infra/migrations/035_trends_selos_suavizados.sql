-- Amplia CHECK de trends_selo para suportar a régua suavizada de 4 faixas (+ sazonal).
-- Mantém GRANT mínimo por papel e nunca concede escrita em ofertas para streamlit_readonly.

ALTER TABLE ofertas DROP CONSTRAINT IF EXISTS ofertas_trends_selo_check;
ALTER TABLE ofertas
    ADD CONSTRAINT ofertas_trends_selo_check
    CHECK (trends_selo IS NULL OR trends_selo IN ('ruido', 'emergente', 'em_alta', 'estavel', 'sazonal'));

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pipeline_writer') THEN
        GRANT UPDATE (
            trends_indice_12m,
            trends_variacao_30d,
            trends_selo
        ) ON TABLE ofertas TO pipeline_writer;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'streamlit_readonly') THEN
        GRANT SELECT (
            trends_indice_12m,
            trends_variacao_30d,
            trends_selo
        ) ON TABLE ofertas TO streamlit_readonly;
    END IF;
END $$;
