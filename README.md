# Minerador de Produtos Avançado (Facebook Ads) 🚀

Este projeto é uma arquitetura de nível Enterprise para extração, qualificação, enriquecimento e armazenamento de anúncios validados do Facebook Ads. Utiliza microsserviços, inteligência artificial multimodal (Gemini 3.8 Flash e `gemini-embedding-2`), fila de tarefas assíncronas e busca vetorial (HNSW) para criar um SaaS autônomo e resiliente.

## 🏗️ Arquitetura e Stack Tecnológico

- **Producer (Extrator):** Python + Playwright conectado via CDP a navegadores Anti-Detect. Interceptação direta de tráfego GraphQL (Zero Fingerprint) e mascaramento de automação (`playwright-stealth`).
- **Message Broker:** Redis 7 + Celery para roteamento estrito e concorrência balanceada. Monitoramento via Flower.
- **Storage Relacional e Vetorial:** PostgreSQL 16 com extensão `pgvector` e busca otimizada HNSW.
- **Workers:** Qualificação, página de destino, agrupamento, busca de fornecedor, Google Trends (`worker-trends`), worker multimodal (Gemini + Jinja2) e ciclo de vida noturno.
- **CDN Privada:** Cloudflare R2 atuando como intermediário para evitar perda de mídia ("Link Rot") da Meta.
- **Frontend / RAG:** Interface analítica reativa em Streamlit conectada com o papel `streamlit_readonly`: `SELECT` restrito às tabelas de leitura (`ofertas`, `oferta_vetor`, `preco_modelo_ia`, `falha_ia_definitiva`, `avaliacao_amostral`, `parametro_viabilidade`, `faixa_frete_nicho`, `loja_pixel`, `variacao_copy`, `financial_parameters` e `triagem_oferta`) e escrita controlada apenas em `triagem_oferta` (`SELECT, INSERT, UPDATE, DELETE` na triagem atômica) e `integracao_evento` (somente `INSERT` para intenções e pedido de exportação 1-clique Shopify), sem escrita em `ofertas`.
- **DevSecOps & Qualidade:** Hooks de pré-commit (`pre-commit`), Linter ultra-rápido (`Ruff`), análise estática de segurança (`Bandit`) e testes unitários (`pytest`).

## 📁 Estrutura do Projeto

```text
product_mining/
├── .github/                   # Pipelines de CI/CD (Linter e Segurança)
├── core/
│   ├── celery_app.py          # Configuração do Celery e roteamento de filas
│   └── http_seguro.py         # Proteção SSRF e IP pinning TLS/SNI/Host compartilhado
├── docker/
│   ├── producer.Dockerfile    # Imagem do serviço de extração (Playwright)
│   ├── streamlit.Dockerfile   # Imagem do painel analítico
│   └── worker.Dockerfile      # Imagem base para os workers de IA e Qualificação
├── docs/                      # SDD, skills da IA, acessibilidade e avaliação do agente
├── infra/
│   ├── minerar.ps1            # Inicia ou pausa a varredura no Windows
│   ├── cdp-bridge.ps1         # Ponte CDP restrita à sub-rede virtual do WSL/Rancher
│   ├── init-db.sql            # DDL do PostgreSQL, índices pgvector e RBAC
│   └── migrations/            # Migrações idempotentes aplicadas por apply-migrations.sh
├── prompts/                   # Skills do Gemini: persona, extração e ângulo A/B
├── src/
│   ├── producer.py            # Interceptação via Playwright CDP
│   ├── worker_qualification.py
│   ├── worker_ia.py           # Gemini, embedding e ângulo de teste
│   ├── trends.py              # Worker Google Trends (trends_queue)
│   ├── landing.py             # Preço público em HTTPS da página de destino
│   ├── agrupamento.py         # Criativos do mesmo produto
│   ├── sourcing.py            # COGS por busca reversa de imagem
│   ├── provas_sociais.py      # Depoimentos de 5 estrelas
│   ├── midia_r2.py            # URLs assinadas de mídia no Cloudflare R2
│   ├── loja.py                # Gate de margem e rascunho REST Shopify
│   ├── operacao.py            # Despacho de eventos e persistência shopify_product_id
│   ├── integrations/
│   │   └── shopify_exporter.py # Exportação DRAFT via Shopify Admin GraphQL
│   ├── metricas.py            # Métricas Prometheus (:9108) na rede dados
│   ├── lifecycle.py           # Decaimento e expiração em lotes com R2 pós-commit
│   └── dashboard.py           # Painel Streamlit (rede painel, conexões curtas)
├── tests/                     # Suite de testes unitários (pytest)
├── .env.example               # Template das variáveis de ambiente
├── .pre-commit-config.yaml    # Configuração de ganchos de segurança e formatação
├── docker-compose.yml         # Orquestração de todos os microsserviços
├── pyproject.toml             # Configurações do Ruff (Linter/Formatter)
├── requirements.txt           # Dependências globais do projeto em Python
└── schemas.py                 # Esquemas estritos Pydantic para saída da IA

```

