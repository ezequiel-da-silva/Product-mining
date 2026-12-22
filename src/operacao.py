"""Tarefas do beat na lifecycle_queue: DLQ, câmbio, integração e partições."""

import hashlib
import hmac
import json
import logging
import os
import time

import requests
from core.celery_app import app
from core.secrets import ler_segredo
from src.cambio import coletar_paridades, completar_brl, gravar_paridades
from src.reprocesso_ia import revalidar_texto

logger = logging.getLogger(__name__)

LIMITE_LOTE = 20
LIMIAR_ALERTA = 25
_carimbo_alerta = 0.0


def _pool():
    from src.lifecycle import get_pool

    return get_pool()


def _linhas(cur) -> list[dict]:
    linhas = cur.fetchall()
    if not isinstance(linhas, list):
        return []
    return [linha for linha in linhas if isinstance(linha, dict)]


@app.task(name="tasks.lifecycle.reprocessar_falhas_ia")
def reprocessar_falhas_ia() -> dict:
    """Trava um lote. Estrutural sem texto válido não chama o Gemini."""
    with _pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE falha_ia_definitiva
                SET estado = 'pendente'
                WHERE estado = 'em_reprocesso'
                  AND reprocessado_em < CURRENT_TIMESTAMP - INTERVAL '30 minutes'
                """
            )
            cur.execute(
                """
                WITH lote AS (
                    SELECT id
                    FROM falha_ia_definitiva
                    WHERE estado = 'pendente'
                    ORDER BY id
                    FOR UPDATE SKIP LOCKED
                    LIMIT %(limite)s
                )
                UPDATE falha_ia_definitiva AS falha
                SET estado = 'em_reprocesso',
                    reprocessado_em = CURRENT_TIMESTAMP
                FROM lote
                WHERE falha.id = lote.id
                RETURNING falha.id, falha.oferta_id, falha.classe, falha.tentativas
                """,
                {"limite": LIMITE_LOTE},
            )
            lote = _linhas(cur)
        conn.commit()
    enfileiradas = 0
    esgotadas = 0
    for linha in lote:
        if linha.get("classe") == "estrutural" and not _estrutural_revalidavel(int(linha["oferta_id"])):
            _marcar(int(linha["id"]), "esgotada")
            esgotadas += 1
            continue
        if linha.get("classe") == "transporte" and int(linha.get("tentativas") or 0) >= 3:
            _marcar(int(linha["id"]), "esgotada")
            esgotadas += 1
            continue
        if _enviar_reprocesso(int(linha["id"])):
            enfileiradas += 1
        else:
            _marcar(int(linha["id"]), "pendente")
    return {"lidas": len(lote), "enfileiradas": enfileiradas, "esgotadas": esgotadas}


@app.task(name="tasks.lifecycle.alertar_dlq_ia")
def alertar_dlq_ia() -> dict:
    """Conta pendências definitivas na tabela falha_ia_definitiva."""
    with _pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS total FROM falha_ia_definitiva WHERE estado = 'pendente'")
            linha = cur.fetchone() or {}
        conn.commit()
    total = int(linha.get("total") or 0)
    logger.info("DLQ de IA: %s pendentes na tabela falha_ia_definitiva.", total)
    if total > LIMIAR_ALERTA:
        _postar_alerta(total)
    sessao = _alertar_sessao()
    return {"pendentes": total, "sessao": sessao}


@app.task(name="tasks.lifecycle.coletar_paridade_cambio")
def coletar_paridade_cambio() -> dict:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    vigencia = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
    linhas = coletar_paridades(vigencia)
    with _pool().connection() as conn:
        with conn.cursor() as cur:
            gravar_paridades(cur, vigencia, linhas)
            atualizadas = _preencher_brl_pendente(cur)
            from src.viabilidade import preencher_viabilidade_pendente

            viabilidade = preencher_viabilidade_pendente(cur)
        conn.commit()
    return {"vigencia": vigencia.isoformat(), "linhas": len(linhas), "ofertas": atualizadas, "viabilidade": viabilidade}


def _loja_configurada() -> bool:
    from src.integrations.shopify_exporter import shopify_configurada

    return shopify_configurada()


def _reivindicar_eventos(cur, *, apenas_internos: bool = False) -> list[dict]:
    filtro_tipo = "AND corpo->>'tipo' = 'cogs_manual'" if apenas_internos else ""
    cur.execute(
        f"""
        UPDATE integracao_evento
        SET estado = 'em_envio',
            atualizado_em = CURRENT_TIMESTAMP
        WHERE id IN (
            SELECT id
            FROM integracao_evento
            WHERE ((estado = 'pendente' AND disponivel_em <= CURRENT_TIMESTAMP)
               OR (estado = 'em_envio' AND atualizado_em <= CURRENT_TIMESTAMP - INTERVAL '15 minutes'))
               {filtro_tipo}
            ORDER BY id
            FOR UPDATE SKIP LOCKED
            LIMIT %(limite)s
        )
        RETURNING id, corpo, tentativas
        """,  # nosec B608
        {"limite": LIMITE_LOTE},
    )
    return _linhas(cur)


def _oferta_do_evento(cur, corpo: dict) -> dict:
    oferta_id = corpo.get("oferta_id")
    if not isinstance(oferta_id, int) or isinstance(oferta_id, bool):
        return corpo
    cur.execute(
        """
        SELECT id, nicho, copy_texto, venda_brl, cogs_brl, margem_liquida_brl,
               url_destino, fornecedor_url, provas_sociais,
               lifecycle_status, shopify_product_id, url_canonica_verificada,
               fornecedor_score_confianca, score_auditoria_ia,
               oferta_hormozi_json, objecoes_belfort_json, cogs_usd,
               ciclo_recompra_dias, pontos_resgate
        FROM ofertas
        WHERE id = %(id)s
        """,
        {"id": oferta_id},
    )
    linha = cur.fetchone()
    if not isinstance(linha, dict):
        return corpo
    enriquecido = dict(corpo)
    enriquecido.update({chave: linha.get(chave) for chave in linha if chave != "id"})
    enriquecido["oferta_id"] = oferta_id
    return enriquecido


def _marcar_esgotada(evento_id: int) -> None:
    with _pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE integracao_evento
                SET estado = 'esgotada',
                    atualizado_em = CURRENT_TIMESTAMP
                WHERE id = %(id)s
                """,
                {"id": evento_id},
            )
        conn.commit()


