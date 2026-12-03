-- Fase 1 (Ponte Operacional): parâmetros financeiros, ciclo de vida, auditoria IA e exportação Shopify.

CREATE TABLE IF NOT EXISTS financial_parameters (
    id SMALLINT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    simples_nacional_pct NUMERIC(6, 4) NOT NULL DEFAULT 0.0600 CHECK (simples_nacional_pct >= 0 AND simples_nacional_pct < 1),
    gateway_antecipacao_pct NUMERIC(6, 4) NOT NULL DEFAULT 0.0599 CHECK (gateway_antecipacao_pct >= 0 AND gateway_antecipacao_pct < 1),
    gateway_fixo_brl NUMERIC(10, 2) NOT NULL DEFAULT 1.00 CHECK (gateway_fixo_brl >= 0),
    frete_medio_brl NUMERIC(10, 2) NOT NULL DEFAULT 22.00 CHECK (frete_medio_brl >= 0),
    reserva_devolucao_pct NUMERIC(6, 4) NOT NULL DEFAULT 0.0300 CHECK (reserva_devolucao_pct >= 0 AND reserva_devolucao_pct < 1),
    remessa_conforme_teto_usd NUMERIC(10, 2) NOT NULL DEFAULT 50.00 CHECK (remessa_conforme_teto_usd > 0),
    min_net_margin_post_cac NUMERIC(6, 4) NOT NULL DEFAULT 0.2000 CHECK (min_net_margin_post_cac > 0 AND min_net_margin_post_cac < 1),
    cny_to_usd NUMERIC(12, 6) NOT NULL DEFAULT 0.138000 CHECK (cny_to_usd > 0),
    usd_to_brl NUMERIC(12, 6) NOT NULL DEFAULT 5.800000 CHECK (usd_to_brl > 0),
    fx_updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

INSERT INTO financial_parameters (id) VALUES (1)
ON CONFLICT (id) DO NOTHING;

ALTER TABLE ofertas
    ADD COLUMN IF NOT EXISTS lifecycle_status VARCHAR(24) NOT NULL DEFAULT 'minerado',
    ADD COLUMN IF NOT EXISTS shopify_product_id VARCHAR(64) NULL,
    ADD COLUMN IF NOT EXISTS shopify_exported_at TIMESTAMPTZ NULL,
    ADD COLUMN IF NOT EXISTS url_canonica_verificada BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS canonical_supplier_url TEXT NULL,
    ADD COLUMN IF NOT EXISTS fornecedor_score_confianca NUMERIC(5, 2) NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS score_auditoria_ia NUMERIC(4, 2) NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS motivo_bloqueio_url TEXT NULL,
    ADD COLUMN IF NOT EXISTS oferta_hormozi_json JSONB NULL,
    ADD COLUMN IF NOT EXISTS objecoes_belfort_json JSONB NULL,
    ADD COLUMN IF NOT EXISTS cogs_usd NUMERIC(10, 2) NULL,
    ADD COLUMN IF NOT EXISTS ciclo_recompra_dias INTEGER NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS pontos_resgate INTEGER NOT NULL DEFAULT 0;

ALTER TABLE ofertas DROP CONSTRAINT IF EXISTS ofertas_lifecycle_status_check;
ALTER TABLE ofertas ADD CONSTRAINT ofertas_lifecycle_status_check
    CHECK (lifecycle_status IN ('minerado', 'em_cotacao', 'teste_trafego', 'escalando', 'arquivado'));

ALTER TABLE ofertas DROP CONSTRAINT IF EXISTS ofertas_ciclo_recompra_dias_check;
ALTER TABLE ofertas ADD CONSTRAINT ofertas_ciclo_recompra_dias_check
    CHECK (ciclo_recompra_dias IN (0, 30, 60, 90));

ALTER TABLE ofertas DROP CONSTRAINT IF EXISTS ofertas_pontos_resgate_check;
ALTER TABLE ofertas ADD CONSTRAINT ofertas_pontos_resgate_check
    CHECK (pontos_resgate >= 0);

ALTER TABLE ofertas DROP CONSTRAINT IF EXISTS ofertas_fornecedor_score_check;
ALTER TABLE ofertas ADD CONSTRAINT ofertas_fornecedor_score_check
    CHECK (fornecedor_score_confianca >= 0 AND fornecedor_score_confianca <= 100);

ALTER TABLE ofertas DROP CONSTRAINT IF EXISTS ofertas_score_auditoria_ia_check;
ALTER TABLE ofertas ADD CONSTRAINT ofertas_score_auditoria_ia_check
    CHECK (score_auditoria_ia >= 0 AND score_auditoria_ia <= 10);

CREATE UNIQUE INDEX IF NOT EXISTS ofertas_shopify_product_id_uidx
    ON ofertas (shopify_product_id)
    WHERE shopify_product_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS ofertas_elegiveis_aprovacao_idx
    ON ofertas (score_auditoria_ia DESC, id DESC)
    WHERE url_canonica_verificada = TRUE AND score_auditoria_ia >= 8.0;

-- Trava de integridade: proíbe DELETE em ofertas exportadas ou fora de 'minerado'.
CREATE OR REPLACE FUNCTION impedir_delete_oferta_protegida()
RETURNS TRIGGER AS $$
BEGIN
    IF OLD.shopify_product_id IS NOT NULL OR OLD.lifecycle_status <> 'minerado' THEN
        RAISE EXCEPTION
            'Exclusão bloqueada para oferta id=% (lifecycle_status=%, shopify_product_id=%)',
            OLD.id, OLD.lifecycle_status, OLD.shopify_product_id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN OLD;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_impedir_delete_oferta_protegida ON ofertas;
CREATE TRIGGER trg_impedir_delete_oferta_protegida
    BEFORE DELETE ON ofertas
    FOR EACH ROW
    EXECUTE FUNCTION impedir_delete_oferta_protegida();

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pipeline_writer') THEN
        GRANT SELECT ON TABLE financial_parameters TO pipeline_writer;
        GRANT UPDATE (
            lifecycle_status,
            shopify_product_id,
            shopify_exported_at,
            url_canonica_verificada,
            canonical_supplier_url,
            fornecedor_score_confianca,
            score_auditoria_ia,
            motivo_bloqueio_url,
            oferta_hormozi_json,
            objecoes_belfort_json,
            cogs_usd,
            ciclo_recompra_dias,
            pontos_resgate
        ) ON TABLE ofertas TO pipeline_writer;
    END IF;

    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'lifecycle_writer') THEN
        GRANT SELECT, UPDATE ON TABLE financial_parameters TO lifecycle_writer;
        GRANT UPDATE (
            lifecycle_status,
            shopify_product_id,
            shopify_exported_at,
            motivo_bloqueio_url
        ) ON TABLE ofertas TO lifecycle_writer;
    END IF;

    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'streamlit_readonly') THEN
        GRANT SELECT ON TABLE financial_parameters TO streamlit_readonly;
    END IF;
END $$;
