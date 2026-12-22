-- COGS manual via integracao_evento (worker-lifecycle) respeitando streamlit_readonly.
-- Amplia CHECK de cogs_moeda (inclui BRL) e fornecedor_origem (inclui manual)
-- e concede UPDATE minimo das colunas de fornecedor/COGS para lifecycle_writer.
-- NUNCA concede escrita em ofertas para streamlit_readonly.

ALTER TABLE ofertas DROP CONSTRAINT IF EXISTS ofertas_cogs_moeda_check;
ALTER TABLE ofertas
    ADD CONSTRAINT ofertas_cogs_moeda_check
    CHECK (cogs_moeda IS NULL OR cogs_moeda IN ('USD', 'CNY', 'BRL'));

ALTER TABLE ofertas DROP CONSTRAINT IF EXISTS ofertas_fornecedor_origem_check;
ALTER TABLE ofertas
    ADD CONSTRAINT ofertas_fornecedor_origem_check
    CHECK (fornecedor_origem IS NULL OR fornecedor_origem IN ('1688', 'aliexpress', 'manual'));

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'lifecycle_writer') THEN
        GRANT UPDATE (
            cogs_estimado,
            cogs_moeda,
            cogs_usd,
            fornecedor_url,
            fornecedor_origem,
            fornecedor_status,
            fornecedor_consultado_em,
            fornecedor_revisado_em,
            margem_estimada_pct
        ) ON TABLE ofertas TO lifecycle_writer;
    END IF;
END $$;
