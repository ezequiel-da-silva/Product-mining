"""Classe da falha, revalidação do texto já pago e recuperação sem chamada de geração."""

from __future__ import annotations

import argparse
import json
import logging

from pydantic import ValidationError
from schemas import AnaliseAnuncioSchema, nicho_canonico

logger = logging.getLogger(__name__)

SQL_CANDIDATAS_AMBIGUOUS = """
SELECT DISTINCT ON (f.oferta_id)
    f.id AS falha_id,
    f.oferta_id,
    f.analise,
    f.uso_tokens,
    o.status_qualificacao,
    COUNT(*) OVER (PARTITION BY f.oferta_id) AS linhas_da_oferta
FROM falha_ia_definitiva AS f
JOIN ofertas AS o ON o.id = f.oferta_id
WHERE f.erro LIKE 'AmbiguousParameter%%'
  AND f.estado = 'esgotada'
  AND f.analise IS NOT NULL
ORDER BY f.oferta_id, f.id DESC
"""

SQL_RESOLVER_FALHAS_AMBIGUOUS = """
UPDATE falha_ia_definitiva
SET estado = 'resolvida',
    reprocessado_em = CURRENT_TIMESTAMP
WHERE oferta_id = %(oferta_id)s
  AND erro LIKE 'AmbiguousParameter%%'
  AND estado = 'esgotada'
  AND analise IS NOT NULL
"""

SQL_TOTAL_SEM_EMBEDDING = """
SELECT COUNT(*) AS total
FROM ofertas
WHERE status_qualificacao = 'concluido'
  AND embedding_analise IS NULL
"""

SQL_LOTE_SEM_EMBEDDING = """
SELECT id, transcricao_video, nicho, sub_nicho, gatilho_mental, gancho_3s, embedding_texto_hash
FROM ofertas
WHERE status_qualificacao = 'concluido'
  AND embedding_analise IS NULL
ORDER BY id
LIMIT %(lote)s
"""

SQL_GRAVAR_EMBEDDING_OFERTA = """
UPDATE ofertas
SET embedding_analise = %(embedding)s::vector,
    embedding_texto_hash = %(texto_hash)s
WHERE id = %(id)s
  AND status_qualificacao = 'concluido'
  AND embedding_analise IS NULL
"""


def classe_da_excecao(erro: BaseException) -> str:
    """JSON inválido e validação são estruturais. O resto que esgota retry é transporte."""
    if isinstance(erro, (json.JSONDecodeError, ValidationError, ValueError)):
        return "estrutural"
    return "transporte"


def enquadrar_nicho(dados: dict) -> dict:
    """Encaixa texto livre já pago no catálogo, sem nova chamada ao modelo."""
    ajustado = dict(dados)
    bruto = str(ajustado.get("nicho") or "").strip()
    canonico = nicho_canonico(bruto)
    if canonico:
        ajustado["nicho"] = canonico
        if canonico != "Outros":
            ajustado["sub_nicho"] = None
        return ajustado
    if bruto:
        sub = str(ajustado.get("sub_nicho") or "").strip() or bruto
        ajustado["nicho"] = "Outros"
        ajustado["sub_nicho"] = sub[:100]
    return ajustado


def revalidar_texto(texto: object) -> dict | None:
    """Relê a resposta bruta. Não chama o Gemini."""
    if not isinstance(texto, str) or not texto.strip():
        return None
    try:
        dados = json.loads(texto)
    except json.JSONDecodeError:
        return None
    return normalizar_analise_salva(dados)


def normalizar_analise_salva(analise: object) -> dict | None:
    """Revalida JSON/dict já pago com defaults seguros de AnaliseAnuncioSchema."""
    if isinstance(analise, str):
        if not analise.strip():
            return None
        try:
            analise = json.loads(analise)
        except json.JSONDecodeError:
            return None
    if not isinstance(analise, dict):
        return None
    preparado = enquadrar_nicho(analise)
    sem_termos = not preparado.get("termos_busca")
    if sem_termos:
        preparado["termos_busca"] = ["produto"]
    try:
        validado = AnaliseAnuncioSchema(**preparado).model_dump()
    except ValidationError:
        return None
    if sem_termos:
        validado["termos_busca"] = []
    return validado


def _marcar_falhas_resolvidas(cur, oferta_id: int) -> int:
    cur.execute(SQL_RESOLVER_FALHAS_AMBIGUOUS, {"oferta_id": oferta_id})
    return int(cur.rowcount or 0)


def _resolver_em_banco(pool, oferta_id: int) -> int:
    with pool.connection() as conn:
        with conn.cursor() as cur:
            resolvidas = _marcar_falhas_resolvidas(cur, oferta_id)
        conn.commit()
    return resolvidas