## ⚙️ Pré-requisitos

1. **Docker Engine** (>= 20.10) e **Docker Compose** instalados.
2. Navegador Anti-Detect (AdsPower, Dolphin{anty}, etc.) ou Chrome dedicado rodando na máquina hospedeira.
   O producer conecta pelo CDP em `host.docker.internal` e na porta configurada (`9222`). No Windows com
   Rancher Desktop, `host.docker.internal` aponta para `CDP_BRIDGE_IP` (o IP do adaptador virtual
   `vEthernet (WSL)` resolvido dinamicamente por `infra/cdp-bridge.ps1`, que aceita apenas `Loopback` +
   a sub-rede exata desse adaptador). Não exponha a porta CDP em `0.0.0.0`: o protocolo CDP controla o
   navegador, inclusive sessões e cookies. Use um perfil dedicado (`C:\chrome-dev-profile` no
   `infra/minerar.ps1`), sem conta pessoal, e bloqueie a porta para o restante da rede.


3. Python 3.11+ para execução de testes e linters locais.
4. Chaves de API ativas: Gemini AI Studio e Cloudflare R2.

## 🚀 Setup e Deploy Inicial

1. **Configuração de Variáveis de Ambiente:**
Copie o arquivo de exemplo e preencha com suas credenciais reais:
```bash
cp .env.example .env

```


2. **Ativar Qualidade de Código (Local):**
Crie um ambiente virtual, instale as dependências e ative os hooks:
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt pre-commit pytest
pre-commit install

```

O `pre-commit install` instala os hooks `pre-commit` e `commit-msg` (Conventional Commits).
Em um clone que já tinha os hooks, rode `pre-commit install` de novo para ativar o `commit-msg`.


3. **Inicialização do Cluster:**
Com o `.env` configurado e o navegador Anti-Detect aberto, faça o build e suba os contêineres
num volume novo. Em um volume que já existe, siga antes a ordem de
"Atualizar um volume já existente" abaixo:
```bash
docker compose up -d --build

