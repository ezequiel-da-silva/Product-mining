"""Conector Mercado Livre (MLB) — desligado por padrão (ATIVAR_MERCADO_LIVRE=false).

Antes de ativar em produção, confirme os paths atuais no portal
https://developers.mercadolivre.com.br :
- OAuth2 token/refresh: https://api.mercadolibre.com/oauth/token
- Tendências por categoria MLB: https://api.mercadolibre.com/trends/MLB/{categoria_id}
- Mais vendidos (highlights) MLB: https://api.mercadolibre.com/highlights/MLB/category/{categoria_id}

Regras de segurança:
- Todas as chamadas HTTP passam exclusivamente por core.http_seguro (HTTPS + IP pinning).
- Refresh token do Mercado Livre é de uso único (Access 6h, Refresh 6 meses):
  a renovação usa SELECT ... FOR UPDATE em ml_oauth_estado e faz commit() do novo par
  ANTES de retornar/usar o access_token.
- Nenhum access_token, refresh_token ou client_secret é gravado em logs ou exceções.
"""

from __future__ import annotations

import logging
import os
import re
import sys
import unicodedata
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from celery.signals import worker_process_init, worker_process_shutdown
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from core.celery_app import app  # noqa: E402
from core.http_seguro import abrir_requisicao_fixada, resolver_publico  # noqa: E402

logger = logging.getLogger(__name__)

ML_SITE_ID = "MLB"
ML_OAUTH_TOKEN_URL = "https://api.mercadolibre.com/oauth/token"  # nosec B105
ML_TRENDS_URL_TEMPLATE = "https://api.mercadolibre.com/trends/MLB/{categoria_id}"
ML_HIGHLIGHTS_URL_TEMPLATE = "https://api.mercadolibre.com/highlights/MLB/category/{categoria_id}"
MARGEM_RENOVACAO_SEGUNDOS = 600
_CATEGORIA_VALIDA = re.compile(r"^[A-Z0-9]{4,24}$")
_ESPACOS = re.compile(r"\s+")

pool_db: ConnectionPool | None = None


class MercadoLivreAuthError(Exception):
    """Erro de autenticação/refresh OAuth2 sem expor credenciais."""


class MercadoLivreHttpError(Exception):
    """Erro HTTP da API do Mercado Livre."""

    def __init__(self, status_code: int, detalhe: str = "") -> None:
        self.status_code = status_code
        super().__init__(f"HTTP {status_code}{f': {detalhe}' if detalhe else ''}")


def get_pool() -> ConnectionPool:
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
    if _integracao_ativa():
        get_pool()


@worker_process_shutdown.connect
def _close_db_pool(**_kwargs):
    global pool_db
    if pool_db is not None:
        pool_db.close()
        pool_db = None


def _integracao_ativa() -> bool:
    valor = os.environ.get("ATIVAR_MERCADO_LIVRE", "")
    return valor.strip().lower() in {"1", "true", "yes", "on", "sim"}


def _categorias_configuradas() -> list[str]:
    bruto = os.environ.get("ML_CATEGORIAS_MLB", "")
    categorias: list[str] = []
    for item in bruto.split(","):
        codigo = item.strip().upper()
        if codigo and _CATEGORIA_VALIDA.fullmatch(codigo) and codigo not in categorias:
            categorias.append(codigo)
    return categorias


def normalizar_termo_ml(texto: object) -> str:
    if not isinstance(texto, str):
        return ""
    sem_acento = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode("ascii")
    limpo = re.sub(r"[^a-z0-9\s]", " ", sem_acento.lower())
    return _ESPACOS.sub(" ", limpo).strip()


def cruzar_ofertas_ml(termos_oferta: list[str], termos_ml: list[str]) -> list[str]:
    """Cruza termos da oferta com tendências do ML por sobreposição normalizada (0 chamadas de IA)."""
    mapa_ml: dict[str, str] = {}
    for termo in termos_ml:
        chave = normalizar_termo_ml(termo)
        if chave and chave not in mapa_ml:
            mapa_ml[chave] = termo
    if not mapa_ml:
        return []

    correspondencias: list[str] = []
    for bruto in termos_oferta:
        chave_oferta = normalizar_termo_ml(bruto)
        if not chave_oferta:
            continue
        palavras_oferta = {p for p in chave_oferta.split() if len(p) >= 3}
        for chave_ml, original_ml in mapa_ml.items():
            if original_ml in correspondencias:
                continue
            if chave_oferta in chave_ml or chave_ml in chave_oferta:
                correspondencias.append(original_ml)
                continue
            palavras_ml = {p for p in chave_ml.split() if len(p) >= 3}
            if len(palavras_oferta) >= 2 and len(palavras_oferta & palavras_ml) >= 2:
                correspondencias.append(original_ml)
    return correspondencias


