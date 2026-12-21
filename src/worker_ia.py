import hashlib
import ipaddress
import json
import logging
import math
import os
import socket
import sys
import tempfile
import time
import uuid
from decimal import ROUND_HALF_UP, Decimal
from urllib.parse import urljoin, urlsplit

import requests
import yaml
from celery.signals import worker_process_init, worker_process_shutdown
from google import genai
from google.genai import types
from google.genai.errors import ClientError
from jinja2 import Template
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from pydantic import ValidationError

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from core.celery_app import app  # noqa: E402
from core.pontuacao import BONUS_ANALISE_IA, TETO_SCORE  # noqa: E402
from core.secrets import ler_segredo  # noqa: E402
from schemas import (  # noqa: E402
    TIPOS_ANGULO,
    AnaliseAnuncioSchema,
    ParecerJuizSchema,
    PecasVariacaoSchema,
    nicho_canonico,
    schema_geracao_angulo,
)
from src.agrupamento import vincular_grupo  # noqa: E402
from src.comercial import aplicar_preco_lido, qualificar_pagina  # noqa: E402
from src.midia_r2 import url_leitura  # noqa: E402
from src.phash_visual import LIMIAR_HAMMING  # noqa: E402
from src.reprocesso_ia import classe_da_excecao, revalidar_texto  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s - [%(levelname)s] - %(message)s")
logger = logging.getLogger(__name__)

cliente_ia = genai.Client(api_key=ler_segredo("GEMINI_API_KEY"))

# Pool limitado a 1-2 conexões por processo worker do Celery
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


def _aplicar_governanca_prompt(config: object) -> tuple[str, float]:
    """O YAML só troca o literal se o modelo for o contratado e a temperatura estiver em [0, 1]."""
    modelo = "gemini-3.8-flash"
    temperatura = 0.2
    if not isinstance(config, dict):
        return modelo, temperatura
    if config.get("model") == "gemini-3.8-flash":
        modelo = "gemini-3.8-flash"
    lida = config.get("temperature")
    if isinstance(lida, (int, float)) and not isinstance(lida, bool) and 0 <= float(lida) <= 1:
        temperatura = float(lida)
    return modelo, temperatura


MODELO_ANALISE = "gemini-3.8-flash"
TEMPERATURA_ANALISE = 0.2
PERSONA_PATH = os.path.join(BASE_DIR, "prompts", "system_persona.yaml")
ANGULO_PATH = os.path.join(BASE_DIR, "prompts", "angulo_ab.jinja")
instrucao_sistema = (
    "Você é um estrategista de tráfego pago nível Doutor. "
    "Extraia informações de VSLs e anúncios com precisão cirúrgica."
)
instrucao_angulo = "Você propõe um único ângulo de venda para um teste A/B."

if os.path.exists(PERSONA_PATH):
    try:
        with open(PERSONA_PATH, "r", encoding="utf-8") as f:
            config_persona = yaml.safe_load(f)
            if isinstance(config_persona, dict):
                lida = config_persona.get("instruction")
                if isinstance(lida, str) and lida.strip():
                    instrucao_sistema = lida.strip()
                lida_angulo = config_persona.get("angulo_instruction")
                if isinstance(lida_angulo, str) and lida_angulo.strip():
                    instrucao_angulo = lida_angulo.strip()
            MODELO_ANALISE, TEMPERATURA_ANALISE = _aplicar_governanca_prompt(config_persona)
    except Exception as e:
        logger.warning(f"Falha ao ler {PERSONA_PATH}, usando instrução padrão: {e}")
MODELO_EMBEDDING = "gemini-embedding-2"
DIMENSAO_EMBEDDING = 768
FILA_DEAD_LETTER = "ai_dead_letter"
TAREFA_DEAD_LETTER = "src.worker_ia.reprocessar_falha_definitiva"
MILHAO_TOKENS = Decimal(1_000_000)
PRECISAO_CUSTO = Decimal("0.000001")
_tokens_embedding_pendentes: dict[str, int | None] = {"valor": None}
JANELA_VIDEO_FIM = "30s"
LIMITE_COPY_PROMPT = 2000
LOTE_ANGULOS = 3

MAX_VIDEO_BYTES = 250 * 1024 * 1024  # Teto de 250 MB para proteger tmpfs
PROCESSING_LEASE_SECONDS = 2 * 60 * 60
R2_HOST_SUFFIX = "r2.cloudflarestorage.com"
MAX_VIDEO_REDIRECTS = 5


def _reservar_oferta_para_processamento(oferta_id: int) -> tuple[str, int, str | None]:
    """Reserva a oferta com um token exclusivo e recupera reservas abandonadas."""
    token = str(uuid.uuid4())
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE ofertas
                SET status_qualificacao = 'processando_ia',
                    processamento_iniciado_em = CURRENT_TIMESTAMP,
                    processamento_token = %s
                WHERE id = %s
                  AND status_qualificacao != 'concluido'
                  AND (
                      status_qualificacao != 'processando_ia'
                      OR processamento_iniciado_em IS NULL
                      OR processamento_iniciado_em <
                          CURRENT_TIMESTAMP - (%s * INTERVAL '1 second')
                  )
                RETURNING id;
                """,
                (token, oferta_id, PROCESSING_LEASE_SECONDS),
            )
            row = cur.fetchone()
            if row:
                conn.commit()
                return "reserved", 0, token

            cur.execute(
                """
                SELECT status_qualificacao,
                       GREATEST(
                           0,
                           CEIL(EXTRACT(EPOCH FROM (
                               processamento_iniciado_em
                               + (%s * INTERVAL '1 second')
                               - CURRENT_TIMESTAMP
                           )))
                       )::INTEGER AS lease_remaining
                FROM ofertas
                WHERE id = %s;
                """,
                (PROCESSING_LEASE_SECONDS, oferta_id),
            )
            row = cur.fetchone()
            conn.commit()
            if not row:
                return "missing", 0, None
            if row["status_qualificacao"] == "concluido":
                return "completed", 0, None
            if row["status_qualificacao"] == "processando_ia":
                return "processing", row["lease_remaining"] or 0, None
            return "unavailable", 0, None


TETO_RESPOSTA_BRUTA = 20_000
TETO_MOTIVO_IA = 500


def _gravar_falha_definitiva(cur, oferta_id: int, contexto: dict) -> None:
    """A linha na tabela existe antes de qualquer publicação na fila."""
    estrutural = contexto.get("classe") == "estrutural"
    bruta = contexto.get("bruta") if estrutural else None
    if isinstance(bruta, str):
        bruta = bruta[:TETO_RESPOSTA_BRUTA] or None
    else:
        bruta = None
    motivo = str(contexto.get("motivo") or "")[:TETO_MOTIVO_IA] or None
    cur.execute(
        """
        UPDATE ofertas
        SET falhas_ia = falhas_ia + %(inc_estrutural)s,
            falhas_ia_transporte = falhas_ia_transporte + %(inc_transporte)s,
            falhas_ia_em = CASE
                WHEN %(inc_estrutural)s = 1 THEN CURRENT_TIMESTAMP
                ELSE falhas_ia_em
            END,
            resposta_ia_bruta = CASE
                WHEN %(inc_estrutural)s = 1 THEN %(bruta)s
                ELSE resposta_ia_bruta
            END,
            resposta_ia_motivo = CASE
                WHEN %(inc_estrutural)s = 1 THEN %(motivo)s
                ELSE resposta_ia_motivo
            END
        WHERE id = %(id)s
        """,
        {
            "inc_estrutural": int(estrutural),
            "inc_transporte": int(not estrutural),
            "bruta": bruta,
            "motivo": motivo if estrutural else None,
            "id": oferta_id,
        },
    )
    analise = contexto.get("analise")
    uso = contexto.get("uso_tokens")
    cur.execute(
        """
        INSERT INTO falha_ia_definitiva (
            oferta_id, video_url_r2, ad_copy_texto, analise, uso_tokens, erro, classe, estado
        ) VALUES (
            %(oferta_id)s, %(video)s, %(copy)s, %(analise)s::jsonb, %(uso)s::jsonb, %(erro)s, %(classe)s, 'pendente'
        )
        """,
        {
            "oferta_id": oferta_id,
            "video": contexto.get("video_url_r2"),
            "copy": contexto.get("ad_copy_texto"),
            "analise": json.dumps(analise) if isinstance(analise, dict) else None,
            "uso": json.dumps(uso) if isinstance(uso, dict) else None,
            "erro": str(contexto.get("erro") or "")[:TETO_MOTIVO_IA],
            "classe": "estrutural" if estrutural else "transporte",
        },
    )


def _liberar_reserva_erro(
    oferta_id: int,
    token: str,
    definitiva: bool = False,
    contexto: dict | None = None,
):
    """Restaura somente a reserva pertencente a esta execução."""
    if not definitiva:
        contexto = None
    incremento = 0 if contexto else int(definitiva)
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE ofertas
                SET status_qualificacao = 'pendente',
                    processamento_iniciado_em = NULL,
                    processamento_token = NULL,
                    falhas_ia = falhas_ia + %(incremento)s,
                    falhas_ia_em = CASE WHEN %(incremento)s = 1 THEN CURRENT_TIMESTAMP ELSE falhas_ia_em END
                WHERE id = %(id)s
                  AND status_qualificacao = 'processando_ia'
                  AND processamento_token = %(token)s;
                """,
                {"incremento": incremento, "id": oferta_id, "token": token},
            )
            if contexto:
                _gravar_falha_definitiva(cur, oferta_id, contexto)
            conn.commit()