```

PostgreSQL e Redis não são publicados no host. Dashboard (`127.0.0.1:8501`) e Flower
(`127.0.0.1:5555`) pedem as credenciais `DASHBOARD_PASSWORD` e `FLOWER_BASIC_AUTH`.
Para TLS fora da máquina local, coloque um proxy reverso na frente desses painéis.

### Atualizar um volume já existente

Os scripts em `/docker-entrypoint-initdb.d` só rodam na primeira inicialização do volume, e o
código novo pode depender de colunas criadas pelas migrações. Por isso, atualize o schema
antes de subir as imagens novas, sempre sem `down -v`:

```bash
# .env com todas as senhas, incluindo LIFECYCLE_DB_PASSWORD
docker compose up -d --no-deps --force-recreate postgres
docker compose exec -T postgres /docker-entrypoint-initdb.d/zz-readonly-role.sh
docker compose exec -T postgres /docker-entrypoint-initdb.d/zz-pipeline-role.sh
docker compose exec -T postgres /docker-entrypoint-initdb.d/zz-lifecycle-role.sh
./infra/apply-migrations.sh
docker compose up -d --build
```

Cada migração roda com `lock_timeout` de 5 s (ajustável em `MIGRATION_LOCK_TIMEOUT`). Se uma
delas não conseguir o lock, o script para com erro, nada daquela migração é gravado e as
anteriores continuam válidas. Nesse caso, rode `./infra/apply-migrations.sh` de novo e não
suba o código novo enquanto ele não terminar sem erro.

Para trocar a senha de `pipeline_writer`, `lifecycle_writer` ou `streamlit_readonly` em um
volume que já existe, aplique o `ALTER ROLE` antes de recriar os serviços. A ordem inversa
derruba a conexão até o recreate. Não use `docker compose down -v`: isso apaga o volume
`postgres_data`.

```bash
./infra/rotate-role-password.sh pipeline_writer 'senha-nova'
./infra/rotate-role-password.sh lifecycle_writer 'senha-nova'
./infra/rotate-role-password.sh streamlit_readonly 'senha-nova'
```

O script aplica o `ALTER ROLE` e, para `pipeline_writer` e `lifecycle_writer`, reescreve
`/tmp/pgbouncer/userlist.txt` no contêiner e manda `SIGHUP` ao PgBouncer. Sem esse passo o
Postgres aceita a senha nova e o PgBouncer continua na antiga: o worker recebe `auth failed`.
`streamlit_readonly` não passa pelo PgBouncer.

Grave a mesma senha em `PIPELINE_DB_PASSWORD`, `LIFECYCLE_DB_PASSWORD` ou
`STREAMLIT_DB_PASSWORD` no `.env` antes de recriar o `spy_pgbouncer`. O arquivo vive no
tmpfs e o próximo start gera o userlist de novo a partir do `.env`. Senhas colocadas nas
URLs não podem conter `@`, `:`, `/` ou `#`, nem quebra de linha.

O `pgbouncer` (`edoburu/pgbouncer:1.22.0-p0`) roda endurecido com `read_only: true`,
`cap_drop: [ALL]`, `security_opt: [no-new-privileges:true]`, `tmpfs` em `/tmp` (onde ficam
`/tmp/pgbouncer/userlist.txt`, `pgbouncer.ini` e o socket `.s.PGSQL.6432`) e `healthcheck`
via `pg_isready` (sem senha em `argv`). Os cinco serviços dependentes (`worker-qualification`,
`worker-trends`, `worker-ia`, `worker-lifecycle` e `metricas`) só sobem após `condition: service_healthy`.

```bash
docker compose up -d --no-deps --force-recreate pgbouncer worker-qualification worker-trends worker-ia dashboard-ui celery-beat worker-lifecycle metricas
```

### Juiz de 2%

`MODELO_JUIZ` vazio, ou igual ao modelo da extração, deixa a rotina em `sem_juiz` e não chama
a API. Para ligar a auditoria, escolha outro modelo, rápido e barato, com raciocínio
analítico — um endpoint ou uma versão distinta do extrator. A mesma `GEMINI_API_KEY` do
`worker-ia` precisa de cota para esse modelo. O Beat só enfileira a cada cinco minutos; a
chamada roda na `ai_multimodal_queue`. Um HTTP 429 interrompe o lote, apaga as amostras
ainda sem parecer e não reagenda a tarefa, para o erro de cota não ocupar a fila da análise.

### Papel `lifecycle_writer` em um volume já existente

A partir da migração `009`, o `pipeline_writer` perde `DELETE` em `ofertas`; só o
`lifecycle_writer` (usado pelo `worker-lifecycle`) pode apagar linhas. Em um volume criado antes
dessa mudança, use a ordem de "Atualizar um volume já existente": recriar o `postgres` só
monta o `zz-lifecycle-role.sh` (ele não roda sozinho), a execução manual cria o papel, o
`apply-migrations.sh` aplica a `009` e o `docker compose up -d --build` recria o
`worker-lifecycle` já com `lifecycle_writer`. Se a atualização atravessar as 03:00, a expiração
daquela noite pode falhar sem apagar nada e roda de novo na noite seguinte.

`GEMINI_API_KEY` e as chaves do R2 podem ficar no `.env`. Para limitar o acesso por serviço,
um arquivo não vazio em `secrets/gemini/GEMINI_API_KEY` substitui a variável para o worker de
IA e o dashboard; arquivos homônimos em `secrets/r2/` substituem as variáveis para a
qualificação e o lifecycle. Arquivo ausente ou vazio mantém o `.env`. Crie os diretórios e
copie os valores antes de recriar os serviços, sem `down -v`:

