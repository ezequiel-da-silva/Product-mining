# Software Design Document - Minerador FB

## Visão Geral

O sistema recolhe anúncios da Biblioteca do Facebook, qualifica a oferta, lê o preço da página de destino, agrupa criativos do mesmo produto e busca o custo de fábrica. O Gemini 3.8 Flash lê os primeiros 30 segundos do vídeo. O PostgreSQL 16 guarda a oferta e o embedding de 768 dimensões.

## Fluxo

1. O producer conecta por CDP a um navegador anti-detect e intercepta o GraphQL da biblioteca. A porta CDP fica no host, fora de `0.0.0.0`; no Windows, `infra/cdp-bridge.ps1` restringe o tráfego a `Loopback` + sub-rede dinâmica do adaptador virtual WSL/Rancher.
2. A qualificação exige `url_destino` em `https://`, calcula o score, sobe o vídeo ao Cloudflare R2 com IP pinning (`core/http_seguro.py`) e guarda o SHA-256 + pHash perceptual. Quando o vídeo já existe no R2, reaproveita os hashes persistidos no Postgres ou calcula no stream local sem reupload para não pular a deduplicação visual. Um criativo já analisado herda a análise da irmã e segue para a página desta oferta.
3. O worker de IA baixa o vídeo, chama o Gemini com as skills de `prompts/` e grava transcrição, nicho, objeções, preço falado, margem estimada e embedding. Falha de schema com análise já paga vai para a tabela `falha_ia_definitiva`. Apenas erros HTTP `4xx` definitivos (`!= 429`) são permanentes; `5xx` e `429` são transitórios.
4. A página de destino é lida exclusivamente em `https://` (recusando `http://` e downgrade em redirect) com socket preso no IP público validado (`core/http_seguro.py`, preservando SNI, TLS `verify=True` e `Host`). O preço só entra em BRL ou USD. Valor ambíguo é descartado.
5. Criativos do mesmo produto apontam para a oferta mais antiga. Essa canônica fica com `oferta_canonica_id` nulo. A triagem do grupo sobe para ela.
6. A oferta canônica, depois da leitura de preço, passa pela busca reversa de imagem no 1688 e no AliExpress (com validação SSRF e IP pinning em `link_authenticator.py`). O resultado grava COGS, URL do fornecedor e até cinco depoimentos de 5 estrelas.
7. Quando a canônica está em teste e ainda não tem ângulo, o beat gera um único ângulo A/B (interrompendo o lote imediatamente em HTTP `429`).
8. Às 03:00 o lifecycle remove ofertas fracas em lotes (`TAMANHO_LOTE_EXPIRACAO = 50`): primeiro executa `DELETE` + `commit()` no Postgres sob lock e, só depois do `commit()`, apaga do R2 as chaves exclusivas com tolerância a erro por chave.
9. O painel Streamlit lê com `streamlit_readonly`, usa conexões curtas por operação em `autocommit=False` (`prepare_threshold=None`, sem conexão global em cache) e grava `triagem_oferta` e eventos de exportação em transação atômica.
10. A margem líquida usa frete do nicho e alíquotas da tabela `parametro_viabilidade`. Sem faixa de frete, a margem fica vazia e o rascunho Shopify não nasce.
11. O pixel e o order bump saem do HTML já baixado. O índice de lojas conta avistamentos, não faturamento.
12. Se `MODELO_TRIAGEM_PATH` aponta para um arquivo, a triagem local descarta texto genérico ou fora do catálogo com confiança de pelo menos 0,90. Sem o arquivo, o fluxo segue para o Gemini.
13. A canônica estrelada ganha headline, gancho de UGC e texto de stories em `variacao_copy`. Nada disso vai ao gerenciador de anúncios.
14. Bloqueios de egress acima de 30% em cinco minutos pausam a abertura de página por 15 minutos. O processo em `src/metricas.py` publica filas, PgBouncer e a razão de bloqueio em `:9108`. O backup contínuo com WAL-G fica numa imagem filha e não liga no Postgres padrão.

## Componentes

- **Produtor** (`src/producer.py`): Playwright sobre CDP e intercepção GraphQL.
- **HTTP Seguro** (`core/http_seguro.py`): resolução DNS única, proteção SSRF e IP pinning com preservação de SNI, TLS (`verify=True`) e `Host`.
- **Qualificação** (`src/worker_qualification.py`): score, upload, pHash (inclusive com vídeo já existente no R2), herança de criativo e beat de revisão.
- **Página** (`src/landing.py`, `src/comercial.py`): leitura HTTPS de preço público, sem copiar o preço da irmã.
- **IA** (`src/worker_ia.py`, `prompts/`, `schemas.py`): extração multimodal, embedding e ângulo.
- **Grupo** (`src/agrupamento.py`): vizinhança por URL de vídeo, pHash e cosseno do embedding.
- **Fornecedor** (`src/sourcing.py`, `src/provas_sociais.py`, `src/fornecedor.py`): COGS e prova social.
- **Ciclo de vida** (`src/lifecycle.py`): decaimento e expiração.
- **Painel** (`src/dashboard.py`): triagem, busca vetorial e leitura do COGS.
- **Dados**: PostgreSQL 16, pgvector, partição mensal de `oferta_vetor`, Redis 7 e Celery.