def _processar_evento_cogs_manual(evento_id: int, corpo: dict) -> bool:
    from src.fornecedor import TaxaCambioAusenteError, registrar_cogs_manual

    try:
        with _pool().connection() as conn:
            with conn.cursor() as cur:
                resultado = registrar_cogs_manual(
                    cur,
                    corpo.get("oferta_id"),
                    corpo.get("cogs_valor"),
                    corpo.get("cogs_moeda"),
                    corpo.get("fornecedor_url"),
                    limpar_fornecedor_url=bool(corpo.get("limpar_fornecedor_url")),
                )
            conn.commit()
    except TaxaCambioAusenteError:
        logger.warning("COGS manual evento %s aguardando cotação de câmbio.", evento_id)
        _falha_transporte(evento_id)
        return False
    except ValueError as erro:
        logger.warning("COGS manual evento %s rejeitado por validação: %s", evento_id, erro)
        _marcar_esgotada(evento_id)
        return False
    except Exception:
        logger.exception("Falha ao processar COGS manual no evento %s.", evento_id)
        _falha_transporte(evento_id)
        return False

    resumo = dict(corpo)
    resumo["resultado"] = {
        "cogs_brl": str(resultado["cogs_brl"]),
        "cogs_usd": str(resultado["cogs_usd"]),
        "viabilidade_recalculada": resultado["viabilidade_recalculada"],
    }
    _marcar_enviado(evento_id, resumo)
    return True


@app.task(name="tasks.lifecycle.enviar_integracao_evento")
def enviar_integracao_evento() -> dict:
    segredo = ler_segredo("ERP_WEBHOOK_SEGREDO").strip()
    url = ler_segredo("ERP_WEBHOOK_URL").strip()
    loja = _loja_configurada()
    sem_destino_externo = (not segredo or not url) and not loja
    with _pool().connection() as conn:
        with conn.cursor() as cur:
            lote = _reivindicar_eventos(cur, apenas_internos=sem_destino_externo)
        conn.commit()
    if sem_destino_externo and not lote:
        logger.info("Integração sem ERP_WEBHOOK_SEGREDO ou ERP_WEBHOOK_URL; triagem permanece.")
        return {"enviados": 0, "motivo": "sem_segredo"}
    enviados = 0
    for linha in lote:
        corpo = linha.get("corpo") if isinstance(linha.get("corpo"), dict) else {}
        if corpo.get("tipo") == "cogs_manual":
            if _processar_evento_cogs_manual(int(linha["id"]), corpo):
                enviados += 1
        elif _postar_evento(url, segredo, linha, loja):
            enviados += 1
    return {"enviados": enviados, "lidos": len(lote)}


@app.task(name="tasks.lifecycle.manter_particoes_oferta_vetor")
def manter_particoes_oferta_vetor() -> dict:
    with _pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT manter_particoes_oferta_vetor()")
        conn.commit()
    return {"status": "ok"}


def _estrutural_revalidavel(oferta_id: int) -> bool:
    with _pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT resposta_ia_bruta FROM ofertas WHERE id = %(id)s",
                {"id": oferta_id},
            )
            linha = cur.fetchone()
        conn.commit()
    texto = linha.get("resposta_ia_bruta") if isinstance(linha, dict) else None
    return revalidar_texto(texto) is not None


