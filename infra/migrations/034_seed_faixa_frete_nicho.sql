-- Seed inicial idempotente de faixas de frete para os 11 nichos canonicos do catalogo.
-- Valores de partida ancorados em financial_parameters.frete_medio_brl (R$ 22,00);
-- o operador pode ajustar qualquer linha sem sobrescrita em reexecucoes (ON CONFLICT DO NOTHING).

INSERT INTO faixa_frete_nicho (nicho, peso_gramas, frete_brl) VALUES
    ('Saúde e Beleza', 200, 18.00),
    ('Moda', 250, 20.00),
    ('Gadgets', 300, 22.00),
    ('Alimentação', 300, 22.00),
    ('Pet', 350, 22.00),
    ('Infantil', 350, 22.00),
    ('Utilidades', 350, 22.00),
    ('Outros', 350, 22.00),
    ('Fitness', 400, 24.00),
    ('Casa', 450, 25.00),
    ('Automotivo', 450, 25.00)
ON CONFLICT (nicho) DO NOTHING;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pipeline_writer') THEN
        GRANT SELECT ON TABLE faixa_frete_nicho TO pipeline_writer;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'lifecycle_writer') THEN
        GRANT SELECT ON TABLE faixa_frete_nicho TO lifecycle_writer;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'streamlit_readonly') THEN
        GRANT SELECT ON TABLE faixa_frete_nicho TO streamlit_readonly;
    END IF;
END $$;
