import argparse
import json
import logging
import os
import re
import sys
from datetime import datetime, timedelta, timezone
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
from src.midia_r2 import extrair_chave  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s - [%(levelname)s] - %(message)s")
logger = logging.getLogger(__name__)

pool_db: ConnectionPool | None = None
TAMANHO_LOTE_EXPIRACAO = 50
PREFIXOS_R2 = ("videos/", "reviews/")
MAX_DELECAO_R2_PCT_PADRAO = 20.0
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


def _flag_env(nome: str, padrao: bool = False) -> bool:
    valor = os.environ.get(nome)
    if valor is None:
        return padrao
    return valor.strip().lower() in {"1", "true", "yes", "on", "sim"}


def _max_delecao_pct(override: float | None = None) -> float:
    if override is not None:
        return max(0.0, float(override))
    bruto = os.environ.get("MAX_DELECAO_R2_PCT", "").strip()
    if not bruto:
        return MAX_DELECAO_R2_PCT_PADRAO
    try:
        return max(0.0, float(bruto.replace(",", ".")))
    except ValueError:
        return MAX_DELECAO_R2_PCT_PADRAO


def _chaves_referenciadas_no_banco() -> set[str]:
    """Lê todas as chaves R2 ainda referenciadas em ofertas e falha_ia_definitiva."""
    chaves: set[str] = set()
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT url_video_r2 FROM ofertas WHERE url_video_r2 IS NOT NULL")
            for linha in cur.fetchall() or []:
                valor = linha.get("url_video_r2") if isinstance(linha, dict) else None
                chave = extrair_chave(valor) if isinstance(valor, str) else None
                if chave:
                    chaves.add(chave)
            cur.execute(
                """
                SELECT elem->>'foto_url' AS foto_url
                FROM ofertas,
                     jsonb_array_elements(COALESCE(provas_sociais, '[]'::jsonb)) AS elem
                WHERE provas_sociais IS NOT NULL
                """
            )
            for linha in cur.fetchall() or []:
                valor = linha.get("foto_url") if isinstance(linha, dict) else None
                chave = extrair_chave(valor) if isinstance(valor, str) else None
                if chave:
                    chaves.add(chave)
            cur.execute("SELECT video_url_r2 FROM falha_ia_definitiva WHERE video_url_r2 IS NOT NULL")
            for linha in cur.fetchall() or []:
                valor = linha.get("video_url_r2") if isinstance(linha, dict) else None
                chave = extrair_chave(valor) if isinstance(valor, str) else None
                if chave:
                    chaves.add(chave)
        conn.commit()
    return chaves


def _listar_objetos_r2(cliente, bucket: str, prefixos: tuple[str, ...] = PREFIXOS_R2) -> list[dict]:
    objetos: list[dict] = []
    paginador = cliente.get_paginator("list_objects_v2")
    for prefixo in prefixos:
        for pagina in paginador.paginate(Bucket=bucket, Prefix=prefixo):
            for item in pagina.get("Contents") or []:
                if isinstance(item, dict) and isinstance(item.get("Key"), str):
                    objetos.append(item)
    return objetos


def _fora_do_grace(last_modified: object, corte: datetime) -> bool:
    if not isinstance(last_modified, datetime):
        return False
    instante = last_modified if last_modified.tzinfo is not None else last_modified.replace(tzinfo=timezone.utc)
    return instante < corte


