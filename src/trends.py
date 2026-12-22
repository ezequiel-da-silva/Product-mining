"""Consulta leve ao Google Trends depois de preço e fornecedor. Não trava a oferta."""

import json
import logging
import os
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta
from statistics import median

import requests
from celery.signals import worker_process_init, worker_process_shutdown
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from core.celery_app import app  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s - [%(levelname)s] - %(message)s")
logger = logging.getLogger(__name__)

pool_db: ConnectionPool | None = None
LOTE = 2
PAUSA_SEGUNDOS = 30
PAUSA_FALLBACK_SEGUNDOS = 3


class TrendsLimite(Exception):
    """HTTP 429 do Google. O lote para e a linha não é marcada."""


class TrendsIndisponivel(Exception):
    """Timeout ou erro do Trends. A oferta segue com trends_indisponivel."""


def get_pool() -> ConnectionPool:
    """Abre o pool no processo atual, nunca no processo pai do Celery."""
    global pool_db
    if pool_db is None:
        conninfo = os.environ.get("POSTGRES_URL")
        if not conninfo:
            raise RuntimeError("POSTGRES_URL é obrigatória.")
        pool_db = ConnectionPool(
            conninfo=conninfo,
            min_size=1,
            max_size=1,
            kwargs={"row_factory": dict_row, "prepare_threshold": None},
            open=True,
        )
    return pool_db


@worker_process_init.connect
def _open_db_pool(**_kwargs):
    get_pool()


@worker_process_shutdown.connect
def _close_db_pool(**_kwargs):
    global pool_db
    if pool_db is not None:
        pool_db.close()
        pool_db = None


def _numero(valor: object) -> float | None:
    if isinstance(valor, bool) or valor is None:
        return None
    try:
        numero = float(valor)
    except (TypeError, ValueError):
        return None
    if numero != numero:
        return None
    return numero


def _instante(valor: object) -> datetime | None:
    if hasattr(valor, "to_pydatetime"):
        valor = valor.to_pydatetime()
    if not isinstance(valor, datetime):
        return None
    if valor.tzinfo is not None:
        return valor.replace(tzinfo=None)
    return valor


def serie_de_quadro(quadro: object, termo: str) -> list[tuple[datetime, float]]:
    """Lê a coluna numérica do termo. Ignora colunas que não são número."""
    if quadro is None or getattr(quadro, "empty", True):
        return []
    colunas = list(quadro.columns)
    nome = termo if termo in colunas else None
    if nome is None:
        for candidata in colunas:
            amostra = next(iter(quadro[candidata].items()), None)
            if amostra and _numero(amostra[1]) is not None:
                nome = candidata
                break
    if nome is None:
        return []
    pontos: list[tuple[datetime, float]] = []
    for indice, valor in quadro[nome].items():
        numero = _numero(valor)
        quando = _instante(indice)
        if numero is None or quando is None:
            continue
        pontos.append((quando, numero))
    return pontos


def classificar_serie(pontos: list[tuple[datetime, float]]) -> dict:
    """Selo suavizado em 4 faixas (+ sazonal): elimina explosões de base baixa e picos isolados."""
    ordenados = sorted((_instante(quando) or quando, valor) for quando, valor in pontos)
    ordenados = [(quando, valor) for quando, valor in ordenados if isinstance(quando, datetime)]
    if not ordenados:
        raise TrendsIndisponivel
    valores = [valor for _, valor in ordenados]
    indice = sum(valores) / len(valores)
    por_mes: dict[str, list[float]] = defaultdict(list)
    for quando, valor in ordenados:
        por_mes[quando.strftime("%Y-%m")].append(valor)
    serie = [{"mes": mes, "indice": round(sum(por_mes[mes]) / len(por_mes[mes]), 2)} for mes in sorted(por_mes)][-12:]
    medias = [item["indice"] for item in serie]
    eh_mensal = len(ordenados) <= 12
    ultimo = ordenados[-1][0]
    if eh_mensal:
        recente = [float(item["indice"]) for item in serie[-2:]]
    else:
        recente = [valor for quando, valor in ordenados if quando >= ultimo - timedelta(days=30)]
    media_30d = (sum(recente) / len(recente)) if recente else None
    variacao = None
    if media_30d is not None:
        variacao = (media_30d - indice) / max(indice, 15.0) * 100

    if eh_mensal:
        persistente = len(recente) >= 2 and all(valor >= 10.0 for valor in recente)
    elif len(recente) >= 3:
        persistente = sum(1 for valor in recente if valor >= 10.0) >= 3
    else:
        persistente = bool(recente) and all(valor >= 10.0 for valor in recente)

    acima_media = sum(1 for valor in recente if valor >= indice)
    persistente_alta = persistente and (
        (acima_media >= 2) if len(recente) >= 2 else (bool(recente) and ordenados[-1][1] >= indice)
    )

    if (indice < 5.0 and not persistente) or (
        indice < 15.0 and (not persistente or media_30d is None or media_30d < 15.0)
    ):
        selo = "ruido"
    elif (
        variacao is not None
        and variacao >= 25.0
        and media_30d is not None
        and media_30d >= 15.0
        and indice >= 15.0
        and persistente_alta
    ):
        selo = "em_alta"
    elif variacao is not None and variacao >= 15.0 and media_30d is not None and media_30d >= 15.0 and persistente:
        selo = "emergente"
    else:
        selo = "estavel"
        if medias:
            meio = median(medias)
            pico = max(medias)
            mes_pico = serie[medias.index(pico)]["mes"]
            if meio > 0 and pico >= 2 * meio and mes_pico != serie[-1]["mes"]:
                selo = "sazonal"
    return {
        "indice": round(indice, 2),
        "variacao": None if variacao is None else round(variacao, 2),
        "selo": selo,
        "serie": serie,
    }


