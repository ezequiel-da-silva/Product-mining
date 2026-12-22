import hashlib
import json
import logging
import os
import re
import sys
import unicodedata
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlsplit

import boto3
import requests
from botocore.exceptions import BotoCoreError, ClientError
from celery.signals import worker_process_init, worker_process_shutdown
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from core.celery_app import app  # noqa: E402
from core.http_seguro import abrir_requisicao_fixada, resolver_publico  # noqa: E402
from core.pontuacao import (  # noqa: E402
    BONUS_ANALISE_IA,
    DESPACHO_IMEDIATO,
    PONTOS_FADIGA_POR_DIA,
    TETO_HEURISTICO,
    TETO_SCORE,
)
from core.secrets import ler_segredo  # noqa: E402
from src.agrupamento import ids_para_agrupar, vincular_grupo  # noqa: E402
from src.comercial import aplicar_preco_lido, listar_precos_ausentes, qualificar_pagina  # noqa: E402
from src.fornecedor import aplicar_fornecedor, listar_sem_fornecedor, sourcing_http_ativo  # noqa: E402
from src.midia_r2 import referencia_armazenada  # noqa: E402
from src.phash_visual import LIMIAR_HAMMING, CapturaQuadro  # noqa: E402
from src.visao import ColetorVisao, narracao_parecida  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s - [%(levelname)s] - %(message)s")
logger = logging.getLogger(__name__)

pool_db: ConnectionPool | None = None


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


MAX_VIDEO_BYTES = 250 * 1024 * 1024
R2_MULTIPART_PART_BYTES = 8 * 1024 * 1024
MAX_FALHAS_IA = 3
MIN_AVISTAMENTOS_IA = 2
SCORE_DESPACHO_IMEDIATO = DESPACHO_IMEDIATO
TETO_FALHAS_IA = 5
ESPERA_REPROCESSAMENTO_IA = timedelta(days=7)
COMMERCIAL_CTAS = {
    "BUY_NOW",
    "COMPRAR_AGORA",
    "GET_OFFER",
    "LEARN_MORE",
    "OBTER_OFERTA",
    "ORDER_NOW",
    "SAIBA_MAIS",
    "SAIBAR_MAIS",
    "SHOP_NOW",
    "VER_DETALHES",
}
# Plataformas de loja, em qualquer parte da URL.
ECOMMERCE_MARKERS = (
    "shopify",
    "yampi",
    "cartpanda",
    "nuvemshop",
    "tiendanube",
    "mitiendanube",
    "woocommerce",
    "lojaintegrada",
)
# Caminhos típicos de página de produto em loja com domínio próprio.
PRODUTO_PATH_MARKERS = ("/products/", "/produto/", "/produtos/")
# Segmentos de listagem, busca ou categoria (não são página de produto único).
PATHS_LISTAGEM_OU_BUSCA = (
    "collections",
    "colecoes",
    "search",
    "busca",
    "categoria",
    "categorias",
    "category",
)
# Destino que não é loja: perfil, conversa, afiliado/encurtador ou marketplace de terceiros.
HOSTS_SEM_LOJA = (
    "instagram.com",
    "wa.me",
    "whatsapp.com",
    "facebook.com",
    "fb.me",
    "mercadolivre.com.br",
    "shopee.com.br",
    "amazon.com.br",
    "olx.com.br",
    "amzn.to",
    "shope.ee",
    "s.click.aliexpress.com",
    "meli.la",
    "linktr.ee",
    "tiktok.com",
    "youtube.com",
    "youtu.be",
    "t.me",
)
TETO_SEM_LOJA = 10
# Ingresso, evento e inscrição não são produto físico: o score zera.
HOSTS_E_PATHS_BLOQUEADOS = (
    "bilheteria",
    "ingresso",
    "ticketsports",
    "sympla",
    "eventbrite",
    "ticket360",
    "eventim",
    "inscricao",
    "inscricoes",
)
VIDEO_HOST_SUFFIXES = ("fbcdn.net", "fbsbx.com")


def _normalizar_cta(value: object) -> str:
    if not isinstance(value, str):
        return ""
    normalized = unicodedata.normalize("NFKD", value)
    normalized = "".join(char for char in normalized if not unicodedata.combining(char))
    return re.sub(r"[^A-Z0-9]+", "_", normalized.upper()).strip("_")


def _url_https(valor: object) -> str | None:
    if not isinstance(valor, str):
        return None
    texto = valor.strip()
    partes = urlsplit(texto)
    if partes.scheme != "https" or not partes.hostname or partes.username or partes.password:
        return None
    return texto


def _imagem_criativo(snapshot: dict, card: dict) -> str | None:
    candidatos: list[object] = []
    for origem in (snapshot, card):
        imagens = origem.get("images")
        if isinstance(imagens, list):
            for imagem in imagens:
                if isinstance(imagem, dict):
                    candidatos.append(imagem.get("original_image_url") or imagem.get("resized_image_url"))
                else:
                    candidatos.append(imagem)
        candidatos.append(origem.get("original_image_url"))
    for candidato in candidatos:
        url = _url_https(candidato)
        if url:
            return url
    return None


