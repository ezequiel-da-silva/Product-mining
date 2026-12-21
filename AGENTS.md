# Agente de código

Roteador e invariantes invioláveis do repositório. Abra `docs/` ou o `README.md` só quando precisar do detalhe.

## Invariantes invioláveis

1. **HTTP seguro**: toda chamada HTTP externa passa por `core/http_seguro.py` (HTTPS estrito, DNS único, IP pinning, `verify=True`, sem SSRF).
2. **Sem `ai_dead_letter` no Redis**: nunca recriar a fila órfã `ai_dead_letter`. A fonte única de falhas definitivas de IA é a tabela `falha_ia_definitiva` no Postgres.
3. **Painel somente leitura**: `dashboard-ui` conecta apenas com `streamlit_readonly`, nunca recebe `SELECT` em tabelas de segredo/OAuth (`ml_oauth_estado`), e mantém `painel` (saída externa para `gemini-embedding-2`) + `db_painel` (`internal: true`).
4. **Postgres isolado**: `postgres` fica exclusivamente em redes internas (`dados` e `db_painel`), sem saída externa. Nunca `docker compose down -v` em volume existente; schema antes das imagens novas.
5. **Beat separado do lifecycle**: `celery-beat` roda apenas o scheduler na rede `dados` (sem segredos DB/R2/Shopify). `worker-lifecycle` consome `lifecycle_queue` (`lifecycle_writer`, R2 e credenciais Shopify DRAFT).
6. **Migrações com GRANT explícito**: toda migração SQL em `infra/migrations/` traz `GRANT` mínimo por papel (`pipeline_writer`, `lifecycle_writer`, `streamlit_readonly`) e nunca concede escrita em `ofertas` para `streamlit_readonly`.
7. **Cota e contrato Gemini**: nunca trocar `MODELO_ANALISE` nem religar `ATIVAR_TAREFAS_IA_SECUNDARIAS` sem validar custo/avaliação. Extração, ângulo e variações usam `thinking_budget` 0, sem context cache, e sem COGS/fornecedor/depoimento no prompt. `AnaliseAnuncioSchema`/`GeracaoAnguloSchema` mudam junto com `prompts/` e `docs/SKILLS_IA.md`.
8. **Backups fora do git**: nunca commitar `backup_*.jsonl`, `backup_*.dump` ou arquivos em `backups/`. Sem AdsPower/Dolphin, sem add-to-cart sintético. Commits: Conventional Commits.

## Skills e docs

- Skills de domínio (`.cursor/skills/<nome>/SKILL.md`): `mining-producer`, `qualification-funnel`, `shopify-export`, `gemini-workers`, `docker-wsl-ops`.
- Docs: `docs/SDD.md`, `docs/FRONTEIRAS.md`, `docs/SKILLS_IA.md`, `docs/RUNBOOK.md`, `docs/AGENT_EVALUATION.md`, `docs/ACCESSIBILITY.md`, `README.md`.
- `prompts/` é contrato do Gemini (`system_persona.yaml`, `extracao_vsl.jinja`, `angulo_ab.jinja`), não skill de código.
