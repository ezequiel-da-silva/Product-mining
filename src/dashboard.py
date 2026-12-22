import csv
import html
import io
import json
import logging
import math
import os
import secrets
import time
from contextlib import contextmanager
from decimal import ROUND_HALF_UP, Decimal
from urllib.parse import quote, urlsplit

import psycopg
import streamlit as st
from core.pontuacao import NOTA_MINIMA_PAINEL
from core.secrets import ler_segredo
from google import genai
from google.genai import types
from psycopg.rows import dict_row
from schemas import nicho_canonico
from src.cambio import margem_em_brl
from src.midia_r2 import url_leitura
from src.provas_sociais import url_http_publica

logging.basicConfig(level=logging.INFO, format="%(asctime)s - [%(levelname)s] - %(message)s")
logger = logging.getLogger(__name__)

TITULO_PAINEL = "Painel Analítico: Mineração FB Ads"
TITULO_OFERTAS_RECENTES = "Ofertas concluídas mais recentes"
OFERTAS_RECENTES_LEGENDA = "Ofertas concluídas, da captura mais recente para a mais antiga."
LEGENDA_BUSCA = (
    "Esta busca filtra ofertas já analisadas. "
    "Para minerar anúncios novos, pesquise na aba do Chrome da Biblioteca de Anúncios."
)
PRECO_AUSENTE = "não identificado"
LEGENDA_ATALHOS = "Com o foco no card, S salva, D descarta e T marca testando."
ROTULO_SALVAR = "Salvar"
ROTULO_DESCARTAR = "Descartar"
ROTULO_TESTANDO = "Testando"
ESTADOS_TRIAGEM = ("estrelada", "descartada", "testando")
FILTRO_TODOS = "Todos"
FILTRO_NOTA = "Nota de 75 ou mais"
FILTRO_RISCO_OCULTAR_ALTO = "Ocultar risco alto"
FILTRO_RISCO_TODOS = "Todos os riscos"
FILTRO_RISCO_SO_ALTO = "Só risco alto"
OPCOES_FILTRO_RISCO = (FILTRO_RISCO_OCULTAR_ALTO, FILTRO_RISCO_TODOS, FILTRO_RISCO_SO_ALTO)
NOTA_MINIMA = NOTA_MINIMA_PAINEL
BOTAO_DETALHES = "Ver detalhes"
ESTIMATIVA_SOURCING = "Estimativa Sourcing (China)"
LEGENDA_MARGEM = "Markup padrão de sourcing na China. Não é conciliação fiscal."
LARGURA_VIDEO = 420
ALTURA_VIDEO = 280
GANCHO_LIMITE = 160
MODELO_EMBEDDING = "gemini-embedding-2"
DIMENSAO_EMBEDDING = 768
PAGE_SIZE = 10
LIMITE_EMBEDDING_POR_MINUTO = 12
JANELA_EMBEDDING_SEGUNDOS = 60.0
COLUNAS_OFERTA = """
    id, nicho, sub_nicho, gancho_3s, gatilho_mental, tipo_angulo, url_destino, copy_texto,
    transcricao_video, url_video_r2, objecoes_quebradas, angulos_alternativos,
    preco_oferta_estimado, preco_moeda, score, margem_estimada_pct, data_ultima_captura,
    dados_comerciais_ausentes, cogs_estimado, cogs_moeda, fornecedor_url,
    fornecedor_origem, provas_sociais, venda_brl, cogs_brl,
    paridade_vigencia, paridade_fonte, margem_liquida_brl, preco_bump,
    tem_order_bump, lifecycle_status, shopify_product_id, url_canonica_verificada,
    canonical_supplier_url, fornecedor_score_confianca, score_auditoria_ia,
    motivo_bloqueio_url, termos_busca, trends_termo, trends_indice_12m,
    trends_variacao_30d, trends_serie, trends_selo, trends_status,
    nivel_risco, alertas_risco, vezes_visto
"""
ROTULOS_OFERTAS = {
    "id": "Identificador",
    "nicho": "Nicho",
    "sub_nicho": "Subnicho",
    "gancho_3s": "Gancho",
    "gatilho_mental": "Gatilho",
    "tipo_angulo": "Arquétipo",
    "url_destino": "Link da oferta",
    "copy_texto": "Copy",
    "transcricao_video": "Transcrição",
    "url_video_r2": "Vídeo",
    "objecoes_quebradas": "Objeções",
    "angulos_alternativos": "Ângulos",
    "preco_oferta_estimado": "Preço estimado",
    "score": "Pontuação",
    "margem_estimada_pct": "Margem estimada",
    "data_ultima_captura": "Última captura",
    "similaridade_pct": "Similaridade",
}
# Bandit B608 is suppressed below because only this fixed column list is interpolated.
OFERTAS_RECENTES_SQL = (
    f"\n    SELECT {COLUNAS_OFERTA}"  # nosec B608
    """
    FROM ofertas
    WHERE status_qualificacao = 'concluido'
    ORDER BY data_ultima_captura DESC, id DESC
    LIMIT %s
"""
)

OFERTAS_RECENTES_CURSOR_SQL = (
    f"\n    SELECT {COLUNAS_OFERTA}"  # nosec B608
    """
    FROM ofertas
    WHERE status_qualificacao = 'concluido'
      AND (data_ultima_captura, id) < (%s, %s)
    ORDER BY data_ultima_captura DESC, id DESC
    LIMIT %s
"""
)

OFERTAS_BUSCA_SQL = (
    f"\n    SELECT {COLUNAS_OFERTA},"  # nosec B608
    """
           vetor.embedding <=> %s::vector AS distancia
    FROM ofertas
    JOIN oferta_vetor AS vetor ON vetor.oferta_id = ofertas.id
    WHERE status_qualificacao = 'concluido'
      AND vetor.mes_captura >= (date_trunc('month', (CURRENT_TIMESTAMP AT TIME ZONE 'America/Sao_Paulo')) - INTERVAL '18 months')::date
    ORDER BY vetor.embedding <=> %s::vector, ofertas.id
    LIMIT %s
"""
)

OFERTAS_BUSCA_CURSOR_SQL = (
    f"\n    SELECT {COLUNAS_OFERTA},"  # nosec B608
    """
           vetor.embedding <=> %s::vector AS distancia
    FROM ofertas
    JOIN oferta_vetor AS vetor ON vetor.oferta_id = ofertas.id
    WHERE status_qualificacao = 'concluido'
      AND vetor.mes_captura >= (date_trunc('month', (CURRENT_TIMESTAMP AT TIME ZONE 'America/Sao_Paulo')) - INTERVAL '18 months')::date
      AND (vetor.embedding <=> %s::vector, ofertas.id) > (%s, %s)
    ORDER BY vetor.embedding <=> %s::vector, ofertas.id
    LIMIT %s
"""
)

NICHOS_CONCLUIDOS_SQL = """
    SELECT DISTINCT nicho
    FROM ofertas
    WHERE status_qualificacao = 'concluido'
      AND oferta_canonica_id IS NULL
      AND nicho IS NOT NULL
      AND btrim(nicho) <> ''
    ORDER BY nicho
"""


def _descartar_credencial_na_url() -> None:
    if "sessao" in st.query_params:
        del st.query_params["sessao"]


def _encerrar_sessao() -> None:
    st.session_state["dashboard_authenticated"] = False
    _descartar_credencial_na_url()


def _require_dashboard_auth() -> None:
    expected = os.environ.get("DASHBOARD_PASSWORD", "")
    _descartar_credencial_na_url()
    if not expected:
        st.error("O dashboard não está configurado.")
        st.stop()
    if st.session_state.get("dashboard_authenticated"):
        return

    st.title(TITULO_PAINEL)
    password = st.text_input("Senha", type="password")
    if st.button("Entrar"):
        if secrets.compare_digest(password, expected):
            st.session_state["dashboard_authenticated"] = True
            st.rerun()
        st.error("Senha incorreta.")
    st.stop()


def _criar_conexao():
    """Cria conexão curta por operação sem autocommit, compatível com PgBouncer."""
    db_url = os.environ.get("POSTGRES_URL")
    return psycopg.connect(
        db_url,
        autocommit=False,
        row_factory=dict_row,
        prepare_threshold=None,
    )


@contextmanager
def abrir_conexao():
    """Abre conexão curta por operação, com rollback em erro e fechamento em finally."""
    conn = _criar_conexao()
    try:
        yield conn
    except Exception:
        if not getattr(conn, "closed", False):
            conn.rollback()
        raise
    finally:
        if not getattr(conn, "closed", False):
            try:
                conn.rollback()
            except Exception:
                logger.debug("Falha ao descartar transação pendente antes de fechar conexão.", exc_info=True)
            conn.close()


@contextmanager
def _com_conexao(conn=None):
    if conn is not None:
        yield conn
        return
    with abrir_conexao() as nova:
        yield nova


@st.cache_resource
def init_embedding_client():
    api_key = ler_segredo("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY não configurada para a busca.")
    return genai.Client(api_key=api_key)


def get_connection():
    """Retorna nova conexão curta em autocommit=False; prefira `with abrir_conexao() as conn:`."""
    return _criar_conexao()


def _vetor_embedding(resposta) -> list[float]:
    embeddings = getattr(resposta, "embeddings", None)
    if not embeddings:
        raise ValueError("A resposta de embedding não contém um vetor.")
    valores = getattr(embeddings[0], "values", None)
    if not valores:
        raise ValueError("A resposta de embedding não contém um vetor.")
    vetor = [float(valor) for valor in valores]
    if len(vetor) != DIMENSAO_EMBEDDING or not all(math.isfinite(valor) for valor in vetor):
        raise ValueError(f"Embedding inválido; a busca exige {DIMENSAO_EMBEDDING} dimensões finitas.")
    return vetor


def _normalizar_frase_busca(frase: str) -> str:
    return frase.strip().casefold()


@st.cache_data(ttl=3600, show_spinner=False)
def gerar_embedding_busca(frase: str) -> list[float]:
    resposta = init_embedding_client().models.embed_content(
        model=MODELO_EMBEDDING,
        contents=frase,
        config=types.EmbedContentConfig(
            task_type="RETRIEVAL_QUERY",
            output_dimensionality=DIMENSAO_EMBEDDING,
        ),
    )
    return _vetor_embedding(resposta)


def _vetor_para_pg(vetor: list[float]) -> str:
    if len(vetor) != DIMENSAO_EMBEDDING or not all(math.isfinite(valor) for valor in vetor):
        raise ValueError(f"O vetor da busca deve ter {DIMENSAO_EMBEDDING} dimensões finitas.")
    return f"[{','.join(format(valor, '.17g') for valor in vetor)}]"


def _limitar_pagina(ofertas: list[dict]) -> tuple[list[dict], bool]:
    return ofertas[:PAGE_SIZE], len(ofertas) > PAGE_SIZE


