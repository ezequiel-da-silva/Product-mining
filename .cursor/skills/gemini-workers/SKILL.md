---
name: gemini-workers
description: Mantém o contrato Gemini de extração e ângulo, o cache de embedding, o juiz de 2% e a dead letter. Use ao editar src/worker_ia.py, src/ia/offer_generator.py, src/ia/offer_auditor_judge.py, src/reprocesso_ia.py, prompts/, schemas.py ou docs/SKILLS_IA.md.
---

# Workers Gemini

`prompts/` é o contrato do modelo, não skill de código. QA manual da extração e do ângulo fica em `docs/AGENT_EVALUATION.md`.

## Invariantes

- Campo novo em `AnaliseAnuncioSchema` ou `GeracaoAnguloSchema` exige a mesma regra no prompt e em `docs/SKILLS_IA.md`. Os três mudam no mesmo commit.
- Extração: `prompts/system_persona.yaml` chave `instruction`, `prompts/extracao_vsl.jinja`, modelo `gemini-3.8-flash`, temperatura 0,2, `thinking_budget` 0. Mídia: primeiros 30 s do vídeo no R2. Copy cortada em 2.000 caracteres.
- Ângulo: chave `angulo_instruction`, `prompts/angulo_ab.jinja`, um ângulo para oferta canônica em triagem `testando` ainda sem ângulo. Não inventa preço, depoimento nem fornecedor.
- `nicho_canonico` encaixa sinônimo já pago no catálogo. Sem match, grava `Outros` e o texto original em `sub_nicho`. O worker não chama o modelo de novo para corrigir nicho.
- Preço só com moeda BRL ou USD dita no vídeo ou na copy. `margem_estimada_pct` é estimativa de sourcing, não COGS medido.
- `termos_busca` traz 1 ou 2 nomes curtos para o Google Shopping, sem URL. O Trends não roda no Gemini.
- `nivel_risco` e `alertas_risco` (CDC/reguladores/Meta) só com evidência concreta; o validador recalcula o nível.
- Se o Jinja não estiver no disco, o worker usa o roteiro embutido em `_obter_prompt_final`. Mantenha os dois alinhados.
- Embedding 768d (`gemini-embedding-2`) reutiliza o vetor quando o hash do texto já existe. Isso não é context cache.
- Resposta que não valida o schema não volta para a fila multimodal. O payload pago fica na tabela `falha_ia_definitiva` e sai por `reprocessar_falha_da_tabela` ou pela CLI de recuperação em `src/reprocesso_ia.py`.
- Erros HTTP do Gemini (`src/worker_ia.py`): `_erro_permanente` marca apenas `4xx` definitivos (`400 <= codigo < 500` e `codigo != 429`); `5xx` e `429` são transitórios (retry). Em `gerar_angulos_em_teste`, HTTP `429` interrompe o lote imediatamente (`_cota_esgotada`).
- `MODELO_JUIZ` vazio ou igual ao modelo da extração responde `sem_juiz` e não chama a API. Com outro modelo, amostra 2% das conclusões do dia na `ai_multimodal_queue`. HTTP 429 interrompe o lote, apaga amostras ainda sem parecer e não reagenda. O Beat só enfileira.
- `triagem_local` só entra se `MODELO_TRIAGEM_PATH` aponta para um arquivo. Confiança ≥ 0,90 em `generico` ou rótulo fora do catálogo descarta local e não entra na fila. Abaixo disso, segue para o Gemini.

## Mapa

- `src/worker_ia.py` — extração, ângulo, embedding, juiz, dead letter
- `src/ia/offer_generator.py` — peças de copy da canônica (`thinking_budget` 0)
- `src/ia/offer_auditor_judge.py` — parecer do juiz
- `schemas.py` — `AnaliseAnuncioSchema`, `GeracaoAnguloSchema`, `nicho_canonico`

## Ler agora

- `docs/SKILLS_IA.md` por inteiro antes de mudar prompt ou schema
- `docs/FRONTEIRAS.md` §4
- `docs/AGENT_EVALUATION.md` se a mudança altera o que um humano confere na amostra

## Não implementar

COGS, fornecedor ou depoimento dentro do prompt. Context cache do Gemini. Segunda chamada para "corrigir" nicho. Reenfileirar payload inválido na fila multimodal.
