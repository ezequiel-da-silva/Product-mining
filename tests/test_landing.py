import socket
from decimal import Decimal
from unittest.mock import MagicMock

from src.comercial import aplicar_preco_lido, qualificar_pagina
from src.landing import LeituraPagina, PrecoLido, buscar_preco, extrair_preco_html, host_publico, ler_preco


def test_extrai_preco_so_com_moeda_inequivoca():
    html_brl = (
        '<script type="application/ld+json">'
        '{"@type":"Product","offers":{"price":"49.90","priceCurrency":"BRL"}}'
        "</script>"
    )
    html_usd = (
        '<script type="application/ld+json">'
        '{"@type":"Product","offers":{"price":"49.90","priceCurrency":"USD"}}'
        "</script>"
    )
    html_sem_moeda = '<script type="application/ld+json">' '{"@type":"Product","offers":{"price":"49.90"}}' "</script>"
    assert extrair_preco_html(html_brl) == PrecoLido(Decimal("49.90"), "BRL")
    assert extrair_preco_html(html_usd) == PrecoLido(Decimal("49.90"), "USD")
    assert extrair_preco_html(html_sem_moeda) is None
    assert extrair_preco_html("<p>por R$ 1.299,90 à vista</p>") == PrecoLido(Decimal("1299.90"), "BRL")
    assert extrair_preco_html("<p>R$ 49,90</p>") == PrecoLido(Decimal("49.90"), "BRL")
    assert extrair_preco_html("<p>R$ 49.90</p>") == PrecoLido(Decimal("49.90"), "BRL")
    assert extrair_preco_html("<p>R$ 1.299</p>") is None
    assert extrair_preco_html("<p>1.299</p>") is None
    assert extrair_preco_html("<p>US$ 1,299.90</p>") == PrecoLido(Decimal("1299.90"), "USD")
    assert extrair_preco_html("<p>$ 49.90</p>") == PrecoLido(Decimal("49.90"), "USD")
    assert extrair_preco_html("<p>sem preço</p>") is None
    assert extrair_preco_html("<span>doar R$ 2,00</span>") is None
    assert extrair_preco_html("<span>doar R$ 2,00</span><p>R$ 120,00</p>") == PrecoLido(Decimal("120.00"), "BRL")
    euro = '<script type="application/ld+json">{"offers":{"price":"49.90","priceCurrency":"EUR"}}</script>'
    assert extrair_preco_html(euro) is None
    assert ler_preco("1.299", "BRL") is None
    assert ler_preco("1,299.90") == PrecoLido(Decimal("1299.90"), "USD")
    assert ler_preco("1,299.90", "BRL") is None
    assert ler_preco("49.90") is None


def test_host_privado_e_metadata_sao_recusados(monkeypatch):
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *_args, **_kwargs: [(None, None, None, None, ("127.0.0.1", 0))],
    )
    assert host_publico("loja.interna") is False
    assert host_publico("169.254.169.254") is False
    assert host_publico("localhost") is False


def test_busca_nao_chama_a_rede_quando_o_host_e_privado(monkeypatch):
    import src.landing as landing

    monkeypatch.setattr(landing, "resolver_publico", lambda _host: None)
    pedido = MagicMock()
    monkeypatch.setattr(landing, "_abrir_pagina", pedido)

    assert buscar_preco("http://127.0.0.1/admin") is None
    pedido.assert_not_called()


def test_socket_abre_no_ip_validado_mesmo_se_o_dns_mudar(monkeypatch):
    import urllib3.util.connection as conexao_urllib

    consultas: list[str] = []

    def getaddrinfo(host, _port, *_args, **_kwargs):
        consultas.append(host)
        if host == "loja.example":
            ip = "1.1.1.1" if consultas.count("loja.example") == 1 else "169.254.169.254"
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0))]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (host, 0))]

    destinos: list[str] = []

    def criar(address, *_args, **_kwargs):
        destinos.append(address[0])
        raise OSError("sem rede")

    monkeypatch.setattr("src.landing._modulo_curl", lambda: None)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(conexao_urllib, "create_connection", criar)

    assert buscar_preco("https://loja.example/produto") is None
    assert destinos == ["1.1.1.1"]
    assert consultas.count("loja.example") == 1


def test_sni_permanece_o_nome_original(monkeypatch):
    import requests
    import urllib3.connection as conexao_https
    import urllib3.util.connection as conexao_urllib

    def getaddrinfo(host, _port, *_args, **_kwargs):
        if host == "loja.example":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", 0))]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (host, 0))]

    def criar(_address, *_args, **_kwargs):
        return MagicMock()

    vistos: dict[str, str] = {}

    def embrulho(**kwargs):
        vistos["sni"] = kwargs["server_hostname"]
        vistos["nome"] = kwargs["assert_hostname"]
        raise requests.ConnectionError("sem tls")

    monkeypatch.setattr("src.landing._modulo_curl", lambda: None)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(conexao_urllib, "create_connection", criar)
    monkeypatch.setattr(conexao_https, "_ssl_wrap_socket_and_match_hostname", embrulho)

    assert buscar_preco("https://loja.example/produto") is None
    assert vistos == {"sni": "loja.example", "nome": "loja.example"}