def _extrair_payload(payload: dict) -> dict:
    snapshot = payload.get("snapshot")
    if not isinstance(snapshot, dict):
        snapshot = {}

    cards = snapshot.get("cards")
    first_card = cards[0] if isinstance(cards, list) and cards else {}
    if not isinstance(first_card, dict):
        first_card = {}

    body = snapshot.get("body")
    if isinstance(body, dict):
        copy_texto = body.get("text", "")
    elif isinstance(body, str):
        copy_texto = body
    else:
        copy_texto = ""
    if not copy_texto:
        message = snapshot.get("message", "")
        copy_texto = message if isinstance(message, str) else ""

    cta = snapshot.get("cta_text") or snapshot.get("cta_type")
    page_id = payload.get("page_id") or snapshot.get("page_id")
    video_url = None

    videos = payload.get("videos")
    if isinstance(videos, list) and videos and isinstance(videos[0], dict):
        video_url = videos[0].get("video_hd_url")

    if not video_url:
        snapshot_videos = snapshot.get("videos")
        if isinstance(snapshot_videos, list) and snapshot_videos and isinstance(snapshot_videos[0], dict):
            video_url = snapshot_videos[0].get("video_sd_url") or snapshot_videos[0].get("video_hd_url")

    return {
        "ad_id": payload.get("ad_archive_id") or payload.get("collateral_id") or payload.get("id"),
        "url_destino": snapshot.get("link_url") or first_card.get("link_url") or payload.get("link_url"),
        "copy_texto": copy_texto if isinstance(copy_texto, str) else "",
        "tipo_cta": cta if isinstance(cta, str) else None,
        "page_id": str(page_id) if page_id is not None else None,
        "video_url": video_url,
        "url_imagem_criativo": _imagem_criativo(snapshot, first_card),
        "ad_delivery_start_time": payload.get("ad_delivery_start_time"),
    }


def _host_da_url(url: str) -> str:
    return (urlsplit(url.strip()).hostname or "").lower()


def _host_sem_loja(url: str) -> bool:
    host = _host_da_url(url)
    return any(host == base or host.endswith("." + base) for base in HOSTS_SEM_LOJA)


def _url_bloqueada(url: str) -> bool:
    normalized = url.lower()
    return any(marker in normalized for marker in HOSTS_E_PATHS_BLOQUEADOS)


def _url_listagem_ou_busca(url: str) -> bool:
    path = (urlsplit(url.strip()).path or "").lower()
    if any(marker in path for marker in PRODUTO_PATH_MARKERS):
        return False
    segmentos = [seg for seg in path.split("/") if seg]
    return any(seg in PATHS_LISTAGEM_OU_BUSCA for seg in segmentos)


def _url_ecommerce(url: str) -> bool:
    normalized = url.lower()
    if _url_bloqueada(normalized) or _host_sem_loja(normalized) or _url_listagem_ou_busca(url):
        return False
    return any(marker in normalized for marker in ECOMMERCE_MARKERS) or any(
        marker in normalized for marker in PRODUTO_PATH_MARKERS
    )


def _calcular_score(campos: dict) -> int:
    score = 0
    if campos.get("video_url"):
        score += 15
    if _normalizar_cta(campos.get("tipo_cta")) in COMMERCIAL_CTAS:
        score += 15

    destination = campos.get("url_destino")
    if isinstance(destination, str):
        if _url_bloqueada(destination):
            return 0
        if _host_sem_loja(destination) or _url_listagem_ou_busca(destination):
            return min(score, TETO_SEM_LOJA)
        if _url_ecommerce(destination):
            score += 25

    return min(score, TETO_HEURISTICO)


def _r2_configurado() -> bool:
    return all(
        ler_segredo(key)
        for key in (
            "CLOUDFLARE_R2_ACCOUNT_ID",
            "CLOUDFLARE_R2_ACCESS_KEY",
            "CLOUDFLARE_R2_SECRET_KEY",
            "CLOUDFLARE_R2_BUCKET",
        )
    )


def _criar_cliente_r2():
    account_id = ler_segredo("CLOUDFLARE_R2_ACCOUNT_ID")
    return boto3.client(
        "s3",
        endpoint_url=f"https://{account_id}.r2.cloudflarestorage.com",
        aws_access_key_id=ler_segredo("CLOUDFLARE_R2_ACCESS_KEY"),
        aws_secret_access_key=ler_segredo("CLOUDFLARE_R2_SECRET_KEY"),
        region_name="auto",
    )


def _url_r2(_client, _bucket: str, key: str) -> str:
    return referencia_armazenada(key)