def _clausula_filtro(filtro: str | None) -> tuple[str, tuple]:
    if not filtro or filtro == FILTRO_TODOS:
        return "", ()
    if filtro == FILTRO_NOTA:
        return "score >= %s", (NOTA_MINIMA,)
    return "nicho = %s", (filtro,)


def _clausula_risco(filtro_risco: str | None) -> tuple[str, tuple]:
    """Default oculta alto para manter a fila limpa."""
    if not filtro_risco or filtro_risco == FILTRO_RISCO_OCULTAR_ALTO:
        return "nivel_risco IS DISTINCT FROM 'alto'", ()
    if filtro_risco == FILTRO_RISCO_SO_ALTO:
        return "nivel_risco = 'alto'", ()
    return "", ()


def _sql_com_filtro(
    consulta: str,
    clausula: str,
    ocultar_descartadas: bool = True,
    clausula_risco: str = "",
) -> str:
    partes = ["ofertas.oferta_canonica_id IS NULL"]
    if clausula:
        partes.append(clausula)
    if clausula_risco:
        partes.append(clausula_risco)
    if ocultar_descartadas:
        partes.append(
            "NOT EXISTS (SELECT 1 FROM triagem_oferta AS triagem "
            "WHERE triagem.oferta_id = ofertas.id AND triagem.estado = 'descartada')"
        )
    if not partes:
        return consulta
    marcador = "\n    ORDER BY"
    if marcador not in consulta:
        raise ValueError("A consulta filtrada precisa de ORDER BY.")
    extra = "\n      AND " + "\n      AND ".join(partes)
    return consulta.replace(marcador, f"{extra}{marcador}", 1)


def consultar_ofertas_recentes(
    conn,
    cursor: tuple[object, int] | None = None,
    filtro: str | None = None,
    ocultar_descartadas: bool = True,
    filtro_risco: str | None = None,
) -> tuple[list[dict], bool]:
    clausula, extra = _clausula_filtro(filtro)
    risco, _ = _clausula_risco(filtro_risco)
    if cursor is None:
        consulta = _sql_com_filtro(OFERTAS_RECENTES_SQL, clausula, ocultar_descartadas, risco)
        parametros = (*extra, PAGE_SIZE + 1)
    else:
        consulta = _sql_com_filtro(OFERTAS_RECENTES_CURSOR_SQL, clausula, ocultar_descartadas, risco)
        parametros = (cursor[0], cursor[1], *extra, PAGE_SIZE + 1)
    with conn.cursor() as cur:
        cur.execute(consulta, parametros)
        return _limitar_pagina(cur.fetchall())


def consultar_ofertas_por_similaridade(
    conn,
    vetor: list[float],
    cursor: tuple[float, int] | None = None,
    filtro: str | None = None,
    ocultar_descartadas: bool = True,
    filtro_risco: str | None = None,
) -> tuple[list[dict], bool]:
    clausula, extra = _clausula_filtro(filtro)
    risco, _ = _clausula_risco(filtro_risco)
    vetor_pg = _vetor_para_pg(vetor)
    if cursor is None:
        consulta = _sql_com_filtro(OFERTAS_BUSCA_SQL, clausula, ocultar_descartadas, risco)
        parametros = (vetor_pg, *extra, vetor_pg, PAGE_SIZE + 1)
    else:
        consulta = _sql_com_filtro(OFERTAS_BUSCA_CURSOR_SQL, clausula, ocultar_descartadas, risco)
        parametros = (vetor_pg, vetor_pg, cursor[0], cursor[1], *extra, vetor_pg, PAGE_SIZE + 1)
    with conn.cursor() as cur:
        cur.execute(consulta, parametros)
        return _limitar_pagina(cur.fetchall())


def listar_nichos_concluidos(conn) -> list[str]:
    with conn.cursor() as cur:
        cur.execute(NICHOS_CONCLUIDOS_SQL)
        return [str(linha["nicho"]) for linha in cur.fetchall() if linha.get("nicho")]