def test_redirect_repete_a_checagem_e_nao_abre_host_privado(monkeypatch):
    import src.landing as landing

    def resolver(hostname: str):
        if hostname == "loja.example":
            return ["1.1.1.1"]
        return None

    aberturas: list[tuple[str, str]] = []

    def abrir(url, hostname, ip, _tentativa=0):
        aberturas.append((url, hostname, ip))
        resposta = MagicMock()
        resposta.is_redirect = True
        resposta.headers = {"Location": "http://169.254.169.254/latest/meta-data/"}
        return resposta

    monkeypatch.setattr(landing, "resolver_publico", resolver)
    monkeypatch.setattr(landing, "_abrir_pagina", abrir)

    assert buscar_preco("https://loja.example/produto") is None
    assert aberturas == [("https://loja.example/produto", "loja.example", "1.1.1.1")]


def test_qualificar_pagina_marca_dados_ausentes_quando_nao_ha_preco(monkeypatch):
    monkeypatch.setattr("src.comercial.avaliar_destino", lambda _url: LeituraPagina("ausente"))
    cursor = MagicMock()
    cursor.rowcount = 1
    conexao = MagicMock()
    conexao.cursor.return_value.__enter__.return_value = cursor

    assert qualificar_pagina(conexao, 7, "https://loja.example/produto") is True

    _consulta, params = cursor.execute.call_args.args
    assert params == {"preco": None, "moeda": None, "ausentes": True, "origem": "ausente", "id": 7}
    assert "dados_comerciais_ausentes" in cursor.execute.call_args.args[0]
    assert "preco_pagina_consultado_em" in cursor.execute.call_args.args[0]
    assert "pendente_lp" in cursor.execute.call_args.args[0]


def test_aplicar_preco_lido_substitui_a_fala_e_consulta_unica(monkeypatch):
    monkeypatch.setattr(
        "src.comercial.avaliar_destino",
        lambda _url: LeituraPagina("json_ld", PrecoLido(Decimal("39.90"), "BRL")),
    )
    cursor = MagicMock()
    cursor.rowcount = 1
    conexao = MagicMock()
    conexao.cursor.return_value.__enter__.return_value = cursor

    assert aplicar_preco_lido(conexao, 8, "https://loja.example/produto") is True

    consulta, params = cursor.execute.call_args.args
    assert params == {"preco": Decimal("39.90"), "moeda": "BRL", "origem": "json_ld", "id": 8}
    assert "status_qualificacao = 'concluido'" in consulta
    assert "preco_pagina_consultado_em" in consulta
    conexao.commit.assert_called_once()


def test_aplicar_preco_lido_sem_pagina_nao_apaga_o_preco_da_fala(monkeypatch):
    monkeypatch.setattr("src.comercial.avaliar_destino", lambda _url: LeituraPagina("ausente"))
    cursor = MagicMock()
    cursor.rowcount = 1
    conexao = MagicMock()
    conexao.cursor.return_value.__enter__.return_value = cursor

    assert aplicar_preco_lido(conexao, 8, "https://loja.example/produto") is True

    consulta, params = cursor.execute.call_args.args
    assert params == {"id": 8, "origem": "ausente"}
    assert "preco_oferta_estimado" not in consulta
    assert "preco_pagina_consultado_em = CURRENT_TIMESTAMP" in consulta


def test_buscar_preco_recusa_http_sem_tls(monkeypatch):
    import src.landing as landing

    monkeypatch.setattr(landing, "resolver_publico", lambda _host: ["1.1.1.1"])
    abrir = MagicMock()
    monkeypatch.setattr(landing, "_abrir_pagina", abrir)

    assert buscar_preco("http://loja.example/produto") is None
    abrir.assert_not_called()


def test_buscar_preco_recusa_downgrade_https_para_http_em_redirect(monkeypatch):
    import src.landing as landing

    aberturas: list[str] = []

    def fake_abrir(url, _hostname, _ip, _tentativa=0):
        aberturas.append(url)
        resposta = MagicMock()
        resposta.is_redirect = True
        resposta.headers = {"Location": "http://loja.example/produto"}
        return resposta

    monkeypatch.setattr(landing, "resolver_publico", lambda _host: ["1.1.1.1"])
    monkeypatch.setattr(landing, "_abrir_pagina", fake_abrir)

    assert buscar_preco("https://loja.example/produto") is None
    assert aberturas == ["https://loja.example/produto"]


