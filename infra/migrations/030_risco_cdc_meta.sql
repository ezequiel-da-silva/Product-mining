-- Avaliação de risco CDC / reguladores / Meta na extração. Linhas antigas ficam nulas.

ALTER TABLE ofertas
    ADD COLUMN IF NOT EXISTS nivel_risco TEXT;

ALTER TABLE ofertas
    ADD COLUMN IF NOT EXISTS alertas_risco JSONB NOT NULL DEFAULT '[]'::jsonb;

DO $$
BEGIN
    ALTER TABLE ofertas
        ADD CONSTRAINT ofertas_nivel_risco_check
        CHECK (nivel_risco IS NULL OR nivel_risco IN ('baixo', 'medio', 'alto'));
EXCEPTION
    WHEN duplicate_object THEN NULL;
END $$;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pipeline_writer') THEN
        GRANT UPDATE (nivel_risco, alertas_risco) ON TABLE ofertas TO pipeline_writer;
    END IF;
END $$;