```bash
mkdir -p secrets/gemini secrets/r2
printf '%s' "$GEMINI_API_KEY" > secrets/gemini/GEMINI_API_KEY
printf '%s' "$CLOUDFLARE_R2_SECRET_KEY" > secrets/r2/CLOUDFLARE_R2_SECRET_KEY
docker compose up -d --no-deps --force-recreate worker-qualification worker-ia worker-lifecycle dashboard-ui
```

A referência persistida é a chave `videos/<id>.mp4`. A URL de playback nasce no diálogo
e morre em 300 s (na exportação de imagens para a Shopify o TTL é de 6 h / `21600 s`). `CLOUDFLARE_R2_PUBLIC_URL` não entra mais na coluna. Objetos antigos
gravados como URL pública continuam legíveis: a chave é reconhecida dentro da URL e
assinada na leitura. O par `CLOUDFLARE_R2_ACCESS_KEY_PROXIMO` /
`CLOUDFLARE_R2_SECRET_KEY_PROXIMO` fica disponível para rotação; a assinatura usa o par
vigente. `infra/r2-deny-listbucket-anonimo.json` é só referência e não é aplicado na Cloudflare.

O painel e o Flower continuam em `127.0.0.1:8501` e `127.0.0.1:5555`. No Compose, o
`postgres` fica restrito a redes internas (`dados` e `db_painel`, sem saída externa), enquanto
o `dashboard-ui` fala com o banco pela rede interna `db_painel` e mantém a rede `painel` para
chamar `gemini-embedding-2` (busca semântica) sem compartilhar a rede `borda` com os workers
de raspagem. O painel usa conexões curtas por operação em `autocommit=False`, triagem atômica
e traz a simulação fiscal BR compacta (`src/margem_br.py`, comparando PF Remessa Conforme vs.
CNPJ/Fora PRC e repasse Meta Ads BR pós-pago). `infra/Caddyfile`
é uma camada opcional na frente desses binds, com os cabeçalhos de segurança. Ele não
sobe no `docker compose up`. O dashboard assina o vídeo com a secret key que o compose
já injeta em `dashboard-ui`; o volume `/run/secrets` desse serviço continua sendo o do Gemini.

## Busca semântica e paginação

Após entrar no dashboard, use a busca para descrever um nicho, promessa, gancho ou
necessidade. Cada envio de uma frase gera um embedding de consulta com
`gemini-embedding-2`; o botão **Carregar mais** reutiliza esse vetor e não chama o modelo
novamente. A listagem e a busca carregam dez ofertas por página, usando cursor em vez de
`OFFSET`.

Em um volume PostgreSQL já existente, aplique as migrações pendentes com:

```bash
./infra/apply-migrations.sh
```

O comando preserva `postgres_data`. Ele registra as versões novas e, se a migração `003`
ainda não tiver sido gravada, corrige status, score, margem e preço inválidos antes de criar
as constraints. A migração `006` concede `DELETE` em `ofertas` ao papel `pipeline_writer`; a
migração `009` revoga esse `DELETE`, pois a partir dela só o `lifecycle_writer` apaga linhas
(veja "Papel `lifecycle_writer` em um volume já existente" acima). A migração `019` acrescenta COGS, fornecedor e provas sociais; o detalhe está em "Preço da página, grupo e fornecedor".

## Ofertas com o mesmo vídeo

Uma oferta cujo vídeo (mesma URL no R2 ou mesmo hash do criativo) já foi analisado herda a
análise da irmã sem chamar o Gemini: transcrição, gancho, nicho, gatilho, objeções, ângulo e
embedding. Preço e margem ficam vazios, porque a irmã aponta para outra página de destino.
Quando a IA conclui uma oferta, as irmãs ainda pendentes recebem a análise na mesma
transação.

Ofertas herdadas antes dessa regra podem exibir o preço de outra loja. A consulta abaixo é
opcional, altera dados de produção e não roda automaticamente: ela limpa preço e margem das
concluídas que compartilham o texto analisado com uma irmã concluída mais antiga.