def _host_video_permitido(video_url: str) -> bool:
    try:
        parsed = urlsplit(video_url)
    except ValueError:
        return False
    if parsed.scheme != "https" or not parsed.hostname:
        return False
    hostname = parsed.hostname.lower()
    return any(hostname == suffix or hostname.endswith(f".{suffix}") for suffix in VIDEO_HOST_SUFFIXES)


def _url_video_existente(client, bucket: str, object_key: str) -> str | None:
    try:
        client.head_object(Bucket=bucket, Key=object_key)
    except ClientError as error:
        error_code = str(error.response.get("Error", {}).get("Code", ""))
        if error_code in {"404", "NoSuchKey", "NotFound"}:
            return None
        raise
    return _url_r2(client, bucket, object_key)


def _abrir_stream_video(video_url: str):
    current_url = video_url
    for _ in range(6):
        if not _host_video_permitido(current_url):
            raise ValueError("A URL ou o redirecionamento do vídeo não é permitido.")
        hostname = urlsplit(current_url).hostname or ""
        ips = resolver_publico(hostname)
        if not ips:
            raise ValueError("O host do vídeo resolve para um endereço não público ou não pôde ser resolvido.")
        response = abrir_requisicao_fixada(
            current_url,
            hostname,
            ips[0],
            timeout=(10, 60),
            stream=True,
            somente_https=True,
        )
        if response.is_redirect:
            location = response.headers.get("Location")
            response.close()
            if not location:
                raise ValueError("Redirecionamento de vídeo sem cabeçalho Location.")
            current_url = urljoin(current_url, location)
            continue
        try:
            response.raise_for_status()
        except Exception:
            response.close()
            raise
        return response
    raise ValueError("O vídeo excedeu o limite de redirecionamentos permitidos.")


def _enviar_stream_multipart(
    client,
    bucket: str,
    object_key: str,
    response,
    coletor: ColetorVisao | None = None,
) -> tuple[str, str | None]:
    content_length = response.headers.get("Content-Length")
    if content_length and int(content_length) > MAX_VIDEO_BYTES:
        raise ValueError("Vídeo excede o limite de 250 MB.")

    response.raw.decode_content = True
    digest = hashlib.sha256()
    captura = CapturaQuadro()
    if coletor is None:
        coletor = ColetorVisao()
    multipart = client.create_multipart_upload(Bucket=bucket, Key=object_key, ContentType="video/mp4")
    upload_id = multipart["UploadId"]
    parts = []
    buffered = bytearray()
    bytes_uploaded = 0

    try:
        for chunk in response.iter_content(chunk_size=1024 * 1024):
            if not chunk:
                continue
            digest.update(chunk)
            captura.escrever(chunk)
            coletor.escrever(chunk)
            bytes_uploaded += len(chunk)
            if bytes_uploaded > MAX_VIDEO_BYTES:
                raise ValueError("Vídeo excede o limite de 250 MB.")
            buffered.extend(chunk)

            while len(buffered) >= R2_MULTIPART_PART_BYTES:
                part_number = len(parts) + 1
                part = client.upload_part(
                    Bucket=bucket,
                    Key=object_key,
                    UploadId=upload_id,
                    PartNumber=part_number,
                    Body=bytes(buffered[:R2_MULTIPART_PART_BYTES]),
                )
                parts.append({"ETag": part["ETag"], "PartNumber": part_number})
                del buffered[:R2_MULTIPART_PART_BYTES]

        if bytes_uploaded == 0:
            raise ValueError("A resposta de vídeo está vazia.")

        if not parts:
            client.abort_multipart_upload(Bucket=bucket, Key=object_key, UploadId=upload_id)
            client.put_object(
                Bucket=bucket,
                Key=object_key,
                Body=bytes(buffered),
                ContentType="video/mp4",
            )
            coletor.fechar()
            return digest.hexdigest(), captura.fechar()

        if buffered:
            part_number = len(parts) + 1
            part = client.upload_part(
                Bucket=bucket,
                Key=object_key,
                UploadId=upload_id,
                PartNumber=part_number,
                Body=bytes(buffered),
            )
            parts.append({"ETag": part["ETag"], "PartNumber": part_number})
        client.complete_multipart_upload(
            Bucket=bucket,
            Key=object_key,
            UploadId=upload_id,
            MultipartUpload={"Parts": parts},
        )
        coletor.fechar()
        return digest.hexdigest(), captura.fechar()
    except Exception:
        try:
            client.abort_multipart_upload(Bucket=bucket, Key=object_key, UploadId=upload_id)
        except (BotoCoreError, ClientError) as error:
            logger.warning("Falha ao abortar multipart do vídeo %s: %s", object_key, error)
        raise
    finally:
        captura.encerrar()
        coletor.encerrar()