SQL_PROPAGAR_IRMAS = """
UPDATE ofertas AS irma
SET transcricao_video = origem.transcricao_video,
    gancho_3s = origem.gancho_3s,
    nicho = origem.nicho,
    sub_nicho = origem.sub_nicho,
    gatilho_mental = origem.gatilho_mental,
    tipo_angulo = origem.tipo_angulo,
    objecoes_quebradas = origem.objecoes_quebradas,
    angulos_alternativos = origem.angulos_alternativos,
    embedding_analise = origem.embedding_analise,
    embedding_texto_hash = origem.embedding_texto_hash,
    score = LEAST(irma.score + %(bonus)s, %(teto)s),
    status_qualificacao = 'pendente_lp',
    dados_comerciais_ausentes = FALSE,
    processamento_iniciado_em = NULL,
    processamento_token = NULL
FROM ofertas AS origem
WHERE origem.id = %(id)s
  AND irma.id <> origem.id
  AND irma.status_qualificacao = 'pendente'
  AND (
    irma.url_video_r2 = origem.url_video_r2
    OR irma.phash_criativo = origem.phash_criativo
    OR (
      irma.phash_perceptual IS NOT NULL
      AND origem.phash_perceptual IS NOT NULL
      AND bit_count(irma.phash_perceptual # origem.phash_perceptual) <= %(limiar)s
    )
  )
RETURNING irma.id, irma.url_destino;
"""


def _componente_custo(tokens: object, usd_por_milhao: object) -> Decimal | None:
    if isinstance(tokens, bool) or not isinstance(tokens, int) or tokens < 0 or usd_por_milhao is None:
        return None
    return (Decimal(tokens) * Decimal(str(usd_por_milhao))) / MILHAO_TOKENS


def custo_tokens_usd(
    uso: dict | None,
    preco_analise: dict | None,
    preco_embedding: dict | None,
) -> tuple[Decimal | None, str | None]:
    """Soma o preço vigente do modelo de análise e, se houver, o do embedding."""
    if not preco_analise:
        return None, None
    partes = [
        _componente_custo(uso.get("prompt") if uso else None, preco_analise.get("usd_por_milhao_prompt")),
        _componente_custo(uso.get("saida") if uso else None, preco_analise.get("usd_por_milhao_saida")),
    ]
    if preco_embedding:
        partes.append(
            _componente_custo(
                uso.get("embedding") if uso else None,
                preco_embedding.get("usd_por_milhao_prompt"),
            )
        )
    conhecidas = [parte for parte in partes if parte is not None]
    versao = preco_analise.get("versao")
    if not conhecidas:
        return None, versao if isinstance(versao, str) else None
    total = sum(conhecidas, Decimal(0)).quantize(PRECISAO_CUSTO, rounding=ROUND_HALF_UP)
    return total, versao if isinstance(versao, str) else None


def _preco_vigente(cur, modelo: str) -> dict | None:
    cur.execute(
        """
        SELECT versao, usd_por_milhao_prompt, usd_por_milhao_saida
        FROM preco_modelo_ia
        WHERE modelo = %s
        ORDER BY vigente_desde DESC, versao DESC
        LIMIT 1
        """,
        (modelo,),
    )
    linha = cur.fetchone()
    if not isinstance(linha, dict):
        return None
    return linha


