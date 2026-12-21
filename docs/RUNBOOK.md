# Runbook Operacional (PowerShell 5.1)

Referência rápida Day-2 (serviços reais: `postgres`, `redis`, `spy_admin`, `mineracao_fb`).
- Saúde geral (< 5 s): `.\infra\saude.ps1`
- Backup + validação de restore: `.\infra\backup-db.ps1 -TestarRestore`

## 1. Queda CDP / `sessao:estado`

Sintoma: `ad-producer` em `ECONNRESET` ou `sessao:estado != ok`.
```powershell
docker compose exec -T redis sh -c 'REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli --no-auth-warning GET sessao:estado'
docker compose logs --tail=50 ad-producer
.\infra\minerar.ps1 -Pausar
# Reabra o Chrome (--remote-debugging-port=9222 --user-data-dir=C:\chrome-dev-profile) na Biblioteca de Anúncios e retome:
.\infra\minerar.ps1 -Term "skin care"
```

## 2. Cota Gemini `429` / `falha_ia_definitiva`

Sintoma: aumento em `falha_ia_definitiva` ou ofertas concluídas sem embedding.
```powershell
# Conferir pendências por estado e ofertas sem embedding
.\infra\saude.ps1
# Confirmar tarefas secundárias desligadas no Beat (ATIVAR_TAREFAS_IA_SECUNDARIAS=false)
docker compose logs --tail=50 worker-ia
# Backfill seguro de embeddings sem chamar generate_content (dry-run, depois --aplicar)
docker compose exec worker-ia python -m src.reprocesso_ia --backfill-embeddings --lote 50
docker compose exec worker-ia python -m src.reprocesso_ia --backfill-embeddings --lote 50 --aplicar
```

## 3. `Egress pausado` / `egress_bloqueio_ratio`

Sintoma: `egress:pausa = 1` ou `Egress pausado: bloqueios acima de 30% em 5 minutos.`
```powershell
# Inspecionar pausa, TTL e amostras na janela
docker compose exec -T redis sh -c 'REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli --no-auth-warning MGET egress:pausa; REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli --no-auth-warning TTL egress:pausa; REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli --no-auth-warning ZCARD egress:janela'
# Aguardar expiração natural (15 min) ou, após confirmar causa raiz, limpar manualmente:
docker compose exec -T redis sh -c 'REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli --no-auth-warning DEL egress:pausa egress:janela'
```

## 4. `trends_indisponivel` / `429` no Google Trends

Sintoma: `worker-trends` interrompendo lote por `429` ou gravando `trends_indisponivel`.
```powershell
docker compose logs --tail=60 worker-trends
docker compose exec -T postgres psql -U spy_admin -d mineracao_fb -c "SELECT trends_status, COUNT(*) FROM ofertas WHERE status_qualificacao = 'concluido' GROUP BY trends_status;"
# Em 429, trends_consultado_em permanece NULL e o próximo ciclo do Beat retenta automaticamente.
```