def _hashes_video_existente(existing_url: str) -> tuple[str | None, str | None]:
    """Reaproveita phash_criativo e phash_perceptual já persistidos para o mesmo vídeo no R2."""
    if pool_db is None and not os.environ.get("POSTGRES_URL"):
        return None, None
    try:
        with get_pool().connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT phash_criativo, phash_perceptual::text AS phash_perceptual
                    FROM ofertas
                    WHERE url_video_r2 = %(url)s
                      AND (phash_criativo IS NOT NULL OR phash_perceptual IS NOT NULL)
                    ORDER BY (phash_perceptual IS NOT NULL) DESC, id ASC
                    LIMIT 1
                    """,
                    {"url": existing_url},
                )
                row = cur.fetchone()
                conn.commit()
    except Exception as error:
        logger.warning("Falha ao consultar hashes persistidos para %s: %s", existing_url, error)
        return None, None
    if not row:
        return None, None
    return row.get("phash_criativo"), row.get("phash_perceptual")


def _calcular_hashes_stream(
    response,
    coletor: ColetorVisao | None = None,
) -> tuple[str, str | None]:
    """Calcula SHA-256 e pHash visual a partir do stream local sem reenviar ao R2."""
    content_length = response.headers.get("Content-Length")
    if content_length and int(content_length) > MAX_VIDEO_BYTES:
        raise ValueError("Vídeo excede o limite de 250 MB.")

    response.raw.decode_content = True
    digest = hashlib.sha256()
    captura = CapturaQuadro()
    if coletor is None:
        coletor = ColetorVisao()
    bytes_read = 0

    try:
        for chunk in response.iter_content(chunk_size=1024 * 1024):
            if not chunk:
                continue
            digest.update(chunk)
            captura.escrever(chunk)
            coletor.escrever(chunk)
            bytes_read += len(chunk)
            if bytes_read > MAX_VIDEO_BYTES:
                raise ValueError("Vídeo excede o limite de 250 MB.")

        if bytes_read == 0:
            raise ValueError("A resposta de vídeo está vazia.")

        coletor.fechar()
        return digest.hexdigest(), captura.fechar()
    finally:
        captura.encerrar()
        coletor.encerrar()


def _upload_video_r2(
    video_url: str | None,
    ad_id: object,
    extras: dict | None = None,
) -> tuple[str | None, str | None, str | None]:
    if not video_url:
        return None, None, None
    if not ad_id:
        logger.warning("Vídeo ignorado: anúncio sem identificador para a chave do objeto R2.")
        return None, None, None
    if not _host_video_permitido(video_url):
        logger.warning("URL de vídeo ignorada por não pertencer a um host HTTPS permitido.")
        return None, None, None
    if not _r2_configurado():
        logger.warning("Credenciais incompletas do Cloudflare R2; vídeo não enviado.")
        return None, None, None

    bucket = ler_segredo("CLOUDFLARE_R2_BUCKET")
    safe_ad_id = re.sub(r"[^A-Za-z0-9_-]", "_", str(ad_id or "unknown"))
    object_key = f"videos/{safe_ad_id}.mp4"

    try:
        client = _criar_cliente_r2()
        existing_url = _url_video_existente(client, bucket, object_key)
        if existing_url:
            phash_db, visual_db = _hashes_video_existente(existing_url)
            if phash_db and visual_db:
                return existing_url, phash_db, visual_db
            coletor = ColetorVisao()
            try:
                with _abrir_stream_video(video_url) as response:
                    digest, visual = _calcular_hashes_stream(response, coletor)
                if extras is not None:
                    extras["visao"] = coletor.resultado
                return existing_url, digest or phash_db, visual or visual_db
            except (requests.RequestException, ValueError) as error:
                logger.warning("Falha ao calcular pHash do vídeo já existente %s: %s", object_key, error)
                return existing_url, phash_db, visual_db

        coletor = ColetorVisao()
        with _abrir_stream_video(video_url) as response:
            digest, visual = _enviar_stream_multipart(client, bucket, object_key, response, coletor)
        if extras is not None:
            extras["visao"] = coletor.resultado

        return _url_r2(client, bucket, object_key), digest, visual
    except (BotoCoreError, ClientError, requests.RequestException, ValueError, KeyError) as error:
        logger.warning("Falha ao enviar o vídeo %s ao Cloudflare R2: %s", object_key, error)
        return None, None, None
    except Exception as error:
        logger.exception("Erro inesperado no upload R2 do vídeo %s: %s", object_key, error)
        return None, None, None


def _deve_analisar(phash: str | None, oferta_id: int, visual: str | None = None) -> bool:
    chave = phash or visual
    if not chave:
        return True
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(hashtext(%(chave)s)::bigint)", {"chave": chave})
            cur.execute(
                """
                SELECT id
                FROM ofertas
                WHERE id <> %(id)s
                  AND (
                    (%(phash)s::text IS NOT NULL AND phash_criativo = %(phash)s::text)
                    OR (
                      %(visual)s::bit(64) IS NOT NULL
                      AND phash_perceptual IS NOT NULL
                      AND bit_count(phash_perceptual # %(visual)s::bit(64)) <= %(limiar)s
                    )
                  )
                  AND (
                    status_qualificacao IN ('concluido', 'processando_ia')
                    OR (
                      id < %(id)s
                      AND status_qualificacao = 'pendente'
                      AND url_video_r2 IS NOT NULL
                      AND score >= 50
                    )
                  )
                LIMIT 1
                """,
                {"phash": phash, "visual": visual, "limiar": LIMIAR_HAMMING, "id": oferta_id},
            )
            duplicada = cur.fetchone() is not None
            conn.commit()
            return not duplicada


def _persistir_oferta(
    campos: dict,
    score: int,
    url_video_r2: str | None,
    phash_criativo: str | None,
    phash_perceptual: str | None = None,
) -> dict | None:
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO ofertas (
                    url_destino, page_id, copy_texto, tipo_cta,
                    url_video_r2, url_imagem_criativo, score, phash_criativo, phash_perceptual
                )
                VALUES (
                    %(url_destino)s, %(page_id)s, %(copy_texto)s,
                    %(tipo_cta)s, %(url_video_r2)s, %(url_imagem_criativo)s, %(score)s, %(phash_criativo)s,
                    %(phash_perceptual)s::bit(64)
                )
                ON CONFLICT (url_destino) DO UPDATE
                SET vezes_avistado = ofertas.vezes_avistado + 1,
                    vezes_visto = COALESCE(ofertas.vezes_visto, 1) + 1,
                    data_ultima_captura = CURRENT_TIMESTAMP,
                    page_id = COALESCE(EXCLUDED.page_id, ofertas.page_id),
                    copy_texto = COALESCE(NULLIF(EXCLUDED.copy_texto, ''), ofertas.copy_texto),
                    tipo_cta = COALESCE(EXCLUDED.tipo_cta, ofertas.tipo_cta),
                    url_video_r2 = COALESCE(EXCLUDED.url_video_r2, ofertas.url_video_r2),
                    url_imagem_criativo = COALESCE(EXCLUDED.url_imagem_criativo, ofertas.url_imagem_criativo),
                    score = GREATEST(
                        LEAST(ofertas.score + ofertas.fadiga_dias * %(pontos_fadiga)s, %(teto_score)s),
                        EXCLUDED.score
                    ),
                    fadiga_dias = 0,
                    phash_criativo = COALESCE(EXCLUDED.phash_criativo, ofertas.phash_criativo),
                    phash_perceptual = COALESCE(EXCLUDED.phash_perceptual, ofertas.phash_perceptual)
                RETURNING id, score, status_qualificacao, phash_criativo, phash_perceptual,
                          falhas_ia, falhas_ia_em, vezes_avistado;
                """,
                {
                    "url_destino": campos["url_destino"],
                    "page_id": campos.get("page_id"),
                    "copy_texto": campos.get("copy_texto") or "",
                    "tipo_cta": campos.get("tipo_cta"),
                    "url_video_r2": url_video_r2,
                    "url_imagem_criativo": campos.get("url_imagem_criativo"),
                    "score": score,
                    "phash_criativo": phash_criativo,
                    "phash_perceptual": phash_perceptual,
                    "pontos_fadiga": PONTOS_FADIGA_POR_DIA,
                    "teto_score": TETO_SCORE,
                },
            )
            oferta = cur.fetchone()
            conn.commit()
            return oferta


