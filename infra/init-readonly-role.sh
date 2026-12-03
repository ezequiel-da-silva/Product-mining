#!/bin/sh
set -eu

if [ -z "${STREAMLIT_DB_PASSWORD:-}" ]; then
  echo "STREAMLIT_DB_PASSWORD is required" >&2
  exit 1
fi

psql -v ON_ERROR_STOP=1 \
  --username "$POSTGRES_USER" \
  --dbname "$POSTGRES_DB" \
  -v readonly_password="$STREAMLIT_DB_PASSWORD" \
  -v dbname="$POSTGRES_DB" <<'SQL'
SELECT set_config('app.readonly_password', :'readonly_password', false);

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'streamlit_readonly') THEN
    EXECUTE format(
      'CREATE USER streamlit_readonly WITH PASSWORD %L',
      current_setting('app.readonly_password')
    );
  ELSE
    EXECUTE format(
      'ALTER USER streamlit_readonly WITH PASSWORD %L',
      current_setting('app.readonly_password')
    );
  END IF;
END
$$;

GRANT CONNECT ON DATABASE :"dbname" TO streamlit_readonly;
GRANT USAGE ON SCHEMA public TO streamlit_readonly;
REVOKE SELECT ON ALL TABLES IN SCHEMA public FROM streamlit_readonly;
ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE SELECT ON TABLES FROM streamlit_readonly;

DO $$
BEGIN
  IF to_regclass('public.ofertas') IS NOT NULL THEN
    GRANT SELECT ON TABLE ofertas TO streamlit_readonly;
  END IF;
  IF to_regclass('public.triagem_oferta') IS NOT NULL THEN
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE triagem_oferta TO streamlit_readonly;
  END IF;
  IF to_regclass('public.triagem_oferta_id_seq') IS NOT NULL THEN
    GRANT USAGE, SELECT ON SEQUENCE triagem_oferta_id_seq TO streamlit_readonly;
  END IF;
  IF to_regclass('public.preco_modelo_ia') IS NOT NULL THEN
    GRANT SELECT ON TABLE preco_modelo_ia TO streamlit_readonly;
  END IF;
  IF to_regclass('public.oferta_vetor') IS NOT NULL THEN
    GRANT SELECT ON TABLE oferta_vetor TO streamlit_readonly;
  END IF;
  IF to_regclass('public.falha_ia_definitiva') IS NOT NULL THEN
    GRANT SELECT ON TABLE falha_ia_definitiva TO streamlit_readonly;
  END IF;
  IF to_regclass('public.integracao_evento') IS NOT NULL THEN
    GRANT INSERT ON TABLE integracao_evento TO streamlit_readonly;
  END IF;
  IF to_regclass('public.integracao_evento_id_seq') IS NOT NULL THEN
    GRANT USAGE, SELECT ON SEQUENCE integracao_evento_id_seq TO streamlit_readonly;
  END IF;
  IF to_regclass('public.avaliacao_amostral') IS NOT NULL THEN
    GRANT SELECT ON TABLE avaliacao_amostral TO streamlit_readonly;
  END IF;
  IF to_regclass('public.parametro_viabilidade') IS NOT NULL THEN
    GRANT SELECT ON TABLE parametro_viabilidade TO streamlit_readonly;
  END IF;
  IF to_regclass('public.faixa_frete_nicho') IS NOT NULL THEN
    GRANT SELECT ON TABLE faixa_frete_nicho TO streamlit_readonly;
  END IF;
  IF to_regclass('public.loja_pixel') IS NOT NULL THEN
    GRANT SELECT ON TABLE loja_pixel TO streamlit_readonly;
  END IF;
  IF to_regclass('public.variacao_copy') IS NOT NULL THEN
    GRANT SELECT ON TABLE variacao_copy TO streamlit_readonly;
  END IF;
  IF to_regclass('public.financial_parameters') IS NOT NULL THEN
    GRANT SELECT ON TABLE financial_parameters TO streamlit_readonly;
  END IF;
END $$;

DO $$
DECLARE
  particao regclass;
BEGIN
  IF to_regclass('public.oferta_vetor') IS NULL THEN
    RETURN;
  END IF;
  FOR particao IN
    SELECT inhrelid
    FROM pg_inherits
    WHERE inhparent = 'public.oferta_vetor'::regclass
  LOOP
    EXECUTE format('GRANT SELECT ON TABLE %s TO streamlit_readonly', particao);
  END LOOP;
END $$;
SQL