def _consultar_gprop(cliente, termo: str, gprop: str) -> list[tuple[datetime, float]]:
    from pytrends.exceptions import ResponseError, TooManyRequestsError

    try:
        cliente.build_payload([termo], cat=0, timeframe="today 12-m", geo="BR", gprop=gprop)
        quadro = cliente.interest_over_time()
    except TooManyRequestsError as erro:
        raise TrendsLimite from erro
    except (ResponseError, requests.Timeout, requests.ConnectionError, OSError) as erro:
        raise TrendsIndisponivel from erro
    return serie_de_quadro(quadro, termo)


def consultar_interesse(termo: str) -> list[tuple[datetime, float]]:
    """Consulta Shopping BR (froogle) e, em série vazia, faz fallback único para Web BR."""
    from pytrends.request import TrendReq

    cliente = TrendReq(hl="pt-BR", tz=180, timeout=(10, 25), retries=0)
    pontos = _consultar_gprop(cliente, termo, "froogle")
    if pontos:
        logger.info("Trends termo=%r origem=froogle pontos=%s", termo, len(pontos))
        return pontos
    logger.info("Trends termo=%r sem série em froogle; tentando fallback web.", termo)
    time.sleep(PAUSA_FALLBACK_SEGUNDOS)
    pontos_web = _consultar_gprop(cliente, termo, "")
    if pontos_web:
        logger.info("Trends termo=%r origem=web pontos=%s", termo, len(pontos_web))
    return pontos_web


def primeiro_termo(bruto: object) -> str | None:
    if isinstance(bruto, str):
        try:
            bruto = json.loads(bruto)
        except json.JSONDecodeError:
            return None
    if not isinstance(bruto, list) or not bruto:
        return None
    texto = " ".join(str(bruto[0]).split())
    return texto or None


SQL_CANDIDATAS = """
SELECT id, termos_busca
FROM ofertas
WHERE oferta_canonica_id IS NULL
  AND status_qualificacao = 'concluido'
  AND score > 40
  AND (venda_brl IS NOT NULL OR preco_oferta_estimado IS NOT NULL)
  AND fornecedor_consultado_em IS NOT NULL
  AND trends_consultado_em IS NULL
  AND jsonb_typeof(termos_busca) = 'array'
  AND jsonb_array_length(termos_busca) >= 1
ORDER BY score DESC, id
LIMIT %(limite)s
"""

SQL_GRAVAR = """
UPDATE ofertas
SET trends_termo = %(termo)s,
    trends_indice_12m = %(indice)s,
    trends_variacao_30d = %(variacao)s,
    trends_serie = %(serie)s::jsonb,
    trends_selo = %(selo)s,
    trends_status = %(status)s,
    trends_consultado_em = CURRENT_TIMESTAMP
WHERE id = %(id)s
  AND trends_consultado_em IS NULL
"""