def _requisicao_segura(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    data: dict[str, str] | None = None,
    timeout: tuple[float, float] = (5, 15),
) -> tuple[int, dict | list | None]:
    partes = urlsplit(url)
    if partes.scheme != "https" or not partes.hostname:
        raise MercadoLivreHttpError(0, "URL inválida")
    ips = resolver_publico(partes.hostname)
    if not ips:
        raise MercadoLivreHttpError(0, "Host não público")
    resposta = abrir_requisicao_fixada(
        url,
        partes.hostname,
        ips[0],
        timeout=timeout,
        headers=headers,
        stream=False,
        somente_https=True,
        method=method,
        data=data,
    )
    try:
        status = int(resposta.status_code)
        try:
            corpo = resposta.json()
        except ValueError:
            corpo = None
        return status, corpo
    finally:
        resposta.close()


def _marcar_reautorizacao(cur) -> None:
    cur.execute(
        """
        UPDATE ml_oauth_estado
        SET status_integracao = 'reautorizacao_necessaria',
            atualizado_em = CURRENT_TIMESTAMP
        WHERE id = 1
        """
    )


def _token_ainda_valido(expira_em: object, agora: datetime) -> bool:
    if not isinstance(expira_em, datetime):
        return False
    instante = expira_em if expira_em.tzinfo is not None else expira_em.replace(tzinfo=timezone.utc)
    return instante > agora + timedelta(seconds=MARGEM_RENOVACAO_SEGUNDOS)


def obter_access_token_valido(conn) -> str | None:
    """Obtém access_token sob SELECT ... FOR UPDATE; grava e faz commit() do refresh antes do uso."""
    agora = datetime.now(timezone.utc)
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT access_token, refresh_token, expira_em, status_integracao
            FROM ml_oauth_estado
            WHERE id = 1
            FOR UPDATE
            """
        )
        estado = cur.fetchone()
        if not isinstance(estado, dict):
            conn.commit()
            logger.warning("ml_oauth_estado sem registro id=1; reautorização necessária.")
            return None

        if estado.get("status_integracao") == "reautorizacao_necessaria":
            conn.commit()
            logger.warning("Integração Mercado Livre aguardando reautorização manual.")
            return None

        access_atual = str(estado.get("access_token") or "").strip()
        if access_atual and _token_ainda_valido(estado.get("expira_em"), agora):
            conn.commit()
            return access_atual

        refresh_atual = str(estado.get("refresh_token") or "").strip()
        client_id = os.environ.get("ML_CLIENT_ID", "").strip()
        client_secret = os.environ.get("ML_CLIENT_SECRET", "").strip()
        if not refresh_atual or not client_id or not client_secret:
            _marcar_reautorizacao(cur)
            conn.commit()
            logger.warning("Credenciais OAuth2 ou refresh_token do Mercado Livre ausentes.")
            return None

        status, corpo = _requisicao_segura(
            ML_OAUTH_TOKEN_URL,
            method="POST",
            headers={"Accept": "application/json"},
            data={
                "grant_type": "refresh_token",
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh_atual,
            },
        )
        erro_oauth = str(corpo.get("error") or "").strip().lower() if isinstance(corpo, dict) else ""
        if status in {400, 401} and (erro_oauth == "invalid_grant" or status == 401):
            _marcar_reautorizacao(cur)
            conn.commit()
            logger.error("Refresh OAuth2 Mercado Livre recusado (status=%s, erro=%s).", status, erro_oauth or "auth")
            return None
        if status != 200 or not isinstance(corpo, dict):
            conn.rollback()
            raise MercadoLivreHttpError(status, "falha ao renovar token OAuth2")

        novo_access = str(corpo.get("access_token") or "").strip()
        novo_refresh = str(corpo.get("refresh_token") or "").strip()
        expires_in = int(corpo.get("expires_in") or 21600)
        if not novo_access or not novo_refresh:
            conn.rollback()
            raise MercadoLivreAuthError("Resposta OAuth2 incompleta.")

        nova_expiracao = agora + timedelta(seconds=max(60, expires_in))
        cur.execute(
            """
            UPDATE ml_oauth_estado
            SET access_token = %(access)s,
                refresh_token = %(refresh)s,
                expira_em = %(expira_em)s,
                status_integracao = 'ok',
                atualizado_em = CURRENT_TIMESTAMP
            WHERE id = 1
            """,
            {"access": novo_access, "refresh": novo_refresh, "expira_em": nova_expiracao},
        )
        # Commit obrigatório ANTES de usar o novo access_token (refresh token de uso único).
        conn.commit()
        logger.info("Token OAuth2 do Mercado Livre renovado e persistido com sucesso.")
        return novo_access


def parse_trends_ml(corpo: object, categoria_id: str) -> list[dict]:
    if not isinstance(corpo, list):
        return []
    itens: list[dict] = []
    for posicao, entrada in enumerate(corpo, start=1):
        if not isinstance(entrada, dict):
            continue
        keyword = str(entrada.get("keyword") or "").strip()
        normalizado = normalizar_termo_ml(keyword)
        if not normalizado:
            continue
        itens.append(
            {
                "site_id": ML_SITE_ID,
                "categoria_id": categoria_id,
                "termo_normalizado": normalizado,
                "termo_original": keyword[:200],
                "origem": "trend",
                "item_id_ml": None,
                "posicao": posicao,
            }
        )
    return itens


def parse_highlights_ml(corpo: object, categoria_id: str) -> list[dict]:
    conteudo = corpo.get("content") if isinstance(corpo, dict) else corpo
    if not isinstance(conteudo, list):
        return []
    itens: list[dict] = []
    for entrada in conteudo:
        if not isinstance(entrada, dict):
            continue
        item_id = str(entrada.get("id") or "").strip() or None
        titulo = str(entrada.get("title") or entrada.get("name") or item_id or "").strip()
        normalizado = normalizar_termo_ml(titulo)
        if not normalizado:
            continue
        posicao = entrada.get("position")
        itens.append(
            {
                "site_id": ML_SITE_ID,
                "categoria_id": categoria_id,
                "termo_normalizado": normalizado,
                "termo_original": titulo[:200],
                "origem": "highlight",
                "item_id_ml": item_id[:32] if item_id else None,
                "posicao": int(posicao) if isinstance(posicao, int) else None,
            }
        )
    return itens


SQL_UPSERT_TENDENCIA = """
INSERT INTO ml_tendencias (
    site_id, categoria_id, termo_normalizado, termo_original,
    origem, item_id_ml, posicao, coletado_dia, coletado_em
) VALUES (
    %(site_id)s, %(categoria_id)s, %(termo_normalizado)s, %(termo_original)s,
    %(origem)s, %(item_id_ml)s, %(posicao)s, CURRENT_DATE, CURRENT_TIMESTAMP
)
ON CONFLICT (site_id, categoria_id, origem, termo_normalizado, coletado_dia) DO UPDATE
SET termo_original = EXCLUDED.termo_original,
    item_id_ml = COALESCE(EXCLUDED.item_id_ml, ml_tendencias.item_id_ml),
    posicao = EXCLUDED.posicao,
    coletado_em = CURRENT_TIMESTAMP
