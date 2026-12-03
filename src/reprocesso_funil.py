"""Re-pontua as ofertas pendentes com as regras atuais e despacha um lote pequeno ao Gemini.

Uso, dentro do contêiner worker-qualification:
    python -m src.reprocesso_funil --lote 50            # simulação, não grava nada
    python -m src.reprocesso_funil --lote 50 --aplicar  # grava scores e despacha
"""

from __future__ import annotations

import argparse
import logging
from collections import Counter

from core.pontuacao import DESPACHO_IMEDIATO

logger = logging.getLogger(__name__)

SQL_PENDENTES = """
SELECT id, url_destino, tipo_cta, url_video_r2, copy_texto, score,
       phash_criativo, phash_perceptual, falhas_ia, falhas_ia_em
FROM ofertas
WHERE status_qualificacao = 'pendente'
ORDER BY id
"""


def reclassificar(linhas: list[dict], lote: int) -> dict:
    """Decide, sem tocar no banco, quem é descartada, quem muda de score e quem vai ao Gemini."""
    from src.worker_qualification import _calcular_score, _url_bloqueada

    descartar: list[int] = []
    novos_scores: dict[int, int] = {}
    candidatas: list[tuple[int, int, dict]] = []
    for linha in linhas:
        url = linha.get("url_destino") or ""
        if _url_bloqueada(url):
            descartar.append(int(linha["id"]))
            continue
        novo = _calcular_score(
            {
                "video_url": linha.get("url_video_r2"),
                "tipo_cta": linha.get("tipo_cta"),
                "url_destino": url,
            }
        )
        if novo != (linha.get("score") or 0):
            novos_scores[int(linha["id"])] = novo
        if novo >= DESPACHO_IMEDIATO and linha.get("url_video_r2"):
            candidatas.append((novo, int(linha["id"]), linha))
    candidatas.sort(key=lambda item: (-item[0], -item[1]))
    return {
        "descartar": descartar,
        "novos_scores": novos_scores,
        "elegiveis": len(candidatas),
        "despachar": [linha for _, _, linha in candidatas[: max(0, lote)]],
    }


def executar(aplicar: bool, lote: int) -> dict:
    from core.celery_app import app
    from src.worker_qualification import (
        _deve_analisar,
        _pode_despachar_ia,
        _url_video_ja_analisada,
        get_pool,
    )

    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(SQL_PENDENTES)
            linhas = cur.fetchall()
        conn.commit()

    plano = reclassificar(linhas, lote * 3)  # folga: parte cai em duplicata ou falha
    resumo = {
        "pendentes": len(linhas),
        "a_descartar": len(plano["descartar"]),
        "scores_a_mudar": len(plano["novos_scores"]),
        "elegiveis_ao_gemini": plano["elegiveis"],
        "aplicado": aplicar,
    }
    if not aplicar:
        distribuicao = Counter(plano["novos_scores"].values())
        resumo["novos_scores_distribuicao"] = dict(sorted(distribuicao.items()))
        return resumo

    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            if plano["descartar"]:
                cur.execute(
                    "UPDATE ofertas SET status_qualificacao = 'descartado_local' "
                    "WHERE id = ANY(%s) AND status_qualificacao = 'pendente'",
                    (plano["descartar"],),
                )
            for oferta_id, novo in plano["novos_scores"].items():
                if oferta_id in set(plano["descartar"]):
                    continue
                cur.execute(
                    "UPDATE ofertas SET score = %s WHERE id = %s AND status_qualificacao = 'pendente'",
                    (novo, oferta_id),
                )
        conn.commit()

    despachadas = 0
    ignoradas = 0
    for oferta in plano["despachar"]:
        if despachadas >= lote:
            break
        phash = oferta.get("phash_criativo")
        visual = oferta.get("phash_perceptual")
        video = oferta["url_video_r2"]
        if (
            not _pode_despachar_ia(oferta)
            or ((phash or visual) and not _deve_analisar(phash, oferta["id"], visual))
            or _url_video_ja_analisada(video, oferta["id"])
        ):
            ignoradas += 1
            continue
        app.send_task(
            "src.worker_ia.processar_anuncio_multimodal",
            args=[oferta["id"], video, oferta.get("copy_texto") or ""],
            queue="ai_multimodal_queue",
        )
        despachadas += 1
    resumo.update({"despachadas": despachadas, "ignoradas_duplicata_ou_falha": ignoradas})
    return resumo


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - [%(levelname)s] - %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lote", type=int, default=50, help="máximo de ofertas despachadas ao Gemini")
    parser.add_argument("--aplicar", action="store_true", help="grava scores e despacha; sem isso é simulação")
    args = parser.parse_args()
    print(executar(args.aplicar, args.lote))


if __name__ == "__main__":
    main()