```bash
docker compose exec -T postgres psql -U spy_admin -d mineracao_fb -c "
UPDATE ofertas AS copia
SET preco_oferta_estimado = NULL, margem_estimada_pct = NULL
WHERE copia.status_qualificacao = 'concluido'
  AND (copia.preco_oferta_estimado IS NOT NULL OR copia.margem_estimada_pct IS NOT NULL)
  AND EXISTS (
    SELECT 1 FROM ofertas AS origem
    WHERE origem.id < copia.id
      AND origem.status_qualificacao = 'concluido'
      AND origem.embedding_texto_hash = copia.embedding_texto_hash
      AND (origem.url_video_r2 = copia.url_video_r2 OR origem.phash_criativo = copia.phash_criativo)
  );"
```

## Preço da página, grupo e fornecedor

A página de destino desta oferta é a fonte do preço de venda. A leitura aceita BRL ou USD e descarta valor ambíguo. O preço da irmã não é copiado.

Criativos do mesmo produto formam um grupo. A oferta mais antiga é a canônica (`oferta_canonica_id` nulo) e as outras apontam para ela. A triagem do grupo fica na canônica.

A revisão que roda a cada dois minutos também busca o fornecedor de até cinco canônicas que já tiveram o preço consultado. A imagem do criativo, ou a `og:image` da loja, vai para a busca pública do 1688 (CNY) e do AliExpress (USD). O 1688 prevalece. A página escolhida contribui com até cinco depoimentos de nota 5. A margem do modelo só vira cálculo quando a moeda da venda é a mesma do COGS. O contrato dessas etapas está em `docs/SKILLS_IA.md` e `docs/SDD.md`.

Em um volume que já existe, a migração `019_cogs_fornecedor_e_provas` cria essas colunas. Rode `./infra/apply-migrations.sh` antes de subir o worker novo.

## Google Trends (`worker-trends` e `029_google_trends.sql`)

O serviço `worker-trends` (`src/trends.py`) consome a fila dedicada `trends_queue` (`--concurrency=1`, sem credenciais de Gemini, R2 ou Shopify) e não bloqueia o avanço da oferta. O Beat agenda `tasks.qualification.consultar_trends` a cada 15 minutos (`crontab(minute="*/15")`).

- **Lote e cadência:** consulta até `2` ofertas canônicas por rodada (`LOTE = 2`), já concluídas, com `score > 40`, `venda_brl` e `fornecedor_consultado_em` preenchidos, `termos_busca` válido e `trends_consultado_em` nulo, aguardando `30 s` (`PAUSA_SEGUNDOS = 30`) entre consultas.
- **Série e selo:** consulta o primeiro termo via `pytrends` no Google Shopping Brasil (`geo="BR"`, `timeframe="today 12-m"`, `gprop="froogle"`, `retries=0`); se `froogle` retornar série vazia (não em `429`), aguarda pausa curta e faz fallback único para busca Web Brasil (`gprop=""`), classificando `trends_selo` em `em_alta`, `estavel` ou `sazonal` (`em_alta` prevalece sobre `sazonal`).
- **Tratamento de falhas:** HTTP `429` (`TooManyRequestsError`) interrompe o lote imediatamente **sem** gravar `trends_consultado_em`, deixando a oferta para o próximo agendamento; timeout, erro de rede ou série vazia gravam `trends_status = 'trends_indisponivel'` e seguem sem travar a fila.

## Avaliação de risco CDC/Meta (`030_risco_cdc_meta.sql`)

Na extração multimodal, o modelo preenche `nivel_risco` (`baixo`, `medio` ou `alto`; ofertas antigas permanecem `NULL`) e `alertas_risco` (`JSONB`, default `'[]'`) apenas quando há evidência concreta no criativo (`regulatorio`, `garantia_sem_lastro`, `alegacao_saude`, `atributo_pessoal`, `marca_copia`), e o validador recalcula `nivel_risco` a partir dos alertas encontrados. No painel Streamlit, o filtro padrão oculta ofertas de risco `alto` e exige confirmação explícita para exibi-las.

## Shopify: rascunho e token automático