## Filas

- `qualification_queue`: anúncio novo, revisão de preço, grupo e fornecedor.
- `ai_multimodal_queue`: análise do vídeo e ângulo de teste.
- Tabela `falha_ia_definitiva` (Postgres): fonte única de falhas definitivas já pagas. Reprocesso entra em `ai_multimodal_queue` via `reprocessar_falha_da_tabela`.
- `lifecycle_queue`: expiração noturna.
- `trends_queue`: Google Trends da canônica, depois de preço e fornecedor. Não bloqueia a oferta.

## Moeda e margem

O preço falado e o preço da página usam BRL ou USD. O COGS do 1688 é CNY e o do AliExpress é USD. A margem estimada do modelo só é substituída pelo cálculo `(venda - COGS) / venda` quando as duas moedas coincidem. Venda em BRL com custo em CNY permanece estimativa e o painel mostra os dois números. Imposto, gateway e frete entram em `margem_liquida_brl`.

## Estado

As migrações vão de `001` a `030`. O mapa do que entrou e do que continua de fora está em `docs/FRONTEIRAS.md`.

- O producer usa uma única aba CDP em `host.docker.internal`, na Biblioteca de Anúncios ou em `CDP_TARGET_URL`. O aquecimento do navegador continua manual.
- A página de destino sai por `curl_cffi` com `impersonate` de Chrome quando `EGRESS_PROXIES` está definido. O resolve é `HOST:PORT:IP`. Sem proxy, o socket continua no IP já validado.
- A rede `dados` é internal. A rede `borda` leva apenas a saída externa dos workers e do `ad-producer`. A rede interna `db_painel` liga exclusivamente `dashboard-ui` e `postgres`, mantendo `postgres` restrito a redes internas (`dados` e `db_painel`, sem saída externa), enquanto `dashboard-ui` mantém a rede `painel` (não interna) para chamar `gemini-embedding-2` e expor `127.0.0.1:8501:8501` sem compartilhar `borda` com os workers de raspagem. O `celery-beat` roda apenas o scheduler na rede `dados` e o `worker-lifecycle` consome `lifecycle_queue` (`lifecycle_writer`, R2 e Shopify). O PgBouncer roda em modo transação com `read_only: true`, `cap_drop: [ALL]`, `no-new-privileges:true`, `tmpfs` em `/tmp`, `healthcheck` via `pg_isready` (sem senha em `argv`) e `depends_on: condition: service_healthy` nos 5 serviços dependentes. O Redis usa `healthcheck` autenticado via `REDISCLI_AUTH`. O `userlist.txt` vive em tmpfs e a rotação de senha manda `SIGHUP`.
- Visão: OCR do primeiro quadro, cortes nos 30 primeiros segundos e fingerprint de áudio com folga de quatro quadros.
- O rascunho de loja é só Shopify, em `rascunho_shopify` (REST) e `ShopifyGraphQLExporter.export_draft_product` (GraphQL). WooCommerce é marcador de host, junto com Yampi e Cartpanda. Ambas as descrições (`body_html` / `descriptionHtml`) aplicam escape HTML, URLs de mídia assinadas para a Shopify usam TTL de 6 h (`21600 s`, enquanto o painel mantém `300 s`), e o fluxo GraphQL persiste `shopify_product_id` logo após `productCreate` para retomar variantes/metafields no retry sem duplicar rascunho.
- Fluxo da ponte: Minerador → rascunho (DRAFT) na Shopify com preço, imagens e os 5 metafields `custom.*` → revisão humana muda para ACTIVE na Shopify → webhook `products/update` da Shopify → `next-dato` sincroniza o DatoCMS. O minerador não guarda segredo de webhook, DatoCMS nem URL do site.
- O token Admin vem de `SHOPIFY_ADMIN_TOKEN` (estático, prioridade) ou de OAuth `client_credentials` com `SHOPIFY_CLIENT_ID` e `SHOPIFY_API_SECRET_KEY`, em `resolve_shopify_admin_token`. O token fica em cache no processo e é renovado dez minutos antes de expirar. O domínio passa por `normalizar_dominio_shopify` (compartilhado entre `shopify_exporter.py` e `loja.py`), aceitando apenas `https://*.myshopify.com` sem userinfo, porta ou redirect, e o erro mostra só o status HTTP. O domínio vem de `SHOPIFY_STORE_DOMAIN`, com `LOJA_SHOPIFY_DOMINIO` como alternativa.
- O cache de embedding é por hash de texto. Não há context cache do Gemini. A extração usa `thinking_budget` 0.
- O juiz de 2% só chama a API quando `MODELO_JUIZ` é outro modelo. HTTP 429 interrompe o lote e não devolve a tarefa à fila.
