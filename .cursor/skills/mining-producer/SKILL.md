---
name: mining-producer
description: Opera o producer CDP da Biblioteca de Anúncios, a classificação de sessão e os scripts minerar.ps1 e cdp-bridge.ps1. Use ao editar src/producer.py, src/sessao.py, infra/minerar.ps1, infra/cdp-bridge.ps1 ou a sessão do navegador.
---

# Producer e sessão CDP

## Invariantes

- `CDP_HOST` só aceita `host.docker.internal`. Outro host levanta `ValueError`. Porta padrão `9222`.
- `infra/cdp-bridge.ps1` resolve dinamicamente o adaptador virtual WSL/Rancher (`vEthernet (WSL*)` ou `*Rancher*`) obtendo `IPAddress` e `PrefixLength`, e aceita apenas `Loopback` + sub-rede exata desse adaptador (sem permissões amplas para `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, recusando LAN/Wi-Fi).
- Uma única aba em `https://www.facebook.com/ads/library`, ou exatamente uma aba que contenha `CDP_TARGET_URL`.
- `classificar_sessao`: uma aba da Biblioteca → `ok`; URL com `checkpoint` ou `/login` → `sessao_pedida`; resto → `aba_ausente`. Só `ok` publica anúncio.
- Estado em Redis `sessao:estado`, TTL 15 minutos (`TTL_SEGUNDOS` 900).
- O producer lê GraphQL da Ad Library. Corpo acima do limite é descartado. Não abre perfil, não simula carrinho, não troca de conta.
- Retomada é humana, no navegador que a pessoa abriu.

## Mapa

- `src/producer.py` — CDP, filtro GraphQL, loop de sessão
- `src/sessao.py` — `classificar_sessao`, gravação de `sessao:estado`
- `infra/minerar.ps1` — Chrome de depuração, perfil `C:\chrome-dev-profile`, sobe só `ad-producer`
- `infra/cdp-bridge.ps1` — ponte CDP no Windows

## Ler agora

- `docs/FRONTEIRAS.md` §1 e o fecho de §3 (pedido simulado fora)
- `README.md`, "Sessão do navegador" e o item de iniciar a mineração
- `docs/SDD.md`, fluxo, se a mudança atravessa fila

## Não implementar

Cliente de AdsPower ou Dolphin, add-to-cart sintético, rotina que aposenta perfil para contornar checkpoint, ou publicação com sessão diferente de `ok`.
