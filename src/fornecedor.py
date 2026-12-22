"""Consulta o fornecedor da oferta canônica e grava COGS e prova social."""

import json
import logging
import os
from datetime import datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from src.cambio import completar_brl, margem_em_brl, taxas_com_origem
from src.landing import buscar_html, codigo_http, host_publico
from src.provas_r2 import arquivar_fotos
from src.provas_sociais import extrair_provas, url_http_publica
from src.sourcing import (
    Candidato,
    escolher_cogs,
    extrair_fornecedores,
    extrair_og_image,
    margem_com_cogs,
    origem_da_url,
    url_busca_imagem,
    urls_de_produto,
)
from src.viabilidade import aplicar_viabilidade

logger = logging.getLogger(__name__)

MOEDAS_COGS_MANUAL = ("USD", "CNY", "BRL")
MAX_COGS_MANUAL = Decimal("1000000")


class TaxaCambioAusenteError(ValueError):
    """Cotação necessária ausente em paridade_cambio."""


def sourcing_http_ativo() -> bool:
    """Feature flag do scraping HTTP de 1688/AliExpress (desativado por padrão)."""
    return os.environ.get("ATIVAR_SOURCING_HTTP", "false").strip().lower() in {"1", "true", "yes", "on"}


SQL_SEM_FORNECEDOR = """
SELECT id, url_destino, url_imagem_criativo, preco_oferta_estimado, preco_moeda
FROM ofertas
WHERE status_qualificacao = 'concluido'
  AND oferta_canonica_id IS NULL
  AND fornecedor_consultado_em IS NULL
  AND preco_pagina_consultado_em IS NOT NULL
ORDER BY id
LIMIT %(limite)s
"""

SQL_GRAVAR_FORNECEDOR = """
UPDATE ofertas
SET cogs_estimado = %(cogs)s,
    cogs_moeda = %(moeda)s,
    fornecedor_url = %(url)s,
    fornecedor_origem = %(origem)s,
    provas_sociais = %(provas)s::jsonb,
    fornecedor_consultado_em = CURRENT_TIMESTAMP,
    margem_estimada_pct = CASE
        WHEN %(margem)s::smallint IS NULL THEN margem_estimada_pct
        ELSE %(margem)s::smallint
    END,
    url_imagem_criativo = COALESCE(url_imagem_criativo, %(imagem)s)
WHERE id = %(id)s
  AND status_qualificacao = 'concluido'
  AND fornecedor_consultado_em IS NULL
"""


def _linhas(cur) -> list[dict]:
    linhas = cur.fetchall()
    if not isinstance(linhas, list):
        return []
    return [linha for linha in linhas if isinstance(linha, dict)]


def listar_sem_fornecedor(cur, limite: int) -> list[dict]:
    cur.execute(SQL_SEM_FORNECEDOR, {"limite": limite})
    return _linhas(cur)


def _imagem_utilizavel(url: object) -> str | None:
    if not isinstance(url, str) or not url_http_publica(url):
        return None
    host = urlsplit(url.strip()).hostname
    if not host or not host_publico(host):
        return None
    return url.strip()


def resolver_imagem(direta: object, html_destino: str | None) -> str | None:
    candidatas = [direta]
    if html_destino:
        candidatas.append(extrair_og_image(html_destino))
    for candidata in candidatas:
        imagem = _imagem_utilizavel(candidata)
        if imagem:
            return imagem
    return None


def _buscar_paginas_imagem(imagem: str) -> tuple[list[str], int]:
    paginas: list[str] = []
    tentativas = 0
    for origem in ("1688", "aliexpress"):
        endereco = url_busca_imagem(origem, imagem)
        if not endereco:
            continue
        tentativas += 1
        html = buscar_html(endereco)
        if html and html.strip():
            paginas.append(html)
    return paginas, tentativas


def _paginas_busca(imagem: str) -> list[str]:
    paginas, _tentativas = _buscar_paginas_imagem(imagem)
    return paginas