def _pode_despachar_ia(oferta: dict, agora: datetime | None = None) -> bool:
    """Permite até MAX_FALHAS_IA sem espera; depois disso, só reprocessa com teto e espera."""
    falhas = oferta.get("falhas_ia") or 0
    if falhas < MAX_FALHAS_IA:
        return True
    if falhas >= TETO_FALHAS_IA:
        return False
    ultima = oferta.get("falhas_ia_em")
    agora = agora or datetime.now(timezone.utc)
    return ultima is not None and agora - ultima >= ESPERA_REPROCESSAMENTO_IA


def _url_video_ja_analisada(url: str, oferta_id: int) -> bool:
    """Outra oferta com o mesmo objeto já foi paga, está em análise ou tem prioridade na fila."""
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(hashtext(%(url)s)::bigint)", {"url": url})
            cur.execute(
                """
                SELECT 1
                FROM ofertas
                WHERE url_video_r2 = %(url)s
                  AND id <> %(id)s
                  AND (
                    status_qualificacao IN ('concluido', 'processando_ia')
                    OR (
                      id < %(id)s
                      AND status_qualificacao = 'pendente'
                      AND score >= 50
                      AND falhas_ia < 5
                    )
                  )
                LIMIT 1
                """,
                {"url": url, "id": oferta_id},
            )
            ja_analisada = cur.fetchone() is not None
            conn.commit()
            return ja_analisada