"""


def _consultar_categoria_ml(access_token: str, categoria_id: str) -> list[dict]:
    headers = {"Authorization": f"Bearer {access_token}", "Accept": "application/json"}
    registros: list[dict] = []
    for origem, template, parser in (
        ("trend", ML_TRENDS_URL_TEMPLATE, parse_trends_ml),
        ("highlight", ML_HIGHLIGHTS_URL_TEMPLATE, parse_highlights_ml),
    ):
        url = template.format(categoria_id=categoria_id)
        status, corpo = _requisicao_segura(url, method="GET", headers=headers)
        if status == 401:
            raise MercadoLivreHttpError(401, f"unauthorized em {origem}")
        if status == 200:
            registros.extend(parser(corpo, categoria_id))
        else:
            logger.info("Mercado Livre %s categoria=%s retornou HTTP %s.", origem, categoria_id, status)
    return registros


def _gravar_tendencias(pool, registros: list[dict]) -> int:
    if not registros:
        return 0
    with pool.connection() as conn:
        with conn.cursor() as cur:
            for item in registros:
                cur.execute(SQL_UPSERT_TENDENCIA, item)
        conn.commit()
    return len(registros)


@app.task(name="tasks.qualification.coletar_mercado_livre")
def coletar_mercado_livre() -> dict:
    """Coleta tendências e highlights do Mercado Livre MLB quando ATIVAR_MERCADO_LIVRE=true."""
    if not _integracao_ativa():
        return {"status": "desativado"}

    categorias = _categorias_configuradas()
    if not categorias:
        logger.info("ATIVAR_MERCADO_LIVRE=true, mas ML_CATEGORIAS_MLB está vazia.")
        return {"status": "sem_categorias", "gravados": 0}

    pool = get_pool()
    with pool.connection() as conn:
        token = obter_access_token_valido(conn)
    if not token:
        return {"status": "reautorizacao_necessaria", "gravados": 0}

    gravados = 0
    for categoria_id in categorias:
        try:
            itens = _consultar_categoria_ml(token, categoria_id)
        except MercadoLivreHttpError as erro:
            if erro.status_code == 401:
                with pool.connection() as conn:
                    with conn.cursor() as cur:
                        _marcar_reautorizacao(cur)
                    conn.commit()
                logger.error("Mercado Livre retornou 401 persistente; marcado para reautorização.")
                return {"status": "reautorizacao_necessaria", "gravados": gravados}
            logger.warning("Erro HTTP no Mercado Livre para categoria=%s: %s", categoria_id, erro)
            continue
        gravados += _gravar_tendencias(pool, itens)
    return {"status": "ok", "categorias": len(categorias), "gravados": gravados}