def _gravar(oferta_id: int, termo: str | None, status: str, resultado: dict | None) -> None:
    corpo = resultado or {}
    serie = corpo.get("serie")
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                SQL_GRAVAR,
                {
                    "id": oferta_id,
                    "termo": termo,
                    "indice": corpo.get("indice"),
                    "variacao": corpo.get("variacao"),
                    "serie": None if serie is None else json.dumps(serie),
                    "selo": corpo.get("selo"),
                    "status": status,
                },
            )
        conn.commit()


@app.task(name="tasks.qualification.consultar_trends")
def consultar_trends():
    """Lote de duas canônicas. 429 interrompe sem marcar; o próximo beat tenta de novo."""
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(SQL_CANDIDATAS, {"limite": LOTE})
            linhas = list(cur.fetchall())
        conn.commit()
    consultadas = 0
    for indice, linha in enumerate(linhas):
        if indice:
            time.sleep(PAUSA_SEGUNDOS)
        oferta_id = int(linha["id"])
        termo = primeiro_termo(linha.get("termos_busca"))
        if not termo:
            _gravar(oferta_id, None, "trends_indisponivel", None)
            consultadas += 1
            continue
        try:
            pontos = consultar_interesse(termo)
        except TrendsLimite:
            logger.info("Trends 429 na oferta %s. Lote interrompido.", oferta_id)
            return {"consultadas": consultadas, "interrompido": "429"}
        except TrendsIndisponivel:
            logger.info("Trends indisponível na oferta %s.", oferta_id)
            _gravar(oferta_id, termo, "trends_indisponivel", None)
            consultadas += 1
            continue
        if not pontos:
            _gravar(oferta_id, termo, "trends_indisponivel", None)
            consultadas += 1
            continue
        _gravar(oferta_id, termo, "consultado", classificar_serie(pontos))
        consultadas += 1
    return {"consultadas": consultadas, "interrompido": None}


def pontos_de_serie_salva(bruto: object) -> list[tuple[datetime, float]]:
    """Converte trends_serie JSON mensal salva no banco em pontos para reclassificação sem rede."""
    if isinstance(bruto, str):
        try:
            bruto = json.loads(bruto)
        except json.JSONDecodeError:
            return []
    if not isinstance(bruto, list):
        return []
    pontos: list[tuple[datetime, float]] = []
    for item in bruto:
        if not isinstance(item, dict):
            continue
        mes = item.get("mes")
        numero = _numero(item.get("indice"))
        if not isinstance(mes, str) or numero is None:
            continue
        try:
            quando = datetime.strptime(f"{mes.strip()}-15", "%Y-%m-%d")
        except ValueError:
            continue
        pontos.append((quando, numero))
    return pontos


def reprocessar_series_salvas(conn) -> dict:
    """Recalcula trends_indice_12m, trends_variacao_30d e trends_selo a partir das séries JSON já salvas."""
    por_selo: dict[str, int] = defaultdict(int)
    reprocessadas = 0
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, trends_serie
            FROM ofertas
            WHERE trends_status = 'consultado'
              AND trends_serie IS NOT NULL
            ORDER BY id
            """
        )
        linhas = list(cur.fetchall())
        for linha in linhas:
            pontos = pontos_de_serie_salva(linha.get("trends_serie"))
            if not pontos:
                continue
            classificado = classificar_serie(pontos)
            cur.execute(
                """
                UPDATE ofertas
                SET trends_indice_12m = %(indice)s,
                    trends_variacao_30d = %(variacao)s,
                    trends_selo = %(selo)s
                WHERE id = %(id)s
                """,
                {
                    "id": int(linha["id"]),
                    "indice": classificado["indice"],
                    "variacao": classificado["variacao"],
                    "selo": classificado["selo"],
                },
            )
            reprocessadas += 1
            por_selo[classificado["selo"]] += 1
    conn.commit()
    return {"reprocessadas": reprocessadas, "por_selo": dict(por_selo)}


def _main_cli() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Utilitário de reprocessamento local de séries do Google Trends.")
    parser.add_argument(
        "--reprocessar-salvas",
        action="store_true",
        help="Reclassifica ofertas já consultadas a partir de trends_serie no Postgres (custo zero de API).",
    )
    args = parser.parse_args()
    if args.reprocessar_salvas:
        with get_pool().connection() as conn:
            resumo = reprocessar_series_salvas(conn)
        print(json.dumps(resumo, ensure_ascii=False))
    else:
        parser.print_help()


if __name__ == "__main__":
    _main_cli()
