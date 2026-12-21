# Agente de código

Roteador. Não substitui `docs/` nem o README. Abra o doc citado só quando a tarefa precisar do detalhe.

## Invariantes

- Volume Postgres existente: nunca `docker compose down -v`. Schema antes das imagens novas. Ordem no README, "Atualizar um volume já existente".
- `AnaliseAnuncioSchema` ou `GeracaoAnguloSchema` mudam junto com `prompts/` e `docs/SKILLS_IA.md`.
- COGS, fornecedor e depoimento não entram no prompt do Gemini. Vêm da busca pública.
- Produto na Shopify nasce DRAFT. Credencial Shopify só no `celery-beat`. Sem segredo de webhook, DatoCMS ou URL do site.
- Sem cliente AdsPower ou Dolphin, sem add-to-cart sintético, sem pedido simulado.
- Extração, ângulo e variações usam `thinking_budget` 0. Não há context cache do Gemini. O cache que existe é embedding por hash de texto.
- Requisições HTTP(S) de landing, autenticação de fornecedor e download de vídeo passam por `core/http_seguro.py` (DNS único + IP pinning preservando SNI/TLS `verify=True`/Host). Qualificação, leitura de preço e vídeo exigem `https://` sem downgrade.
- `dashboard-ui` fica isolado na rede `painel` (fora de `borda`) e usa conexões curtas em `autocommit=False` com triagem atômica. `src/lifecycle.py` apaga objetos no R2 somente após `conn.commit()` no Postgres.
- Cada serviço só recebe o segredo que usa. Arquivo não vazio em `secrets/gemini/` ou `secrets/r2/` substitui a variável daquele serviço.
- Commits: Conventional Commits (`feat`, `fix`, `docs`, `refactor`, `chore`).

## Skills

Abra a skill do domínio antes de editar:

- Producer, CDP, sessão da Biblioteca: `.cursor/skills/mining-producer/SKILL.md`
- Qualificação, funil, margem, fornecedor: `.cursor/skills/qualification-funnel/SKILL.md`
- Rascunho Shopify: `.cursor/skills/shopify-export/SKILL.md`
- Gemini, prompts, juiz, dead letter: `.cursor/skills/gemini-workers/SKILL.md`
- Compose, migração, PgBouncer, WSL: `.cursor/skills/docker-wsl-ops/SKILL.md`

## Docs

- Fluxo, filas, margem, estado: `docs/SDD.md`
- O que a main não faz: `docs/FRONTEIRAS.md`
- Contrato Gemini: `docs/SKILLS_IA.md`
- QA manual da extração e do ângulo (não é agente de código): `docs/AGENT_EVALUATION.md`
- Dashboard Streamlit: `docs/ACCESSIBILITY.md`
- Setup, volume, juiz, Shopify, `minerar.ps1`: `README.md`

`prompts/` é contrato do Gemini (`system_persona.yaml`, `extracao_vsl.jinja`, `angulo_ab.jinja`). Não é skill de código.

## Sem skill própria

- Dashboard: `src/dashboard.py`, `docs/ACCESSIBILITY.md`
- HTTP seguro e IP pinning: `core/http_seguro.py`, `docs/SDD.md`
- Expiração noturna e R2 pós-commit: `src/lifecycle.py`, `docs/SDD.md`
- Egress e métricas: `src/egress_pausa.py`, `src/metricas.py`, `docs/FRONTEIRAS.md` §5
- Agrupamento e sourcing: `src/agrupamento.py`, `src/sourcing.py`, `src/fornecedor.py`

## Skill nova

Use a skill `create-skill` já instalada no Cursor. Antes de uma skill genérica de ecossistema, `npx skills find`. Corpo curto; o detalhe fica no doc que já existe. Não copie `find-skills` nem `create-skill` para este repositório. Skill de projeto fica em `.cursor/skills/<nome>/SKILL.md`. Não grave skill em `~/.cursor/skills-cursor/`.