def test_avaliar_destino_nao_conta_404_ou_dns_morto_como_bloqueio_egress(monkeypatch):
    import src.landing as landing

    resultados: list[bool] = []
    monkeypatch.setattr("src.egress_pausa.pausa_ativa", lambda: False)
    monkeypatch.setattr("src.egress_pausa.registrar_resultado", lambda bloqueou: resultados.append(bloqueou))

    # 1) 404 não conta como bloqueio
    monkeypatch.setattr(landing, "resolver_publico", lambda _host: ["1.1.1.1"])
    resp_404 = MagicMock()
    resp_404.is_redirect = False
    resp_404.status_code = 404
    resp_404.headers = {}
    monkeypatch.setattr(landing, "_abrir_pagina", lambda *_args: resp_404)
    leitura_404 = landing.avaliar_destino("https://loja.example/nao-existe")
    assert leitura_404.origem == "ausente"
    assert resultados[-1] is False

    # 2) DNS morto não conta como bloqueio
    monkeypatch.setattr(landing, "resolver_publico", lambda _host: [])
    leitura_dns = landing.avaliar_destino("https://dominio-morto.example/produto")
    assert leitura_dns.origem == "ausente"
    assert resultados[-1] is False

    # 3) 403 e 429 contam como bloqueio real
    monkeypatch.setattr(landing, "resolver_publico", lambda _host: ["1.1.1.1"])
    for codigo in (403, 429):
        resp = MagicMock()
        resp.is_redirect = False
        resp.status_code = codigo
        resp.headers = {}
        monkeypatch.setattr(landing, "_abrir_pagina", lambda *_args, r=resp: r)
        leitura = landing.avaliar_destino("https://loja.example/bloqueada")
        assert leitura.origem == "bloqueado"
        assert resultados[-1] is True


def test_pagina_grande_com_recaptcha_e_preco_json_ld_extrai_preco_sem_bloquear(monkeypatch):
    import src.landing as landing

    resultados: list[bool] = []
    monkeypatch.setattr("src.egress_pausa.pausa_ativa", lambda: False)
    monkeypatch.setattr("src.egress_pausa.registrar_resultado", lambda bloqueou: resultados.append(bloqueou))
    monkeypatch.setattr(landing, "resolver_publico", lambda _host: ["1.1.1.1"])

    html_grande = (
        '<html><head><script type="application/ld+json">'
        '{"@type":"Product","offers":{"price":"149.90","priceCurrency":"BRL"}}'
        '</script></head><body><form class="g-recaptcha" data-hcaptcha="true"></form>'
        + ("<div>conteudo real da loja shopify</div>" * 2000)
        + "</body></html>"
    )
    assert len(html_grande.encode("utf-8")) > 60_000

    resp = MagicMock()
    resp.is_redirect = False
    resp.status_code = 200
    resp.headers = {}
    resp.iter_content.return_value = [html_grande.encode("utf-8")]
    monkeypatch.setattr(landing, "_abrir_pagina", lambda *_args: resp)

    leitura = landing.avaliar_destino("https://loja.example/products/kit-skincare")
    assert leitura.origem == "json_ld"
    assert leitura.preco is not None
    assert leitura.preco.valor == Decimal("149.90")
    assert leitura.preco.moeda == "BRL"
    assert resultados == [False]


def test_pagina_grande_com_recaptcha_sem_preco_retorna_ausente_sem_bloquear(monkeypatch):
    import src.landing as landing

    resultados: list[bool] = []
    monkeypatch.setattr("src.egress_pausa.pausa_ativa", lambda: False)
    monkeypatch.setattr("src.egress_pausa.registrar_resultado", lambda bloqueou: resultados.append(bloqueou))
    monkeypatch.setattr(landing, "resolver_publico", lambda _host: ["1.1.1.1"])

    html_colecao = (
        '<html><body><div class="g-recaptcha"></div>'
        + ("<p>catalogo de colecao sem preco unico</p>" * 2000)
        + "</body></html>"
    )
    assert len(html_colecao.encode("utf-8")) > 60_000

    resp = MagicMock()
    resp.is_redirect = False
    resp.status_code = 200
    resp.headers = {}
    resp.iter_content.return_value = [html_colecao.encode("utf-8")]
    monkeypatch.setattr(landing, "_abrir_pagina", lambda *_args: resp)

    leitura = landing.avaliar_destino("https://loja.example/collections/mais-vendidos")
    assert leitura.origem == "ausente"
    assert leitura.preco is None
    assert resultados == [False]


def test_interstitial_curto_cloudflare_ou_captcha_continua_bloqueado(monkeypatch):
    import src.landing as landing

    resultados: list[bool] = []
    monkeypatch.setattr("src.egress_pausa.pausa_ativa", lambda: False)
    monkeypatch.setattr("src.egress_pausa.registrar_resultado", lambda bloqueou: resultados.append(bloqueou))
    monkeypatch.setattr(landing, "resolver_publico", lambda _host: ["1.1.1.1"])

    for miolo in (
        "<title>Just a moment...</title><div class='cf-turnstile'></div>",
        "<div class='hcaptcha'>verificacao de seguranca</div>",
    ):
        html_curto = "<html><body>" + miolo + (" " * 1200) + "</body></html>"
        assert 800 < len(html_curto.encode("utf-8")) < 10_000
        resp = MagicMock()
        resp.is_redirect = False
        resp.status_code = 200
        resp.headers = {}
        resp.iter_content.return_value = [html_curto.encode("utf-8")]
        monkeypatch.setattr(landing, "_abrir_pagina", lambda *_args, r=resp: r)

        leitura = landing.avaliar_destino("https://loja.example/products/bloqueado")
        assert leitura.origem == "bloqueado"
        assert resultados[-1] is True
