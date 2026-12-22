from decimal import Decimal
from unittest.mock import MagicMock

from src.fornecedor import aplicar_fornecedor, resolver_imagem

DESTINO = '<meta property="og:image" content="https://cdn.example/og.jpg">'
BUSCA = """
<script type="application/json">
{"items":[
  {"productUrl":"https://detail.1688.com/offer/222.html","price":"8.50","currency":"CNY","similarity":0.93}
]}
</script>
"""
PRODUTO = """
<script type="application/ld+json">
{"@type":"Review","reviewRating":{"ratingValue":5},"reviewBody":"Tecido firme",
 "image":"https://img.example/cliente.jpg"}
</script>
<script type="application/json">
{"offers":{"url":"https://detail.1688.com/offer/222.html","price":"8.50","priceCurrency":"CNY"}}
</script>
"""


def test_imagem_publica_vence_og_de_host_privado(monkeypatch):
    import src.fornecedor as fornecedor

    def publico(host: str) -> bool:
        return host == "cdn.example"

    monkeypatch.setattr(fornecedor, "host_publico", publico)

    assert resolver_imagem("https://cdn.example/criativo.jpg", DESTINO) == "https://cdn.example/criativo.jpg"
    assert resolver_imagem("http://127.0.0.1/secreta.jpg", DESTINO) == "https://cdn.example/og.jpg"
    assert resolver_imagem(None, "<html></html>") is None


def test_aplicar_fornecedor_grava_cogs_e_depoimento(monkeypatch):
    import src.fornecedor as fornecedor

    def html(url: str):
        if url.startswith("https://loja.example"):
            return DESTINO
        if "1688.com/youyuan" in url:
            return BUSCA
        if "aliexpress.com/w/" in url:
            return "<html></html>"
        if url == "https://detail.1688.com/offer/222.html":
            return PRODUTO
        return None

    monkeypatch.setattr(fornecedor, "buscar_html", html)
    monkeypatch.setattr(fornecedor, "host_publico", lambda _host: True)
    monkeypatch.setattr(
        fornecedor,
        "arquivar_fotos",
        lambda _oferta_id, provas: [
            {chave: valor for chave, valor in prova.items() if chave != "foto_url"} for prova in provas
        ],
    )
    monkeypatch.setattr(fornecedor, "completar_brl", lambda *_args, **_kwargs: False)
    cursor = MagicMock()
    cursor.rowcount = 1
    conexao = MagicMock()
    conexao.cursor.return_value.__enter__.return_value = cursor

    assert aplicar_fornecedor(
        conexao,
        {
            "id": 7,
            "url_destino": "https://loja.example/produto",
            "url_imagem_criativo": None,
            "preco_oferta_estimado": 100,
            "preco_moeda": "BRL",
        },
    )

    _consulta, params = cursor.execute.call_args.args
    assert params["cogs"] == Decimal("8.50")
    assert params["moeda"] == "CNY"
    assert params["origem"] == "1688"
    assert params["url"] == "https://detail.1688.com/offer/222.html"
    assert params["margem"] is None
    assert params["imagem"] == "https://cdn.example/og.jpg"
    assert "Tecido firme" in params["provas"]
    assert "foto_url" not in params["provas"]
    assert "https://img.example/cliente.jpg" not in params["provas"]
    conexao.commit.assert_called_once()


def test_sem_imagem_ainda_registra_a_tentativa(monkeypatch):
    import src.fornecedor as fornecedor

    monkeypatch.setattr(fornecedor, "buscar_html", lambda _url: None)
    monkeypatch.setattr(fornecedor, "host_publico", lambda _host: True)
    cursor = MagicMock()
    cursor.rowcount = 1
    conexao = MagicMock()
    conexao.cursor.return_value.__enter__.return_value = cursor

    assert aplicar_fornecedor(
        conexao,
        {"id": 8, "url_destino": None, "url_imagem_criativo": None, "preco_moeda": "USD"},
    )

    _consulta, params = cursor.execute.call_args.args
    assert params["cogs"] is None
    assert params["moeda"] is None
    assert params["provas"] is None
    assert "fornecedor_consultado_em = CURRENT_TIMESTAMP" in _consulta


