# Changelog

## [0.10.0](https://github.com/ezequiel-da-silva/Product-mining/compare/v0.9.0...v0.10.0) (2026-12-22)


### Features

* add new agent skills and update contributing guidelines ([40fdd6f](https://github.com/ezequiel-da-silva/Product-mining/commit/40fdd6f746c6953196f4a89af9557d337a5d169b))
* add tipo_angulo field and related functionality ([7dc0cbf](https://github.com/ezequiel-da-silva/Product-mining/commit/7dc0cbf2c5d1cb22a45233bc08bd2a9ee8ea0c30))
* **cogs:** add manual COGS flow, ATIVAR_SOURCING_HTTP flag, and niche freight seed ([ab669f5](https://github.com/ezequiel-da-silva/Product-mining/commit/ab669f58d6eb3d34c57e28f2cf8d9d0b66ab779d))
* **dash,infra:** add BR fiscal simulation calculator, Google Trends fallback, and container isolation ([3361b32](https://github.com/ezequiel-da-silva/Product-mining/commit/3361b32908c7c421081652ff514c51148a1b83af))
* enhance ofertas schema and Shopify integration ([b6a746a](https://github.com/ezequiel-da-silva/Product-mining/commit/b6a746a72bba74ed3aeda305179ef02774fdcc54))
* enhance Shopify integration and add reprocessing functionality ([ca66dc7](https://github.com/ezequiel-da-silva/Product-mining/commit/ca66dc737c398dddeae9f9fcb15dc92c2bcc95ed))
* implement risk assessment features in ofertas schema ([f9d1a87](https://github.com/ezequiel-da-silva/Product-mining/commit/f9d1a871a8ad8443a3e74274c00bb984b179b34f))
* integrate Google Trends functionality into ofertas schema ([b9aa5b8](https://github.com/ezequiel-da-silva/Product-mining/commit/b9aa5b8d1053a17263cae5982fabf2b5c081028f))
* **p2:** add R2 orphan reconciliation, vezes_visto counter, ML connector and runbook ([e360a98](https://github.com/ezequiel-da-silva/Product-mining/commit/e360a98b116e6f9e0a75e250bb17ef386436c3fd))
* **p2b:** calibrate trends persistence rules, add assisted sourcing links and group domain count ([ff2a741](https://github.com/ezequiel-da-silva/Product-mining/commit/ff2a7417252cd6bdd6afad64921f0b0ed43dc51c))


### Bug Fixes

* improve error handling, HTML escaping, and Redis security in workers and exporters ([52f77fb](https://github.com/ezequiel-da-silva/Product-mining/commit/52f77fb9a448d9ca2177839616d3208ba939e7b4))
* **ops:** pause secondary AI beat tasks, add embedding backfill, refine egress breaker ([a6da309](https://github.com/ezequiel-da-silva/Product-mining/commit/a6da3096794bf1d17946b61863195056af9d9aba))
* **pipeline:** persist REST Shopify draft ID, complement CNY parity, stop empty scrolls, and filter URL noise ([b37f91f](https://github.com/ezequiel-da-silva/Product-mining/commit/b37f91f6393c61bf4940f12b59a67bce210b3f25))
* use explicit boolean parameter for `dados_comerciais_ausentes` in worker_ia ([c2bae71](https://github.com/ezequiel-da-silva/Product-mining/commit/c2bae71f8b183bbc4cf019622b3bbff3b23f6a49))

## [0.9.0](https://github.com/ezequiel-da-silva/Product-mining/compare/v0.8.1...v0.9.0) (2026-11-09)


### Features

* pausa sessão e egress e grava a margem líquida ([#17](https://github.com/ezequiel-da-silva/Product-mining/issues/17)) ([e91ea1b](https://github.com/ezequiel-da-silva/Product-mining/commit/e91ea1b3268d543f935a3f819d82867653c13db2))


### Bug Fixes

* acha o userlist do PgBouncer pela raiz do repositório ([#19](https://github.com/ezequiel-da-silva/Product-mining/issues/19)) ([2ab806d](https://github.com/ezequiel-da-silva/Product-mining/commit/2ab806d729287cc4a5f3bded5bccb44cd25b5a9a))

## [0.8.1](https://github.com/ezequiel-da-silva/Product-mining/compare/v0.8.0...v0.8.1) (2026-11-05)


### Bug Fixes

* recarrega o userlist na rotação e corta o juiz em 429 ([#14](https://github.com/ezequiel-da-silva/Product-mining/issues/14)) ([d56a35e](https://github.com/ezequiel-da-silva/Product-mining/commit/d56a35e900f4443936e1204a1c2a2263fbcd0a1c))

## [0.8.0](https://github.com/ezequiel-da-silva/Product-mining/compare/v0.7.0...v0.8.0) (2026-11-05)


### Features

* separa a rede, segura o egress e recupera o evento órfão ([1021343](https://github.com/ezequiel-da-silva/Product-mining/commit/1021343f244a1b74c428ccfe40e1a9dd368f3bd5))
* separa a rede, segura o egress e recupera o evento órfão ([77bd514](https://github.com/ezequiel-da-silva/Product-mining/commit/77bd514f349bb251ead4d877d001978832f8bcd8))

## [0.7.0](https://github.com/ezequiel-da-silva/Product-mining/compare/v0.6.0...v0.7.0) (2026-11-05)


### Features

* classifica cloaking, Shopify e paridade em BRL ([1a85770](https://github.com/ezequiel-da-silva/Product-mining/commit/1a85770aca87852af1536d8141b9e2f06a1f9eb5))
* fecha o painel, o proxy opcional e a regressão de prompt ([f190e7a](https://github.com/ezequiel-da-silva/Product-mining/commit/f190e7ab52ed28061097d2510af36ef4468c9181))
* persiste a DLQ de IA e reprocessa pela tabela ([c0fd0f5](https://github.com/ezequiel-da-silva/Product-mining/commit/c0fd0f556b837177d690d73a7f9496f2116fadf8))
* registra falha de IA, preço, câmbio e partições ([ba108c7](https://github.com/ezequiel-da-silva/Product-mining/commit/ba108c704a4433abc96ba5cccd1d2073daf29397))


### Bug Fixes

* grava a chave do R2 e assina só na leitura ([94a9477](https://github.com/ezequiel-da-silva/Product-mining/commit/94a947720891d86bcd6ff81126d514e67140336e))
* prende a sessão CDP na aba da Biblioteca ([df92c49](https://github.com/ezequiel-da-silva/Product-mining/commit/df92c49e13e06a68ae1a38aac1de195672841a97))
* torna tests/avaliacao um pacote para o pytest do CI ([9a1f3ab](https://github.com/ezequiel-da-silva/Product-mining/commit/9a1f3ab41f550ad4e53990dd298ad0fd91954be9))

## [0.6.0](https://github.com/ezequiel-da-silva/Product-mining/compare/v0.5.0...v0.6.0) (2026-11-05)


### Features

* source factory cost and five-star reviews ([43f661a](https://github.com/ezequiel-da-silva/Product-mining/commit/43f661a4e5e2aa5ae03ae22e608ce7cff1b4483f))

## [0.5.0](https://github.com/ezequiel-da-silva/Product-mining/compare/v0.4.1...v0.5.0) (2026-11-05)


### Features

* introduce angle generation and grouping for offers ([f28065a](https://github.com/ezequiel-da-silva/Product-mining/commit/f28065a85c938030281945bacf39036b812613b4))


### Bug Fixes

* unblock the 0.5.0 quality and migration checks ([#8](https://github.com/ezequiel-da-silva/Product-mining/issues/8)) ([808981d](https://github.com/ezequiel-da-silva/Product-mining/commit/808981d2a8ef3892665985b99698cab1d0905190))

## [0.4.1](https://github.com/ezequiel-da-silva/Product-mining/compare/v0.4.0...v0.4.1) (2026-10-30)


### Bug Fixes

* decay stale scores and drain the nightly cleanup ([dbf5bf2](https://github.com/ezequiel-da-silva/Product-mining/commit/dbf5bf27ebccaf6ef4631073a2765a8d0d2fb3ac))
* mark the fixed ffmpeg argv for Bandit ([f884dd5](https://github.com/ezequiel-da-silva/Product-mining/commit/f884dd5db3cb5d13c9a70efc97964fbb0973f79e))
* match near-duplicate creatives with a perceptual hash ([b9f1b89](https://github.com/ezequiel-da-silva/Product-mining/commit/b9f1b894ee5f3b25f6b4d39d1879eb10bfd841b7))
* narrow grants and sign videos only at playback ([834ad48](https://github.com/ezequiel-da-silva/Product-mining/commit/834ad48ff1873edff2988119bc571a9f536f6800))
* open landing fetches on the already validated IP ([281a9ee](https://github.com/ezequiel-da-silva/Product-mining/commit/281a9eedcd8eb1c34cb7392afbfaf2cdb72cf0a8))
* price AI tokens, partition completed embeddings, and queue dead letters ([968f0c1](https://github.com/ezequiel-da-silva/Product-mining/commit/968f0c1f1ecda5927de3a46caf17ed028ca05b54))
* reject ambiguous prices and store the currency ([9a385be](https://github.com/ezequiel-da-silva/Product-mining/commit/9a385be07a46776983f7acd971df615d84da156d))
* render stored niche and angle titles as text ([b58e469](https://github.com/ezequiel-da-silva/Product-mining/commit/b58e4690480077bfe16a90f623b237617baf41ef))
* triage cards from the keyboard and announce the list ([3be51ed](https://github.com/ezequiel-da-silva/Product-mining/commit/3be51edc0f1eb3c19ca6bcf63accd830f6cfef0c))

## [0.4.0](https://github.com/ezequiel-da-silva/Product-mining/compare/v0.3.0...v0.4.0) (2026-10-29)


### Features

* label estimated margins and name each offer button ([#5](https://github.com/ezequiel-da-silva/Product-mining/issues/5)) ([f83a05f](https://github.com/ezequiel-da-silva/Product-mining/commit/f83a05ff04f7323ab0292916e680f19a57e29239))


### Bug Fixes

* warn on insecure store links and cap embedding searches ([c16dc06](https://github.com/ezequiel-da-silva/Product-mining/commit/c16dc06db2bf406e0aa5270d088a76500eb5b7a7))

## [0.3.0](https://github.com/ezequiel-da-silva/Product-mining/compare/v0.2.0...v0.3.0) (2026-10-29)


### Features

* catalog niches and grant triage writes to the panel ([8530478](https://github.com/ezequiel-da-silva/Product-mining/commit/85304781291158837fca5c9285bc11a65967ef93))
* qualify each landing page before closing an offer ([#2](https://github.com/ezequiel-da-silva/Product-mining/issues/2)) ([0c60cfb](https://github.com/ezequiel-da-silva/Product-mining/commit/0c60cfbfc2b551460b1a74c5cc553029b80352d3))


### Bug Fixes

* align CI lint and migration database user ([98e3965](https://github.com/ezequiel-da-silva/Product-mining/commit/98e3965f7663d3d6444a01ccb2b767f6fb061e21))

## [0.2.0](https://github.com/ezequiel-da-silva/Product-mining/compare/v0.1.0...v0.2.0) (2026-10-28)


### Features

* Add .gitignore for Python and environment files ([979cdc3](https://github.com/ezequiel-da-silva/Product-mining/commit/979cdc3b1ac738f223db5950207eca1d7c1671f9))
* Add CI workflow for Python linting and testing ([220e6a6](https://github.com/ezequiel-da-silva/Product-mining/commit/220e6a6675e0505a68a079f7f8fa5cb247d0d958))
* Add conventional-pre-commit hook to config ([5aad409](https://github.com/ezequiel-da-silva/Product-mining/commit/5aad409a54c9bf898deff25c8a971f2699c9ce51))
* Add GitHub Actions workflow for Python security audit ([7061331](https://github.com/ezequiel-da-silva/Product-mining/commit/7061331d560d772d950bbf1946a8e63283f4f3c0))
* Add LIFECYCLE_DB_PASSWORD to .env.example ([b96ec13](https://github.com/ezequiel-da-silva/Product-mining/commit/b96ec1328db09a6b95551101f30bca6f7166b1ce))
* Add migrations check workflow to GitHub Actions ([84a9539](https://github.com/ezequiel-da-silva/Product-mining/commit/84a953986759c5b6137f0f71ba8f1ef24a8685d3))
* add normalization function and enhance worker qualification logic ([8bd7155](https://github.com/ezequiel-da-silva/Product-mining/commit/8bd715565836bb1414213eeb4f8dbd4de245a3af))
* Add pre-commit hooks for code quality checks ([5d9103a](https://github.com/ezequiel-da-silva/Product-mining/commit/5d9103a0a9ae47f4ee734378d95d968ca3387cf7))
* Add release manifest for version 0.1.0 ([fa7ba10](https://github.com/ezequiel-da-silva/Product-mining/commit/fa7ba10f5302d21a64d79520be1804b0c0107415))
* Add schema comparison step in migrations check workflow ([f37cdee](https://github.com/ezequiel-da-silva/Product-mining/commit/f37cdee70612463a3c50ccfaa0e2746f0d63a8b4))
* create .env.example with configuration settings ([23d0fde](https://github.com/ezequiel-da-silva/Product-mining/commit/23d0fde16a099a2797d70dd68c73efcf2da8ad88))
* Create pull request template for contributions ([1fe279d](https://github.com/ezequiel-da-silva/Product-mining/commit/1fe279dac6c7823188a06b4aca4832de64b224e3))
* Create release.yml for automated release process ([d51f283](https://github.com/ezequiel-da-silva/Product-mining/commit/d51f28393cc12dbf3d13b33e857c00fa1565a97b))
* enhance configuration for secrets management and lifecycle processing ([f6a571f](https://github.com/ezequiel-da-silva/Product-mining/commit/f6a571f983d88d925acef80e4429a551f72c22d2))
* enhance dashboard functionality with session management and filtering options ([8db4275](https://github.com/ezequiel-da-silva/Product-mining/commit/8db427540ad52e489cf54dbd3dfc743d1e6b9aee))
* enhance database role management and migration handling ([2a145c9](https://github.com/ezequiel-da-silva/Product-mining/commit/2a145c9cc12bea033ed72089d0ee38a627fb17f0))
* Enhance migrations-check workflow with new roles ([b96aa51](https://github.com/ezequiel-da-silva/Product-mining/commit/b96aa51709744c0036b8edba9fcd77ac097fbb06))
* enhance offer analysis and token management in worker IA ([b2d1618](https://github.com/ezequiel-da-silva/Product-mining/commit/b2d16186bbc95c1596b48a78703c609ecca98c86))
* enhance pre-commit configuration and worker error handling ([d04f6ca](https://github.com/ezequiel-da-silva/Product-mining/commit/d04f6ca9948d61659bd615289e3c7cd7b17f3612))
* enhance worker qualification logic with new scoring and enrichment features ([b418623](https://github.com/ezequiel-da-silva/Product-mining/commit/b418623f40531d0f615bde8640cf4b832e7e797d))
* initial product mining framework ([093eb7c](https://github.com/ezequiel-da-silva/Product-mining/commit/093eb7c5e5b1cdea9e08ae0f2a9a5a58f301dd81))
* refactor SQL query formatting and update test imports for consistency ([2f2aedd](https://github.com/ezequiel-da-silva/Product-mining/commit/2f2aeddd3f312eb1a46db55b301942cfc167ccd0))
* update .env.example and docker-compose.yml for improved configuration and connectivity ([cf19ea5](https://github.com/ezequiel-da-silva/Product-mining/commit/cf19ea50eee5d9c55ef60920ad247270af30e061))
* update AI model version in configuration files ([265ee8a](https://github.com/ezequiel-da-silva/Product-mining/commit/265ee8aa3b606ceace6aafe51668ef432890adac))
* update project configuration and enhance logging ([3406a8a](https://github.com/ezequiel-da-silva/Product-mining/commit/3406a8a3979656ca2c9a41668c7b388c153ffecc))
* update setuptools version for security fix and adjust test assertions ([876c085](https://github.com/ezequiel-da-silva/Product-mining/commit/876c085770238086b5f3dd42f1faf183b6ae9724))
* update Streamlit version and simplify logging in producer ([a1cb03a](https://github.com/ezequiel-da-silva/Product-mining/commit/a1cb03a4260dcaa76bc801fefd42635fa34aa5e5))


### Bug Fixes

* Add optional environment variables for Gemini and Cloudflare R2 ([3026b8e](https://github.com/ezequiel-da-silva/Product-mining/commit/3026b8ee2e319cf5cdc95a6d5baa34d7e47ee688))
* Update .gitignore to include gemini and r2 ([566ffdd](https://github.com/ezequiel-da-silva/Product-mining/commit/566ffdd1c34fb1ca2ec1879e251030582cfb7225))