def persistir_resultado_ia(
    oferta_id: int,
    dados: dict,
    embedding: list,
    token: str,
    uso_tokens: dict | None = None,
) -> bool:
    """Grava o enriquecimento somente se esta execução ainda possui a reserva."""
    embedding_str = f"[{','.join(map(str, embedding))}]"
    uso_tokens = uso_tokens or {}
    moeda = dados.get("preco_moeda")
    preco = dados.get("preco_oferta_estimado")
    if moeda not in {"BRL", "USD"}:
        preco = None
        moeda = None

    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            preco_analise = _preco_vigente(cur, MODELO_ANALISE)
            preco_embedding = _preco_vigente(cur, MODELO_EMBEDDING)
            custo, versao_preco = custo_tokens_usd(uso_tokens, preco_analise, preco_embedding)
            if preco_analise is None:
                logger.warning(
                    "[Oferta %s] Análise gravada sem preço vigente para %s.",
                    oferta_id,
                    MODELO_ANALISE,
                )
            cur.execute(
                """
                UPDATE ofertas
                SET transcricao_video = %(transcricao)s,
                    gancho_3s = %(gancho)s,
                    nicho = %(nicho)s,
                    sub_nicho = %(sub_nicho)s,
                    gatilho_mental = %(gatilho)s,
                    tipo_angulo = %(tipo_angulo)s,
                    preco_oferta_estimado = %(preco)s,
                    preco_moeda = %(moeda)s,
                    margem_estimada_pct = %(margem)s,
                    termos_busca = %(termos)s::jsonb,
                    nivel_risco = %(nivel_risco)s,
                    alertas_risco = %(alertas_risco)s::jsonb,
                    objecoes_quebradas = %(objecoes)s::jsonb,
                    angulos_alternativos = %(angulos)s::jsonb,
                    embedding_analise = %(embedding)s::vector,
                    embedding_texto_hash = %(embedding_texto_hash)s,
                    tokens_prompt_ia = %(tokens_prompt)s,
                    tokens_saida_ia = %(tokens_saida)s,
                    custo_tokens_ia = %(custo)s,
                    modelo_ia = %(modelo)s,
                    versao_preco_ia = %(versao_preco)s,
                    analise_concluida_em = CURRENT_TIMESTAMP,
                    score = CASE
                        WHEN status_qualificacao != 'concluido' THEN LEAST(score + %(bonus)s, %(teto)s)
                        ELSE score
                    END,
                    dados_comerciais_ausentes = %(ausentes)s,
                    status_qualificacao = 'concluido',
                    processamento_iniciado_em = NULL,
                    processamento_token = NULL
                WHERE id = %(id)s
                  AND processamento_token = %(token)s;
                """,
                {
                    "transcricao": dados["transcricao_video"],
                    "gancho": dados["gancho_3s"],
                    "nicho": dados["nicho"],
                    "sub_nicho": dados.get("sub_nicho"),
                    "gatilho": dados["gatilho_mental"],
                    "tipo_angulo": dados.get("tipo_angulo"),
                    "preco": preco,
                    "ausentes": preco is None,
                    "moeda": moeda,
                    "margem": dados.get("margem_estimada_pct"),
                    "termos": json.dumps(dados.get("termos_busca") or []),
                    "nivel_risco": dados.get("nivel_risco") or "baixo",
                    "alertas_risco": json.dumps(
                        [
                            item.model_dump() if hasattr(item, "model_dump") else item
                            for item in (dados.get("alertas_risco") or [])
                        ]
                    ),
                    "objecoes": json.dumps(dados.get("objecoes_quebradas", [])),
                    "angulos": "[]",
                    "embedding": embedding_str,
                    "embedding_texto_hash": _hash_texto_embedding(_texto_embedding(dados)),
                    "tokens_prompt": uso_tokens.get("prompt"),
                    "tokens_saida": uso_tokens.get("saida"),
                    "custo": custo,
                    "modelo": MODELO_ANALISE,
                    "versao_preco": versao_preco,
                    "token": token,
                    "id": oferta_id,
                    "bonus": BONUS_ANALISE_IA,
                    "teto": TETO_SCORE,
                },
            )
            persisted = cur.rowcount == 1
            irmas = []
            url_destino = None
            if persisted:
                cur.execute("SELECT url_destino FROM ofertas WHERE id = %(id)s", {"id": oferta_id})
                linha_url = cur.fetchone()
                if isinstance(linha_url, dict):
                    url_destino = linha_url.get("url_destino")
                cur.execute(
                    SQL_PROPAGAR_IRMAS,
                    {"id": oferta_id, "bonus": BONUS_ANALISE_IA, "teto": TETO_SCORE, "limiar": LIMIAR_HAMMING},
                )
                encontradas = cur.fetchall()
                irmas = encontradas if isinstance(encontradas, list) else []
            conn.commit()
    if persisted:
        try:
            with get_pool().connection() as conn:
                aplicar_preco_lido(conn, oferta_id, url_destino if isinstance(url_destino, str) else None)
        except Exception:
            logger.exception("Oferta %s concluída sem ler o preço da página.", oferta_id)
    for irma in irmas:
        if not isinstance(irma, dict):
            continue
        with get_pool().connection() as conn:
            qualificar_pagina(conn, irma["id"], irma.get("url_destino"))
    if irmas:
        logger.info("Oferta %s propagou o criativo para %s irmãs.", oferta_id, len(irmas))
    if persisted:
        try:
            with get_pool().connection() as conn:
                vincular_grupo(conn, oferta_id)
        except Exception:
            logger.exception("Oferta %s concluída sem agrupar o criativo.", oferta_id)
    return persisted


def _hosts_r2_permitidos() -> set[str]:
    hosts = set()
    public_url = ler_segredo("CLOUDFLARE_R2_PUBLIC_URL").strip()
    if public_url:
        hostname = urlsplit(public_url).hostname
        if hostname:
            hosts.add(hostname.lower().rstrip("."))
    return hosts


def _host_r2_permitido(hostname: str) -> bool:
    host = hostname.lower().rstrip(".")
    if host == R2_HOST_SUFFIX or host.endswith(f".{R2_HOST_SUFFIX}"):
        return True
    return host in _hosts_r2_permitidos()