def test_aplicar_fornecedor_loga_sem_imagem_utilizavel(monkeypatch, caplog):
    import src.fornecedor as fornecedor

    monkeypatch.setattr(fornecedor, "buscar_html", lambda _url: None)
    monkeypatch.setattr(fornecedor, "host_publico", lambda _host: False)
    cursor = MagicMock()
    cursor.rowcount = 1
    conexao = MagicMock()
    conexao.cursor.return_value.__enter__.return_value = cursor

    with caplog.at_level("INFO", logger="src.fornecedor"):
        assert aplicar_fornecedor(
            conexao,
            {
                "id": 21,
                "url_destino": "https://loja.example/p?token=segredo123",
                "url_imagem_criativo": "https://127.0.0.1/img.jpg?sig=vazamento",
            },
        )

    assert any("motivo=sem_imagem_utilizavel" in msg for msg in caplog.messages)
    assert not any("segredo123" in msg or "vazamento" in msg for msg in caplog.messages)


def test_consultar_imagem_loga_motivos_objetivos_de_ausencia(monkeypatch, caplog):
    import src.fornecedor as fornecedor

    monkeypatch.setattr(fornecedor, "url_busca_imagem", lambda _origem, _img: None)
    with caplog.at_level("INFO", logger="src.fornecedor"):
        assert fornecedor.consultar_imagem("https://cdn.example/img.jpg?token=abc") == (None, [])
    assert any("motivo=sem_paginas_busca" in msg for msg in caplog.messages)
    assert not any("token=abc" in msg for msg in caplog.messages)

    caplog.clear()
    monkeypatch.setattr(fornecedor, "url_busca_imagem", lambda origem, _img: f"https://{origem}.example/busca?q=1")
    monkeypatch.setattr(fornecedor, "buscar_html", lambda _url: "")
    with caplog.at_level("INFO", logger="src.fornecedor"):
        assert fornecedor.consultar_imagem("https://cdn.example/img.jpg?token=abc") == (None, [])
    assert any("motivo=html_vazio_ou_bloqueado" in msg for msg in caplog.messages)

    caplog.clear()
    monkeypatch.setattr(fornecedor, "buscar_html", lambda _url: "<html><body>sem itens</body></html>")
    with caplog.at_level("INFO", logger="src.fornecedor"):
        assert fornecedor.consultar_imagem("https://cdn.example/img.jpg") == (None, [])
    assert any("motivo=sem_urls_produto" in msg for msg in caplog.messages)

    caplog.clear()

    def html_com_url_sem_preco(url: str):
        if "busca" in url:
            return '<a href="https://detail.1688.com/offer/999.html">item</a>'
        return "<html><body>pagina sem json de preco</body></html>"

    monkeypatch.setattr(fornecedor, "buscar_html", html_com_url_sem_preco)
    with caplog.at_level("INFO", logger="src.fornecedor"):
        assert fornecedor.consultar_imagem("https://cdn.example/img.jpg") == (None, [])
    assert any("motivo=sem_preco_nas_paginas" in msg for msg in caplog.messages)


class _CursorCogsManual:
    """Simula cursor de Postgres para validar registrar_cogs_manual em USD, CNY e BRL."""

    def __init__(
        self, *, taxas: list[dict], venda_brl: Decimal | None = Decimal("199.90"), frete: Decimal = Decimal("18.00")
    ):
        self.taxas = taxas
        self.frete = frete
        self.oferta = {
            "id": 55,
            "nicho": "casa",
            "preco_oferta_estimado": Decimal("199.90"),
            "preco_moeda": "BRL",
            "venda_brl": venda_brl,
            "cogs_estimado": None,
            "cogs_moeda": None,
            "cogs_brl": None,
            "cogs_usd": None,
            "fornecedor_url": None,
            "fornecedor_origem": None,
            "fornecedor_status": None,
            "margem_liquida_brl": None,
            "margem_estimada_pct": None,
        }
        self.sqls: list[str] = []
        self.rowcount = 0
        self._one: dict | None = None
        self._many: list[dict] = []

    def execute(self, sql: str, params: dict | None = None) -> None:
        self.sqls.append(sql)
        params = params or {}
        if "FROM paridade_cambio" in sql:
            if "DISTINCT ON" in sql:
                moedas = set(params.get("moedas") or [])
                self._many = [t for t in self.taxas if t["moeda_origem"] in moedas]
            elif "fonte = 'bacen'" in sql:
                self._many = [t for t in self.taxas if t.get("fonte") == "bacen" and t.get("hoje", True)]
            else:
                self._many = [t for t in self.taxas if t.get("fonte") == "awesomeapi" and t.get("hoje", True)]
            self.rowcount = len(self._many)
            return
        if "SET cogs_estimado =" in sql:
            self.oferta["cogs_estimado"] = params["cogs"]
            self.oferta["cogs_moeda"] = params["moeda"]
            self.oferta["cogs_brl"] = params["cogs_brl"]
            self.oferta["cogs_usd"] = params["cogs_usd"]
            self.oferta["paridade_vigencia"] = params["vigencia"]
            self.oferta["paridade_fonte"] = params["fonte"]
            self.oferta["fornecedor_origem"] = "manual"
            self.oferta["fornecedor_status"] = "ok"
            if params["atualizar_url"]:
                self.oferta["fornecedor_url"] = params["fornecedor_url"]
            self._one = {
                "id": self.oferta["id"],
                "nicho": self.oferta["nicho"],
                "preco_oferta_estimado": self.oferta["preco_oferta_estimado"],
                "preco_moeda": self.oferta["preco_moeda"],
                "venda_brl": self.oferta["venda_brl"],
            }
            self.rowcount = 1
            return
        if "FROM faixa_frete_nicho" in sql:
            self._one = {"frete_brl": self.frete}
            return
        if "FROM parametro_viabilidade" in sql:
            self._many = [
                {"nome": "ii", "valor": Decimal("0.20")},
                {"nome": "icms", "valor": Decimal("0.17")},
                {"nome": "gateway_percentual", "valor": Decimal("0.05")},
                {"nome": "gateway_fixo_brl", "valor": Decimal("1.00")},
                {"nome": "chargeback", "valor": Decimal("0.01")},
            ]
            return
        if "SET frete_estimado_brl =" in sql:
            self.oferta["margem_liquida_brl"] = params["liquida"]
            self.rowcount = 1
            return
        if "SET margem_estimada_pct =" in sql:
            self.oferta["margem_estimada_pct"] = params["margem"]
            self.rowcount = 1
            return

    def fetchone(self):
        return self._one

    def fetchall(self):
        return list(self._many)