def _urls_novas(paginas: list[str], conhecidas: set[str]) -> list[str]:
    achados: list[str] = []
    for html in paginas:
        for url in urls_de_produto(html):
            if url not in conhecidas and url not in achados:
                achados.append(url)
    return achados


def _com_preco_na_pagina(url: str, html: str) -> Candidato | None:
    origem = origem_da_url(url)
    if origem is None:
        return None
    for candidato in extrair_fornecedores(html):
        if candidato.origem == origem:
            return Candidato(origem, url, candidato.preco, candidato.moeda, candidato.similaridade)
    return None


def _primeiro_com_preco(urls: list[str]) -> tuple[Candidato | None, list[dict]]:
    ordenadas = [url for url in urls if origem_da_url(url) == "1688"][:1]
    ordenadas.extend(url for url in urls if origem_da_url(url) == "aliexpress")
    ordenadas = ordenadas[:2]
    for url in ordenadas:
        html = buscar_html(url)
        if not html:
            continue
        candidato = _com_preco_na_pagina(url, html)
        if candidato is not None:
            return candidato, extrair_provas(html)
    return None, []


def _consultar_imagem_com_motivo(imagem: str) -> tuple[Candidato | None, list[dict], str | None]:
    paginas, tentativas = _buscar_paginas_imagem(imagem)
    if tentativas == 0:
        logger.info("Busca de fornecedor sem resultado (motivo=sem_paginas_busca).")
        return None, [], "sem_paginas_busca"
    if not paginas:
        logger.info("Busca de fornecedor sem resultado (motivo=html_vazio_ou_bloqueado).")
        return None, [], "html_vazio_ou_bloqueado"
    candidatos: list[Candidato] = []
    for html in paginas:
        candidatos.extend(extrair_fornecedores(html))
    escolhido = escolher_cogs(candidatos)
    if escolhido is None:
        urls = _urls_novas(paginas, {candidato.url for candidato in candidatos})
        if not urls:
            logger.info("Busca de fornecedor sem resultado (motivo=sem_urls_produto).")
            return None, [], "sem_urls_produto"
        escolhido_pagina, provas_pagina = _primeiro_com_preco(urls)
        if escolhido_pagina is None:
            logger.info("Busca de fornecedor sem resultado (motivo=sem_preco_nas_paginas).")
            return None, [], "sem_preco_nas_paginas"
        return escolhido_pagina, provas_pagina, None
    html_produto = buscar_html(escolhido.url)
    provas = extrair_provas(html_produto) if html_produto else []
    return escolhido, provas, None


def consultar_imagem(imagem: str) -> tuple[Candidato | None, list[dict]]:
    escolhido, provas, _motivo = _consultar_imagem_com_motivo(imagem)
    return escolhido, provas


def aplicar_fornecedor(conn, linha: dict) -> bool:
    """Uma consulta por oferta. Sem imagem pública, registra a tentativa e segue."""
    destino = linha.get("url_destino")
    html_destino = buscar_html(destino.strip()) if isinstance(destino, str) and destino.strip() else None
    imagem = resolver_imagem(linha.get("url_imagem_criativo"), html_destino)
    if imagem:
        escolhido, provas, motivo = _consultar_imagem_com_motivo(imagem)
    else:
        escolhido, provas, motivo = None, [], "sem_imagem_utilizavel"
    if provas:
        provas = arquivar_fotos(linha.get("id"), provas)
    margem = None
    if escolhido is not None:
        margem = margem_com_cogs(
            linha.get("preco_oferta_estimado"),
            linha.get("preco_moeda"),
            escolhido.preco,
            escolhido.moeda,
        )
    with conn.cursor() as cur:
        cur.execute(
            SQL_GRAVAR_FORNECEDOR,
            {
                "cogs": escolhido.preco if escolhido else None,
                "moeda": escolhido.moeda if escolhido else None,
                "url": escolhido.url if escolhido else None,
                "origem": escolhido.origem if escolhido else None,
                "provas": json.dumps(provas) if provas else None,
                "margem": margem,
                "imagem": imagem,
                "id": linha.get("id"),
            },
        )
        gravou = cur.rowcount == 1
        if gravou and escolhido is not None and isinstance(linha.get("id"), int):
            completar_brl(
                cur,
                linha["id"],
                linha.get("preco_oferta_estimado"),
                linha.get("preco_moeda"),
                escolhido.preco,
                escolhido.moeda,
            )
    conn.commit()
    if gravou and escolhido is not None:
        logger.info("Oferta %s recebeu COGS de %s.", linha.get("id"), escolhido.origem)
    elif gravou:
        logger.info(
            "Oferta %s ficou sem fornecedor identificado (motivo=%s).",
            linha.get("id"),
            motivo or "desconhecido",
        )
    return gravou


