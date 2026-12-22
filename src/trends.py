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
    """Selo a partir da série. Em alta vence sazonal quando os dois disparam."""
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
    ultimo = ordenados[-1][0]
    recente = [valor for quando, valor in ordenados if quando >= ultimo - timedelta(days=30)]
    anterior = [
        valor for quando, valor in ordenados if ultimo - timedelta(days=60) <= quando < ultimo - timedelta(days=30)
    ]
    variacao = None
    if recente and anterior:
        media_recente = sum(recente) / len(recente)
        media_anterior = sum(anterior) / len(anterior)
        variacao = (media_recente - media_anterior) / max(media_anterior, 1) * 100
    selo = "estavel"
    if medias:
        meio = median(medias)
        pico = max(medias)
        mes_pico = serie[medias.index(pico)]["mes"]
        if meio > 0 and pico >= 2 * meio and mes_pico != serie[-1]["mes"]:
            selo = "sazonal"
    if variacao is not None and variacao >= 25 and ordenados[-1][1] >= indice:
        selo = "em_alta"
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