def test_registrar_cogs_manual_usd_cny_brl_sobrescreve_e_sem_is_null_sem_cast(monkeypatch, caplog):
    import re

    import pytest
    import src.fornecedor as fornecedor

    monkeypatch.setattr(fornecedor, "host_publico", lambda host: host == "fornecedor.example")
    taxas = [
        {"moeda_origem": "USD", "taxa": Decimal("5.00"), "fonte": "bacen"},
        {"moeda_origem": "CNY", "taxa": Decimal("0.70"), "fonte": "bacen", "hoje": False},
    ]
    cur = _CursorCogsManual(taxas=taxas)

    with caplog.at_level("INFO", logger="src.fornecedor"):
        res_usd = fornecedor.registrar_cogs_manual(
            cur, 55, Decimal("10.00"), "USD", "https://fornecedor.example/item?token=segredo"
        )
    assert res_usd["cogs_usd"] == Decimal("10.00")
    assert res_usd["cogs_brl"] == Decimal("50.00")
    assert res_usd["viabilidade_recalculada"] is True
    assert cur.oferta["margem_liquida_brl"] is not None
    assert cur.oferta["fornecedor_origem"] == "manual"
    assert cur.oferta["fornecedor_url"] == "https://fornecedor.example/item?token=segredo"
    assert any("COGS manual registrado para oferta 55 (moeda=USD)." in m for m in caplog.messages)
    assert not any("segredo" in m for m in caplog.messages)

    # Sobrescrever com CNY (usa fallback de cotação mais recente) sem apagar URL existente
    res_cny = fornecedor.registrar_cogs_manual(cur, 55, Decimal("100.00"), "CNY", None)
    assert res_cny["cogs_brl"] == Decimal("70.00")
    assert res_cny["cogs_usd"] == Decimal("14.00")
    assert cur.oferta["fornecedor_url"] == "https://fornecedor.example/item?token=segredo"

    # Sobrescrever com BRL e limpar URL explicitamente
    res_brl = fornecedor.registrar_cogs_manual(cur, 55, Decimal("40.00"), "BRL", None, limpar_fornecedor_url=True)
    assert res_brl["cogs_brl"] == Decimal("40.00")
    assert res_brl["cogs_usd"] == Decimal("8.00")
    assert cur.oferta["fornecedor_url"] is None

    for sql in cur.sqls:
        assert re.search(r"%\([^)]+\)s\s+IS\s+(?:NOT\s+)?NULL", sql, re.IGNORECASE) is None

    # Validações negativas
    with pytest.raises(ValueError):
        fornecedor.registrar_cogs_manual(cur, 55, Decimal("0"), "USD")
    with pytest.raises(ValueError):
        fornecedor.registrar_cogs_manual(cur, 55, Decimal("10"), "EUR")
    with pytest.raises(ValueError):
        fornecedor.registrar_cogs_manual(cur, 55, Decimal("10"), "USD", "http://127.0.0.1/privado")

    cur_sem_taxa = _CursorCogsManual(taxas=[])
    with pytest.raises(fornecedor.TaxaCambioAusenteError):
        fornecedor.registrar_cogs_manual(cur_sem_taxa, 55, Decimal("10"), "USD")
    assert cur_sem_taxa.oferta["cogs_brl"] is None