def formatar_preco_br(valor: object) -> str | None:
    if valor is None:
        return None
    quantizado = Decimal(str(valor)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    texto = f"{quantizado:,.2f}"
    texto = texto.replace(",", "X").replace(".", ",").replace("X", ".")
    return f"R$ {texto}"


def formatar_preco(valor: object, moeda: str) -> str | None:
    if valor is None:
        return None
    if moeda == "BRL":
        return formatar_preco_br(valor)
    if moeda == "USD":
        quantizado = Decimal(str(valor)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return f"US$ {quantizado:,.2f}"
    if moeda == "CNY":
        quantizado = Decimal(str(valor)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return f"CN¥ {quantizado:,.2f}"
    return None


def texto_preco(valor: object, moeda: str | None = None) -> str:
    if moeda in {"BRL", "USD"}:
        return formatar_preco(valor, moeda) or PRECO_AUSENTE
    if valor is None:
        return PRECO_AUSENTE
    return "Moeda não identificada"


def texto_nota(nota: object) -> str:
    if nota is None:
        return "—"
    return f"{nota}/100"


def rotulo_nicho(oferta: dict) -> str:
    nicho = str(oferta.get("nicho") or "").strip()
    sub = str(oferta.get("sub_nicho") or "").strip()
    if not nicho:
        return "—"
    if nicho == "Outros" and sub:
        return f"Outros: {sub}"
    return nicho


def texto_cogs(oferta: dict) -> str | None:
    moeda = oferta.get("cogs_moeda")
    if moeda not in {"USD", "CNY"} or oferta.get("cogs_estimado") is None:
        return None
    return formatar_preco(oferta.get("cogs_estimado"), moeda)


def rotulo_cogs(oferta: dict) -> str:
    origem = oferta.get("fornecedor_origem")
    if origem == "1688":
        return "COGS 1688"
    if origem == "aliexpress":
        return "COGS AliExpress"
    return "COGS do fornecedor"


def texto_provas(valor: object) -> str | None:
    provas = _como_json(valor)
    if not isinstance(provas, list):
        return None
    total = sum(1 for item in provas if isinstance(item, dict) and item.get("estrelas") == 5)
    if total == 1:
        return "1 depoimento 5 estrelas"
    if total > 1:
        return f"{total} depoimentos 5 estrelas"
    return None


def _cogs_na_moeda_da_venda(oferta: dict) -> bool:
    return (
        oferta.get("cogs_estimado") is not None
        and isinstance(oferta.get("cogs_moeda"), str)
        and oferta.get("cogs_moeda") == oferta.get("preco_moeda")
    )


def _rotulo_percentual(valor: object) -> str:
    if valor is None:
        return "Margem não identificada"
    numero = int(valor)
    if numero >= 60:
        faixa = "alta"
    elif numero >= 40:
        faixa = "média"
    else:
        faixa = "baixa"
    return f"Margem {faixa}: {numero}%"


def _rotulo_paridade(oferta: dict) -> str | None:
    venda_moeda = oferta.get("preco_moeda")
    cogs_moeda = oferta.get("cogs_moeda")
    if not isinstance(venda_moeda, str) or not isinstance(cogs_moeda, str) or venda_moeda == cogs_moeda:
        return None
    if oferta.get("venda_brl") is None or oferta.get("cogs_brl") is None:
        return None
    percentual = margem_em_brl(oferta.get("venda_brl"), oferta.get("cogs_brl"))
    if percentual is None:
        return None
    fonte = oferta.get("paridade_fonte") or ""
    vigencia = oferta.get("paridade_vigencia") or ""
    return f"{_rotulo_percentual(percentual)} · paridade {fonte} {vigencia}".strip()


ROTULOS_TIPO_ANGULO = {
    "dor_problema": "Dor / problema",
    "demonstracao": "Demonstração",
    "prova_social_ugc": "Prova social / UGC",
    "comparativo": "Comparativo",
}


def rotulo_tipo_angulo(valor: object) -> str:
    if not isinstance(valor, str):
        return "—"
    return ROTULOS_TIPO_ANGULO.get(valor, "—")


def rotulo_margem(
    valor: object,
    moeda: str | None = None,
    moeda_cogs: str | None = None,
    oferta: dict | None = None,
) -> str:
    """Moedas iguais são comparáveis sem paridade. Paridade só entra quando as moedas diferem."""
    moeda_efetiva = moeda
    cogs_efetiva = moeda_cogs
    if isinstance(oferta, dict):
        if not isinstance(moeda_efetiva, str) and isinstance(oferta.get("preco_moeda"), str):
            moeda_efetiva = oferta.get("preco_moeda")
        if not isinstance(cogs_efetiva, str) and isinstance(oferta.get("cogs_moeda"), str):
            cogs_efetiva = oferta.get("cogs_moeda")
        convertido = _rotulo_paridade(oferta)
        if convertido:
            return convertido
    if isinstance(moeda_efetiva, str) and isinstance(cogs_efetiva, str) and moeda_efetiva == cogs_efetiva:
        return _rotulo_percentual(valor)
    if moeda_efetiva != "BRL":
        return "Margem não comparável"
    return _rotulo_percentual(valor)


_CORES_MARGEM = {
    "alta": "#9AE6B4",
    "média": "#F6E05E",
    "baixa": "#FEB2B2",
    "estimativa": "#E2E8F0",
}


def html_badge(texto: str, faixa: str) -> str:
    fundo = _CORES_MARGEM.get(faixa, _CORES_MARGEM["estimativa"])
    return (
        '<span style="display:inline-block;background:'
        + fundo
        + ';color:#0E1117;padding:0.15rem 0.5rem;border-radius:999px;font-weight:600;">'
        + html.escape(texto)
        + "</span>"
    )


def _faixa_do_rotulo(texto: str) -> str:
    if "alta" in texto:
        return "alta"
    if "média" in texto:
        return "média"
    if "baixa" in texto:
        return "baixa"
    return "estimativa"


def rotulo_vezes_visto(oferta: dict | None) -> str | None:
    if not isinstance(oferta, dict):
        return None
    bruto = oferta.get("vezes_visto")
    if isinstance(bruto, bool) or bruto is None:
        return None
    try:
        total = int(bruto)
    except (TypeError, ValueError):
        return None
    if total <= 1:
        return None
    return f"Visto {total}x"


def _mostrar_margem(valor: object, moeda: str | None = None, oferta: dict | None = None) -> None:
    texto = rotulo_margem(valor, moeda, oferta=oferta)
    st.caption(texto)
    st.html(html_badge(texto, _faixa_do_rotulo(texto)))
    visto = rotulo_vezes_visto(oferta)
    if visto:
        st.html(html_badge(visto, "estimativa"))
    badge_dominios = rotulo_dominios_grupo(oferta)
    if badge_dominios:
        st.html(html_badge(badge_dominios[0], badge_dominios[1]))
    if isinstance(oferta, dict) and _cogs_na_moeda_da_venda(oferta):
        st.html(html_badge(rotulo_cogs(oferta), "estimativa"))
    else:
        st.html(html_badge(ESTIMATIVA_SOURCING, "estimativa"))
        st.caption(LEGENDA_MARGEM)
    if isinstance(oferta, dict):
        liquida = oferta.get("margem_liquida_brl")
        if liquida is not None:
            st.caption(f"Margem líquida: R$ {liquida}")
        if oferta.get("preco_bump") is not None:
            st.caption(f"Bump explícito: R$ {oferta.get('preco_bump')}")
        cogs = texto_cogs(oferta)
        if cogs:
            st.caption(cogs)
        _mostrar_calculadora_br(oferta)
        _mostrar_botoes_pesquisa_assistida(oferta)
        _mostrar_formulario_cogs_manual(oferta)


def _parametros_fiscais_sessao():
    from decimal import Decimal

    from src.financial.financial_calculator import FinancialParameters, load_financial_parameters
    from src.margem_br import ParametrosFiscaisBR

    estado = getattr(st, "session_state", None)
    if isinstance(estado, dict) and "parametros_fiscais_br" in estado:
        return estado["parametros_fiscais_br"]

    financeiros = FinancialParameters()
    try:
        with _com_conexao() as conn:
            with conn.cursor() as cur:
                financeiros = load_financial_parameters(cur)
    except Exception:
        financeiros = FinancialParameters()

    base = ParametrosFiscaisBR.de_ambiente(financeiros)
    if isinstance(estado, dict):
        icms_pct = estado.get("calc_br_icms_pct")
        meta_pct = estado.get("calc_br_meta_pct")
        gw_pct = estado.get("calc_br_gateway_pct")
        op_pct = estado.get("calc_br_imposto_op_pct")
        if any(v is not None for v in (icms_pct, meta_pct, gw_pct, op_pct)):
            base = ParametrosFiscaisBR(
                icms_pct=Decimal(str(icms_pct)) / Decimal("100") if icms_pct is not None else base.icms_pct,
                prc_desconto_fixo_usd=base.prc_desconto_fixo_usd,
                taxa_meta_ads_pct=(
                    Decimal(str(meta_pct)) / Decimal("100") if meta_pct is not None else base.taxa_meta_ads_pct
                ),
                gateway_pct=Decimal(str(gw_pct)) / Decimal("100") if gw_pct is not None else base.gateway_pct,
                imposto_operacao_pct=(
                    Decimal(str(op_pct)) / Decimal("100") if op_pct is not None else base.imposto_operacao_pct
                ),
                usd_to_brl=base.usd_to_brl,
                frete_medio_brl=base.frete_medio_brl,
            )
        estado["parametros_fiscais_br"] = base
    return base


def _mostrar_calculadora_br(oferta: dict) -> None:
    from decimal import Decimal, InvalidOperation

    from src.margem_br import TOOLTIP_META_ADS_BR, simular_cenarios_br

    venda_bruta = oferta.get("venda_brl")
    cogs_bruto = oferta.get("cogs_brl")
    if venda_bruta is None or cogs_bruto is None:
        return
    try:
        venda = Decimal(str(venda_bruta))
        cogs = Decimal(str(cogs_bruto))
    except InvalidOperation:
        return
    if venda <= 0 or cogs <= 0:
        return

    cfg = _parametros_fiscais_sessao()
    estado = getattr(st, "session_state", None)
    cpa_alvo = Decimal(str(estado.get("calc_br_cpa_alvo_brl", 0))) if isinstance(estado, dict) else Decimal("0")
    cenarios = simular_cenarios_br(venda_brl=venda, cogs_brl=cogs, cpa_alvo_brl=cpa_alvo, params=cfg)
    pf = cenarios["pf_prc"]
    cnpj = cenarios["cnpj_fora_prc"]

    with st.expander("Simulação Fiscal BR (PF PRC vs. CNPJ)", expanded=False):
        col_pf, col_cnpj = st.columns(2)
        with col_pf:
            st.markdown("**PF — Remessa Conforme**")
            st.caption(
                f"II+ICMS ({pf.tributacao_usd.carga_efetiva_pct}%): R$ {pf.impostos_importacao_brl} | "
                f"Líquida: **R$ {pf.margem_liquida_brl}** ({pf.margem_liquida_pct}%)"
            )
        with col_cnpj:
            st.markdown("**CNPJ / Fora PRC**")
            st.caption(
                f"II+ICMS ({cnpj.tributacao_usd.carga_efetiva_pct}%): R$ {cnpj.impostos_importacao_brl} | "
                f"Líquida: **R$ {cnpj.margem_liquida_brl}** ({cnpj.margem_liquida_pct}%)"
            )
        st.caption(
            f"Câmbio US$ 1 = R$ {cfg.usd_to_brl:.2f} | Gateway {cfg.gateway_pct * 100:.1f}% | "
            f"Op. BR {cfg.imposto_operacao_pct * 100:.1f}% | CPA real Meta: R$ {pf.cpa_real_brl}",
            help=TOOLTIP_META_ADS_BR,
        )


def _termo_pesquisa_oferta(oferta: dict) -> str | None:
    termo = oferta.get("trends_termo")
    if isinstance(termo, str) and termo.strip():
        return " ".join(termo.split())
    termos = _como_json(oferta.get("termos_busca"))
    if isinstance(termos, list):
        for item in termos:
            if isinstance(item, str) and item.strip():
                return " ".join(item.split())
    nicho = oferta.get("nicho")
    if isinstance(nicho, str) and nicho.strip():
        return " ".join(nicho.split())
    return None


def links_pesquisa_assistida(oferta: dict | None) -> list[tuple[str, str]]:
    """Gera atalhos 1-clique seguros (Google Lens, AliExpress, Mercado Livre BR e Shopee BR)."""
    if not isinstance(oferta, dict):
        return []
    links: list[tuple[str, str]] = []
    imagem = oferta.get("url_imagem_criativo")
    if isinstance(imagem, str) and url_http_publica(imagem.strip()):
        links.append(("Google Lens", f"https://lens.google.com/uploadbyurl?url={quote(imagem.strip(), safe='')}"))
    termo = _termo_pesquisa_oferta(oferta)
    if termo:
        termo_q = quote(termo, safe="")
        termo_slug = quote("-".join(termo.lower().split()), safe="-")
        links.append(("AliExpress", f"https://www.aliexpress.com/wholesale?SearchText={termo_q}"))
        links.append(("Mercado Livre BR", f"https://lista.mercadolivre.com.br/{termo_slug}"))
        links.append(("Shopee BR", f"https://shopee.com.br/search?keyword={termo_q}"))
    return links


def _mostrar_botoes_pesquisa_assistida(oferta: dict) -> None:
    if not hasattr(st, "link_button"):
        return
    links = links_pesquisa_assistida(oferta)
    if not links:
        return
    colunas = st.columns(len(links)) if hasattr(st, "columns") else None
    for indice, (rotulo, url) in enumerate(links):
        if colunas is not None:
            with colunas[indice]:
                st.link_button(rotulo, url)
        else:
            st.link_button(rotulo, url)


def _mostrar_formulario_cogs_manual(oferta: dict) -> None:
    """Formulário compacto por oferta para informar/editar COGS manual via integracao_evento."""
    oferta_id = oferta.get("id")
    if isinstance(oferta_id, bool) or not isinstance(oferta_id, int) or oferta_id <= 0:
        return
    if not (hasattr(st, "expander") and hasattr(st, "form") and hasattr(st, "form_submit_button")):
        return

    moedas = ("USD", "CNY", "BRL")
    moeda_atual = str(oferta.get("cogs_moeda") or "USD").strip().upper()
    indice_moeda = moedas.index(moeda_atual) if moeda_atual in moedas else 0
    valor_inicial = 10.0
    cogs_atual = oferta.get("cogs_estimado")
    if cogs_atual is not None and not isinstance(cogs_atual, bool):
        try:
            candidato = float(cogs_atual)
            if 0.01 <= candidato <= 1000000.0:
                valor_inicial = candidato
        except (TypeError, ValueError):
            pass
    url_inicial = str(oferta.get("fornecedor_url") or "").strip()

    with st.expander("Informar COGS manual", expanded=False):
        with st.form(key=f"form-cogs-manual-{oferta_id}"):
            valor_cogs = st.number_input(
                "Valor do COGS",
                min_value=0.01,
                max_value=1000000.0,
                value=valor_inicial,
                step=0.50,
                format="%.2f",
                key=f"cogs-valor-{oferta_id}",
            )
            moeda_cogs = st.selectbox(
                "Moeda",
                options=moedas,
                index=indice_moeda,
                key=f"cogs-moeda-{oferta_id}",
            )
            url_fornecedor = st.text_input(
                "URL do fornecedor (opcional)",
                value=url_inicial,
                key=f"cogs-url-{oferta_id}",
            )
            enviado = st.form_submit_button("Salvar COGS")
            if enviado:
                limpar_url = bool(url_inicial) and not str(url_fornecedor or "").strip()
                try:
                    with abrir_conexao() as conn:
                        solicitar_cogs_manual(
                            conn,
                            oferta_id,
                            valor_cogs,
                            moeda_cogs,
                            url_fornecedor or None,
                            limpar_fornecedor_url=limpar_url,
                        )
                except ValueError as erro:
                    st.warning(str(erro))
                except Exception:
                    st.warning("Não foi possível gravar o COGS manual (verifique permissão ou conexão).")
                else:
                    st.success("COGS salvo na fila para cálculo de margem e viabilidade.")
                    if hasattr(st, "rerun"):
                        st.rerun()


def texto_literal(valor: object) -> str:
    """Impede que um texto persistido vire link, negrito ou código no rótulo."""
    texto = str(valor).replace("\\", "\\\\")
    for caractere in ("[", "]", "*", "_", "`"):
        texto = texto.replace(caractere, f"\\{caractere}")
    return texto.replace("://", ":\u2060//")


def rotulo_acessivel_detalhes(oferta: dict) -> str:
    nicho = str(oferta.get("nicho") or "").strip() or "sem nicho"
    identificador = oferta.get("id")
    numero = identificador if identificador is not None else "s/n"
    return f"{BOTAO_DETALHES} da oferta {texto_literal(nicho)} #{numero}"


def checkout_detectado(url: object) -> str | None:
    if not isinstance(url, str):
        return None
    texto = url.lower()
    for marcador, nome in (
        ("shopify", "Shopify"),
        ("yampi", "Yampi"),
        ("bilheteria", "Bilheteria Digital"),
        ("cartpanda", "CartPanda"),
        ("nuvemshop", "Nuvemshop"),
        ("tiendanube", "Tiendanube"),
        ("woocommerce", "WooCommerce"),
    ):
        if marcador in texto:
            return nome
    return None


def texto_bloqueio_cota() -> str:
    return (
        f"Limite de {LIMITE_EMBEDDING_POR_MINUTO} buscas com embedding por minuto. "
        "Aguarde a janela liberar antes de tentar de novo."
    )


def texto_regiao_viva(
    *,
    busca_limitada: bool,
    total: int,
    em_busca: bool,
    frase: str,
    tem_mais: bool,
) -> str:
    if busca_limitada:
        return texto_bloqueio_cota()
    if total <= 0:
        return "Nenhuma oferta concluída encontrada."
    extras = " Há mais ofertas." if tem_mais else ""
    if em_busca:
        return f'{total} ofertas para "{frase}".{extras}'
    if total == 1:
        return f"1 oferta concluída.{extras}"
    return f"{total} ofertas concluídas.{extras}"


def html_regiao_viva(texto: str) -> str:
    return '<div data-regiao-viva role="status" aria-live="polite" aria-atomic="true">' f"{html.escape(texto)}</div>"


def _html_atalhos_triagem() -> str:
    mapa = f'{{s: "{ROTULO_SALVAR}", d: "{ROTULO_DESCARTAR}", t: "{ROTULO_TESTANDO}"}}'
    return f"""
<style>
div[data-testid="stHtml"]:has(script[data-atalhos-triagem]) {{
  height: 0;
  overflow: hidden;
  margin: 0;
  padding: 0;
}}
a[href] {{
  color: #B9A8FF;
}}
</style>
<script data-atalhos-triagem>
(() => {{
  const mapa = {mapa};
  const cardDoFoco = (alvo) => {{
    let no = alvo;
    while (no && no !== document.body) {{
      if (no.querySelectorAll && no.querySelectorAll("[data-oferta-card]").length === 1) return no;
      no = no.parentElement;
    }}
    return null;
  }};
  const anterior = window.__atalhosTriagem;
  if (anterior) {{
    document.removeEventListener("keydown", anterior.tecla, true);
    document.removeEventListener("pointerdown", anterior.ponteiro, true);
  }}
  let cardApontado = null;
  const ponteiro = (evento) => {{
    const alvo = evento.target instanceof Element ? evento.target : null;
    cardApontado = alvo ? cardDoFoco(alvo) : null;
  }};
  const prenderFoco = (dialogo, evento) => {{
    const focaveis = [...dialogo.querySelectorAll("a, button, input, select, textarea, [tabindex]")]
      .filter((item) => !item.disabled && item.tabIndex !== -1);
    if (!focaveis.length) {{
      evento.preventDefault();
      return;
    }}
    const primeiro = focaveis[0];
    const ultimo = focaveis[focaveis.length - 1];
    const atual = document.activeElement;
    if (evento.shiftKey && (atual === primeiro || !dialogo.contains(atual))) {{
      evento.preventDefault();
      ultimo.focus();
      return;
    }}
    if (!evento.shiftKey && (atual === ultimo || !dialogo.contains(atual))) {{
      evento.preventDefault();
      primeiro.focus();
    }}
  }};
  const tecla = (evento) => {{
    const dialogo = document.querySelector("[data-testid='stDialog']");
    if (dialogo) {{
      if ((evento.key || "") === "Tab") prenderFoco(dialogo, evento);
      return;
    }}
    if (evento.repeat || evento.metaKey || evento.ctrlKey || evento.altKey) return;
    const alvo = evento.target instanceof Element ? evento.target : document.activeElement;
    if (!(alvo instanceof Element)) return;
    const tag = (alvo.tagName || "").toLowerCase();
    if (tag === "textarea" || alvo.isContentEditable) return;
    if (tag === "input") {{
      const tipo = (alvo.type || "").toLowerCase();
      if (tipo !== "checkbox" && tipo !== "radio") return;
    }}
    const rotulo = mapa[(evento.key || "").toLowerCase()];
    if (!rotulo) return;
    const peloFoco = cardDoFoco(alvo) || (document.activeElement instanceof Element ? cardDoFoco(document.activeElement) : null);
    const controleForaDoCard = !peloFoco && (tag === "button" || tag === "a" || tag === "select");
    const card = peloFoco || (controleForaDoCard ? null : cardApontado);
    if (!card) return;
    const botao = [...card.querySelectorAll("button")].find(
      (item) => (item.textContent || "").replace(/\\s+/g, " ").trim() === rotulo
    );
    if (!botao) return;
    evento.preventDefault();
    botao.click();
  }};
  window.__atalhosTriagem = {{tecla, ponteiro}};
  document.addEventListener("pointerdown", ponteiro, true);
  document.addEventListener("keydown", tecla, true);
}})();
</script>
"""


def _registrar_atalhos_triagem() -> None:
    st.html(_html_atalhos_triagem(), unsafe_allow_javascript=True)


def texto_criativos(total: object) -> str | None:
    if isinstance(total, bool) or not isinstance(total, int) or total <= 1:
        return None
    return f"{total} criativos"


def _dominio_normalizado(url: object) -> str | None:
    if not isinstance(url, str) or not url.strip():
        return None
    host = (urlsplit(url.strip()).hostname or "").lower().rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    return host or None


def rotulo_dominios_grupo(oferta: dict | None) -> tuple[str, str] | None:
    """Destaca ofertas validadas por múltiplos domínios distintos no mesmo grupo de criativo."""
    if not isinstance(oferta, dict):
        return None
    bruto = oferta.get("dominios_unicos")
    if isinstance(bruto, bool) or bruto is None:
        return None
    try:
        total = int(bruto)
    except (TypeError, ValueError):
        return None
    if total < 2:
        return None
    if total >= 3:
        return (f"{total} domínios (validado)", "alta")
    return (f"{total} domínios", "estimativa")


def aplicar_grupo_na_oferta(oferta: dict, membros: list[dict]) -> None:
    """O cartão usa o preço em BRL de qualquer URL do grupo e lista os outros destinos."""
    proprios = [membro for membro in membros if isinstance(membro, dict)]
    oferta["criativos"] = len(proprios) if proprios else 1
    dominios = {
        dom
        for dom in (
            [_dominio_normalizado(oferta.get("url_destino"))]
            + [_dominio_normalizado(membro.get("url_destino")) for membro in proprios]
        )
        if dom
    }
    oferta["dominios_unicos"] = len(dominios) if dominios else 1
    _copiar_cogs(oferta, proprios)
    oferta["destinos_irmas"] = [
        membro["url_destino"]
        for membro in proprios
        if membro.get("id") != oferta.get("id") and isinstance(membro.get("url_destino"), str)
    ]
    if oferta.get("preco_moeda") == "BRL" and oferta.get("preco_oferta_estimado") is not None:
        return
    for membro in sorted(proprios, key=lambda item: item.get("id") or 0):
        if membro.get("preco_moeda") == "BRL" and membro.get("preco_oferta_estimado") is not None:
            oferta["preco_oferta_estimado"] = membro["preco_oferta_estimado"]
            oferta["preco_moeda"] = "BRL"
            oferta["dados_comerciais_ausentes"] = False
            return


def _copiar_cogs(oferta: dict, membros: list[dict]) -> None:
    if oferta.get("cogs_estimado") is not None:
        return
    for membro in sorted(membros, key=lambda item: item.get("id") or 0):
        if membro.get("cogs_moeda") in {"USD", "CNY"} and membro.get("cogs_estimado") is not None:
            oferta["cogs_estimado"] = membro["cogs_estimado"]
            oferta["cogs_moeda"] = membro["cogs_moeda"]
            oferta["fornecedor_origem"] = membro.get("fornecedor_origem")
            oferta["fornecedor_url"] = membro.get("fornecedor_url")
            if oferta.get("provas_sociais") is None:
                oferta["provas_sociais"] = membro.get("provas_sociais")
            return


SQL_MEMBROS_GRUPO = """
SELECT id, oferta_canonica_id, url_destino, preco_oferta_estimado, preco_moeda,
       cogs_estimado, cogs_moeda, fornecedor_origem, fornecedor_url, provas_sociais
FROM ofertas
WHERE status_qualificacao = 'concluido'
  AND (id = ANY(%s) OR oferta_canonica_id = ANY(%s))
ORDER BY id
"""


def _enriquecer_grupos(conn, ofertas: list[dict]) -> None:
    ids = [
        oferta["id"]
        for oferta in ofertas
        if isinstance(oferta.get("id"), int) and not isinstance(oferta.get("id"), bool)
    ]
    if not ids:
        return
    with conn.cursor() as cur:
        cur.execute(SQL_MEMBROS_GRUPO, (ids, ids))
        linhas = cur.fetchall()
    por_canon: dict[int, list[dict]] = {identificador: [] for identificador in ids}
    for linha in linhas:
        if not isinstance(linha, dict):
            continue
        canonica = linha.get("oferta_canonica_id")
        if canonica in por_canon:
            por_canon[canonica].append(linha)
        elif linha.get("id") in por_canon:
            por_canon[linha["id"]].append(linha)
    for oferta in ofertas:
        aplicar_grupo_na_oferta(oferta, por_canon.get(oferta.get("id"), []))


def texto_comercial(oferta: dict) -> str:
    if oferta.get("dados_comerciais_ausentes"):
        return "Dados comerciais ausentes"
    return texto_preco(oferta.get("preco_oferta_estimado"), oferta.get("preco_moeda"))


def aviso_destino_inseguro(url: str) -> str | None:
    partes = urlsplit(url.strip())
    if partes.scheme.lower() != "http":
        return None
    host = partes.hostname or "domínio externo"
    return f"O destino {host} trafega por HTTP, sem criptografia, e pertence a um domínio externo."


def _link_loja(url: str, rotulo: str = "Abrir loja") -> None:
    seguro = html.escape(url, quote=True)
    aviso = aviso_destino_inseguro(url)
    titulo_padrao = "Abrir a loja em uma nova aba" if rotulo == "Abrir loja" else rotulo
    titulo = html.escape(aviso, quote=True) if aviso else titulo_padrao
    st.markdown(
        f'<a href="{seguro}" target="_blank" rel="noopener noreferrer" title="{titulo}">{html.escape(rotulo)}</a>',
        unsafe_allow_html=True,
    )
    if aviso:
        st.caption(aviso)


def _avaliar_cota_embedding(
    historico: list[float],
    agora: float,
    limite: int = LIMITE_EMBEDDING_POR_MINUTO,
    janela: float = JANELA_EMBEDDING_SEGUNDOS,
) -> tuple[bool, list[float]]:
    recentes = [marca for marca in historico if agora - marca < janela]
    if len(recentes) >= limite:
        return False, recentes
    return True, [*recentes, agora]


def similaridade_percentual(distancia: object) -> float:
    return max(0.0, min(100.0, (1.0 - float(distancia)) * 100.0))


def gancho_curto(texto: object, limite: int = GANCHO_LIMITE) -> str:
    if texto is None:
        return "—"
    limpo = str(texto).strip()
    if not limpo:
        return "—"
    if len(limpo) <= limite:
        return limpo
    return limpo[: limite - 1].rstrip() + "…"


def formatar_data_card(valor: object) -> str:
    if valor is None or not hasattr(valor, "strftime"):
        return "—"
    return valor.strftime("%d/%m/%Y %H:%M")


def _como_json(valor: object) -> object:
    if not isinstance(valor, str):
        return valor
    try:
        return json.loads(valor)
    except json.JSONDecodeError:
        return valor


def _url_http(valor: object) -> str | None:
    if isinstance(valor, str) and valor.startswith(("http://", "https://")):
        return valor
    return None


def _escrever_objecoes(valor: object) -> None:
    objecoes = _como_json(valor)
    if isinstance(objecoes, list) and objecoes:
        for item in objecoes:
            st.write(f"- {item}")
        return
    st.write("—")


def _escrever_provas(valor: object) -> None:
    provas = _como_json(valor)
    if not isinstance(provas, list):
        return
    for prova in provas:
        if not isinstance(prova, dict) or prova.get("estrelas") != 5:
            continue
        autor = prova.get("autor") if isinstance(prova.get("autor"), str) else ""
        texto = prova.get("texto") if isinstance(prova.get("texto"), str) else ""
        linha = f"{autor}: {texto}".strip(": ").strip()
        if linha:
            st.text(linha)
        foto = prova.get("foto_url")
        assinada = url_leitura(foto) if isinstance(foto, str) else None
        if isinstance(assinada, str):
            segura = html.escape(assinada, quote=True)
            st.html(f'<img src="{segura}" referrerpolicy="no-referrer" ' 'alt="Foto enviada pelo cliente" width="160">')


def _escrever_fornecedor(oferta: dict) -> None:
    cogs = texto_cogs(oferta)
    provas = texto_provas(oferta.get("provas_sociais"))
    if not cogs and not provas and not oferta.get("fornecedor_url"):
        return
    with st.container(border=True):
        st.markdown("**Fornecedor**")
        st.text(rotulo_cogs(oferta) if cogs else "Fornecedor não identificado")
        if cogs:
            st.text(cogs)
        _escrever_provas(oferta.get("provas_sociais"))
        url = _url_http(oferta.get("fornecedor_url"))
        if isinstance(url, str) and url_http_publica(url):
            _link_loja(url, "Abrir fornecedor")


def _escrever_angulos(valor: object) -> None:
    angulos = _como_json(valor)
    if not isinstance(angulos, list) or not angulos:
        st.write("—")
        return
    for angulo in angulos:
        if not isinstance(angulo, dict):
            st.text(str(angulo))
            continue
        titulo = str(angulo.get("titulo") or "Ângulo")
        foco = str(angulo.get("foco_emocional") or "").strip()
        tipo = ROTULOS_TIPO_ANGULO.get(str(angulo.get("tipo") or ""))
        nome = f"{tipo}: {titulo}" if tipo else titulo
        linha = f"{nome} — {foco}" if foco else nome
        st.text(linha)
        st.write(angulo.get("copy_sugerida") or "—")


def html_player(url: str) -> str:
    """O playback nasce aqui e a URL já veio assinada por 300 s."""
    segura = html.escape(url, quote=True)
    return f"""
<video controls data-player-oferta src="{segura}" style="height:{ALTURA_VIDEO}px;max-width:{LARGURA_VIDEO}px;width:100%;object-fit: contain;background:#000;"></video>
<div>
  <button type="button" data-velocidade="1.5">1,5×</button>
  <button type="button" data-velocidade="2">2×</button>
  <button type="button" data-quadro="1">Avançar 1 quadro</button>
</div>
<script>
(() => {{
  const video = document.querySelector("[data-testid='stDialog'] video[data-player-oferta]");
  if (!video) return;
  document.querySelectorAll("[data-velocidade]").forEach((botao) => {{
    botao.addEventListener("click", () => {{
      video.playbackRate = Number(botao.getAttribute("data-velocidade"));
    }});
  }});
  const quadro = document.querySelector("[data-quadro]");
  if (quadro) {{
    quadro.addEventListener("click", () => {{
      video.currentTime += 1/30;
    }});
  }}
}})();
</script>
"""


def _dialogo_oferta(oferta: dict) -> None:
    titulo = rotulo_acessivel_detalhes(oferta)

    @st.dialog(titulo, width="large")
    def _conteudo(oferta: dict) -> None:
        _corpo_dialogo(oferta)

    _conteudo(oferta)


def _corpo_dialogo(oferta: dict) -> None:
    st.text(rotulo_nicho(oferta))
    nota = oferta.get("score")
    st.caption(
        f"{ROTULOS_OFERTAS['score']}: {texto_nota(nota)} · "
        f"{ROTULOS_OFERTAS['data_ultima_captura']}: {formatar_data_card(oferta.get('data_ultima_captura'))}"
    )
    video = url_leitura(oferta.get("url_video_r2"))
    if video:
        st.caption("Prévia do vídeo do anúncio")
        st.html(html_player(video))
    with st.expander("Transcrição do Criativo"):
        st.write(oferta.get("transcricao_video") or "—")

    gatilho, margem, preco = st.columns(3, vertical_alignment="top")
    with gatilho:
        with st.container(border=True, height="stretch"):
            st.caption(ROTULOS_OFERTAS["gatilho_mental"])
            st.write(oferta.get("gatilho_mental") or "—")
            st.caption(ROTULOS_OFERTAS["tipo_angulo"])
            st.write(rotulo_tipo_angulo(oferta.get("tipo_angulo")))
    with margem:
        with st.container(border=True, height="stretch"):
            st.caption(ROTULOS_OFERTAS["margem_estimada_pct"])
            _mostrar_margem(oferta.get("margem_estimada_pct"), oferta.get("preco_moeda"), oferta)
    with preco:
        with st.container(border=True, height="stretch"):
            st.caption(ROTULOS_OFERTAS["preco_oferta_estimado"])
            st.write(texto_comercial(oferta))

    with st.container(border=True):
        st.markdown(f"**{ROTULOS_OFERTAS['gancho_3s']}**")
        st.write(oferta.get("gancho_3s") or "—")

    with st.container(border=True):
        st.markdown(f"**{ROTULOS_OFERTAS['copy_texto']}**")
        st.write(oferta.get("copy_texto") or "—")

    if oferta.get("estado_triagem") == "testando":
        objecoes_col, angulos_col = st.columns(2, vertical_alignment="top")
        with objecoes_col:
            with st.container(border=True, height="stretch"):
                st.markdown(f"**{ROTULOS_OFERTAS['objecoes_quebradas']}**")
                _escrever_objecoes(oferta.get("objecoes_quebradas"))
        with angulos_col:
            with st.container(border=True, height="stretch"):
                st.markdown(f"**{ROTULOS_OFERTAS['angulos_alternativos']}**")
                angulos = _como_json(oferta.get("angulos_alternativos"))
                if isinstance(angulos, list) and angulos:
                    _escrever_angulos(oferta.get("angulos_alternativos"))
                else:
                    st.write("O ângulo desta oferta ainda está sendo gerado.")
    else:
        with st.container(border=True):
            st.markdown(f"**{ROTULOS_OFERTAS['objecoes_quebradas']}**")
            _escrever_objecoes(oferta.get("objecoes_quebradas"))

    destinos = oferta.get("destinos_irmas")
    if isinstance(destinos, list) and destinos:
        st.markdown("**Também neste produto**")
        for destino in destinos:
            if isinstance(destino, str):
                _link_loja(destino)

    _escrever_fornecedor(oferta)
    _escrever_trends(oferta)
    _escrever_risco(oferta)
    render_shopify_export_controls(oferta, on_export=_solicitar_exportacao_shopify_ui)

    url = _url_http(oferta.get("url_destino"))
    if url:
        _link_loja(url)


SELOS_TRENDS = {
    "ruido": "Ruído (base baixa)",
    "emergente": "Emergente",
    "em_alta": "Em Alta",
    "estavel": "Estável",
    "sazonal": "Sazonal",
}


def resumo_trends(oferta: dict) -> str:
    """Legenda do card. Não entra na decisão de exportar o rascunho."""
    status = oferta.get("trends_status")
    if not status:
        return "Trends ainda não consultado"
    if status == "trends_indisponivel":
        return "Trends indisponível"
    return SELOS_TRENDS.get(str(oferta.get("trends_selo") or ""), "")


def _escrever_trends(oferta: dict) -> None:
    with st.container(border=True):
        st.markdown("**Google Trends**")
        st.caption(resumo_trends(oferta))
        if oferta.get("trends_status") != "consultado":
            return
        termo = oferta.get("trends_termo")
        if termo:
            st.caption(str(termo))
        termos = _como_json(oferta.get("termos_busca"))
        if isinstance(termos, list) and len(termos) > 1:
            st.caption(f"Também: {termos[1]}")
        indice_12m = oferta.get("trends_indice_12m")
        if indice_12m is not None:
            st.caption(f"Índice médio 12 meses: {float(indice_12m):.1f}")
        variacao = oferta.get("trends_variacao_30d")
        if variacao is not None:
            st.caption(f"Variação 30 dias: {float(variacao):.0f}%")
        serie = _como_json(oferta.get("trends_serie"))
        if isinstance(serie, list):
            pontos = [
                float(item["indice"]) for item in serie if isinstance(item, dict) and item.get("indice") is not None
            ]
            if pontos:
                st.line_chart({"indice": pontos})


ROTULOS_NIVEL_RISCO = {
    "baixo": "Risco baixo",
    "medio": "Risco médio — reescreva a copy antes de publicar",
    "alto": "Risco alto",
}


def resumo_risco(oferta: dict) -> str:
    nivel = oferta.get("nivel_risco")
    if not nivel:
        return "Risco ainda sem avaliação"
    return ROTULOS_NIVEL_RISCO.get(str(nivel), "Risco ainda sem avaliação")


def listar_alertas_risco(oferta: dict) -> list[str]:
    alertas = _como_json(oferta.get("alertas_risco"))
    if not isinstance(alertas, list):
        return []
    linhas: list[str] = []
    for item in alertas:
        if not isinstance(item, dict):
            continue
        tipo = str(item.get("tipo") or "").strip()
        trecho = str(item.get("trecho_ou_motivo") or "").strip()
        if tipo and trecho:
            linhas.append(f"{tipo}: {trecho}")
        elif tipo:
            linhas.append(tipo)
    return linhas


def export_shopify_liberado(oferta: dict, *, ciente_risco_alto: bool = False) -> bool:
    """Gates da Fase 1 mais o desbloqueio manual de risco alto no painel."""
    if oferta.get("shopify_product_id"):
        return False
    if not oferta.get("url_canonica_verificada"):
        return False
    if float(oferta.get("score_auditoria_ia") or 0) < 8.0:
        return False
    if oferta.get("nivel_risco") == "alto" and not ciente_risco_alto:
        return False
    return True


def _escrever_risco(oferta: dict) -> None:
    nivel = oferta.get("nivel_risco")
    with st.container(border=True):
        st.markdown("**Risco CDC / Meta**")
        st.caption(resumo_risco(oferta))
        for linha in listar_alertas_risco(oferta):
            if nivel == "alto":
                st.error(linha)
            elif nivel == "medio":
                st.warning(linha)
            else:
                st.caption(linha)


def render_shopify_export_controls(oferta: dict, *, on_export) -> None:
    """Badges de validação da Fase 1 e botão idempotente de exportação para Shopify via integracao_evento."""
    url_ok = bool(oferta.get("url_canonica_verificada"))
    score_forn = float(oferta.get("fornecedor_score_confianca") or 0)
    score_ia = float(oferta.get("score_auditoria_ia") or 0)
    ja_exportada = bool(oferta.get("shopify_product_id"))
    risco_alto = oferta.get("nivel_risco") == "alto"
    oferta_id = oferta.get("id")

    with st.container(border=True):
        c1, c2, c3 = st.columns(3)
        c1.caption("URL Oficial Verificada")
        c1.write("Verificada" if url_ok else "Bloqueada")
        c2.caption("Score do Fornecedor")
        c2.write(f"{score_forn:.0f}/100")
        c3.caption("Nota do Auditor IA")
        c3.write(f"{score_ia:.1f}/10")

        motivo_bloqueio = str(oferta.get("motivo_bloqueio_url") or "").strip()
        if motivo_bloqueio:
            st.caption(f"Bloqueio: {motivo_bloqueio}")

        ciente = False
        if risco_alto and not ja_exportada:
            ciente = st.checkbox(
                "Ciente do risco alto, liberar rascunho",
                key=f"ciente-risco-{oferta_id}",
            )
        pode_exportar = export_shopify_liberado(oferta, ciente_risco_alto=ciente)
        rotulo = "Já exportado para Shopify" if ja_exportada else "Exportar para Shopify"
        if st.button(rotulo, key=f"export-shopify-{oferta_id}", disabled=not pode_exportar):
            on_export(oferta)
            st.success("Exportação para rascunho Shopify enfileirada.")
            st.rerun()


def _zerar_paginacao() -> None:
    st.session_state["ofertas_resultados"] = []
    st.session_state["ofertas_cursor"] = None
    st.session_state["ofertas_tem_mais"] = True
    st.session_state["ofertas_inicializadas"] = False


def _reiniciar_listagem(frase: str = "", vetor: list[float] | None = None) -> None:
    st.session_state["ofertas_modo"] = "busca" if vetor is not None else "recentes"
    st.session_state["ofertas_frase"] = frase
    st.session_state["ofertas_vetor"] = vetor
    _zerar_paginacao()


def _opcoes_filtro(nichos: list[str]) -> list[str]:
    nomes: list[str] = []
    for nome in nichos:
        if nome and nome not in nomes:
            nomes.append(nome)
    return [FILTRO_TODOS, *nomes, FILTRO_NOTA]


def _vetor_reutilizavel(frase: str) -> list[float] | None:
    """A página seguinte e a mesma frase usam o vetor já pago nesta sessão."""
    if frase != st.session_state.get("ofertas_frase"):
        return None
    vetor = st.session_state.get("ofertas_vetor")
    if not isinstance(vetor, list) or len(vetor) != DIMENSAO_EMBEDDING:
        return None
    if not all(isinstance(valor, (int, float)) and not isinstance(valor, bool) for valor in vetor):
        return None
    if not all(math.isfinite(float(valor)) for valor in vetor):
        return None
    return [float(valor) for valor in vetor]


def _aplicar_busca(frase: str, agora: float | None = None) -> None:
    normalizada = _normalizar_frase_busca(frase)
    nicho = nicho_canonico(normalizada)
    if nicho:
        st.session_state["filtro_ofertas"] = nicho
        st.session_state["busca_limitada"] = False
        _reiniciar_listagem()
        return
    if not normalizada:
        st.session_state["busca_limitada"] = False
        _reiniciar_listagem()
        return
    reutilizado = _vetor_reutilizavel(normalizada)
    if reutilizado is not None:
        st.session_state["busca_limitada"] = False
        _reiniciar_listagem(normalizada, reutilizado)
        return
    instante = time.monotonic() if agora is None else agora
    permitido, historico = _avaliar_cota_embedding(
        list(st.session_state.get("embedding_buscas_em", [])),
        instante,
    )
    st.session_state["embedding_buscas_em"] = historico
    if not permitido:
        st.session_state["busca_limitada"] = True
        return
    st.session_state["busca_limitada"] = False
    _reiniciar_listagem(normalizada, gerar_embedding_busca(normalizada))


def _sincronizar_filtro(opcoes: list[str]) -> str:
    if "filtro_ofertas" not in st.session_state or st.session_state["filtro_ofertas"] not in opcoes:
        st.session_state["filtro_ofertas"] = FILTRO_TODOS
    filtro = st.pills(
        "Filtrar ofertas",
        opcoes,
        selection_mode="single",
        key="filtro_ofertas",
        format_func=texto_literal,
    )
    if not filtro:
        filtro = FILTRO_TODOS
    if st.session_state.get("ofertas_filtro_visto") != filtro:
        if "ofertas_filtro_visto" in st.session_state:
            _zerar_paginacao()
        st.session_state["ofertas_filtro_visto"] = filtro
    return filtro


def _sincronizar_filtro_risco() -> str:
    if "filtro_risco" not in st.session_state or st.session_state["filtro_risco"] not in OPCOES_FILTRO_RISCO:
        st.session_state["filtro_risco"] = FILTRO_RISCO_OCULTAR_ALTO
    filtro = st.pills(
        "Risco",
        list(OPCOES_FILTRO_RISCO),
        selection_mode="single",
        key="filtro_risco",
        format_func=texto_literal,
    )
    if not filtro:
        filtro = FILTRO_RISCO_OCULTAR_ALTO
    if st.session_state.get("ofertas_filtro_risco_visto") != filtro:
        if "ofertas_filtro_risco_visto" in st.session_state:
            _zerar_paginacao()
        st.session_state["ofertas_filtro_risco_visto"] = filtro
    return filtro


def _carregar_proxima_pagina(
    conn,
    filtro: str | None,
    ocultar_descartadas: bool = True,
    filtro_risco: str | None = None,
) -> None:
    modo = st.session_state["ofertas_modo"]
    cursor = st.session_state["ofertas_cursor"]
    if modo == "busca":
        ofertas, tem_mais = consultar_ofertas_por_similaridade(
            conn,
            st.session_state["ofertas_vetor"],
            cursor,
            filtro,
            ocultar_descartadas,
            filtro_risco,
        )
    else:
        ofertas, tem_mais = consultar_ofertas_recentes(conn, cursor, filtro, ocultar_descartadas, filtro_risco)

    _enriquecer_grupos(conn, ofertas)
    st.session_state["ofertas_resultados"].extend(ofertas)
    if ofertas:
        ultima = ofertas[-1]
        if modo == "busca":
            st.session_state["ofertas_cursor"] = (float(ultima["distancia"]), ultima["id"])
        else:
            st.session_state["ofertas_cursor"] = (ultima["data_ultima_captura"], ultima["id"])
    st.session_state["ofertas_tem_mais"] = tem_mais
    st.session_state["ofertas_inicializadas"] = True


def _legenda_provas(oferta: dict) -> None:
    provas = texto_provas(oferta.get("provas_sociais"))
    if provas:
        st.caption(provas)


def _legenda_triagem(estado: object) -> None:
    if estado == "estrelada":
        st.caption("Salva")
    elif estado == "descartada":
        st.caption("Descartada")
    elif estado == "testando":
        st.caption("Em teste")


def _mostrar_cards(ofertas: list[dict], em_busca: bool, triagem: dict[int, str]) -> dict | None:
    escolhida = None
    for inicio in range(0, len(ofertas), 3):
        colunas = st.columns(3, vertical_alignment="top")
        for deslocamento, oferta in enumerate(ofertas[inicio : inicio + 3]):
            with colunas[deslocamento]:
                with st.container(border=True, height="stretch"):
                    nicho = rotulo_nicho(oferta)
                    oferta_id = oferta.get("id")
                    if isinstance(oferta_id, int) and not isinstance(oferta_id, bool):
                        st.html(f'<span data-oferta-card="{oferta_id}" hidden></span>')
                        st.checkbox(
                            f"Selecionar a oferta {texto_literal(nicho)} #{oferta_id}",
                            key=f"selecionar-{oferta_id}",
                        )
                    st.text(nicho)
                    st.caption(texto_comercial(oferta))
                    _mostrar_margem(oferta.get("margem_estimada_pct"), oferta.get("preco_moeda"), oferta)
                    _legenda_provas(oferta)
                    checkout = checkout_detectado(oferta.get("url_destino"))
                    if checkout:
                        st.caption(f"Checkout: {checkout}")
                    contagem = texto_criativos(oferta.get("criativos"))
                    if contagem:
                        st.caption(contagem)
                    st.markdown(f"{ROTULOS_OFERTAS['score']}: {texto_nota(oferta.get('score'))}")
                    if em_busca and oferta.get("distancia") is not None:
                        percentual = similaridade_percentual(oferta["distancia"])
                        st.caption(f"{ROTULOS_OFERTAS['similaridade_pct']}: {percentual:.0f}%")
                    _legenda_triagem(triagem.get(oferta_id))
                    st.write(gancho_curto(oferta.get("gancho_3s")))
                    st.caption(formatar_data_card(oferta.get("data_ultima_captura")))
                    url = _url_http(oferta.get("url_destino"))
                    if url:
                        _link_loja(url)
                    if st.button(rotulo_acessivel_detalhes(oferta), key=f"detalhe-{oferta_id}", width="stretch"):
                        escolhida = {"tipo": "detalhe", "oferta": oferta}
                    salvar, descartar, testar = st.columns(3)
                    with salvar:
                        if st.button(ROTULO_SALVAR, key=f"salvar-{oferta_id}"):
                            escolhida = {"tipo": "triagem", "id": oferta_id, "estado": "estrelada"}
                    with descartar:
                        if st.button(ROTULO_DESCARTAR, key=f"descartar-{oferta_id}"):
                            escolhida = {"tipo": "triagem", "id": oferta_id, "estado": "descartada"}
                    with testar:
                        if st.button(ROTULO_TESTANDO, key=f"testando-{oferta_id}"):
                            escolhida = {"tipo": "triagem", "id": oferta_id, "estado": "testando"}
    return escolhida


SQL_TRIAGEM = """
SELECT oferta_id, estado
FROM triagem_oferta
WHERE oferta_id = ANY(%s)
"""

SQL_DEFINIR_TRIAGEM = """
INSERT INTO triagem_oferta (oferta_id, estado)
VALUES (%s, %s)
ON CONFLICT (oferta_id) DO UPDATE
SET estado = EXCLUDED.estado,
    atualizado_em = CURRENT_TIMESTAMP
"""

SQL_REMOVER_TRIAGEM = "DELETE FROM triagem_oferta WHERE oferta_id = %s AND estado = %s"

SQL_OPERACAO_STATUS = """
SELECT status_qualificacao, COUNT(*) AS total
FROM ofertas
GROUP BY status_qualificacao
ORDER BY status_qualificacao
"""

SQL_OPERACAO_FALHAS = "SELECT COUNT(*) AS total FROM ofertas WHERE falhas_ia > 0"

SQL_OPERACAO_TOKENS = """
SELECT COALESCE(SUM(tokens_prompt_ia), 0) AS prompt,
       COALESCE(SUM(tokens_saida_ia), 0) AS saida
FROM ofertas
WHERE data_ultima_captura >= date_trunc('month', CURRENT_TIMESTAMP)
"""

SQL_OPERACAO_P95 = """
SELECT percentile_cont(0.95) WITHIN GROUP (ORDER BY custo_tokens_ia)
           FILTER (WHERE analise_concluida_em >= CURRENT_TIMESTAMP - INTERVAL '7 days') AS p95_recente,
       percentile_cont(0.95) WITHIN GROUP (ORDER BY custo_tokens_ia)
           FILTER (
               WHERE analise_concluida_em < CURRENT_TIMESTAMP - INTERVAL '7 days'
                 AND analise_concluida_em >= CURRENT_TIMESTAMP - INTERVAL '14 days'
           ) AS p95_anterior
FROM ofertas
WHERE custo_tokens_ia IS NOT NULL
  AND analise_concluida_em >= CURRENT_TIMESTAMP - INTERVAL '14 days'
"""

SQL_OPERACAO_PRECOS = """
SELECT modelo_ia, versao_preco_ia, COUNT(*) AS total
FROM ofertas
WHERE analise_concluida_em >= CURRENT_TIMESTAMP - INTERVAL '14 days'
  AND modelo_ia IS NOT NULL
GROUP BY modelo_ia, versao_preco_ia
ORDER BY modelo_ia, versao_preco_ia
"""


def texto_p95_usd(valor: object) -> str:
    if valor is None:
        return "sem amostras"
    quantizado = Decimal(str(valor)).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
    return f"US$ {quantizado}"


def texto_comparacao_p95(recente: object, anterior: object) -> str | None:
    if recente is None or anterior is None:
        return None
    delta = (Decimal(str(recente)) - Decimal(str(anterior))).quantize(
        Decimal("0.000001"),
        rounding=ROUND_HALF_UP,
    )
    return f"Diferença do p95: {delta:+.6f} USD."


def texto_precos_janela(linhas: list[dict]) -> str | None:
    partes = []
    for linha in linhas:
        modelo = linha.get("modelo_ia")
        versao = linha.get("versao_preco_ia") or "sem versão"
        total = int(linha.get("total") or 0)
        if modelo:
            partes.append(f"{modelo} {versao} ({total})")
    if not partes:
        return None
    return "Preços usados nestes 14 dias: " + ", ".join(partes) + "."


def _triagem_por_oferta(conn, ofertas: list[dict]) -> dict[int, str]:
    ids = [oferta["id"] for oferta in ofertas if oferta.get("id") is not None]
    if not ids:
        return {}
    with conn.cursor() as cur:
        cur.execute(SQL_TRIAGEM, (ids,))
        return {linha["oferta_id"]: linha["estado"] for linha in cur.fetchall()}


def _definir_triagem(conn, oferta_id: int, estado: str) -> None:
    if estado not in ESTADOS_TRIAGEM:
        return
    try:
        with conn.cursor() as cur:
            cur.execute(SQL_REMOVER_TRIAGEM, (oferta_id, estado))
            if cur.rowcount == 0:
                cur.execute(SQL_DEFINIR_TRIAGEM, (oferta_id, estado))
                if estado == "estrelada":
                    cur.execute(SQL_INTENCAO_INTEGRACAO, {"oferta_id": oferta_id, "estado": estado})
        conn.commit()
    except Exception:
        conn.rollback()
        raise


SQL_DEFINIR_TRIAGEM_LOTE = """
WITH gravada AS (
    INSERT INTO triagem_oferta (oferta_id, estado)
    SELECT id, %(estado)s
    FROM unnest(%(ids)s::bigint[]) AS id
    ON CONFLICT (oferta_id) DO UPDATE
    SET estado = EXCLUDED.estado,
        atualizado_em = CURRENT_TIMESTAMP
    RETURNING oferta_id, estado
)
INSERT INTO integracao_evento (estado, corpo, tentativas)
SELECT 'pendente', jsonb_build_object('oferta_id', oferta_id, 'estado', estado), 0
FROM gravada
WHERE estado = 'estrelada'
"""

SQL_INTENCAO_INTEGRACAO = """
INSERT INTO integracao_evento (estado, corpo, tentativas)
VALUES (
    'pendente',
    jsonb_build_object('oferta_id', %(oferta_id)s, 'estado', %(estado)s),
    0
)
"""

SQL_SOLICITAR_EXPORTACAO_SHOPIFY = """
INSERT INTO integracao_evento (estado, corpo, tentativas)
VALUES (
    'pendente',
    jsonb_build_object('oferta_id', %(oferta_id)s, 'tipo', 'exportar_shopify'),
    0
)
"""

SQL_SOLICITAR_COGS_MANUAL = """
INSERT INTO integracao_evento (estado, corpo, tentativas)
VALUES (
    'pendente',
    jsonb_build_object(
        'oferta_id', %(oferta_id)s::bigint,
        'tipo', 'cogs_manual',
        'cogs_valor', %(cogs_valor)s::text,
        'cogs_moeda', %(cogs_moeda)s::text,
        'fornecedor_url', %(fornecedor_url)s::text,
        'limpar_fornecedor_url', %(limpar_fornecedor_url)s::boolean
    ),
    0
)
"""


def solicitar_cogs_manual(
    conn,
    oferta_id: int,
    cogs_valor: object,
    cogs_moeda: object,
    fornecedor_url: object = None,
    *,
    limpar_fornecedor_url: bool = False,
) -> None:
    """Enfileira COGS manual na tabela integracao_evento respeitando streamlit_readonly."""
    from src.fornecedor import validar_cogs_manual

    oid, valor, moeda, url_limpa = validar_cogs_manual(
        oferta_id,
        cogs_valor,
        cogs_moeda,
        fornecedor_url,
        verificar_dns=False,
    )
    try:
        with conn.cursor() as cur:
            cur.execute(
                SQL_SOLICITAR_COGS_MANUAL,
                {
                    "oferta_id": oid,
                    "cogs_valor": str(valor),
                    "cogs_moeda": moeda,
                    "fornecedor_url": url_limpa,
                    "limpar_fornecedor_url": bool(limpar_fornecedor_url),
                },
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def solicitar_exportacao_shopify(conn, oferta_id: int) -> None:
    """Enfileira a exportação 1-clique na tabela integracao_evento respeitando streamlit_readonly."""
    try:
        with conn.cursor() as cur:
            cur.execute(SQL_SOLICITAR_EXPORTACAO_SHOPIFY, {"oferta_id": int(oferta_id)})
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def _solicitar_exportacao_shopify_ui(oferta: dict) -> None:
    oferta_id = oferta.get("id")
    if isinstance(oferta_id, int) and not isinstance(oferta_id, bool):
        with abrir_conexao() as conn:
            solicitar_exportacao_shopify(conn, oferta_id)


def _ids_selecionados(ofertas: list[dict]) -> list[int]:
    ids: list[int] = []
    for oferta in ofertas:
        oferta_id = oferta.get("id")
        if not isinstance(oferta_id, int) or isinstance(oferta_id, bool):
            continue
        if st.session_state.get(f"selecionar-{oferta_id}"):
            ids.append(oferta_id)
    return ids


def _definir_triagem_lote(conn, oferta_ids: list[int], estado: str) -> None:
    ids = [item for item in oferta_ids if isinstance(item, int) and not isinstance(item, bool)]
    if not ids or estado not in ESTADOS_TRIAGEM:
        return
    with conn.transaction():
        with conn.cursor() as cur:
            cur.execute(SQL_DEFINIR_TRIAGEM_LOTE, {"ids": ids, "estado": estado})


def _aplicar_lote(conn, ofertas: list[dict]) -> bool:
    selecionadas = _ids_selecionados(ofertas)
    if not selecionadas:
        return False
    st.caption(f"{len(selecionadas)} ofertas selecionadas")
    salvar, descartar, testar = st.columns(3)
    estado = None
    with salvar:
        if st.button("Salvar seleção", key="lote-salvar"):
            estado = "estrelada"
    with descartar:
        if st.button("Descartar seleção", key="lote-descartar"):
            estado = "descartada"
    with testar:
        if st.button("Testando seleção", key="lote-testando"):
            estado = "testando"
    if estado is None:
        return False
    with _com_conexao(conn) as conexao:
        _definir_triagem_lote(conexao, selecionadas, estado)
    for oferta_id in selecionadas:
        st.session_state[f"selecionar-{oferta_id}"] = False
    return True


SQL_OPERACAO_ADERENCIA = """
SELECT
    (SELECT COUNT(*) FROM ofertas
      WHERE analise_concluida_em >= CURRENT_TIMESTAMP - INTERVAL '7 days') AS aderentes,
    (SELECT COUNT(*) FROM falha_ia_definitiva
      WHERE classe = 'estrutural'
        AND criado_em >= CURRENT_TIMESTAMP - INTERVAL '7 days') AS estruturais,
    (SELECT COUNT(*) FROM falha_ia_definitiva
      WHERE classe = 'transporte'
        AND criado_em >= CURRENT_TIMESTAMP - INTERVAL '7 days') AS transporte
"""

SQL_EXPORTACAO_ESTRELADAS = """
SELECT ofertas.id, ofertas.nicho, ofertas.sub_nicho, ofertas.gancho_3s,
       ofertas.gatilho_mental, ofertas.url_destino, ofertas.copy_texto,
       ofertas.objecoes_quebradas, ofertas.preco_oferta_estimado, ofertas.preco_moeda,
       ofertas.score, ofertas.margem_estimada_pct, ofertas.data_ultima_captura,
       ofertas.cogs_estimado, ofertas.cogs_moeda, ofertas.fornecedor_origem,
       ofertas.venda_brl, ofertas.cogs_brl
FROM ofertas
JOIN triagem_oferta ON triagem_oferta.oferta_id = ofertas.id
WHERE ofertas.oferta_canonica_id IS NULL
  AND triagem_oferta.estado = 'estrelada'
ORDER BY ofertas.id
"""


def texto_aderencia(aderentes: int, estruturais: int) -> str:
    """Aderência = aderentes / (aderentes + estruturais)."""
    base = aderentes + estruturais
    if base == 0:
        return "Aderência: sem amostra nos últimos 7 dias."
    percentual = (Decimal(aderentes) * Decimal(100) / Decimal(base)).quantize(Decimal("0.1"))
    return f"Aderência: {percentual}% ({aderentes} aderentes, {estruturais} estruturais)."


def _csv_ofertas(linhas: list[dict]) -> str:
    if not linhas:
        return ""
    buffer = io.StringIO()
    campos = list(linhas[0].keys())
    escritor = csv.DictWriter(buffer, fieldnames=campos)
    escritor.writeheader()
    for linha in linhas:
        escritor.writerow({chave: "" if valor is None else valor for chave, valor in linha.items()})
    return buffer.getvalue()


def html_exportacao(linhas: list[dict]) -> str:
    """O arquivo nasce no browser. O servidor só entrega o JSON já filtrado."""
    payload = json.dumps(linhas, ensure_ascii=False, default=str)
    tabela = _csv_ofertas(linhas)
    dados = json.dumps({"json": payload, "csv": tabela})
    return f"""
<div id="exportacao-ofertas" hidden>{html.escape(dados)}</div>
<button type="button" id="baixar-csv">Baixar CSV</button>
<button type="button" id="baixar-json">Baixar JSON</button>
<script>
(() => {{
  const cru = document.getElementById("exportacao-ofertas");
  if (!cru) return;
  const pacote = JSON.parse(cru.textContent || "{{}}");
  const baixar = (nome, tipo, conteudo) => {{
    const blob = new Blob([conteudo], {{type: tipo}});
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = nome;
    link.click();
    URL.revokeObjectURL(url);
  }};
  const csv = document.getElementById("baixar-csv");
  const jsonBtn = document.getElementById("baixar-json");
  if (csv) csv.addEventListener("click", () => baixar("ofertas-estreladas.csv", "text/csv", pacote.csv || ""));
  if (jsonBtn) jsonBtn.addEventListener("click", () => baixar("ofertas-estreladas.json", "application/json", pacote.json || "[]"));
}})();
</script>
"""


def listar_estreladas(conn) -> list[dict]:
    with conn.cursor() as cur:
        cur.execute(SQL_EXPORTACAO_ESTRELADAS)
        linhas = cur.fetchall()
    if not isinstance(linhas, list):
        return []
    return [dict(linha) for linha in linhas]


def _painel_exportacao(conn=None) -> None:
    st.subheader("Exportar estreladas")
    st.caption("O download acontece no browser. Vídeo, transcrição completa e foto ficam de fora.")
    with _com_conexao(conn) as conexao:
        estreladas = listar_estreladas(conexao)
    st.html(html_exportacao(estreladas), unsafe_allow_javascript=True)


def _painel_operacao(conn=None) -> None:
    st.header("Operação do pipeline")
    st.caption(
        "Contagens da fila, tokens de IA deste mês e o p95 do custo nos últimos 7 dias " "contra os 7 dias anteriores."
    )
    with _com_conexao(conn) as conexao:
        with conexao.cursor() as cur:
            cur.execute(SQL_OPERACAO_STATUS)
            status = cur.fetchall()
            cur.execute(SQL_OPERACAO_FALHAS)
            falhas = cur.fetchone()
            cur.execute(SQL_OPERACAO_TOKENS)
            tokens = cur.fetchone()
            cur.execute(SQL_OPERACAO_P95)
            p95 = cur.fetchone() or {}
            cur.execute(SQL_OPERACAO_PRECOS)
            precos = cur.fetchall()
            cur.execute(SQL_OPERACAO_ADERENCIA)
            aderencia = cur.fetchone() or {}
    if status:
        colunas = st.columns(len(status))
        for coluna, linha in zip(colunas, status, strict=False):
            with coluna:
                st.metric(str(linha["status_qualificacao"]), int(linha["total"]))
    else:
        st.info("Nenhuma oferta na base.")
    st.metric("Ofertas com falha de IA", int((falhas or {}).get("total") or 0))
    aderentes = int(aderencia.get("aderentes") or 0)
    estruturais = int(aderencia.get("estruturais") or 0)
    transporte = int(aderencia.get("transporte") or 0)
    st.metric("Aderentes, 7 dias", aderentes)
    st.metric("Estruturais, 7 dias", estruturais)
    st.metric("Transporte, 7 dias", transporte)
    st.caption(texto_aderencia(aderentes, estruturais))
    prompt = int((tokens or {}).get("prompt") or 0)
    saida = int((tokens or {}).get("saida") or 0)
    st.caption(f"Tokens neste mês: {prompt} de prompt e {saida} de resposta.")
    recente = p95.get("p95_recente")
    anterior = p95.get("p95_anterior")
    coluna_recente, coluna_anterior = st.columns(2)
    with coluna_recente:
        st.metric("p95 do custo de IA, 7 dias", texto_p95_usd(recente))
    with coluna_anterior:
        st.metric("p95 do custo de IA, 7 dias anteriores", texto_p95_usd(anterior))
    comparacao = texto_comparacao_p95(recente, anterior)
    if comparacao:
        st.caption(comparacao)
    precos_texto = texto_precos_janela(precos)
    if precos_texto:
        st.caption(precos_texto)


def _titulo_lista(em_busca: bool) -> None:
    if em_busca:
        st.header(f'Resultados para "{st.session_state["ofertas_frase"]}"')
        st.caption("Ordenados por similaridade semântica.")
        return
    st.header(TITULO_OFERTAS_RECENTES)
    st.caption(OFERTAS_RECENTES_LEGENDA)


SQL_FUNIL_PENDENTES = """
SELECT
    COUNT(*) FILTER (WHERE score >= %(imediato)s AND url_video_r2 IS NOT NULL) AS prontas,
    COUNT(*) FILTER (WHERE score >= 20 AND score < %(imediato)s) AS medias,
    COUNT(*) FILTER (WHERE score < 20) AS baixas,
    COUNT(*) AS total
FROM ofertas
WHERE status_qualificacao = 'pendente'
"""


def texto_funil_pendentes(faixas: dict | None, concluidas: int) -> str | None:
    """Explica por que a lista está vazia ou curta, quando a maior parte da base ainda está pendente."""
    if not faixas or not faixas.get("total"):
        return None
    total = int(faixas["total"])
    if concluidas > 0 and concluidas * 20 >= total:
        return None
    return (
        f"{total} ofertas aguardam análise: {int(faixas['prontas'])} com score para o Gemini, "
        f"{int(faixas['medias'])} intermediárias e {int(faixas['baixas'])} de score baixo. "
        "Só as ofertas analisadas aparecem aqui."
    )


def _aviso_funil(conn, concluidas: int) -> None:
    from core.pontuacao import DESPACHO_IMEDIATO

    try:
        with conn.cursor() as cur:
            cur.execute(SQL_FUNIL_PENDENTES, {"imediato": DESPACHO_IMEDIATO})
            faixas = cur.fetchone()
        texto = texto_funil_pendentes(faixas, concluidas)
    except Exception:
        return
    if texto:
        st.caption(texto)


def _painel_ofertas(conn=None) -> None:
    if "ofertas_modo" not in st.session_state:
        _reiniciar_listagem()
    with st.form("busca_semantica"):
        frase = st.text_input(
            "Buscar por nicho, promessa, gancho ou necessidade",
            value=st.session_state["ofertas_frase"],
        )
        buscar = st.form_submit_button("Buscar")
    mostrar_descartadas = st.checkbox("Mostrar descartadas", key="mostrar_descartadas")
    if st.session_state.get("descartadas_vistas") != mostrar_descartadas:
        if "descartadas_vistas" in st.session_state:
            _zerar_paginacao()
        st.session_state["descartadas_vistas"] = mostrar_descartadas

    if buscar:
        _aplicar_busca(frase)
    if st.session_state.get("busca_limitada"):
        st.warning(texto_bloqueio_cota())

    with _com_conexao(conn) as conexao:
        opcoes = _opcoes_filtro(listar_nichos_concluidos(conexao))
    filtro = _sincronizar_filtro(opcoes)
    filtro_risco = _sincronizar_filtro_risco()
    filtro_consulta = None if filtro == FILTRO_TODOS else filtro
    ocultar_descartadas = not mostrar_descartadas
    if not st.session_state["ofertas_inicializadas"]:
        with _com_conexao(conn) as conexao:
            _carregar_proxima_pagina(conexao, filtro_consulta, ocultar_descartadas, filtro_risco)

    _painel_exportacao(conn)
    ofertas = st.session_state["ofertas_resultados"]
    em_busca = st.session_state["ofertas_modo"] == "busca"
    anuncio = texto_regiao_viva(
        busca_limitada=bool(st.session_state.get("busca_limitada")),
        total=len(ofertas),
        em_busca=em_busca,
        frase=str(st.session_state.get("ofertas_frase") or ""),
        tem_mais=bool(st.session_state.get("ofertas_tem_mais")),
    )
    st.html(html_regiao_viva(anuncio))
    with _com_conexao(conn) as conexao:
        _aviso_funil(conexao, len(ofertas))
    if not ofertas:
        st.info("Nenhuma oferta concluída encontrada.")
        return

    _titulo_lista(em_busca)
    st.caption(LEGENDA_ATALHOS)
    _registrar_atalhos_triagem()
    if _aplicar_lote(conn, ofertas):
        st.rerun()
    with _com_conexao(conn) as conexao:
        triagem = _triagem_por_oferta(conexao, ofertas)
    escolhida = _mostrar_cards(ofertas, em_busca, triagem)
    if escolhida and escolhida["tipo"] == "detalhe":
        oferta = escolhida["oferta"]
        oferta["estado_triagem"] = triagem.get(oferta.get("id"))
        _dialogo_oferta(oferta)
    elif escolhida and escolhida["tipo"] == "triagem":
        with _com_conexao(conn) as conexao:
            _definir_triagem(conexao, int(escolhida["id"]), escolhida["estado"])
        st.rerun()
    if st.session_state["ofertas_tem_mais"] and st.button("Carregar mais"):
        with _com_conexao(conn) as conexao:
            _carregar_proxima_pagina(conexao, filtro_consulta, ocultar_descartadas, filtro_risco)
        st.rerun()


def main() -> None:
    st.set_page_config(page_title="Minerador Analítico", layout="wide")
    _require_dashboard_auth()
    titulo, sair = st.columns([6, 1])
    with titulo:
        st.title(TITULO_PAINEL)
    with sair:
        if st.button("Sair"):
            _encerrar_sessao()
            st.rerun()
    st.caption(LEGENDA_BUSCA)

    try:
        aba_ofertas, aba_operacao = st.tabs(["Ofertas", "Operação"])
        with aba_ofertas:
            _painel_ofertas()
        with aba_operacao:
            _painel_operacao()
    except Exception:
        logger.exception("Falha ao consultar ofertas no dashboard.")
        st.error("Não foi possível carregar as ofertas.")


if __name__ == "__main__":
    main()