def reconciliar_orfaos_r2(
    *,
    aplicar: bool = False,
    grace_horas: int = 24,
    max_delecao_pct: float | None = None,
) -> dict:
    """Identifica (e opcionalmente apaga) objetos órfãos no R2 com grace period e travas de segurança."""
    limite_pct = _max_delecao_pct(max_delecao_pct)
    resumo = {
        "modo": "aplicar" if aplicar else "dry_run",
        "grace_horas": max(0, int(grace_horas)),
        "max_delecao_pct": limite_pct,
        "referenciadas_banco": 0,
        "objetos_listados": 0,
        "preservados_grace": 0,
        "orfaos_encontrados": 0,
        "apagados": 0,
        "falhas_delecao": 0,
        "abortado": None,
    }

    referenciadas = _chaves_referenciadas_no_banco()
    resumo["referenciadas_banco"] = len(referenciadas)
    if not referenciadas:
        resumo["abortado"] = "banco_sem_referencias"
        logger.error("Reconciliação R2 abortada: banco retornou 0 referências ativas.")
        return resumo

    cliente = _criar_cliente_r2()
    bucket = ler_segredo("CLOUDFLARE_R2_BUCKET")
    if cliente is None or not bucket:
        resumo["abortado"] = "credenciais_r2_ausentes"
        logger.warning("Reconciliação R2 abortada: credenciais R2 ausentes.")
        return resumo

    objetos = _listar_objetos_r2(cliente, bucket, PREFIXOS_R2)
    resumo["objetos_listados"] = len(objetos)
    corte = datetime.now(timezone.utc) - timedelta(hours=resumo["grace_horas"])

    elegiveis: list[str] = []
    for item in objetos:
        if not _fora_do_grace(item.get("LastModified"), corte):
            resumo["preservados_grace"] += 1
            continue
        elegiveis.append(item["Key"])

    orfaos = [chave for chave in elegiveis if chave not in referenciadas]
    resumo["orfaos_encontrados"] = len(orfaos)
    if not orfaos:
        return resumo

    pct_orfaos = (len(orfaos) / len(elegiveis)) * 100.0 if elegiveis else 0.0
    if pct_orfaos > limite_pct:
        resumo["abortado"] = "excedeu_limite_pct"
        logger.warning(
            "Reconciliação R2 abortada: %.2f%% de órfãos (%s/%s) excede MAX_DELECAO_R2_PCT=%.2f%%.",
            pct_orfaos,
            len(orfaos),
            len(elegiveis),
            limite_pct,
        )
        return resumo

    if not aplicar:
        logger.info("Reconciliação R2 (dry-run): %s órfãos encontrados em %s elegíveis.", len(orfaos), len(elegiveis))
        return resumo

    for chave in orfaos:
        if _apagar_objeto(cliente, chave):
            resumo["apagados"] += 1
        else:
            resumo["falhas_delecao"] += 1
    logger.info(
        "Reconciliação R2 aplicada: %s órfãos apagados (%s falhas).", resumo["apagados"], resumo["falhas_delecao"]
    )
    return resumo


@app.task(name="tasks.lifecycle.reconciliar_orfaos_r2")
def reconciliar_orfaos_r2_task(grace_horas: int = 24) -> dict:
    """Agenda semanal (domingo 04:00 BRT). Roda em dry-run até ATIVAR_LIMPEZA_ORFAOS_R2=true."""
    aplicar = _flag_env("ATIVAR_LIMPEZA_ORFAOS_R2", padrao=False)
    return reconciliar_orfaos_r2(aplicar=aplicar, grace_horas=grace_horas)


import src.operacao as operacao  # noqa: E402,F401

_ = operacao


def _main() -> None:
    parser = argparse.ArgumentParser(description="Rotinas operacionais do ciclo de vida (R2 e expiração).")
    parser.add_argument(
        "--reconciliar-r2",
        action="store_true",
        help="Executa a reconciliação de objetos órfãos no R2 (dry-run por padrão).",
    )
    parser.add_argument(
        "--aplicar",
        action="store_true",
        help="Apaga os objetos órfãos encontrados (sem esta flag executa em dry-run).",
    )
    parser.add_argument(
        "--grace-horas",
        type=int,
        default=24,
        help="Ignora objetos modificados nas últimas N horas (padrão: 24).",
    )
    args = parser.parse_args()
    if args.reconciliar_r2:
        resultado = reconciliar_orfaos_r2(aplicar=args.aplicar, grace_horas=args.grace_horas)
        print(json.dumps(resultado, ensure_ascii=False, indent=2))
        return
    parser.print_help()


if __name__ == "__main__":
    _main()
