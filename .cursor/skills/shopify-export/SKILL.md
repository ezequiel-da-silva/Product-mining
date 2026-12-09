---
name: shopify-export
description: Cria produto DRAFT na Shopify Admin, com token OAuth ou estático, cinco metafields custom e gate de margem. Use ao editar src/integrations/shopify_exporter.py, src/loja.py, src/operacao.py ou a ponte com a loja.
---

# Exportação Shopify

## Invariantes

- O minerador fala só com a Shopify. Pessoa revisa o DRAFT, põe ACTIVE, e o webhook `products/update` da Shopify aciona o `next-dato`. Este repo não guarda segredo de webhook, DatoCMS nem URL do site.
- Dois caminhos em `src/operacao.py`: `tipo=exportar_shopify` com `oferta_hormozi_json` usa `ShopifyGraphQLExporter.export_draft_product` (status `DRAFT` e cinco metafields `custom.*`). O outro caminho chama `rascunho_shopify`.
- `rascunho_shopify` exige `LOJA_DESTINO=shopify`, domínio, `venda_brl` e `margem_liquida_brl` > 0. Senão devolve `None` e a operação falha. Preço é `venda_brl * MARKUP_BRL`. Status REST `draft`.
- Metafields do GraphQL, namespace `custom`: `oferta_hormozi`, `objecoes_belfort`, `cogs_usd`, `ciclo_recompra_dias`, `pontos_resgate`. São o contrato do storefront; não renomear.
- Token: `SHOPIFY_ADMIN_TOKEN` tem prioridade. Sem ele, OAuth `client_credentials` com `SHOPIFY_CLIENT_ID` + `SHOPIFY_API_SECRET_KEY`, renovado cerca de dez minutos antes de expirar. API default `2026-07`.
- Domínio: `SHOPIFY_STORE_DOMAIN` ou `LOJA_SHOPIFY_DOMINIO`, só `*.myshopify.com`.
- Só o `celery-beat` recebe essas variáveis. O `dashboard-ui` não recebe credencial Shopify. Depois de mudar o `.env`, recrie só o beat.
- WooCommerce, Yampi e Cartpanda são marcador de plataforma no host, não destino de exportação.

## Mapa

- `src/loja.py` — gate de margem e POST REST de rascunho
- `src/integrations/shopify_exporter.py` — Admin GraphQL, token, domínio, metafields
- `src/operacao.py` — escolhe o caminho e grava `shopify_product_id`

## Ler agora

- `docs/FRONTEIRAS.md` abertura e §2
- `README.md`, "Shopify: rascunho e token automático"
- `docs/SDD.md` se a mudança atravessa fila ou estado da oferta

## Não implementar

Publicar ACTIVE daqui, cliente do Next.js ou do DatoCMS, ou repassar segredo Shopify ao `dashboard-ui` ou a worker que não exporta.