def _endereco_publico(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    return bool(ip.is_global)


def _rejeitar_ip_nao_publico(hostname: str) -> None:
    try:
        infos = socket.getaddrinfo(hostname, 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError("Não foi possível resolver o host do vídeo.") from exc
    if not infos:
        raise ValueError("Não foi possível resolver o host do vídeo.")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not _endereco_publico(ip):
            raise ValueError("O host do vídeo resolve para um endereço não público.")


def _validar_url_video_r2(video_url: str) -> None:
    try:
        parsed = urlsplit(video_url)
    except ValueError as exc:
        raise ValueError("URL de vídeo inválida.") from exc
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("A URL do vídeo precisa usar HTTPS e um host permitido.")
    if not _host_r2_permitido(parsed.hostname):
        raise ValueError("A URL do vídeo não pertence a um host permitido.")
    _rejeitar_ip_nao_publico(parsed.hostname)


def _abrir_stream_video_r2(video_url: str):
    current_url = video_url
    for _ in range(MAX_VIDEO_REDIRECTS + 1):
        _validar_url_video_r2(current_url)
        response = requests.get(
            current_url,
            stream=True,
            timeout=30,
            allow_redirects=False,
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
        except requests.RequestException:
            response.close()
            raise
        return response
    raise ValueError("O vídeo excedeu o limite de redirecionamentos permitidos.")


def _baixar_video_temporario(video_url_r2: str) -> str:
    """Download em tmpfs com proteção de cota e limpeza em caso de falha[cite: 1]."""
    url = url_leitura(video_url_r2)
    if not url:
        raise ValueError("Não foi possível resolver a URL do vídeo.")
    bytes_baixados = 0
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as tmp:
            tmp_path = tmp.name
            with _abrir_stream_video_r2(url) as response:
                for chunk in response.iter_content(chunk_size=1024 * 1024):
                    bytes_baixados += len(chunk)
                    if bytes_baixados > MAX_VIDEO_BYTES:
                        raise ValueError(
                            f"Vídeo excedeu o limite máximo seguro de {MAX_VIDEO_BYTES // (1024 * 1024)} MB."
                        )
                    tmp.write(chunk)
        return tmp_path
    except Exception:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError as cleanup_error:
                logger.warning(
                    "Falha ao remover download temporário incompleto %s: %s",
                    tmp_path,
                    cleanup_error,
                )
        raise


def _estado_arquivo(video_file) -> str:
    state = video_file.state
    name = getattr(state, "name", None)
    if isinstance(name, str) and name:
        return name
    return str(state)


def _aguardar_upload_ativo(video_file, timeout_segundos: int = 90):
    """Guardrail contra travamento indefinido na File API (Timeout de 90s)[cite: 1]."""
    tempo_inicio = time.time()
    while _estado_arquivo(video_file) == "PROCESSING":
        if time.time() - tempo_inicio > timeout_segundos:
            raise TimeoutError(f"A File API excedeu o limite de {timeout_segundos}s.")
        time.sleep(2.5)
        video_file = cliente_ia.files.get(name=video_file.name)

    estado = _estado_arquivo(video_file)
    if estado != "ACTIVE":
        raise ValueError(f"Falha no processamento da mídia: estado '{estado}'.")
    return video_file


def _enquadrar_nicho(dados: dict) -> dict:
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


def _texto_embedding(dados: dict) -> str:
    transcricao = str(dados["transcricao_video"])[:500]
    nicho = str(dados["nicho"])
    sub = str(dados.get("sub_nicho") or "").strip()
    if sub:
        nicho = f"{nicho}: {sub}"
    return f"{nicho} | {dados['gatilho_mental']} | {dados['gancho_3s']} | {transcricao}"


def _hash_texto_embedding(texto: str) -> str:
    return hashlib.sha256(texto.encode("utf-8")).hexdigest()


def _vetor_de_texto(texto: str) -> list[float] | None:
    bruto = texto.strip()
    if bruto.startswith("[") and bruto.endswith("]"):
        bruto = bruto[1:-1]
    if not bruto.strip():
        return None
    try:
        vetor = [float(parte) for parte in bruto.split(",")]
    except ValueError:
        return None
    if len(vetor) != DIMENSAO_EMBEDDING or not all(math.isfinite(valor) for valor in vetor):
        return None
    return vetor


def _embedding_em_cache(texto_hash: str, oferta_id: int) -> list[float] | None:
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT embedding_analise::text AS embedding
                FROM ofertas
                WHERE embedding_texto_hash = %s
                  AND embedding_analise IS NOT NULL
                  AND id <> %s
                LIMIT 1
                """,
                (texto_hash, oferta_id),
            )
            row = cur.fetchone()
            conn.commit()
    if not row or not row.get("embedding"):
        return None
    return _vetor_de_texto(row["embedding"])


def _registrar_tokens_embedding(valor: object) -> None:
    if isinstance(valor, bool) or not isinstance(valor, int) or valor < 0:
        _tokens_embedding_pendentes["valor"] = None
        return
    _tokens_embedding_pendentes["valor"] = valor


def _consumir_tokens_embedding() -> int | None:
    valor = _tokens_embedding_pendentes["valor"]
    _tokens_embedding_pendentes["valor"] = None
    return valor


def _tokens_prompt_embedding(resposta) -> int | None:
    uso = getattr(resposta, "usage_metadata", None)
    if uso is None and isinstance(resposta, dict):
        uso = resposta.get("usage_metadata")
    if isinstance(uso, dict):
        total = uso.get("prompt_token_count")
    else:
        total = getattr(uso, "prompt_token_count", None) if uso is not None else None
    if isinstance(total, bool) or not isinstance(total, int) or total < 0:
        return None
    return total


def _obter_vetor_embedding(oferta_id: int, dados: dict) -> list[float]:
    _registrar_tokens_embedding(None)
    texto_hash = _hash_texto_embedding(_texto_embedding(dados))
    vetor = _embedding_em_cache(texto_hash, oferta_id)
    if vetor is not None:
        logger.info("[Oferta %s] Embedding reutilizado pelo hash do texto.", oferta_id)
        return vetor

    embedding_res = cliente_ia.models.embed_content(
        model=MODELO_EMBEDDING,
        contents=_texto_embedding(dados),
        config=types.EmbedContentConfig(
            task_type="RETRIEVAL_DOCUMENT",
            output_dimensionality=DIMENSAO_EMBEDDING,
        ),
    )
    _registrar_tokens_embedding(_tokens_prompt_embedding(embedding_res))
    return _vetor_embedding(embedding_res)


def _vetor_embedding(resposta) -> list[float]:
    embeddings = getattr(resposta, "embeddings", None)
    if embeddings is None and isinstance(resposta, dict):
        if "embedding" in resposta:
            return list(resposta["embedding"])
        embeddings = resposta.get("embeddings")
    if not embeddings:
        raise ValueError("A resposta de embedding não contém um vetor.")
    primeiro = embeddings[0]
    valores = getattr(primeiro, "values", None)
    if valores is None and isinstance(primeiro, dict):
        valores = primeiro.get("values")
    if not valores:
        raise ValueError("A resposta de embedding não contém um vetor.")
    vetor = list(valores)
    if len(vetor) != DIMENSAO_EMBEDDING:
        raise ValueError(f"Embedding com {len(vetor)} dimensões; a coluna espera {DIMENSAO_EMBEDDING}.")
    return vetor


def _erro_permanente(erro: Exception) -> bool:
    if isinstance(erro, (ValueError, json.JSONDecodeError)):
        return True
    codigo = getattr(erro, "code", None)
    return isinstance(erro, ClientError) and isinstance(codigo, int) and 400 <= codigo < 500 and codigo != 429


def _erro_configuracao(erro: Exception) -> bool:
    """Chave inválida, permissão negada ou modelo inexistente: não é culpa da oferta."""
    if not isinstance(erro, ClientError):
        return False
    if erro.code in (401, 403, 404):
        return True
    texto = f"{getattr(erro, 'status', '') or ''} {getattr(erro, 'message', '') or ''}".upper()
    return erro.code == 400 and ("API_KEY" in texto or "API KEY" in texto)


def _kwargs_retry(task, analise: dict | None, uso_tokens: dict | None) -> dict:
    if not analise:
        return {}
    atuais = task.request.kwargs
    novos = dict(atuais) if isinstance(atuais, dict) else {}
    novos["analise"] = analise
    novos["uso_tokens"] = uso_tokens
    return {"kwargs": novos}


def _publicar_falha_definitiva(
    oferta_id: int,
    video_url_r2: str | None,
    ad_copy_texto: str | None,
    analise: dict | None,
    uso_tokens: dict | None,
    erro: Exception,
) -> None:
    """Entrega a falha definitiva com a análise já paga, para reprocessar sem novo upload."""
    app.send_task(
        TAREFA_DEAD_LETTER,
        kwargs={
            "oferta_id": oferta_id,
            "video_url_r2": video_url_r2,
            "ad_copy_texto": ad_copy_texto,
            "analise": analise,
            "uso_tokens": uso_tokens,
            "erro": f"{type(erro).__name__}: {erro}"[:500],
        },
        queue=FILA_DEAD_LETTER,
    )


def _montar_contexto_falha(
    erro: Exception,
    analise: dict | None,
    uso_tokens: dict | None,
    video_url_r2: str | None,
    ad_copy_texto: str | None,
    resposta_bruta: str | None,
) -> dict:
    classe = classe_da_excecao(erro)
    return {
        "classe": classe,
        "bruta": resposta_bruta if classe == "estrutural" else None,
        "motivo": f"{type(erro).__name__}: {erro}",
        "analise": analise,
        "uso_tokens": uso_tokens,
        "video_url_r2": video_url_r2,
        "ad_copy_texto": ad_copy_texto,
        "erro": f"{type(erro).__name__}: {erro}",
    }


def _tratar_falha_processamento(
    task,
    oferta_id: int,
    lease_token: str,
    erro: Exception,
    analise: dict | None = None,
    uso_tokens: dict | None = None,
    video_url_r2: str | None = None,
    ad_copy_texto: str | None = None,
    republicar: bool = True,
    resposta_bruta: str | None = None,
) -> dict:
    configuracao = _erro_configuracao(erro)
    definitiva = not configuracao and (_erro_permanente(erro) or task.request.retries >= task.max_retries)
    entregue = False
    contexto = (
        _montar_contexto_falha(erro, analise, uso_tokens, video_url_r2, ad_copy_texto, resposta_bruta)
        if definitiva and republicar
        else None
    )
    try:
        if contexto is None:
            _liberar_reserva_erro(oferta_id, lease_token, definitiva and republicar)
        else:
            _liberar_reserva_erro(oferta_id, lease_token, definitiva and republicar, contexto)
        entregue = True
    except Exception as cleanup_error:
        logger.exception(
            "[Oferta %s] Falha ao liberar reserva após erro: %s",
            oferta_id,
            cleanup_error,
        )
    if configuracao:
        logger.critical(
            "[Oferta %s] Erro de configuração do Gemini; oferta não penalizada: %s",
            oferta_id,
            erro,
        )
        return {"status": "config_error", "oferta_id": oferta_id}
    if definitiva:
        if not entregue:
            return {"status": "erro_persistencia", "oferta_id": oferta_id}
        if republicar:
            try:
                _publicar_falha_definitiva(
                    oferta_id,
                    video_url_r2,
                    ad_copy_texto,
                    analise,
                    uso_tokens,
                    erro,
                )
            except Exception:
                logger.exception(
                    "[Oferta %s] A fila %s não recebeu a falha; a tabela segue como reprocesso.",
                    oferta_id,
                    FILA_DEAD_LETTER,
                )
            logger.error(
                "[Oferta %s] Falha permanente gravada e publicada em %s (%s): %s",
                oferta_id,
                FILA_DEAD_LETTER,
                type(erro).__name__,
                erro,
            )
        else:
            logger.error(
                "[Oferta %s] Reprocesso da dead letter falhou de forma definitiva (%s): %s",
                oferta_id,
                type(erro).__name__,
                erro,
            )
        return {"status": "dead_letter", "oferta_id": oferta_id}

    logger.error("[Oferta %s] Erro: %s. Executando retry...", oferta_id, erro)
    raise task.retry(
        exc=erro,
        countdown=15 * (2**task.request.retries),
        **_kwargs_retry(task, analise, uso_tokens),
    ) from erro


def _parte_video(video_file):
    mime = getattr(video_file, "mime_type", None) or "video/mp4"
    return types.Part(
        file_data=types.FileData(file_uri=video_file.uri, mime_type=mime),
        video_metadata=types.VideoMetadata(start_offset="0s", end_offset=JANELA_VIDEO_FIM),
    )


def _config_geracao():
    return types.GenerateContentConfig(
        temperature=TEMPERATURA_ANALISE,
        response_mime_type="application/json",
        response_schema=AnaliseAnuncioSchema,
        system_instruction=instrucao_sistema,
        thinking_config=types.ThinkingConfig(thinking_budget=0),
    )


def _registrar_uso_tokens(oferta_id: int, resposta) -> dict:
    uso = getattr(resposta, "usage_metadata", None)
    prompt_tokens = getattr(uso, "prompt_token_count", None) if uso else None
    candidatos = getattr(uso, "candidates_token_count", None) if uso else None
    total_tokens = getattr(uso, "total_token_count", None) if uso else None
    logger.info(
        "[Oferta %s] Consumo Gemini: prompt=%s, completion=%s, total=%s tokens.",
        oferta_id,
        prompt_tokens,
        candidatos,
        total_tokens,
    )
    return {
        "prompt": prompt_tokens if isinstance(prompt_tokens, int) else None,
        "saida": candidatos if isinstance(candidatos, int) else None,
    }


def _limitar_copy_prompt(ad_copy_texto: str) -> str:
    if len(ad_copy_texto) <= LIMITE_COPY_PROMPT:
        return ad_copy_texto
    logger.info(
        "Copy truncada de %s para %s caracteres no prompt.",
        len(ad_copy_texto),
        LIMITE_COPY_PROMPT,
    )
    return ad_copy_texto[:LIMITE_COPY_PROMPT]


def _obter_prompt_final(ad_copy_texto: str) -> str:
    """Carrega template Jinja2 externo ou utiliza fallback estático."""
    ad_copy_texto = _limitar_copy_prompt(ad_copy_texto)
    prompt_path = os.path.join(BASE_DIR, "prompts", "extracao_vsl.jinja")
    if os.path.exists(prompt_path):
        with open(prompt_path, "r", encoding="utf-8") as f:
            template = Template(f.read())
        return template.render(ad_copy_texto=ad_copy_texto)

    return (
        "Analise só os primeiros 30 segundos deste anúncio.\n"
        "1. Extraia o gancho visual dos 3 primeiros segundos e a fala desses 30 segundos.\n"
        "2. Leia a copy abaixo para entender a promessa escrita.\n"
        "3. Classifique o nicho com um nome do catálogo. Fora de Outros, deixe sub_nicho nulo.\n"
        "4. Preencha preço só com moeda BRL ou USD dita no vídeo ou na copy.\n"
        "5. A margem é estimativa de sourcing na China. Não preencha fornecedor, COGS nem review.\n"
        "6. termos_busca: 1 ou 2 nomes curtos de produto para o Google Shopping, sem URL.\n"
        "7. Risco CDC/reguladores/Meta: nivel_risco e alertas_risco só com evidência concreta. "
        "Tipos: regulatorio, garantia_sem_lastro, alegacao_saude, atributo_pessoal, marca_copia. "
        "Sem risco, alertas_risco [] e nivel_risco baixo.\n"
        "--- COPY ORIGINAL INTERCEPTADA ---\n"
        f"{ad_copy_texto}\n"
        "----------------------------------\n"
        "Responda conforme o schema JSON solicitado.\n"
    )


def _token_da_reserva(task, oferta_id: int) -> str | dict:
    status, restante, token = _reservar_oferta_para_processamento(oferta_id)
    if status == "completed":
        logger.info("[Oferta %s] Tarefa ignorada: oferta já concluída anteriormente.", oferta_id)
        return {"status": "already_processed", "oferta_id": oferta_id}
    if status == "missing":
        logger.warning("[Oferta %s] Tarefa ignorada: registro não encontrado.", oferta_id)
        return {"status": "not_found", "oferta_id": oferta_id}
    if status == "processing":
        logger.info(
            "[Oferta %s] Outra execução mantém a reserva; nova tentativa em %s segundos.",
            oferta_id,
            restante,
        )
        raise task.retry(countdown=max(1, restante), max_retries=1000)
    if status != "reserved" or token is None:
        raise RuntimeError(f"Não foi possível reservar a oferta {oferta_id}: {status}.")
    return token


def _processar_anuncio(
    task,
    oferta_id: int,
    video_url_r2: str,
    ad_copy_texto: str,
    analise: dict | None = None,
    uso_tokens: dict | None = None,
    republicar_falha: bool = True,
):
    """Consome a mídia permanente do R2, processa com Gemini e indexa no pgvector[cite: 1]."""
    reserva = _token_da_reserva(task, oferta_id)
    if isinstance(reserva, dict):
        return reserva
    lease_token = reserva

    video_file = None
    tmp_path = None
    resultado_validado = None
    resposta_bruta = None

    try:
        if analise:
            resultado_validado = AnaliseAnuncioSchema(**_enquadrar_nicho(analise))
            logger.info("[Oferta %s] Retry reaproveita a análise já paga.", oferta_id)
        else:
            tmp_path = _baixar_video_temporario(video_url_r2)

            logger.info(f"[Oferta {oferta_id}] Upload para Gemini File API...")
            video_file = cliente_ia.files.upload(file=tmp_path)
            video_file = _aguardar_upload_ativo(video_file)

            prompt_final = _obter_prompt_final(ad_copy_texto)
            resposta = cliente_ia.models.generate_content(
                model=MODELO_ANALISE,
                contents=[_parte_video(video_file), prompt_final],
                config=_config_geracao(),
            )
            uso_tokens = _registrar_uso_tokens(oferta_id, resposta)
            texto = getattr(resposta, "text", None)
            resposta_bruta = texto if isinstance(texto, str) else None
            dados_extraidos = json.loads(resposta_bruta or "")
            resultado_validado = AnaliseAnuncioSchema(**_enquadrar_nicho(dados_extraidos))

        vetor_embedding = _obter_vetor_embedding(oferta_id, resultado_validado.model_dump())
        tokens_embedding = _consumir_tokens_embedding()
        if tokens_embedding is not None:
            uso_tokens = dict(uso_tokens or {})
            uso_tokens["embedding"] = tokens_embedding

        persisted = persistir_resultado_ia(
            oferta_id,
            resultado_validado.model_dump(),
            vetor_embedding,
            lease_token,
            uso_tokens,
        )
        if not persisted:
            logger.warning(
                "[Oferta %s] Resultado descartado: a reserva pertence a outra execução.",
                oferta_id,
            )
            return {"status": "stale_lease", "oferta_id": oferta_id}
        logger.info(f"[Oferta {oferta_id}] Processamento e persistência concluídos com sucesso.")

        return resultado_validado.model_dump()

    except Exception as e:
        paga = resultado_validado.model_dump() if resultado_validado else None
        return _tratar_falha_processamento(
            task,
            oferta_id,
            lease_token,
            e,
            paga,
            uso_tokens,
            video_url_r2,
            ad_copy_texto,
            republicar_falha,
            resposta_bruta,
        )

    finally:
        # FinOps compulsório: remoção imediata da mídia na nuvem e do arquivo em tmpfs[cite: 1]
        if video_file:
            try:
                cliente_ia.files.delete(name=video_file.name)
            except Exception as cleanup_error:
                logger.warning(
                    "[Oferta %s] Falha ao remover arquivo no Gemini: %s",
                    oferta_id,
                    cleanup_error,
                )
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError as cleanup_error:
                logger.warning(
                    "[Oferta %s] Falha ao remover arquivo temporário %s: %s",
                    oferta_id,
                    tmp_path,
                    cleanup_error,
                )


@app.task(bind=True, max_retries=3, rate_limit="10/m")
def processar_anuncio_multimodal(
    self,
    oferta_id: int,
    video_url_r2: str,
    ad_copy_texto: str,
    analise: dict | None = None,
    uso_tokens: dict | None = None,
):
    """Consome a mídia permanente do R2, processa com Gemini e grava o custo do modelo."""
    return _processar_anuncio(self, oferta_id, video_url_r2, ad_copy_texto, analise, uso_tokens)


@app.task(bind=True, max_retries=3, rate_limit="10/m")
def reprocessar_falha_definitiva(
    self,
    oferta_id: int,
    video_url_r2: str,
    ad_copy_texto: str,
    analise: dict | None = None,
    uso_tokens: dict | None = None,
    erro: str | None = None,
):
    """Reprocessa a mensagem de ai_dead_letter. Não publica outra falha definitiva."""
    logger.info(
        "[Oferta %s] Reprocesso a partir de %s. Erro anterior: %s",
        oferta_id,
        FILA_DEAD_LETTER,
        erro,
    )
    return _processar_anuncio(
        self,
        oferta_id,
        video_url_r2,
        ad_copy_texto,
        analise,
        uso_tokens,
        republicar_falha=False,
    )


def _ler_falha(falha_id: int) -> dict | None:
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, oferta_id, classe, video_url_r2, ad_copy_texto, uso_tokens, estado
                FROM falha_ia_definitiva
                WHERE id = %(id)s
                """,
                {"id": falha_id},
            )
            linha = cur.fetchone()
        conn.commit()
    return linha if isinstance(linha, dict) else None


def _ler_resposta_bruta(oferta_id: int) -> str | None:
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT resposta_ia_bruta FROM ofertas WHERE id = %(id)s",
                {"id": oferta_id},
            )
            linha = cur.fetchone()
        conn.commit()
    if isinstance(linha, dict) and isinstance(linha.get("resposta_ia_bruta"), str):
        return linha["resposta_ia_bruta"]
    return None


def _atualizar_estado_falha(falha_id: int, estado: str, incrementar: bool) -> None:
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            if incrementar:
                cur.execute(
                    """
                    UPDATE falha_ia_definitiva
                    SET tentativas = tentativas + 1,
                        estado = CASE
                            WHEN tentativas + 1 >= 3 THEN 'esgotada'
                            ELSE 'pendente'
                        END,
                        reprocessado_em = CURRENT_TIMESTAMP
                    WHERE id = %(id)s
                    """,
                    {"id": falha_id},
                )
            else:
                cur.execute(
                    """
                    UPDATE falha_ia_definitiva
                    SET estado = %(estado)s,
                        reprocessado_em = CURRENT_TIMESTAMP
                    WHERE id = %(id)s
                    """,
                    {"id": falha_id, "estado": estado},
                )
        conn.commit()


@app.task(bind=True, max_retries=0, name="src.worker_ia.reprocessar_falha_da_tabela")
def reprocessar_falha_da_tabela(self, falha_id: int):
    """Reprocesso oficial da tabela. Estrutural com texto bruto não chama generate_content."""
    linha = _ler_falha(int(falha_id))
    if not isinstance(linha, dict) or linha.get("estado") != "em_reprocesso":
        return {"status": "ignorada", "falha_id": falha_id}
    analise = None
    if linha.get("classe") == "estrutural":
        analise = revalidar_texto(_ler_resposta_bruta(int(linha["oferta_id"])))
        if analise is None:
            _atualizar_estado_falha(int(falha_id), "esgotada", False)
            return {"status": "esgotada", "falha_id": falha_id}
    uso = linha.get("uso_tokens")
    resultado = _processar_anuncio(
        self,
        int(linha["oferta_id"]),
        linha.get("video_url_r2") or "",
        linha.get("ad_copy_texto") or "",
        analise,
        uso if isinstance(uso, dict) else None,
        republicar_falha=False,
    )
    if isinstance(resultado, dict) and resultado.get("status") in {"dead_letter", "erro_persistencia"}:
        _atualizar_estado_falha(int(falha_id), "pendente", True)
        return resultado
    if isinstance(resultado, dict) and resultado.get("status") in {"config_error", "stale_lease", "not_found"}:
        _atualizar_estado_falha(int(falha_id), "pendente", False)
        return resultado
    _atualizar_estado_falha(int(falha_id), "resolvida", False)
    return resultado


SQL_OFERTAS_EM_TESTE = """
SELECT ofertas.id, ofertas.nicho, ofertas.sub_nicho, ofertas.gancho_3s,
       ofertas.gatilho_mental, ofertas.tipo_angulo, ofertas.copy_texto,
       ofertas.transcricao_video
FROM ofertas
JOIN triagem_oferta AS triagem ON triagem.oferta_id = ofertas.id
WHERE triagem.estado = 'testando'
  AND ofertas.oferta_canonica_id IS NULL
  AND ofertas.status_qualificacao = 'concluido'
  AND (
    ofertas.angulos_alternativos IS NULL
    OR ofertas.angulos_alternativos = '[]'::jsonb
  )
ORDER BY triagem.atualizado_em, ofertas.id
LIMIT %(limite)s
"""

SQL_GRAVAR_ANGULO = """
UPDATE ofertas
SET angulos_alternativos = %(angulos)s::jsonb
WHERE id = %(id)s
  AND oferta_canonica_id IS NULL
  AND (
    angulos_alternativos IS NULL
    OR angulos_alternativos = '[]'::jsonb
  )
  AND EXISTS (
    SELECT 1
    FROM triagem_oferta
    WHERE oferta_id = ofertas.id
      AND estado = 'testando'
  )
"""


def _corte(valor: object, limite: int) -> str:
    return str(valor or "").strip()[:limite]


def _campos_do_angulo(oferta: dict) -> dict:
    original = oferta.get("tipo_angulo")
    return {
        "nicho": _corte(oferta.get("nicho"), 100),
        "sub_nicho": _corte(oferta.get("sub_nicho"), 100),
        "gancho": _corte(oferta.get("gancho_3s"), 500),
        "gatilho": _corte(oferta.get("gatilho_mental"), 200),
        "fala": _corte(oferta.get("transcricao_video"), 800),
        "copy": _corte(oferta.get("copy_texto"), 800),
        "angulo_original": original if original in TIPOS_ANGULO else "",
    }


def _texto_angulo_padrao(campos: dict) -> str:
    contraste = ""
    if campos.get("angulo_original"):
        contraste = (
            f"O anúncio original usa o arquétipo {campos['angulo_original']}. "
            "O teste usa outro arquétipo, nunca o mesmo.\n"
        )
    return (
        "Gere 1 ângulo de venda, o mais forte, para um teste A/B desta oferta.\n"
        f"{contraste}"
        f"Nicho: {campos['nicho']}\n"
        f"Subnicho: {campos['sub_nicho']}\n"
        f"Gancho: {campos['gancho']}\n"
        f"Gatilho: {campos['gatilho']}\n"
        f"Fala: {campos['fala']}\n"
        f"Copy: {campos['copy']}\n"
    )


def _texto_do_angulo(oferta: dict) -> str:
    campos = _campos_do_angulo(oferta)
    if os.path.exists(ANGULO_PATH):
        with open(ANGULO_PATH, encoding="utf-8") as arquivo:
            return Template(arquivo.read()).render(**campos)
    return _texto_angulo_padrao(campos)


def _ofertas_em_teste(cur) -> list[dict]:
    cur.execute(SQL_OFERTAS_EM_TESTE, {"limite": LOTE_ANGULOS})
    linhas = cur.fetchall()
    if not isinstance(linhas, list):
        return []
    return [linha for linha in linhas if isinstance(linha, dict)]


def _gravar_angulo(conn, oferta_id: int, angulos: list[dict]) -> bool:
    with conn.cursor() as cur:
        cur.execute(
            SQL_GRAVAR_ANGULO,
            {"id": oferta_id, "angulos": json.dumps(angulos)},
        )
        gravou = cur.rowcount == 1
    conn.commit()
    return gravou


def _gerar_angulo(oferta: dict) -> bool:
    original = oferta.get("tipo_angulo")
    if original not in TIPOS_ANGULO:
        original = None
    esquema = schema_geracao_angulo(original)
    resposta = cliente_ia.models.generate_content(
        model=MODELO_ANALISE,
        contents=_texto_do_angulo(oferta),
        config=types.GenerateContentConfig(
            temperature=TEMPERATURA_ANALISE,
            response_mime_type="application/json",
            response_schema=esquema,
            system_instruction=instrucao_angulo,
            thinking_config=types.ThinkingConfig(thinking_budget=0),
        ),
    )
    gerado = esquema.model_validate_json(resposta.text or "")
    angulos = [item.model_dump() for item in gerado.angulos_alternativos]
    with get_pool().connection() as conn:
        return _gravar_angulo(conn, int(oferta["id"]), angulos)


@app.task(name="src.worker_ia.gerar_angulos_em_teste")
def gerar_angulos_em_teste():
    """Gera um ângulo só para a oferta canônica marcada como testando."""
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            ofertas = _ofertas_em_teste(cur)
        conn.commit()
    gerados = 0
    for oferta in ofertas:
        try:
            if _gerar_angulo(oferta):
                gerados += 1
        except Exception as erro:
            if _cota_esgotada(erro):
                logger.warning(
                    "Cota do Gemini esgotada ao gerar ângulo da oferta %s. Lote interrompido.",
                    oferta.get("id"),
                )
                return {"status": "cota", "gerados": gerados, "candidatas": len(ofertas)}
            logger.exception("Falha ao gerar o ângulo da oferta %s.", oferta.get("id"))
    return {"gerados": gerados, "candidatas": len(ofertas)}


def _modelo_juiz() -> str | None:
    nome = os.environ.get("MODELO_JUIZ", "").strip()
    if not nome or nome == MODELO_ANALISE:
        return None
    return nome


def _cota_esgotada(erro: Exception) -> bool:
    return isinstance(erro, ClientError) and getattr(erro, "code", None) == 429


SQL_AMOSTRA_JUIZ = """
WITH dia AS (
    SELECT COUNT(*) AS concluidas
    FROM ofertas
    WHERE analise_concluida_em >= date_trunc('day', CURRENT_TIMESTAMP)
),
teto AS (
    SELECT COUNT(*) AS julgadas
    FROM avaliacao_amostral
    WHERE criado_em >= date_trunc('day', CURRENT_TIMESTAMP)
)
INSERT INTO avaliacao_amostral (oferta_id, nicho_extraido)
SELECT id, nicho
FROM ofertas
WHERE analise_concluida_em >= CURRENT_TIMESTAMP - INTERVAL '24 hours'
  AND nicho IS NOT NULL
  AND oferta_canonica_id IS NULL
  AND NOT EXISTS (
      SELECT 1 FROM avaliacao_amostral AS existente WHERE existente.oferta_id = ofertas.id
  )
  AND random() < 0.02
  AND (SELECT julgadas FROM teto) < (SELECT concluidas FROM dia) * 0.02
ORDER BY id
LIMIT 10
ON CONFLICT (oferta_id) DO NOTHING
RETURNING id, oferta_id, nicho_extraido
"""


def _parecer_juiz(modelo: str, nicho: str, gancho: str, fala: str) -> tuple[str | None, str]:
    resposta = cliente_ia.models.generate_content(
        model=modelo,
        contents=(
            "Julgue só o nicho canônico desta oferta. Não invente fornecedor, COGS nem review.\n"
            f"Nicho extraído: {nicho}\n"
            f"Gancho: {gancho[:500]}\n"
            f"Fala: {fala[:800]}\n"
            'Responda JSON com as chaves "nicho" e "motivo".'
        ),
        config=types.GenerateContentConfig(
            temperature=0,
            response_mime_type="application/json",
            response_schema=ParecerJuizSchema,
            thinking_config=types.ThinkingConfig(thinking_budget=0),
        ),
    )
    try:
        dados = ParecerJuizSchema.model_validate_json(getattr(resposta, "text", None) or "")
    except (ValidationError, json.JSONDecodeError) as erro:
        return None, str(erro)[:500]
    return nicho_canonico(dados.nicho), dados.motivo[:500]


def _descartar_amostras(amostra_ids: list[int]) -> None:
    if not amostra_ids:
        return
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                DELETE FROM avaliacao_amostral
                WHERE id = ANY(%(ids)s)
                  AND nicho_juiz IS NULL
                  AND motivo IS NULL
                """,
                {"ids": amostra_ids},
            )
        conn.commit()


def _registrar_parecer(amostra_id: int, nicho_extraido: str, nicho_juiz: str | None, motivo: str) -> None:
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE avaliacao_amostral
                SET nicho_juiz = %(juiz)s,
                    concorda = %(concorda)s,
                    motivo = %(motivo)s
                WHERE id = %(id)s
                """,
                {
                    "id": amostra_id,
                    "juiz": nicho_juiz,
                    "concorda": nicho_juiz == nicho_extraido,
                    "motivo": motivo[:500],
                },
            )
        conn.commit()