SQL_REVISAO_FORNECEDOR = """
SELECT id, fornecedor_url, cogs_estimado, cogs_moeda, preco_oferta_estimado, preco_moeda
FROM ofertas
WHERE oferta_canonica_id IS NULL
  AND fornecedor_url IS NOT NULL
  AND fornecedor_consultado_em IS NOT NULL
  AND (
    fornecedor_revisado_em IS NULL
    OR fornecedor_revisado_em < CURRENT_TIMESTAMP - INTERVAL '7 days'
  )
ORDER BY fornecedor_revisado_em NULLS FIRST, id
LIMIT %(limite)s
"""

SQL_CARIMBO_FORNECEDOR = """
UPDATE ofertas
SET fornecedor_revisado_em = CURRENT_TIMESTAMP,
    fornecedor_status = %(status)s
WHERE id = %(id)s
"""

SQL_REAJUSTE_FORNECEDOR = """
UPDATE ofertas
SET cogs_estimado = %(cogs)s,
    fornecedor_status = 'reajuste',
    fornecedor_revisado_em = CURRENT_TIMESTAMP
WHERE id = %(id)s
  AND cogs_moeda = %(moeda)s
"""


def classificar_reajuste(anterior: Decimal, novo: Decimal) -> str:
    if anterior <= 0:
        return "ok"
    if (novo - anterior) / anterior > Decimal("0.15"):
        return "reajuste"
    return "ok"


def listar_revisao_fornecedor(cur, limite: int) -> list[dict]:
    cur.execute(SQL_REVISAO_FORNECEDOR, {"limite": limite})
    return _linhas(cur)


def _preco_atual(url: str, html: str) -> Candidato | None:
    origem = origem_da_url(url)
    for candidato in extrair_fornecedores(html):
        if origem is None or candidato.origem == origem:
            return candidato
    return None


def _decimal(valor: object) -> Decimal | None:
    if isinstance(valor, bool) or valor is None:
        return None
    try:
        numero = Decimal(str(valor))
    except (ArithmeticError, ValueError):
        return None
    if not numero.is_finite():
        return None
    return numero


def revisar_fornecedor(conn, linha: dict) -> str:
    oferta_id = int(linha["id"])
    url = linha.get("fornecedor_url")
    if not isinstance(url, str) or not url.strip():
        return "sem_url"
    codigo = codigo_http(url.strip())
    with conn.cursor() as cur:
        if codigo in {404, 410}:
            cur.execute(SQL_CARIMBO_FORNECEDOR, {"id": oferta_id, "status": "indisponivel"})
            conn.commit()
            return "indisponivel"
        html = buscar_html(url.strip())
        if not isinstance(html, str):
            return "falha_leitura"
        candidato = _preco_atual(url.strip(), html)
        anterior = _decimal(linha.get("cogs_estimado"))
        if candidato is None or anterior is None or candidato.moeda != linha.get("cogs_moeda"):
            cur.execute(SQL_CARIMBO_FORNECEDOR, {"id": oferta_id, "status": "ok"})
            conn.commit()
            return "sem_preco"
        estado = classificar_reajuste(anterior, candidato.preco)
        if estado != "reajuste":
            cur.execute(SQL_CARIMBO_FORNECEDOR, {"id": oferta_id, "status": "ok"})
            conn.commit()
            return "ok"
        cur.execute(
            SQL_REAJUSTE_FORNECEDOR,
            {"id": oferta_id, "cogs": candidato.preco, "moeda": candidato.moeda},
        )
        completar_brl(
            cur,
            oferta_id,
            linha.get("preco_oferta_estimado"),
            linha.get("preco_moeda"),
            candidato.preco,
            candidato.moeda,
        )
    conn.commit()
    return "reajuste"