def _copiar_enriquecimento(
    oferta_id: int,
    url_video_r2: str | None,
    phash: str | None,
    visual: str | None = None,
) -> bool:
    """Copia só o criativo da irmã e qualifica o preço na página desta oferta."""
    url_destino = None
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE ofertas AS destino
                SET transcricao_video = origem.transcricao_video,
                    gancho_3s = origem.gancho_3s,
                    nicho = origem.nicho,
                    sub_nicho = origem.sub_nicho,
                    gatilho_mental = origem.gatilho_mental,
                    objecoes_quebradas = origem.objecoes_quebradas,
                    angulos_alternativos = origem.angulos_alternativos,
                    embedding_analise = origem.embedding_analise,
                    embedding_texto_hash = origem.embedding_texto_hash,
                    score = LEAST(destino.score + %(bonus)s, %(teto)s),
                    status_qualificacao = 'pendente_lp',
                    dados_comerciais_ausentes = FALSE,
                    processamento_iniciado_em = NULL,
                    processamento_token = NULL
                FROM (
                    SELECT *
                    FROM ofertas
                    WHERE id <> %(id)s
                      AND status_qualificacao = 'concluido'
                      AND embedding_analise IS NOT NULL
                      AND (
                        url_video_r2 = %(url)s
                        OR phash_criativo = %(phash)s
                        OR (
                          %(visual)s::bit(64) IS NOT NULL
                          AND phash_perceptual IS NOT NULL
                          AND bit_count(phash_perceptual # %(visual)s::bit(64)) <= %(limiar)s
                        )
                      )
                    ORDER BY id
                    LIMIT 1
                ) AS origem
                WHERE destino.id = %(id)s
                  AND destino.status_qualificacao = 'pendente'
                RETURNING destino.url_destino;
                """,
                {
                    "id": oferta_id,
                    "url": url_video_r2,
                    "phash": phash,
                    "visual": visual,
                    "limiar": LIMIAR_HAMMING,
                    "bonus": BONUS_ANALISE_IA,
                    "teto": TETO_SCORE,
                },
            )
            linha = cur.fetchone()
            enriquecida = linha is not None
            if enriquecida:
                url_destino = linha.get("url_destino")
            conn.commit()
    if not enriquecida:
        return False
    with get_pool().connection() as conn:
        qualificar_pagina(conn, oferta_id, url_destino)
    try:
        with get_pool().connection() as conn:
            vincular_grupo(conn, oferta_id)
    except Exception:
        logger.exception("Oferta %s herdou o criativo sem agrupar o produto.", oferta_id)
    logger.info("Oferta %s herdou o criativo e seguiu para a página de destino.", oferta_id)
    return True


def _triagem_descarta(oferta_id: int, texto: str) -> bool:
    from schemas import NICHOS_CANONICOS
    from src.triagem_local import triagem_local

    if triagem_local(texto, set(NICHOS_CANONICOS)) != "descartar":
        return False
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE ofertas
                SET status_qualificacao = 'descartado_local'
                WHERE id = %(id)s
                  AND status_qualificacao = 'pendente'
                """,
                {"id": oferta_id},
            )
        conn.commit()
    logger.info("Oferta %s descartada pela triagem local.", oferta_id)
    return True


def _copy_com_legenda(copy: str, leitura: object) -> str:
    legenda = getattr(leitura, "legenda", "") or ""
    if not legenda:
        return copy
    return f"{copy}\nLegenda queimada no primeiro quadro: {legenda}".strip()


def _gravar_visao(oferta_id: int, leitura: object) -> None:
    legenda = getattr(leitura, "legenda", "") or ""
    ritmo = getattr(leitura, "cortes_por_segundo", None)
    fingerprint = getattr(leitura, "fingerprint", None)
    if not legenda and ritmo is None and not fingerprint:
        return
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE ofertas
                SET legenda_queimada = COALESCE(%(legenda)s, legenda_queimada),
                    cortes_por_segundo = COALESCE(%(ritmo)s, cortes_por_segundo),
                    fingerprint_audio = COALESCE(%(audio)s::jsonb, fingerprint_audio)
                WHERE id = %(id)s
                """,
                {
                    "id": oferta_id,
                    "legenda": legenda or None,
                    "ritmo": ritmo,
                    "audio": json.dumps(fingerprint) if fingerprint else None,
                },
            )
        conn.commit()


def _narracao_repetida(oferta_id: int, fingerprint: list[int]) -> bool:
    if len(fingerprint) < 20:
        return False
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT fingerprint_audio
                FROM ofertas
                WHERE id <> %(id)s
                  AND fingerprint_audio IS NOT NULL
                  AND status_qualificacao IN ('concluido', 'processando_ia')
                ORDER BY id DESC
                LIMIT 50
                """,
                {"id": oferta_id},
            )
            linhas = cur.fetchall()
        conn.commit()
    if not isinstance(linhas, list):
        return False
    for linha in linhas:
        bruto = linha.get("fingerprint_audio") if isinstance(linha, dict) else None
        if isinstance(bruto, str):
            try:
                bruto = json.loads(bruto)
            except json.JSONDecodeError:
                continue
        if isinstance(bruto, list) and narracao_parecida(
            fingerprint,
            [item for item in bruto if isinstance(item, int) and not isinstance(item, bool)],
        ):
            return True
    return False