def _obter_embedding_recuperacao(
    worker,
    oferta_id: int,
    dados: dict,
    *,
    gerar_embedding: bool,
) -> tuple[list[float] | None, bool, bool]:
    """Busca embedding no cache do Postgres; só chama API se gerar_embedding=True."""
    texto_hash = worker._hash_texto_embedding(worker._texto_embedding(dados))
    vetor = worker._embedding_em_cache(texto_hash, oferta_id)
    if vetor is not None:
        return vetor, True, False
    if not gerar_embedding:
        return None, False, False
    return worker._obter_vetor_embedding(oferta_id, dados), False, True


def _normalizar_uso_tokens(uso: object) -> dict | None:
    if isinstance(uso, str):
        try:
            uso = json.loads(uso)
        except json.JSONDecodeError:
            return None
    return uso if isinstance(uso, dict) else None


def _aplicar_candidata(
    worker,
    pool,
    oferta_id: int,
    dados: dict,
    uso_bruto: object,
    resumo: dict,
    *,
    gerar_embedding: bool,
) -> None:
    estado, _restante, token = worker._reservar_oferta_para_processamento(oferta_id)
    if estado == "completed":
        resumo["ja_concluidas"] += 1
        resumo["linhas_resolvidas"] += _resolver_em_banco(pool, oferta_id)
        return
    if estado != "reserved" or not token:
        resumo["ignoradas"] += 1
        return

    try:
        vetor, veio_cache, gerado = _obter_embedding_recuperacao(
            worker,
            oferta_id,
            dados,
            gerar_embedding=gerar_embedding,
        )
        if veio_cache:
            resumo["embeddings_em_cache"] += 1
        elif gerado:
            resumo["embeddings_gerados"] += 1
        else:
            resumo["sem_embedding"] += 1

        persistida = worker.persistir_resultado_ia(
            oferta_id,
            dados,
            vetor,
            token,
            _normalizar_uso_tokens(uso_bruto),
        )
        if not persistida:
            resumo["ignoradas"] += 1
            worker._liberar_reserva_erro(oferta_id, token, False)
            return
        resumo["recuperadas"] += 1
        resumo["linhas_resolvidas"] += _resolver_em_banco(pool, oferta_id)
    except Exception:
        logger.exception("[Oferta %s] Falha ao recuperar oferta de AmbiguousParameter.", oferta_id)
        worker._liberar_reserva_erro(oferta_id, token, False)
        resumo["ignoradas"] += 1


def recuperar_ofertas_ambiguous_parameter(
    *,
    aplicar: bool = False,
    gerar_embedding: bool = False,
) -> dict:
    """Recupera ofertas presas em falha_ia_definitiva por AmbiguousParameter sem generate_content."""
    import src.worker_ia as worker

    pool = worker.get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(SQL_CANDIDATAS_AMBIGUOUS)
            candidatas = [linha for linha in cur.fetchall() if isinstance(linha, dict)]
        conn.commit()

    resumo = {
        "modo": "aplicar" if aplicar else "dry_run",
        "gerar_embedding": gerar_embedding,
        "ofertas_encontradas": len(candidatas),
        "linhas_encontradas": sum(int(item.get("linhas_da_oferta") or 1) for item in candidatas),
        "ofertas_duplicadas": sum(1 for item in candidatas if int(item.get("linhas_da_oferta") or 1) > 1),
        "recuperadas": 0,
        "ja_concluidas": 0,
        "linhas_resolvidas": 0,
        "embeddings_em_cache": 0,
        "embeddings_gerados": 0,
        "sem_embedding": 0,
        "invalidas": 0,
        "ignoradas": 0,
    }

    for item in candidatas:
        oferta_id = int(item["oferta_id"])
        dados = normalizar_analise_salva(item.get("analise"))
        if dados is None:
            resumo["invalidas"] += 1
            logger.warning("[Oferta %s] Análise salva em falha_ia_definitiva inválida.", oferta_id)
            continue

        if item.get("status_qualificacao") == "concluido":
            resumo["ja_concluidas"] += 1
            if aplicar:
                resumo["linhas_resolvidas"] += _resolver_em_banco(pool, oferta_id)
            continue

        if not aplicar:
            texto_hash = worker._hash_texto_embedding(worker._texto_embedding(dados))
            chave = (
                "embeddings_em_cache"
                if worker._embedding_em_cache(texto_hash, oferta_id) is not None
                else "sem_embedding"
            )
            resumo[chave] += 1
            continue

        _aplicar_candidata(
            worker,
            pool,
            oferta_id,
            dados,
            item.get("uso_tokens"),
            resumo,
            gerar_embedding=gerar_embedding,
        )

    return resumo


def _eh_rate_limit_429(erro: BaseException) -> bool:
    for atributo in ("code", "status_code"):
        if getattr(erro, atributo, None) == 429:
            return True
    mensagem = str(erro)
    return "429" in mensagem or "RESOURCE_EXHAUSTED" in mensagem