SQL_ATUALIZAR_COGS_MANUAL = """
UPDATE ofertas
SET cogs_estimado = %(cogs)s::numeric,
    cogs_moeda = %(moeda)s::text,
    cogs_brl = %(cogs_brl)s::numeric,
    cogs_usd = %(cogs_usd)s::numeric,
    paridade_vigencia = COALESCE(%(vigencia)s::date, paridade_vigencia),
    paridade_fonte = COALESCE(%(fonte)s::text, paridade_fonte),
    fornecedor_url = CASE
        WHEN %(atualizar_url)s::boolean THEN %(fornecedor_url)s::text
        ELSE fornecedor_url
    END,
    fornecedor_origem = 'manual',
    fornecedor_status = 'ok',
    fornecedor_revisado_em = CURRENT_TIMESTAMP,
    fornecedor_consultado_em = COALESCE(fornecedor_consultado_em, CURRENT_TIMESTAMP)
WHERE id = %(id)s
RETURNING id, nicho, preco_oferta_estimado, preco_moeda, venda_brl
"""


def validar_cogs_manual(
    oferta_id: object,
    cogs_valor: object,
    cogs_moeda: object,
    fornecedor_url: object = None,
    *,
    verificar_dns: bool = True,
) -> tuple[int, Decimal, str, str | None]:
    """Valida oferta_id, valor do COGS (>0 e <=1_000_000), moeda (USD/CNY/BRL) e URL opcional."""
    if isinstance(oferta_id, bool) or not isinstance(oferta_id, int) or oferta_id <= 0:
        raise ValueError("oferta_id inválido.")
    if isinstance(cogs_valor, bool) or cogs_valor is None:
        raise ValueError("Valor do COGS deve ser maior que zero.")
    try:
        valor = Decimal(str(cogs_valor).strip())
    except (InvalidOperation, ValueError) as erro:
        raise ValueError("Valor do COGS inválido.") from erro
    if not valor.is_finite() or valor <= 0 or valor > MAX_COGS_MANUAL:
        raise ValueError("Valor do COGS deve ser maior que zero e menor ou igual a 1.000.000.")
    valor = valor.quantize(Decimal("0.01"))
    if valor <= 0:
        raise ValueError("Valor do COGS deve ser maior que zero.")

    moeda = cogs_moeda.strip().upper() if isinstance(cogs_moeda, str) else ""
    if moeda not in MOEDAS_COGS_MANUAL:
        raise ValueError("Moeda do COGS deve ser USD, CNY ou BRL.")

    url_limpa: str | None = None
    if fornecedor_url is not None and str(fornecedor_url).strip():
        candidata = str(fornecedor_url).strip()
        if not url_http_publica(candidata):
            raise ValueError("URL do fornecedor inválida (aceita apenas http/https público).")
        if verificar_dns:
            host = urlsplit(candidata).hostname
            if not host or not host_publico(host):
                raise ValueError("Host da URL do fornecedor não é público.")
        url_limpa = candidata

    return oferta_id, valor, moeda, url_limpa