@app.task(name="src.worker_ia.avaliar_amostra")
def avaliar_amostra() -> dict:
    """Amostra até 2% das análises do dia. Sem MODELO_JUIZ distinto, não chama o extrator."""
    modelo = _modelo_juiz()
    if modelo is None:
        return {"status": "sem_juiz"}
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(SQL_AMOSTRA_JUIZ)
            amostra = cur.fetchall()
        conn.commit()
    if not isinstance(amostra, list):
        return {"julgadas": 0}
    julgadas = 0
    for indice, linha in enumerate(amostra):
        if not isinstance(linha, dict):
            continue
        try:
            with get_pool().connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT gancho_3s, transcricao_video
                        FROM ofertas
                        WHERE id = %(id)s
                        """,
                        {"id": linha["oferta_id"]},
                    )
                    oferta = cur.fetchone()
            gancho = oferta.get("gancho_3s") if isinstance(oferta, dict) else ""
            fala = oferta.get("transcricao_video") if isinstance(oferta, dict) else ""
            nicho_juiz, motivo = _parecer_juiz(
                modelo,
                str(linha.get("nicho_extraido") or ""),
                str(gancho or ""),
                str(fala or ""),
            )
        except Exception as erro:
            if _cota_esgotada(erro):
                restantes = [
                    int(item["id"])
                    for item in amostra[indice:]
                    if isinstance(item, dict) and item.get("id") is not None
                ]
                _descartar_amostras(restantes)
                logger.warning(
                    "Juiz sem cota no modelo %s. Lote interrompido; a tarefa não volta para a fila.",
                    modelo,
                )
                return {"status": "cota", "julgadas": julgadas}
            nicho_juiz, motivo = None, f"{type(erro).__name__}: {erro}"[:500]
        _registrar_parecer(int(linha["id"]), str(linha.get("nicho_extraido") or ""), nicho_juiz, motivo)
        julgadas += 1
    return {"julgadas": julgadas}


SQL_VARIACOES_PENDENTES = """
SELECT ofertas.id, ofertas.nicho, ofertas.copy_texto, ofertas.gancho_3s, ofertas.objecoes_quebradas
FROM ofertas
JOIN triagem_oferta ON triagem_oferta.oferta_id = ofertas.id
WHERE ofertas.oferta_canonica_id IS NULL
  AND ofertas.status_qualificacao = 'concluido'
  AND triagem_oferta.estado = 'estrelada'
  AND NOT EXISTS (
      SELECT 1 FROM variacao_copy WHERE variacao_copy.oferta_id = ofertas.id
  )