@app.task(bind=True, name="tasks.qualification.avaliar_oferta", max_retries=3)
def avaliar_oferta(self, payload: dict):
    if not isinstance(payload, dict):
        logger.warning("Payload de anúncio inválido; esperado objeto JSON.")
        return {"status": "invalid_payload"}

    campos = _extrair_payload(payload)
    destination = campos.get("url_destino")
    if not isinstance(destination, str) or not destination.strip():
        logger.warning(
            "Anúncio %s ignorado: não possui URL de destino.",
            campos.get("ad_id"),
        )
        return {"status": "missing_destination"}
    campos["url_destino"] = destination.strip()
    parsed_destination = urlsplit(campos["url_destino"])
    if parsed_destination.scheme != "https" or not parsed_destination.hostname:
        logger.warning(
            "Anúncio %s ignorado: URL de destino inválida ou sem HTTPS.",
            campos.get("ad_id"),
        )
        return {"status": "invalid_destination"}

    try:
        score = _calcular_score(campos)
        extras: dict = {}
        video_r2_url, digest, visual_upload = _upload_video_r2(
            campos.get("video_url"),
            campos.get("ad_id"),
            extras,
        )
        oferta = _persistir_oferta(campos, score, video_r2_url, digest, visual_upload)
        if not oferta:
            logger.error("Upsert não retornou uma oferta para URL %s.", campos["url_destino"])
            raise RuntimeError("O upsert da oferta não retornou o registro persistido.")
        _gravar_visao(oferta["id"], extras.get("visao"))

        phash = digest or oferta.get("phash_criativo")
        visual = visual_upload or oferta.get("phash_perceptual")
        if (phash or visual) and not _deve_analisar(phash, oferta["id"], visual):
            return {
                "status": "duplicate_creative",
                "oferta_id": oferta["id"],
                "score": oferta["score"],
                "enriquecida": _copiar_enriquecimento(oferta["id"], video_r2_url, phash, visual),
            }

        if (
            score >= 50
            and video_r2_url
            and oferta["status_qualificacao"] == "pendente"
            and ((oferta.get("vezes_avistado") or 0) >= MIN_AVISTAMENTOS_IA or score >= SCORE_DESPACHO_IMEDIATO)
            and _pode_despachar_ia(oferta)
        ):
            leitura = extras.get("visao")
            fingerprint = getattr(leitura, "fingerprint", None)
            if fingerprint and _narracao_repetida(oferta["id"], fingerprint):
                return {
                    "status": "duplicate_creative",
                    "oferta_id": oferta["id"],
                    "score": oferta["score"],
                    "enriquecida": False,
                }
            texto_ia = _copy_com_legenda(campos.get("copy_texto") or "", extras.get("visao"))
            if _triagem_descarta(oferta["id"], texto_ia):
                return {"status": "descartado_local", "oferta_id": oferta["id"], "score": oferta["score"]}
            if _url_video_ja_analisada(video_r2_url, oferta["id"]):
                return {
                    "status": "duplicate_video_url",
                    "oferta_id": oferta["id"],
                    "score": oferta["score"],
                    "enriquecida": _copiar_enriquecimento(oferta["id"], video_r2_url, phash, visual),
                }
            app.send_task(
                "src.worker_ia.processar_anuncio_multimodal",
                args=[
                    oferta["id"],
                    video_r2_url,
                    texto_ia,
                ],
                queue="ai_multimodal_queue",
            )
            motivo = (
                "avistamentos"
                if (oferta.get("vezes_avistado") or 0) >= MIN_AVISTAMENTOS_IA
                else f"score_{SCORE_DESPACHO_IMEDIATO}"
            )
            logger.info(
                "Oferta %s (score %s) despachada para processamento multimodal; motivo=%s.",
                oferta["id"],
                score,
                motivo,
            )

        return {
            "status": "qualified",
            "oferta_id": oferta["id"],
            "score": oferta["score"],
            "video_uploaded": bool(video_r2_url),
        }
    except Exception as error:
        if self.request.retries >= self.max_retries:
            logger.error(
                "Qualificação descartada definitivamente ad=%s url=%s motivo=%s: %s",
                campos.get("ad_id"),
                campos.get("url_destino"),
                type(error).__name__,
                error,
            )
            return {
                "status": "discarded",
                "ad_id": campos.get("ad_id"),
                "url_destino": campos.get("url_destino"),
                "motivo": type(error).__name__,
            }
        logger.exception("Falha ao qualificar anúncio %s: %s", campos.get("ad_id"), error)
        raise self.retry(exc=error, countdown=15 * (2**self.request.retries)) from error