O minerador fala só com a Shopify. O fluxo é: Minerador → produto em DRAFT na Shopify (preço, imagens e os 5 metafields `custom.*`) → uma pessoa revisa e muda para ACTIVE → a Shopify dispara o webhook `products/update` → o `next-dato` sincroniza o DatoCMS. O minerador não guarda segredo de webhook, DatoCMS nem URL do site.

No `.env`, configure (veja `.env.example`):

```
SHOPIFY_ADMIN_API_VERSION=2026-07
SHOPIFY_STORE_DOMAIN=sua-loja.myshopify.com
SHOPIFY_CLIENT_ID=...
SHOPIFY_API_SECRET_KEY=shpss_...
LOJA_DESTINO=shopify
```

O token Admin é obtido por OAuth `client_credentials` e renovado sozinho, dez minutos antes de expirar. Se `SHOPIFY_ADMIN_TOKEN` (`shpat_`) estiver definido, ele tem prioridade. `LOJA_SHOPIFY_DOMINIO` segue valendo como alternativa a `SHOPIFY_STORE_DOMAIN`, sempre validado para `https://*.myshopify.com` (sem userinfo, porta explícita ou redirects). As descrições passam por escape HTML e o fluxo GraphQL persiste `shopify_product_id` logo após `productCreate` para retomar variantes/metafields em caso de retry sem duplicar o rascunho. Só o `worker-lifecycle` recebe essas variáveis (`celery-beat` roda apenas o scheduler na rede `dados`). Depois de mudar o `.env`, reconstrua só ele: `docker compose up -d --no-deps --build worker-lifecycle`.

## Reavaliar as pendentes

Loja é reconhecida por plataforma (`shopify`, `yampi`, `cartpanda`...) ou por caminho de produto (`/products/`, `/produto/`, `/collections/`). Bilheteria e evento zeram o score. Instagram, WhatsApp e marketplace ficam no teto de 10. Para reaplicar essas regras às ofertas já capturadas e mandar um lote ao Gemini:

```bash
docker compose exec worker-qualification python -m src.reprocesso_funil --lote 50            # simulação
docker compose exec worker-qualification python -m src.reprocesso_funil --lote 50 --aplicar  # grava e despacha
```

A análise exige cota do Gemini. Na camada gratuita o limite é de 20 chamadas por dia por modelo; acima disso as tarefas voltam com erro 429.

## Expiração de ofertas fracas

Todos os dias, às 03:00, o `celery-beat` (scheduler puro em `dados`, com tarefas secundárias de IA controladas por `ATIVAR_TAREFAS_IA_SECUNDARIAS=false`) enfileira a tarefa e o `worker-lifecycle` (`--concurrency=2`) remove ofertas com score abaixo de 40
cuja última captura tem mais de 30 dias, em lotes curtos (`TAMANHO_LOTE_EXPIRACAO = 50`).
Dentro de uma transação curta no Postgres, a linha é relida sob lock (`FOR UPDATE SKIP LOCKED`),
as chaves exclusivas de mídia (não referenciadas por outra oferta) são coletadas e o `DELETE`
SQL recebe `commit()`. A exclusão no R2 acontece somente fora da transação (após o `commit()`),
com tratamento de erro isolado por chave: uma falha no R2 registra `warning` e continua removendo
as demais chaves sem desfazer o banco. Essa exclusão de mídia é irreversível.



## 🛠️ Comandos Úteis e Diagnóstico (Day-1 e Day-2)

