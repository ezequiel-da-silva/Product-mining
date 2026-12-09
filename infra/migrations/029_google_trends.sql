-- Termo de busca e consulta leve ao Google Trends. Falha não trava a oferta.

ALTER TABLE ofertas
    ADD COLUMN IF NOT EXISTS termos_busca JSONB;

ALTER TABLE ofertas
    ADD COLUMN IF NOT EXISTS trends_termo TEXT;

ALTER TABLE ofertas
    ADD COLUMN IF NOT EXISTS trends_indice_12m NUMERIC;

ALTER TABLE ofertas
    ADD COLUMN IF NOT EXISTS trends_variacao_30d NUMERIC;

ALTER TABLE ofertas
    ADD COLUMN IF NOT EXISTS trends_serie JSONB;

ALTER TABLE ofertas
    ADD COLUMN IF NOT EXISTS trends_selo TEXT;

ALTER TABLE ofertas
    ADD COLUMN IF NOT EXISTS trends_status TEXT;

ALTER TABLE ofertas
    ADD COLUMN IF NOT EXISTS trends_consultado_em TIMESTAMPTZ;

DO $$
BEGIN
    ALTER TABLE ofertas
        ADD CONSTRAINT ofertas_trends_selo_check
        CHECK (trends_selo IS NULL OR trends_selo IN ('em_alta', 'estavel', 'sazonal'));
EXCEPTION
    WHEN duplicate_object THEN NULL;
END $$;

DO $$
BEGIN
    ALTER TABLE ofertas
        ADD CONSTRAINT ofertas_trends_status_check
        CHECK (
            trends_status IS NULL
            OR trends_status IN ('consultado', 'trends_indisponivel')
        );
EXCEPTION
    WHEN duplicate_object THEN NULL;
END $$;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pipeline_writer') THEN
        GRANT UPDATE (
            termos_busca,
            trends_termo,
            trends_indice_12m,
            trends_variacao_30d,
            trends_serie,
            trends_selo,
            trends_status,
            trends_consultado_em
        ) ON TABLE ofertas TO pipeline_writer;
    END IF;
END $$;