def _gravar_embedding_oferta(pool, oferta_id: int, vetor: list[float], texto_hash: str) -> bool:
    embedding_str = f"[{','.join(map(str, vetor))}]"
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                SQL_GRAVAR_EMBEDDING_OFERTA,
                {"embedding": embedding_str, "texto_hash": texto_hash, "id": oferta_id},
            )
            atualizada = cur.rowcount == 1
        conn.commit()
    return atualizada


def _dados_texto_embedding(linha: dict) -> dict | None:
    transcricao = str(linha.get("transcricao_video") or "").strip()
    nicho = str(linha.get("nicho") or "").strip()
    gatilho = str(linha.get("gatilho_mental") or "").strip()
    gancho = str(linha.get("gancho_3s") or "").strip()
    if not any((transcricao, nicho, gatilho, gancho)):
        return None
    return {
        "transcricao_video": transcricao,
        "nicho": nicho,
        "sub_nicho": linha.get("sub_nicho"),
        "gatilho_mental": gatilho,
        "gancho_3s": gancho,
    }


def _processar_backfill_linha(
    worker,
    pool,
    linha: dict,
    resumo: dict,
    *,
    aplicar: bool,
) -> bool:
    oferta_id = int(linha["id"])
    dados = _dados_texto_embedding(linha)
    if dados is None:
        resumo["invalidas"] += 1
        return True

    texto_hash = worker._hash_texto_embedding(worker._texto_embedding(dados))
    vetor_cache = worker._embedding_em_cache(texto_hash, oferta_id)
    if not aplicar:
        chave = "embeddings_em_cache" if vetor_cache is not None else "sem_cache"
        resumo[chave] += 1
        return True

    if vetor_cache is not None:
        vetor = vetor_cache
        resumo["embeddings_em_cache"] += 1
    else:
        try:
            vetor = worker._obter_vetor_embedding(oferta_id, dados)
        except Exception as erro:
            if _eh_rate_limit_429(erro):
                resumo["parou_por_429"] = True
                logger.warning(
                    "[Oferta %s] HTTP 429 ao gerar embedding no backfill; lote interrompido sem afetar linhas já gravadas.",
                    oferta_id,
                )
                return False
            logger.exception("[Oferta %s] Falha ao gerar embedding no backfill.", oferta_id)
            resumo["falhas"] += 1
            return True
        resumo["embeddings_gerados"] += 1

    if _gravar_embedding_oferta(pool, oferta_id, vetor, texto_hash):
        resumo["atualizadas"] += 1
    else:
        resumo["ignoradas"] += 1
    return True


def backfill_embeddings_concluidas(*, aplicar: bool = False, lote: int = 50) -> dict:
    """Preenche embedding_analise de ofertas concluídas sem vetor (0 chamadas a generate_content)."""
    import src.worker_ia as worker

    limite = max(1, int(lote))
    pool = worker.get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(SQL_TOTAL_SEM_EMBEDDING)
            total_row = cur.fetchone() or {}
            cur.execute(SQL_LOTE_SEM_EMBEDDING, {"lote": limite})
            linhas = [item for item in cur.fetchall() if isinstance(item, dict)]
        conn.commit()

    resumo = {
        "modo": "aplicar" if aplicar else "dry_run",
        "lote": limite,
        "total_sem_embedding": int(total_row.get("total") or 0),
        "selecionadas": len(linhas),
        "atualizadas": 0,
        "embeddings_em_cache": 0,
        "embeddings_gerados": 0,
        "sem_cache": 0,
        "invalidas": 0,
        "ignoradas": 0,
        "falhas": 0,
        "parou_por_429": False,
    }

    for linha in linhas:
        if not _processar_backfill_linha(worker, pool, linha, resumo, aplicar=aplicar):
            break

    return resumo


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Recupera ofertas presas por AmbiguousParameter ou executa backfill de embeddings sem generate_content."
    )
    parser.add_argument(
        "--backfill-embeddings",
        action="store_true",
        help="Seleciona ofertas concluídas com embedding_analise IS NULL e gera/reaproveita embeddings.",
    )
    parser.add_argument(
        "--lote",
        type=int,
        default=50,
        help="Tamanho do lote no modo --backfill-embeddings (padrão: 50).",
    )
    parser.add_argument(
        "--aplicar",
        action="store_true",
        help="Persiste as alterações no Postgres (sem esta flag executa em dry-run).",
    )
    parser.add_argument(
        "--gerar-embedding",
        action="store_true",
        help="No modo AmbiguousParameter, chama gemini-embedding-2 quando não houver cache (exige --aplicar).",
    )
    args = parser.parse_args()
    if args.backfill_embeddings:
        resultado = backfill_embeddings_concluidas(aplicar=args.aplicar, lote=args.lote)
    else:
        resultado = recuperar_ofertas_ambiguous_parameter(
            aplicar=args.aplicar,
            gerar_embedding=args.gerar_embedding and args.aplicar,
        )
    print(json.dumps(resultado, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