* **Acessar Interfaces Locais:**
* **Dashboard Analítico:** [http://127.0.0.1:8501](http://127.0.0.1:8501)
* **Monitoramento Celery (Flower):** [http://127.0.0.1:5555](http://127.0.0.1:5555)


* **Iniciar a mineração (Windows):** o painel em [http://127.0.0.1:8501](http://127.0.0.1:8501) só filtra ofertas já analisadas. A varredura começa no PowerShell, na pasta do projeto, com o Rancher Desktop aberto. O script abre o Chrome na porta `9222` com `--remote-debugging-port=9222` e `--user-data-dir=C:\chrome-dev-profile`, garante a ponte `infra/cdp-bridge.ps1` (atualizando `CDP_BRIDGE_IP` no `.env`), leva a aba à Biblioteca de Anúncios (país BR, anúncios ativos, frase exata) e sobe somente o `ad-producer`.

```powershell
.\infra\minerar.ps1 -Term "skin care"
```

A conclusão aparece como `Varredura no ar: Modo Stealth ativado.` Enquanto o extrator estiver no ar, deixe essa aba da Biblioteca quieta: ele é quem controla a página. Para minerar outra palavra-chave depois, rode o mesmo comando com o termo novo; o script para o extrator atual, deixa o Chrome e a ponte no ar, troca a busca e sobe o extrator de novo.

* **Pausar a mineração:** para só o `ad-producer`. O Chrome, a ponte CDP e os workers continuam no ar.

```powershell
.\infra\minerar.ps1 -Pausar
```

* **Diagnóstico rápido do `ad-producer` (CDP):**
  - `ECONNRESET` em loop: o Chrome está fechado ou foi aberto sem `--remote-debugging-port=9222` e `--user-data-dir=C:\chrome-dev-profile`. Quando não estiver minerando, pause o extrator com `docker compose stop ad-producer`.
  - `aba_ausente`: abra e mantenha logada a aba da Biblioteca de Anúncios do Facebook nesse perfil dedicado (`C:\chrome-dev-profile`).

* **Verificar Logs do Extrator:**
```bash
docker compose logs -f ad-producer
```


* **Verificar filas do Celery no terminal:**
```bash
# Linux / bash
docker compose logs worker-ia worker-qualification worker-trends celery-beat | grep -E "boot steps|ready"
```
```powershell
# PowerShell
docker compose logs worker-ia worker-qualification worker-trends celery-beat | Select-String -Pattern "boot steps|ready"
```


* **Auditoria da memória do Redis (Prevenção de OOM, sem expor senha em `argv`/histórico):**
```bash
# Linux / bash
docker compose exec redis sh -c 'REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli info memory' | grep -E "maxmemory_human|maxmemory_policy"
```
```powershell
# PowerShell
docker compose exec redis sh -c 'REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli info memory' | Select-String -Pattern "maxmemory_human|maxmemory_policy"
```


* **Verificar banco de dados e índice Vetorial:**
```bash
docker compose exec postgres psql -U spy_admin -d mineracao_fb -c "\d ofertas"
```


* **Painel rápido de saúde e backup com teste de restore (Windows PowerShell 5.1):**
```powershell
.\infra\saude.ps1
.\infra\backup-db.ps1 -TestarRestore
```

* **Backup Manual do Banco fora do volume (seguro para binário em Linux e PowerShell 5.1):**
```bash
docker compose exec postgres pg_dump -U spy_admin -d mineracao_fb -Fc -b -v -f /tmp/backup_mineracao.dump
docker compose cp postgres:/tmp/backup_mineracao.dump ./backup_mineracao.dump
docker compose exec postgres rm -f /tmp/backup_mineracao.dump
```

Teste o restore periodicamente em uma base descartável (`pg_restore`) para confirmar que o arquivo `.dump` está íntegro e recuperável.



## Sessão do navegador

O aquecimento continua manual. O producer não abre perfil, não simula carrinho e não troca de conta. A pessoa usa o navegador que ela mesma abriu.

* **D1 a D3:** A pessoa cadastra a conta no IP móvel e navega por conta própria, com o perfil isolado no anti-detect.
* **D4 e D5:** A pessoa visita as lojas do nicho no mesmo navegador. O software não clica em carrinho nem abandona checkout.
* **D7 em diante:** No Windows, `.\infra\minerar.ps1 -Term "..."` abre o Chrome de depuração, sobe `infra/cdp-bridge.ps1` (escutando apenas no adaptador virtual WSL/Rancher e restringindo origens a `Loopback` + sub-rede exata desse adaptador, recusando LAN/Wi-Fi), posiciona a Biblioteca e sobe o extrator. O `ad-producer` só lê essa aba. Se ela some ou a sessão cai no login, ele grava `sessao:estado` e para de publicar. A retomada é humana.

O que o código faz e o que continua manual está em `docs/FRONTEIRAS.md`.
