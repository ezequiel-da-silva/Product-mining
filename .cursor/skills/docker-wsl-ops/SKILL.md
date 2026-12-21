---
name: docker-wsl-ops
description: Sobe o Compose, aplica migração em volume existente, gira senha de role e regenera o userlist do PgBouncer no Rancher/WSL. Use ao editar docker-compose.yml, infra/apply-migrations.sh, infra/rotate-role-password.sh, infra/migrations/ ou o setup do cluster.
---

# Docker, WSL e migração

## Invariantes

- Nunca `docker compose down -v` num volume que já tem dados. Isso apaga `postgres_data`.
- Scripts em `/docker-entrypoint-initdb.d` só rodam na primeira inicialização do volume. Volume existente: recrie o `postgres` sem deps, rode os três `zz-*-role.sh`, `./infra/apply-migrations.sh`, e só então `docker compose up -d --build`. A ordem está no README, "Atualizar um volume já existente".
- Migração nova é SQL idempotente em `infra/migrations/`, registrada em `infra/init-db.sql` e na lista de `infra/apply-migrations.sh`. `lock_timeout` 5 s (`MIGRATION_LOCK_TIMEOUT`). Falha de lock não grava aquela migração; rode o script de novo e não suba código novo antes do sucesso.
- No bash do Windows o `docker` do Linux não fala com o Rancher. `apply-migrations.sh` cai em `docker.exe` quando `docker compose` não responde.
- Senha de `pipeline_writer`, `lifecycle_writer` ou `streamlit_readonly`: `ALTER ROLE` via `infra/rotate-role-password.sh` antes de recriar serviços. A ordem inversa derruba a conexão. Grave a mesma senha no `.env` (`PIPELINE_DB_PASSWORD`, `LIFECYCLE_DB_PASSWORD`, `STREAMLIT_DB_PASSWORD`). Senha em URL não leva `@`, `:`, `/`, `#` nem quebra de linha.
- O script reescreve `/tmp/pgbouncer/userlist.txt` e manda `SIGHUP` para `pipeline_writer` e `lifecycle_writer`. Sem isso o Postgres aceita a senha nova e o PgBouncer fica na antiga (`auth failed`). `streamlit_readonly` não passa pelo PgBouncer. O userlist vive em tmpfs; o próximo start regenera a partir do `.env`.
- A partir da migração `009`, `pipeline_writer` perde `DELETE` em `ofertas`. Só `lifecycle_writer` (celery-beat) apaga linha.
- `secrets/gemini/GEMINI_API_KEY` vale para `worker-ia` e `dashboard-ui`. `secrets/r2/` vale para qualificação e lifecycle. Arquivo ausente ou vazio mantém o `.env`. Não dê credencial a serviço que não a usa. Shopify só no `celery-beat`.
- Postgres e Redis não são publicados no host. Dashboard `127.0.0.1:8501`, Flower `127.0.0.1:5555`.
- Redes do Compose: `dados` (`internal: true`), `borda` (saída dos workers e `ad-producer`) e `painel` (exclusiva para `dashboard-ui` + `postgres`, isolando o painel dos workers de raspagem). Nem `dashboard-ui` nem `postgres` ficam em `borda`.
- `docker/streamlit.Dockerfile` mantém `--server.address=0.0.0.0` no contêiner para não quebrar o port-forward `127.0.0.1:8501:8501` do Docker/Rancher; o isolamento entre contêineres vem da rede `painel`.
- `pgbouncer` (`edoburu/pgbouncer:1.22.0-p0`) roda com `read_only: true`, `cap_drop: [ALL]`, `no-new-privileges:true`, `tmpfs` em `/tmp` (onde vivem `/tmp/pgbouncer/userlist.txt`, `pgbouncer.ini` e o socket `.s.PGSQL.6432`) e `healthcheck` via `pg_isready` sem senha em `argv`. Os 5 serviços dependentes (`worker-qualification`, `worker-trends`, `worker-ia`, `celery-beat`, `metricas`) exigem `condition: service_healthy`.
- `redis` usa `healthcheck` autenticado via `REDISCLI_AUTH="$REDIS_PASSWORD"` (sem senha em `argv`).
- `worker-trends` só consome `trends_queue`, sem segredo de Gemini, R2 ou Shopify. Trends não bloqueia a oferta.

## Mapa

- `docker-compose.yml` — serviços, secrets, PgBouncer
- `infra/apply-migrations.sh`, `infra/init-db.sql`, `infra/migrations/`
- `infra/rotate-role-password.sh`, `infra/pgbouncer-entrypoint.sh`, `infra/pgbouncer-userlist.sh`

## Ler agora

- `README.md`, "Setup e Deploy Inicial" (volume, juiz, secrets) — não cole esse trecho de volta no código
- `docs/FRONTEIRAS.md` §5 se a mudança for backup, métricas ou pausa de egress
- `docs/SDD.md`, "Estado", se a migração muda coluna que o fluxo já lê

## Não implementar

`down -v` como atalho de schema. `archive_mode=on` sem o restart descrito em FRONTEIRAS §5. Grafana dentro do Compose. Publicar Postgres ou Redis no host.