ORDER BY ofertas.id
LIMIT 3
"""


def _pecas_de_variacao(oferta: dict) -> dict[str, str] | None:
    resposta = cliente_ia.models.generate_content(
        model=MODELO_ANALISE,
        contents=(
            "Escreva três peças para teste do anúncio. Não publique nada. "
            "Não invente preço, depoimento nem fornecedor.\n"
            f"Nicho: {str(oferta.get('nicho') or '')[:100]}\n"
            f"Gancho: {str(oferta.get('gancho_3s') or '')[:500]}\n"
            f"Objeções: {str(oferta.get('objecoes_quebradas') or '')[:500]}\n"
            f"Copy: {str(oferta.get('copy_texto') or '')[:800]}\n"
        ),
        config=types.GenerateContentConfig(
            temperature=0.2,
            response_mime_type="application/json",
            response_schema=PecasVariacaoSchema,
            thinking_config=types.ThinkingConfig(thinking_budget=0),
        ),
    )
    try:
        dados = PecasVariacaoSchema.model_validate_json(getattr(resposta, "text", None) or "")
    except (ValidationError, json.JSONDecodeError):
        return None
    pecas = {}
    for peca in ("headline", "ugc", "stories"):
        texto = getattr(dados, peca).strip()
        if not texto:
            return None
        pecas[peca] = texto[:500]
    return pecas


def _gravar_variacoes(oferta_id: int, pecas: dict[str, str]) -> None:
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            for peca, texto in pecas.items():
                cur.execute(
                    """
                    INSERT INTO variacao_copy (oferta_id, peca, texto)
                    VALUES (%(id)s, %(peca)s, %(texto)s)
                    ON CONFLICT (oferta_id, peca) DO NOTHING
                    """,
                    {"id": oferta_id, "peca": peca, "texto": texto},
                )
        conn.commit()


@app.task(name="src.worker_ia.gerar_variacoes_copy")
def gerar_variacoes_copy() -> dict:
    """Três peças para a canônica estrelada. Não envia ao gerenciador de anúncios."""
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(SQL_VARIACOES_PENDENTES)
            lote = cur.fetchall()
        conn.commit()
    if not isinstance(lote, list):
        return {"geradas": 0}
    geradas = 0
    for oferta in lote:
        if not isinstance(oferta, dict):
            continue
        try:
            pecas = _pecas_de_variacao(oferta)
        except Exception:
            logger.exception("Falha ao gerar variações da oferta %s.", oferta.get("id"))
            continue
        if not pecas:
            continue
        _gravar_variacoes(int(oferta["id"]), pecas)
        geradas += 1
    return {"geradas": geradas}