def test_enviar_integracao_evento_processa_cogs_manual_sem_webhook_nem_shopify(monkeypatch):
    import src.operacao as operacao

    chamadas: list[tuple] = []
    enviados: list[tuple] = []

    cursor = MagicMock()
    cursor.fetchall.return_value = [
        {
            "id": 91,
            "corpo": {
                "tipo": "cogs_manual",
                "oferta_id": 55,
                "cogs_valor": "12.50",
                "cogs_moeda": "USD",
                "fornecedor_url": None,
                "limpar_fornecedor_url": False,
            },
            "tentativas": 0,
        }
    ]
    conn = MagicMock()
    conn.cursor.return_value.__enter__.return_value = cursor
    pool = MagicMock()
    pool.connection.return_value.__enter__.return_value = conn

    monkeypatch.setattr(operacao, "_pool", lambda: pool)
    monkeypatch.setattr(operacao, "ler_segredo", lambda _nome: "")
    monkeypatch.setattr(operacao, "_loja_configurada", lambda: False)
    monkeypatch.setattr(operacao, "_marcar_enviado", lambda eid, corpo=None: enviados.append((eid, corpo)))

    import src.fornecedor as fornecedor

    def fake_registrar(_cur, oid, valor, moeda, url, *, limpar_fornecedor_url=False):
        chamadas.append((oid, valor, moeda, url, limpar_fornecedor_url))
        return {"cogs_brl": Decimal("62.50"), "cogs_usd": Decimal("12.50"), "viabilidade_recalculada": True}

    monkeypatch.setattr(fornecedor, "registrar_cogs_manual", fake_registrar)

    res = operacao.enviar_integracao_evento()
    assert res == {"enviados": 1, "lidos": 1}
    assert chamadas == [(55, "12.50", "USD", None, False)]
    assert len(enviados) == 1
    assert enviados[0][0] == 91
    assert "corpo->>'tipo' = 'cogs_manual'" in cursor.execute.call_args.args[0]


def test_registrar_cogs_manual_preserva_vigencia_e_fonte_de_cny_em_fallback_misto(monkeypatch):
    from datetime import date

    import src.fornecedor as fornecedor

    taxas = [
        {"moeda_origem": "USD", "taxa": Decimal("5.66"), "fonte": "bacen", "vigencia": date(2026, 12, 22)},
        {
            "moeda_origem": "CNY",
            "taxa": Decimal("0.86"),
            "fonte": "awesomeapi",
            "vigencia": date(2026, 12, 12),
            "hoje": False,
        },
    ]
    cur = _CursorCogsManual(taxas=taxas)
    fornecedor.registrar_cogs_manual(cur, 55, Decimal("25.00"), "CNY")
    assert cur.oferta["paridade_fonte"] == "awesomeapi"
    assert cur.oferta["paridade_vigencia"] == date(2026, 12, 12)


def test_enriquecer_rest_shopify_persiste_shopify_product_id(monkeypatch):
    import src.loja as loja
    import src.operacao as operacao

    registrados: list[tuple[int, str]] = []
    lembrados: list[tuple[int, dict]] = []

    cursor = MagicMock()
    cursor.fetchone.return_value = {
        "id": 27371,
        "nicho": "Moda",
        "copy_texto": "Brinco",
        "venda_brl": Decimal("109.90"),
        "cogs_brl": Decimal("21.50"),
        "margem_liquida_brl": Decimal("42.32"),
        "shopify_product_id": None,
        "oferta_hormozi_json": None,
    }
    conn = MagicMock()
    conn.cursor.return_value.__enter__.return_value = cursor
    pool = MagicMock()
    pool.connection.return_value.__enter__.return_value = conn

    monkeypatch.setattr(operacao, "_pool", lambda: pool)
    monkeypatch.setattr(loja, "rascunho_shopify", lambda _oferta: "987654321")
    monkeypatch.setattr(operacao, "_registrar_exportacao_shopify", lambda oid, pid: registrados.append((oid, pid)))
    monkeypatch.setattr(operacao, "_lembrar_corpo", lambda eid, corpo: lembrados.append((eid, corpo)))

    enriquecido = operacao._enriquecer(10, {"oferta_id": 27371, "estado": "estrelada"}, loja=True)
    assert registrados == [(27371, "987654321")]
    assert enriquecido["shopify_product_id"] == "987654321"
    assert enriquecido["loja_produto_id"] == "987654321"
    assert len(lembrados) == 1
