import json
import logging
import os
import re
import sys
from urllib.parse import unquote, urlsplit

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from celery.signals import worker_process_init, worker_process_shutdown
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from core.celery_app import app  # noqa: E402
from core.pontuacao import DIAS_SEM_AVISTAMENTO, PONTOS_FADIGA_POR_DIA  # noqa: E402
from core.secrets import ler_segredo  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s - [%(levelname)s] - %(message)s")
logger = logging.getLogger(__name__)

pool_db: ConnectionPool | None = None
TAMANHO_LOTE_EXPIRACAO = 50
_CHAVE_VIDEO = re.compile(r"(?:^|/)(videos/[A-Za-z0-9_-]+\.mp4)$")
_CHAVE_REVIEW = re.compile(r"^reviews/\d+/[a-f0-9]{32}\.webp$")
_CHAVES_R2 = (
    "CLOUDFLARE_R2_ACCOUNT_ID",
    "CLOUDFLARE_R2_ACCESS_KEY",
    "CLOUDFLARE_R2_SECRET_KEY",
    "CLOUDFLARE_R2_BUCKET",
)

SQL_APLICAR_FADIGA = """
UPDATE ofertas AS alvo
SET score = alvo.score - aplicado.dias * %(pontos)s,
    fadiga_dias = alvo.fadiga_dias + aplicado.dias
FROM (
    SELECT id,
           LEAST(
               GREATEST(
                   0,
                   FLOOR(EXTRACT(EPOCH FROM (NOW() - data_ultima_captura)) / 86400)::int - %(dias)s
               ) - fadiga_dias,
               score / %(pontos)s
           )::int AS dias
    FROM ofertas
) AS aplicado
WHERE alvo.id = aplicado.id
  AND aplicado.dias > 0
"""

OFERTAS_FRACAS_SQL = """
SELECT id, url_video_r2, provas_sociais
FROM ofertas
WHERE score < 40
  AND data_ultima_captura < NOW() - INTERVAL '30 days'
  AND shopify_product_id IS NULL
  AND lifecycle_status = 'minerado'
  AND (
    status_qualificacao <> 'processando_ia'
    OR processamento_iniciado_em < NOW() - INTERVAL '2 hours'
  )
ORDER BY data_ultima_captura, id
LIMIT %s
"""

OFERTA_ELEGIVEL_TRAVADA_SQL = """
SELECT id, url_video_r2, provas_sociais
FROM ofertas
WHERE id = %s
  AND score < 40
  AND data_ultima_captura < NOW() - INTERVAL '30 days'
  AND shopify_product_id IS NULL
  AND lifecycle_status = 'minerado'
  AND (
    status_qualificacao <> 'processando_ia'
    OR processamento_iniciado_em < NOW() - INTERVAL '2 hours'
  )
FOR UPDATE SKIP LOCKED
"""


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
            max_size=2,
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


def _chave_objeto_r2(url: str) -> str | None:
    caminho = unquote(urlsplit(url).path)
    encontrada = _CHAVE_VIDEO.search(caminho)
    if not encontrada:
        return None
    return encontrada.group(1)


def _aplicar_fadiga() -> None:
    """Desconta 5 pontos por dia completo além de 14 sem avistamento novo, sem reaplicar."""
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                SQL_APLICAR_FADIGA,
                {"dias": DIAS_SEM_AVISTAMENTO, "pontos": PONTOS_FADIGA_POR_DIA},
            )
        conn.commit()


def _ofertas_fracas(limite: int = TAMANHO_LOTE_EXPIRACAO) -> list[dict]:
    tamanho = max(1, int(limite))
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(OFERTAS_FRACAS_SQL, (tamanho,))
            ofertas = cur.fetchall()
            conn.commit()
            return ofertas


def _criar_cliente_r2():
    if not all(ler_segredo(nome) for nome in _CHAVES_R2):
        return None
    account_id = ler_segredo("CLOUDFLARE_R2_ACCOUNT_ID")
    return boto3.client(
        "s3",
        endpoint_url=f"https://{account_id}.r2.cloudflarestorage.com",
        aws_access_key_id=ler_segredo("CLOUDFLARE_R2_ACCESS_KEY"),
        aws_secret_access_key=ler_segredo("CLOUDFLARE_R2_SECRET_KEY"),
        region_name="auto",
        config=Config(
            connect_timeout=5,
            read_timeout=10,
            retries={"max_attempts": 2, "mode": "standard"},
        ),
    )


