---
name: qualification-funnel
description: Qualifica oferta, herda criativo por pHash, lê funil (pixel e order bump), calcula margem líquida e consulta fornecedor. Use ao editar src/worker_qualification.py, src/funil.py, src/viabilidade.py, src/financial/financial_calculator.py, src/qualification/link_authenticator.py ou src/tasks/celery_supplier_monitor.py.
---

# Funil e qualificação

## Invariantes

- Herança por `phash_criativo` ou `phash_perceptual` (Hamming em `src/phash_visual.py`) evita segunda chamada Gemini do mesmo criativo. Quando o vídeo já existe no R2, `_upload_video_r2` reaproveita os hashes persistidos no Postgres sem baixar de novo ou calcula SHA-256 + pHash no stream local sem reupload, garantindo que `_deve_analisar` não seja pulado.
- Proteção SSRF compartilhada em `core/http_seguro.py` (`resolver_publico` + `abrir_requisicao_fixada`): resolução DNS única com IP pinning (preservando SNI, validação TLS `verify=True` e header `Host`, sem segunda resolução) usada por `src/landing.py`, `src/qualification/link_authenticator.py` e `_abrir_stream_video` (`fbcdn.net` / `fbsbx.com`) em `src/worker_qualification.py`.
- Qualificação (`url_destino` em `avaliar_oferta`) e leitura de preço (`buscar_html` / `codigo_http` em `src/landing.py`) exigem `https://` e recusam `http://` direto ou downgrade `https://` → `http://` em redirects.
- `ler_funil` lê `fbq('init', …)` e marcas de order bump no HTML já baixado. Sem `data-bump-price`, o carimbo existe e o ticket não ganha número inventado.
- `loja_pixel` guarda `pixel_id` e `dominio`, únicos nos dois campos. `tem_order_bump` fica na oferta.
- Margem bruta (`margem_com_cogs`, `margem_em_brl`) olha só venda e COGS. Líquida usa `parametro_viabilidade` e `faixa_frete_nicho` (migração `infra/migrations/026_viabilidade_funil.sql`). Nicho sem faixa deixa a margem vazia.
- A tarefa que preenche `venda_brl` e `cogs_brl` também grava `frete_estimado_brl`, `imposto_estimado_brl` e `margem_liquida_brl`.
- Rascunho em `src/loja.py` só segue com `margem_liquida_brl` positiva. O gate não mora no prompt.
- COGS e depoimento vêm da página pública do 1688 ou do AliExpress. `fornecedor_consultado_em` registra a consulta mesmo sem preço; nova tentativa exige limpar esse campo.
- `ii`, `icms`, gateway e chargeback semeados são exemplo. `MARKUP_BRL` multiplica o preço do rascunho.
- Trends é a fila `trends_queue`, não roda no producer e não bloqueia a oferta.

## Mapa

- `core/http_seguro.py` — resolução pública e IP pinning TLS/SNI/Host compartilhados
- `src/landing.py` — leitura HTTPS de preço e HTML da página de destino
- `src/worker_qualification.py` — score, R2, pHash, herança
- `src/qualification/link_authenticator.py` — página de destino e fornecedor com IP pinning
- `src/funil.py` — pixel e bump
- `src/viabilidade.py`, `src/financial/financial_calculator.py` — margem
- `src/tasks/celery_supplier_monitor.py` — fornecedor
- `src/reprocesso_funil.py` — reavaliar pendentes (`--lote`, `--aplicar` grava)

## Ler agora

- `docs/FRONTEIRAS.md` §2 e §3
- `docs/SKILLS_IA.md`, "O que fica fora do modelo"
- `docs/SDD.md`, "Moeda e margem"

## Não implementar

Pedido simulado (boleto ou Pix sem pagamento), preço de bump inventado, ou rascunho com margem líquida nula, vazia ou menor ou igual a zero.