def _marcar(falha_id: int, estado: str) -> None:
    with _pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE falha_ia_definitiva
                SET estado = %(estado)s
                WHERE id = %(id)s
                """,
                {"estado": estado, "id": falha_id},
            )
        conn.commit()


def _enviar_reprocesso(falha_id: int) -> bool:
    try:
        app.send_task(
            "src.worker_ia.reprocessar_falha_da_tabela",
            kwargs={"falha_id": falha_id},
            queue="ai_multimodal_queue",
        )
    except Exception:
        logger.exception("Não foi possível enfileirar a falha %s.", falha_id)
        return False
    return True


def _alertar_sessao() -> str | None:
    from src.egress_pausa import pausa_ativa
    from src.sessao import estado_atual

    estado = estado_atual()
    if estado in {None, "ok"} and not pausa_ativa():
        return estado
    if estado not in {None, "ok"}:
        _postar_alerta_texto(f"Sessão da Biblioteca: {estado}. A publicação está pausada.")
    if pausa_ativa():
        _postar_alerta_texto("Egress pausado: bloqueios acima de 30% em 5 minutos.")
    return estado


def _postar_alerta_texto(texto: str) -> None:
    url = ler_segredo("ALERTA_WEBHOOK_URL").strip()
    if not url:
        logger.error(texto)
        return
    try:
        requests.post(url, json={"text": texto}, timeout=(3, 5), allow_redirects=False)
    except requests.RequestException:
        logger.exception("Falha ao postar o alerta.")


def _postar_alerta(total: int) -> None:
    if not _pode_alertar():
        return
    url = ler_segredo("ALERTA_WEBHOOK_URL").strip()
    texto = f"DLQ de IA: {total} pendentes"
    if not url:
        logger.error(texto)
        return
    try:
        requests.post(url, json={"text": texto}, timeout=(3, 5), allow_redirects=False)
    except requests.RequestException:
        logger.exception("Falha ao postar o alerta de DLQ.")


def _pode_alertar() -> bool:
    global _carimbo_alerta
    url = os.environ.get("REDIS_URL", "").strip()
    if url:
        try:
            import redis

            cliente = redis.Redis.from_url(url, socket_connect_timeout=1, socket_timeout=1)
            return bool(cliente.set("alerta:dlq", "1", nx=True, ex=1800))
        except Exception:
            logger.info("Alerta de DLQ sem Redis; usando carimbo local.")
    agora = time.time()
    if agora - _carimbo_alerta < 1800:
        return False
    _carimbo_alerta = agora
    return True


def _preencher_brl_pendente(cur) -> int:
    cur.execute(
        """
        SELECT id, preco_oferta_estimado, preco_moeda, cogs_estimado, cogs_moeda
        FROM ofertas
        WHERE status_qualificacao = 'concluido'
          AND (
              (venda_brl IS NULL AND preco_oferta_estimado IS NOT NULL)
              OR (cogs_brl IS NULL AND cogs_estimado IS NOT NULL)
          )
        ORDER BY id
        LIMIT 50
        """
    )
    total = 0
    for linha in _linhas(cur):
        if completar_brl(
            cur,
            int(linha["id"]),
            linha.get("preco_oferta_estimado"),
            linha.get("preco_moeda"),
            linha.get("cogs_estimado"),
            linha.get("cogs_moeda"),
        ):
            total += 1
    return total


def _lembrar_corpo(evento_id: int, corpo: dict) -> None:
    with _pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE integracao_evento
                SET corpo = %(corpo)s::jsonb,
                    atualizado_em = CURRENT_TIMESTAMP
                WHERE id = %(id)s
                """,
                {"id": evento_id, "corpo": json.dumps(corpo, default=str)},
            )
        conn.commit()