def _converter_cogs_manual(
    valor: Decimal,
    moeda: str,
    taxas: dict[str, Decimal],
) -> tuple[Decimal, Decimal]:
    taxa_usd = taxas.get("USD")
    if taxa_usd is None or taxa_usd <= 0:
        raise TaxaCambioAusenteError("Cotação USD/BRL ausente em paridade_cambio; execute a coleta de câmbio.")
    if moeda == "USD":
        cogs_usd = valor
        cogs_brl = (valor * taxa_usd).quantize(Decimal("0.01"))
        return cogs_brl, cogs_usd
    if moeda == "BRL":
        cogs_brl = valor
        cogs_usd = (valor / taxa_usd).quantize(Decimal("0.01"))
        return cogs_brl, cogs_usd
    taxa_cny = taxas.get("CNY")
    if taxa_cny is None or taxa_cny <= 0:
        raise TaxaCambioAusenteError("Cotação CNY/BRL ausente em paridade_cambio; execute a coleta de câmbio.")
    cogs_brl = (valor * taxa_cny).quantize(Decimal("0.01"))
    cogs_usd = (cogs_brl / taxa_usd).quantize(Decimal("0.01"))
    return cogs_brl, cogs_usd


def registrar_cogs_manual(
    cur,
    oferta_id: int,
    cogs_valor: object,
    cogs_moeda: object,
    fornecedor_url: object = None,
    *,
    limpar_fornecedor_url: bool = False,
) -> dict:
    """Persiste COGS manual em ofertas, calcula cogs_brl/cogs_usd e recalcula viabilidade/margem."""
    oid, valor, moeda, url_limpa = validar_cogs_manual(oferta_id, cogs_valor, cogs_moeda, fornecedor_url)
    hoje = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
    origens = taxas_com_origem(cur, hoje)
    taxas = {chave: dados[0] for chave, dados in origens.items()}
    cogs_brl, cogs_usd = _converter_cogs_manual(valor, moeda, taxas)
    moeda_referencia = "CNY" if moeda == "CNY" else "USD"
    _taxa_ref, fonte, vigencia = origens[moeda_referencia]
    atualizar_url = bool(url_limpa is not None or limpar_fornecedor_url)

    cur.execute(
        SQL_ATUALIZAR_COGS_MANUAL,
        {
            "id": oid,
            "cogs": valor,
            "moeda": moeda,
            "cogs_brl": cogs_brl,
            "cogs_usd": cogs_usd,
            "vigencia": vigencia if fonte else None,
            "fonte": fonte,
            "atualizar_url": atualizar_url,
            "fornecedor_url": url_limpa if url_limpa is not None else None,
        },
    )
    linha = cur.fetchone()
    if not isinstance(linha, dict):
        raise ValueError(f"Oferta {oid} não encontrada.")

    venda_brl = linha.get("venda_brl")
    if venda_brl is None and linha.get("preco_oferta_estimado") is not None:
        if completar_brl(
            cur,
            oid,
            linha.get("preco_oferta_estimado"),
            linha.get("preco_moeda"),
            valor,
            moeda,
        ):
            cur.execute("SELECT venda_brl FROM ofertas WHERE id = %(id)s", {"id": oid})
            atualizada = cur.fetchone()
            if isinstance(atualizada, dict):
                venda_brl = atualizada.get("venda_brl")

    viabilidade_ok = False
    margem_pct = None
    if venda_brl is not None:
        viabilidade_ok = aplicar_viabilidade(cur, oid, linha.get("nicho"), venda_brl, cogs_brl)
        margem_pct = margem_em_brl(venda_brl, cogs_brl)
        if margem_pct is not None:
            cur.execute(
                "UPDATE ofertas SET margem_estimada_pct = %(margem)s::smallint WHERE id = %(id)s",
                {"id": oid, "margem": margem_pct},
            )

    logger.info("COGS manual registrado para oferta %s (moeda=%s).", oid, moeda)
    return {
        "oferta_id": oid,
        "cogs_estimado": valor,
        "cogs_moeda": moeda,
        "cogs_brl": cogs_brl,
        "cogs_usd": cogs_usd,
        "viabilidade_recalculada": viabilidade_ok,
        "margem_estimada_pct": margem_pct,
    }