def _apagar_objeto(cliente, chave: str) -> bool:
    if cliente is None:
        logger.warning("Credenciais R2 ausentes; objeto %s não apagado.", chave)
        return False
    try:
        cliente.delete_object(Bucket=ler_segredo("CLOUDFLARE_R2_BUCKET"), Key=chave)
        return True
    except ClientError as error:
        codigo = error.response.get("Error", {}).get("Code", "")
        if codigo in {"404", "NoSuchKey", "NotFound"}:
            return True
        logger.warning("Falha ao apagar objeto %s: %s", chave, error)
        return False
    except BotoCoreError as error:
        logger.warning("Falha ao apagar objeto %s: %s", chave, error)
        return False


def _apagar_chaves_r2(cliente, chaves: list[str], oferta_id: int) -> None:
    """Remove chaves no R2 fora de qualquer transação Postgres, tolerando falha por chave."""
    if not chaves:
        return
    if cliente is None:
        cliente = _criar_cliente_r2()
    for chave in chaves:
        try:
            removido = _apagar_objeto(cliente, chave)
        except Exception as error:
            logger.warning("Erro inesperado ao apagar objeto %s da oferta %s: %s", chave, oferta_id, error)
            continue
        if not removido:
            logger.warning(
                "Objeto R2 %s da oferta %s não foi removido após commit no Postgres.",
                chave,
                oferta_id,
            )


def _expirar_uma(oferta: dict, cliente) -> bool:
    oferta_id = oferta["id"]
    chaves_para_apagar: list[str] = []

    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(OFERTA_ELEGIVEL_TRAVADA_SQL, (oferta_id,))
            oferta_travada = cur.fetchone()
            if not oferta_travada:
                conn.rollback()
                return False

            url = oferta_travada.get("url_video_r2")
            if isinstance(url, str) and url.strip():
                cur.execute(
                    """
                    SELECT 1
                    FROM ofertas
                    WHERE url_video_r2 = %s
                      AND id <> %s
                    LIMIT 1
                    """,
                    (url, oferta_id),
                )
                compartilhada = cur.fetchone() is not None
                if not compartilhada:
                    chave = _chave_objeto_r2(url)
                    if not chave:
                        logger.warning("Oferta %s mantida: URL de vídeo sem chave videos/<id>.mp4.", oferta_id)
                        conn.rollback()
                        return False
                    chaves_para_apagar.append(chave)

            for chave_review in _chaves_review(oferta_travada.get("provas_sociais")):
                if _review_compartilhada(cur, oferta_id, chave_review):
                    continue
                if chave_review not in chaves_para_apagar:
                    chaves_para_apagar.append(chave_review)

            cur.execute("DELETE FROM ofertas WHERE id = %s", (oferta_id,))
            removida = cur.rowcount == 1
            conn.commit()

    if removida:
        _apagar_chaves_r2(cliente, chaves_para_apagar, oferta_id)
        logger.info("Oferta %s expirada.", oferta_id)
    return removida


def _chaves_review(provas: object) -> list[str]:
    if isinstance(provas, str):
        try:
            provas = json.loads(provas)
        except json.JSONDecodeError:
            return []
    if not isinstance(provas, list):
        return []
    chaves = []
    for item in provas:
        if not isinstance(item, dict):
            continue
        foto = item.get("foto_url")
        if isinstance(foto, str) and _CHAVE_REVIEW.fullmatch(foto):
            chaves.append(foto)
    return chaves


def _review_compartilhada(cur, oferta_id: int, chave: str) -> bool:
    cur.execute(
        """
        SELECT 1
        FROM ofertas
        WHERE id <> %s
          AND EXISTS (
            SELECT 1
            FROM jsonb_array_elements(COALESCE(provas_sociais, '[]'::jsonb)) AS elem
            WHERE elem->>'foto_url' = %s
          )
        LIMIT 1
        """,
        (oferta_id, chave),
    )
    return cur.fetchone() is not None


@app.task(name="tasks.lifecycle.expirar_ofertas_fracas")
def expirar_ofertas_fracas(limite_lote: int = TAMANHO_LOTE_EXPIRACAO) -> dict:
    """Aplica a fadiga e expira ofertas em lotes curtos, com remoção R2 fora da transação SQL."""
    _aplicar_fadiga()
    cliente = None
    removidas = 0
    tamanho = max(1, int(limite_lote))
    while True:
        ofertas = _ofertas_fracas(tamanho)
        if not ofertas:
            break
        if cliente is None and any(item.get("url_video_r2") or item.get("provas_sociais") for item in ofertas):
            cliente = _criar_cliente_r2()
        neste_lote = sum(_expirar_uma(oferta, cliente) for oferta in ofertas)
        removidas += neste_lote
        if neste_lote == 0:
            break
    return {"status": "expired", "removidas": removidas}


import src.operacao as operacao  # noqa: E402,F401

_ = operacao