def _registrar_exportacao_shopify(oferta_id: int, shopify_product_id: str) -> None:
    with _pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE ofertas
                SET shopify_product_id = %(shopify_id)s,
                    shopify_exported_at = CURRENT_TIMESTAMP,
                    lifecycle_status = 'em_cotacao'
                WHERE id = %(id)s
                  AND shopify_product_id IS NULL
                """,
                {"id": oferta_id, "shopify_id": shopify_product_id},
            )
        conn.commit()


def _exportar_graphql_shopify(enriquecido: dict) -> str:
    from decimal import Decimal

    from src.ia.offer_generator import ObjecaoBelfortSchema, OfertaHormoziSchema
    from src.integrations.shopify_exporter import ShopifyExportPayload, ShopifyGraphQLExporter
    from src.loja import fotos_assinadas

    hormozi = OfertaHormoziSchema.model_validate(enriquecido["oferta_hormozi_json"])
    objecoes = tuple(
        ObjecaoBelfortSchema.model_validate(item) for item in (enriquecido.get("objecoes_belfort_json") or [])
    )
    oferta_id = int(enriquecido["oferta_id"])
    payload = ShopifyExportPayload(
        oferta_id=oferta_id,
        title=str(enriquecido.get("nicho") or f"Oferta {oferta_id}")[:255],
        description_html=str(enriquecido.get("copy_texto") or "")[:5000],
        price_brl=Decimal(str(enriquecido["venda_brl"])),
        sku=f"OFERTA-{oferta_id}",
        image_urls=tuple(fotos_assinadas(enriquecido.get("provas_sociais"))),
        oferta_hormozi=hormozi,
        objecoes_belfort=objecoes,
        cogs_usd=Decimal(str(enriquecido["cogs_usd"])),
        ciclo_recompra_dias=int(enriquecido.get("ciclo_recompra_dias") or 0),
        pontos_resgate=int(enriquecido.get("pontos_resgate") or 0),
    )
    exporter = ShopifyGraphQLExporter.from_env()
    existente = enriquecido.get("shopify_product_id")
    return exporter.export_draft_product(
        payload,
        existing_product_id=str(existente).strip() if existente else None,
        on_product_created=lambda pid: _registrar_exportacao_shopify(oferta_id, pid),
    )


def _enriquecer(evento_id: int, corpo: dict, loja: bool) -> dict:
    with _pool().connection() as conn:
        with conn.cursor() as cur:
            enriquecido = _oferta_do_evento(cur, corpo)
        conn.commit()
    if not loja or enriquecido.get("loja_produto_id"):
        return enriquecido
    if enriquecido.get("tipo") == "exportar_shopify" and enriquecido.get("oferta_hormozi_json"):
        identificador = _exportar_graphql_shopify(enriquecido)
        if not enriquecido.get("shopify_product_id"):
            enriquecido["shopify_product_id"] = identificador
    else:
        if enriquecido.get("shopify_product_id"):
            return enriquecido
        from src.loja import rascunho_shopify

        identificador = rascunho_shopify(enriquecido)
        if not identificador:
            raise RuntimeError("rascunho da loja não foi criado")
        oferta_id = enriquecido.get("oferta_id")
        if isinstance(oferta_id, int) and not isinstance(oferta_id, bool):
            _registrar_exportacao_shopify(oferta_id, identificador)
        enriquecido["shopify_product_id"] = identificador
    enriquecido["loja_produto_id"] = identificador
    _lembrar_corpo(evento_id, enriquecido)
    return enriquecido


def _postar_evento(url: str, segredo: str, linha: dict, loja: bool = False) -> bool:
    corpo = linha.get("corpo") if isinstance(linha.get("corpo"), dict) else {"oferta_id": None}
    try:
        corpo = _enriquecer(int(linha["id"]), corpo, loja)
    except Exception:
        logger.exception("Falha ao montar o evento %s.", linha.get("id"))
        _falha_transporte(int(linha["id"]))
        return False
    if not url or not segredo:
        _marcar_enviado(int(linha["id"]), corpo)
        return True
    payload = json.dumps(corpo, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    assinatura = hmac.new(segredo.encode(), payload, hashlib.sha256).hexdigest()
    try:
        resposta = requests.post(
            url,
            data=payload,
            headers={"Content-Type": "application/json", "X-Assinatura": f"sha256={assinatura}"},
            timeout=(3, 5),
            allow_redirects=False,
        )
    except requests.RequestException:
        _falha_transporte(int(linha["id"]))
        return False
    if resposta.status_code >= 400 or resposta.is_redirect:
        _falha_transporte(int(linha["id"]))
        return False
    _marcar_enviado(int(linha["id"]), corpo)
    return True


def _falha_transporte(evento_id: int) -> None:
    with _pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE integracao_evento
                SET tentativas = tentativas + 1,
                    atualizado_em = CURRENT_TIMESTAMP,
                    disponivel_em = CURRENT_TIMESTAMP + (INTERVAL '30 seconds' * power(2, tentativas)),
                    estado = CASE WHEN tentativas + 1 >= 3 THEN 'esgotada' ELSE 'pendente' END
                WHERE id = %(id)s
                """,
                {"id": evento_id},
            )
        conn.commit()


def _marcar_enviado(evento_id: int, corpo: dict | None = None) -> None:
    with _pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE integracao_evento
                SET estado = 'enviado',
                    enviado_em = CURRENT_TIMESTAMP,
                    atualizado_em = CURRENT_TIMESTAMP,
                    corpo = COALESCE(%(corpo)s::jsonb, corpo)
                WHERE id = %(id)s
                """,
                {"id": evento_id, "corpo": json.dumps(corpo, default=str) if corpo else None},
            )
        conn.commit()