LOTE_REVISAO = 5
LOTE_GRUPOS = 20


def _lote_revisao() -> int:
    bruto = os.environ.get("LOTE_REVISAO_CONCLUIDAS", "").strip()
    if not bruto:
        return LOTE_REVISAO
    try:
        return max(1, int(bruto))
    except ValueError:
        return LOTE_REVISAO


SQL_DRENAR_PENDENTES = """
SELECT id, url_video_r2, copy_texto, phash_criativo, phash_perceptual,
       falhas_ia, falhas_ia_em
FROM ofertas
WHERE status_qualificacao = 'pendente'
  AND score >= %(limiar)s
  AND url_video_r2 IS NOT NULL
ORDER BY id
"""


@app.task(name="tasks.qualification.revisar_concluidas")
def revisar_concluidas():
    """Agrupa criativos repetidos e lê o preço das concluídas que ainda não têm moeda."""
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            pendentes = ids_para_agrupar(cur, LOTE_GRUPOS)
        conn.commit()
    for oferta_id in pendentes:
        try:
            with get_pool().connection() as conn:
                vincular_grupo(conn, oferta_id)
        except Exception:
            logger.exception("Falha ao agrupar a oferta %s.", oferta_id)
    lote = _lote_revisao()
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            ausentes = listar_precos_ausentes(cur, lote)
        conn.commit()
    lidos = 0
    for linha in ausentes:
        try:
            with get_pool().connection() as conn:
                if aplicar_preco_lido(conn, int(linha["id"]), linha.get("url_destino")):
                    lidos += 1
        except Exception:
            logger.exception("Falha ao ler o preço da oferta %s.", linha.get("id"))
    consultados = 0
    if sourcing_http_ativo():
        with get_pool().connection() as conn:
            with conn.cursor() as cur:
                sem_fornecedor = listar_sem_fornecedor(cur, lote)
            conn.commit()
        for linha in sem_fornecedor:
            try:
                with get_pool().connection() as conn:
                    if aplicar_fornecedor(conn, linha):
                        consultados += 1
            except Exception:
                logger.exception("Falha ao consultar o fornecedor da oferta %s.", linha.get("id"))
    return {"agrupadas": len(pendentes), "precos_consultados": lidos, "fornecedores_consultados": consultados}


@app.task(name="tasks.qualification.drenar_pendentes")
def drenar_pendentes():
    """Promove, uma vez, as pendentes que já atingem a régua imediata e têm vídeo no R2."""
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(SQL_DRENAR_PENDENTES, {"limiar": DESPACHO_IMEDIATO})
            candidatas = cur.fetchall()
        conn.commit()

    despachadas = 0
    duplicadas = 0
    bloqueadas = 0
    for oferta in candidatas:
        if not _pode_despachar_ia(oferta):
            bloqueadas += 1
            continue
        phash = oferta.get("phash_criativo")
        visual = oferta.get("phash_perceptual")
        if (phash or visual) and not _deve_analisar(phash, oferta["id"], visual):
            duplicadas += 1
            continue
        video = oferta["url_video_r2"]
        if _url_video_ja_analisada(video, oferta["id"]):
            duplicadas += 1
            continue
        app.send_task(
            "src.worker_ia.processar_anuncio_multimodal",
            args=[oferta["id"], video, oferta.get("copy_texto") or ""],
            queue="ai_multimodal_queue",
        )
        despachadas += 1
        logger.info(
            "Oferta %s despachada na drenagem; motivo=score_%s.",
            oferta["id"],
            DESPACHO_IMEDIATO,
        )

    resultado = {
        "lidas": len(candidatas),
        "despachadas": despachadas,
        "duplicadas": duplicadas,
        "bloqueadas": bloqueadas,
    }
    logger.info("Drenagem de pendentes concluída: %s.", resultado)
    return resultado


@app.task(name="tasks.qualification.revisar_fornecedores")
def revisar_fornecedores() -> dict:
    """Relê o COGS de canônicas com mais de 7 dias. 404 vira indisponivel; alta acima de 15% vira reajuste."""
    if not sourcing_http_ativo():
        return {"lidos": 0, "fila": 0, "status": "desativado"}
    from src.fornecedor import listar_revisao_fornecedor, revisar_fornecedor

    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            lote = listar_revisao_fornecedor(cur, 20)
        conn.commit()
    lidos = 0
    for linha in lote:
        try:
            with get_pool().connection() as conn:
                revisar_fornecedor(conn, linha)
            lidos += 1
        except Exception:
            logger.exception("Falha ao revisar o fornecedor da oferta %s.", linha.get("id"))
    return {"lidos": lidos, "fila": len(lote)}
