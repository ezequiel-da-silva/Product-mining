import inspect
import os
import sys
from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.dashboard import (
    ALTURA_VIDEO,
    BOTAO_DETALHES,
    COLUNAS_OFERTA,
    DIMENSAO_EMBEDDING,
    ESTIMATIVA_SOURCING,
    FILTRO_NOTA,
    FILTRO_RISCO_OCULTAR_ALTO,
    FILTRO_RISCO_SO_ALTO,
    FILTRO_RISCO_TODOS,
    FILTRO_TODOS,
    GANCHO_LIMITE,
    LARGURA_VIDEO,
    LEGENDA_BUSCA,
    LEGENDA_MARGEM,
    LIMITE_EMBEDDING_POR_MINUTO,
    NICHOS_CONCLUIDOS_SQL,
    NOTA_MINIMA,
    OFERTAS_BUSCA_CURSOR_SQL,
    OFERTAS_BUSCA_SQL,
    OFERTAS_RECENTES_CURSOR_SQL,
    OFERTAS_RECENTES_LEGENDA,
    OFERTAS_RECENTES_SQL,
    PAGE_SIZE,
    PRECO_AUSENTE,
    ROTULOS_OFERTAS,
    SQL_OPERACAO_P95,
    SQL_OPERACAO_PRECOS,
    SQL_OPERACAO_TOKENS,
    TITULO_OFERTAS_RECENTES,
    TITULO_PAINEL,
    _aplicar_busca,
    _avaliar_cota_embedding,
    _carregar_proxima_pagina,
    _corpo_dialogo,
    _definir_triagem_lote,
    _descartar_credencial_na_url,
    _dialogo_oferta,
    _legenda_provas,
    _link_loja,
    _mostrar_cards,
    _mostrar_margem,
    _normalizar_frase_busca,
    _opcoes_filtro,
    _reiniciar_listagem,
    _sincronizar_filtro,
    _vetor_embedding,
    _zerar_paginacao,
    aplicar_grupo_na_oferta,
    aviso_destino_inseguro,
    checkout_detectado,
    consultar_ofertas_por_similaridade,
    consultar_ofertas_recentes,
    export_shopify_liberado,
    formatar_data_card,
    formatar_preco_br,
    gancho_curto,
    gerar_embedding_busca,
    html_regiao_viva,
    listar_alertas_risco,
    listar_nichos_concluidos,
    resumo_risco,
    rotulo_acessivel_detalhes,
    rotulo_cogs,
    rotulo_margem,
    rotulo_nicho,
    similaridade_percentual,
    texto_bloqueio_cota,
    texto_cogs,
    texto_comercial,
    texto_comparacao_p95,
    texto_criativos,
    texto_literal,
    texto_nota,
    texto_p95_usd,
    texto_preco,
    texto_precos_janela,
    texto_provas,
    texto_regiao_viva,
)


def test_ofertas_recentes_ordena_pela_captura_mais_recente():
    consulta = " ".join(OFERTAS_RECENTES_SQL.split())

    assert "data_ultima_captura" in consulta
    assert "ORDER BY data_ultima_captura DESC, id DESC" in consulta
    assert "LIMIT %s" in consulta
    assert "OFFSET" not in consulta


def test_dashboard_tem_rotulos_formato_e_titulo_sem_emoji():
    assert "🎯" not in TITULO_PAINEL
    assert OFERTAS_RECENTES_LEGENDA == ("Ofertas concluídas, da captura mais recente para a mais antiga.")
    assert "Biblioteca de Anúncios" in LEGENDA_BUSCA
    assert ROTULOS_OFERTAS["gancho_3s"] == "Gancho"
    assert ROTULOS_OFERTAS["url_destino"] == "Link da oferta"
    assert ROTULOS_OFERTAS["score"] == "Pontuação"
    assert ROTULOS_OFERTAS["nicho"] == "Nicho"
    assert ROTULOS_OFERTAS["data_ultima_captura"] == "Última captura"
    assert ROTULOS_OFERTAS["similaridade_pct"] == "Similaridade"
    assert ROTULOS_OFERTAS["preco_oferta_estimado"] == "Preço estimado"

    assert TITULO_OFERTAS_RECENTES == "Ofertas concluídas mais recentes"
    assert "#" not in TITULO_OFERTAS_RECENTES
    assert formatar_preco_br(1234.5) == "R$ 1.234,50"
    assert formatar_preco_br(None) is None
    assert texto_preco(None) == PRECO_AUSENTE
    assert PRECO_AUSENTE == "não identificado"
    assert BOTAO_DETALHES == "Ver detalhes"
    assert LARGURA_VIDEO == 420
    assert ALTURA_VIDEO == 280
    assert FILTRO_TODOS == "Todos"
    assert FILTRO_NOTA == "Nota de 75 ou mais"
    assert NOTA_MINIMA == 75
    assert _opcoes_filtro(["Fitness e Esportes", "Entretenimento e Eventos"]) == [
        "Todos",
        "Fitness e Esportes",
        "Entretenimento e Eventos",
        "Nota de 75 ou mais",
    ]
    assert _opcoes_filtro(["Pet", "Pet", ""]) == ["Todos", "Pet", "Nota de 75 ou mais"]
    assert _opcoes_filtro([]) == ["Todos", "Nota de 75 ou mais"]


def _conexao_com_linhas(linhas):
    cursor = MagicMock()
    cursor.fetchall.return_value = linhas
    conexao = MagicMock()
    conexao.cursor.return_value.__enter__.return_value = cursor
    return conexao, cursor


def test_http_avisa_dominio_externo_sem_criptografia():
    aviso = aviso_destino_inseguro("http://loja.example/produto")
    assert aviso is not None
    assert "loja.example" in aviso
    assert "sem criptografia" in aviso
    assert "domínio externo" in aviso
    assert aviso_destino_inseguro("https://loja.example/produto") is None
    assert aviso_destino_inseguro("HTTP://Loja.Example/item") is not None
    fonte = inspect.getsource(_link_loja)
    assert "aviso_destino_inseguro" in fonte
    assert "noopener noreferrer" in fonte
    assert "st.caption" in fonte


def test_cota_de_embedding_usa_janela_deslizante():
    historico = [float(indice) for indice in range(LIMITE_EMBEDDING_POR_MINUTO)]

    permitido, atual = _avaliar_cota_embedding(historico, agora=11.5)

    assert permitido is False
    assert atual == historico

    permitido, atual = _avaliar_cota_embedding(historico, agora=60.0)

    assert permitido is True
    assert atual[0] == 1.0
    assert atual[-1] == 60.0
    assert len(atual) == LIMITE_EMBEDDING_POR_MINUTO


def test_busca_bloqueada_nao_gera_embedding(monkeypatch):
    import src.dashboard as dashboard

    estado = {
        "embedding_buscas_em": [0.0] * LIMITE_EMBEDDING_POR_MINUTO,
        "ofertas_modo": "recentes",
        "ofertas_frase": "anterior",
        "ofertas_vetor": None,
    }
    monkeypatch.setattr(dashboard.st, "session_state", estado)
    embedding = MagicMock()
    monkeypatch.setattr(dashboard, "gerar_embedding_busca", embedding)

    _aplicar_busca("produto para dormir melhor", agora=10.0)

    embedding.assert_not_called()
    assert estado["busca_limitada"] is True
    assert estado["ofertas_frase"] == "anterior"
    assert estado["ofertas_modo"] == "recentes"
    assert len(estado["embedding_buscas_em"]) == LIMITE_EMBEDDING_POR_MINUTO


def test_nicho_canonico_nao_consome_cota_de_embedding(monkeypatch):
    import src.dashboard as dashboard

    historico = [0.0] * LIMITE_EMBEDDING_POR_MINUTO
    estado = {"embedding_buscas_em": list(historico)}
    monkeypatch.setattr(dashboard.st, "session_state", estado)
    embedding = MagicMock()
    monkeypatch.setattr(dashboard, "gerar_embedding_busca", embedding)

    _aplicar_busca("Pet", agora=10.0)

    embedding.assert_not_called()
    assert estado["filtro_ofertas"] == "Pet"
    assert estado["embedding_buscas_em"] == historico
    assert estado["busca_limitada"] is False
    assert estado["ofertas_modo"] == "recentes"


def test_rotulo_de_outros_inclui_sub_nicho():
    assert rotulo_nicho({"nicho": "Outros", "sub_nicho": "Cachorro"}) == "Outros: Cachorro"
    assert rotulo_nicho({"nicho": "Pet", "sub_nicho": "Gatos"}) == "Pet"
    assert rotulo_nicho({}) == "—"


def test_busca_por_nicho_canonico_nao_chama_embedding(monkeypatch):
    import src.dashboard as dashboard

    estado: dict = {}
    monkeypatch.setattr(dashboard.st, "session_state", estado)
    embedding = MagicMock()
    monkeypatch.setattr(dashboard, "gerar_embedding_busca", embedding)

    _aplicar_busca("  Saúde e Beleza ")

    embedding.assert_not_called()
    assert estado["filtro_ofertas"] == "Saúde e Beleza"
    assert estado["ofertas_modo"] == "recentes"
    assert estado["ofertas_vetor"] is None
    assert estado["ofertas_frase"] == ""


def test_busca_por_sinonimo_continua_vetorial(monkeypatch):
    import src.dashboard as dashboard

    estado: dict = {}
    monkeypatch.setattr(dashboard.st, "session_state", estado)
    embedding = MagicMock(return_value=[0.2] * DIMENSAO_EMBEDDING)
    monkeypatch.setattr(dashboard, "gerar_embedding_busca", embedding)

    _aplicar_busca("Pet Shop")

    embedding.assert_called_once_with("pet shop")
    assert estado["ofertas_modo"] == "busca"
    assert "filtro_ofertas" not in estado


def test_normalizar_frase_busca_ignora_espaco_e_maiuscula():
    assert _normalizar_frase_busca(" Emagrecimento ") == "emagrecimento"


def test_embedding_de_busca_usa_retrieval_query_e_768_dimensoes(monkeypatch):
    import src.dashboard as dashboard

    resposta = MagicMock()
    resposta.embeddings = [MagicMock(values=[0.1] * DIMENSAO_EMBEDDING)]
    cliente = MagicMock()
    cliente.models.embed_content.return_value = resposta
    monkeypatch.setattr(dashboard, "init_embedding_client", lambda: cliente)

    vetor = gerar_embedding_busca("produto para dormir melhor")

    assert len(vetor) == DIMENSAO_EMBEDDING
    chamada = cliente.models.embed_content.call_args.kwargs
    assert chamada["model"] == "gemini-embedding-2"
    assert chamada["contents"] == "produto para dormir melhor"
    assert chamada["config"].task_type == "RETRIEVAL_QUERY"
    assert chamada["config"].output_dimensionality == DIMENSAO_EMBEDDING


def test_embedding_de_busca_rejeita_dimensao_errada():
    resposta = MagicMock()
    resposta.embeddings = [MagicMock(values=[0.1, 0.2])]

    with pytest.raises(ValueError, match="768"):
        _vetor_embedding(resposta)


def test_paginacao_recente_usa_cursor_sem_offset():
    instante = datetime(2026, 10, 21, tzinfo=timezone.utc)
    linhas = [{"id": item, "data_ultima_captura": instante} for item in range(PAGE_SIZE + 1)]
    conexao, cursor_db = _conexao_com_linhas(linhas)

    pagina, tem_mais = consultar_ofertas_recentes(conexao, (instante, 50))

    assert len(pagina) == PAGE_SIZE
    assert tem_mais is True
    consulta, parametros = cursor_db.execute.call_args.args
    assert "(data_ultima_captura, id) < (%s, %s)" in consulta
    assert "triagem.estado = 'descartada'" in consulta
    assert "ofertas.oferta_canonica_id IS NULL" in consulta
    assert "nivel_risco IS DISTINCT FROM 'alto'" in consulta
    assert "OFFSET" not in consulta
    assert parametros == (instante, 50, PAGE_SIZE + 1)


def test_busca_vetorial_e_cursor_sao_parametrizados():
    vetor = [0.1] * DIMENSAO_EMBEDDING
    linhas = [{"id": item, "distancia": item / 100} for item in range(PAGE_SIZE + 1)]
    conexao, cursor_db = _conexao_com_linhas(linhas)

    pagina, tem_mais = consultar_ofertas_por_similaridade(conexao, vetor, (0.25, 50))

    assert len(pagina) == PAGE_SIZE
    assert tem_mais is True
    consulta, parametros = cursor_db.execute.call_args.args
    assert "triagem.estado = 'descartada'" in consulta
    assert "ofertas.oferta_canonica_id IS NULL" in consulta
    assert "nivel_risco IS DISTINCT FROM 'alto'" in consulta
    assert consulta.count("%s::vector") == 3
    assert "JOIN oferta_vetor AS vetor" in consulta
    assert "vetor.embedding <=>" in consulta
    assert "embedding_analise <=>" not in consulta
    assert "OFFSET" not in consulta
    assert parametros[2:] == (0.25, 50, parametros[0], PAGE_SIZE + 1)
    assert parametros[0].startswith("[")
    assert parametros[0] == parametros[1] == parametros[4]
    assert "%s::vector" in OFERTAS_BUSCA_SQL


def test_consultas_trazem_gancho_link_e_detalhe():
    for consulta in (
        OFERTAS_RECENTES_SQL,
        OFERTAS_RECENTES_CURSOR_SQL,
        OFERTAS_BUSCA_SQL,
        OFERTAS_BUSCA_CURSOR_SQL,
    ):
        for coluna in (
            "gancho_3s",
            "gatilho_mental",
            "tipo_angulo",
            "url_destino",
            "copy_texto",
            "transcricao_video",
            "url_video_r2",
            "objecoes_quebradas",
            "angulos_alternativos",
            "preco_moeda",
            "cogs_estimado",
            "cogs_moeda",
            "provas_sociais",
            "termos_busca",
            "trends_selo",
            "trends_serie",
            "trends_status",
            "nivel_risco",
            "alertas_risco",
        ):
            assert coluna in consulta
            assert coluna in COLUNAS_OFERTA


def test_credencial_nao_permanece_na_url(monkeypatch):
    import src.dashboard as dashboard

    parametros = {"sessao": "1700000000.assinatura"}
    monkeypatch.setattr(dashboard.st, "query_params", parametros)

    _descartar_credencial_na_url()

    assert "sessao" not in parametros


def test_nota_margem_e_checkout_sao_explicitos():
    assert texto_nota(80) == "80/100"
    assert texto_nota(None) == "—"
    assert rotulo_margem(70, "BRL") == "Margem alta: 70%"
    assert rotulo_margem(45, "BRL") == "Margem média: 45%"
    assert rotulo_margem(10, "BRL") == "Margem baixa: 10%"
    assert rotulo_margem(None, "BRL") == "Margem não identificada"
    assert rotulo_margem(70, "USD") == "Margem não comparável"
    assert rotulo_margem(70) == "Margem não comparável"
    assert rotulo_margem(70, "USD", "USD") == "Margem alta: 70%"
    assert "paridade bacen" in rotulo_margem(
        10,
        "BRL",
        "CNY",
        {
            "preco_moeda": "BRL",
            "cogs_moeda": "CNY",
            "venda_brl": 100,
            "cogs_brl": 40,
            "paridade_fonte": "bacen",
            "paridade_vigencia": "2026-11-05",
        },
    )
    assert ESTIMATIVA_SOURCING == "Estimativa Sourcing (China)"
    assert "conciliação fiscal" in LEGENDA_MARGEM
    assert rotulo_acessivel_detalhes({"nicho": "Pet", "id": 7}) == "Ver detalhes da oferta Pet #7"
    assert texto_literal("Pet [loja](https://evil.example)") == "Pet \\[loja\\](https:\u2060//evil.example)"
    assert "texto_literal(nicho)" in inspect.getsource(rotulo_acessivel_detalhes)
    assert rotulo_acessivel_detalhes({"id": 3}) == "Ver detalhes da oferta sem nicho #3"
    assert checkout_detectado("https://loja.myshopify.com/products/x") == "Shopify"
    assert checkout_detectado("https://brans.catalog.yampi.io/produto/p") == "Yampi"
    assert checkout_detectado("https://checkout2.bilheteriadigital.com/evento") == "Bilheteria Digital"
    assert checkout_detectado("https://exemplo.com") is None
    assert texto_comercial({"dados_comerciais_ausentes": True}) == "Dados comerciais ausentes"
    assert texto_comercial({"preco_oferta_estimado": 10, "preco_moeda": "BRL"}) == "R$ 10,00"
    assert texto_comercial({"preco_oferta_estimado": 1299.9, "preco_moeda": "USD"}) == "US$ 1,299.90"
    assert texto_comercial({"preco_oferta_estimado": 49.90}) == "Moeda não identificada"


def test_similaridade_e_reset_da_paginacao(monkeypatch):
    import src.dashboard as dashboard

    assert similaridade_percentual(0.2) == pytest.approx(80.0)
    assert formatar_data_card(datetime(2026, 10, 27, 12, 45, tzinfo=timezone.utc)) == "27/10/2026 12:45"
    assert formatar_data_card(None) == "—"

    estado = {
        "ofertas_resultados": [{"id": 99}],
        "ofertas_frase": "sono",
        "ofertas_vetor": [0.1],
        "filtro_ofertas": FILTRO_NOTA,
    }
    monkeypatch.setattr(dashboard.st, "session_state", estado)
    _zerar_paginacao()

    assert estado["ofertas_resultados"] == []
    assert estado["ofertas_cursor"] is None
    assert estado["ofertas_inicializadas"] is False
    assert estado["ofertas_frase"] == "sono"
    assert estado["filtro_ofertas"] == FILTRO_NOTA

    _reiniciar_listagem("sono", [0.1] * DIMENSAO_EMBEDDING)

    assert estado["ofertas_modo"] == "busca"
    assert estado["ofertas_resultados"] == []
    assert estado["ofertas_cursor"] is None
    assert estado["ofertas_inicializadas"] is False
    assert estado["filtro_ofertas"] == FILTRO_NOTA


def test_filtro_de_nota_parametriza_o_score():
    conexao, cursor_db = _conexao_com_linhas([])

    consultar_ofertas_recentes(conexao, filtro=FILTRO_NOTA, filtro_risco=FILTRO_RISCO_TODOS)

    consulta, parametros = cursor_db.execute.call_args.args
    assert "score >= %s" in consulta
    assert "ORDER BY data_ultima_captura DESC, id DESC" in consulta
    assert "OFFSET" not in consulta
    assert parametros == (NOTA_MINIMA, PAGE_SIZE + 1)
    assert FILTRO_NOTA not in consulta


def test_filtro_de_nicho_nao_interpola_o_valor():
    nicho = "Fitness' OR 1=1 --"
    instante = datetime(2026, 10, 27, tzinfo=timezone.utc)
    conexao, cursor_db = _conexao_com_linhas([])

    consultar_ofertas_recentes(conexao, (instante, 9), filtro=nicho, filtro_risco=FILTRO_RISCO_TODOS)

    consulta, parametros = cursor_db.execute.call_args.args
    assert "nicho = %s" in consulta
    assert nicho not in consulta
    assert parametros == (instante, 9, nicho, PAGE_SIZE + 1)


def test_busca_com_filtro_de_nota_preserva_o_cursor_vetorial():
    vetor = [0.1] * DIMENSAO_EMBEDDING
    conexao, cursor_db = _conexao_com_linhas([])

    consultar_ofertas_por_similaridade(conexao, vetor, (0.25, 50), filtro=FILTRO_NOTA, filtro_risco=FILTRO_RISCO_TODOS)

    consulta, parametros = cursor_db.execute.call_args.args
    assert "score >= %s" in consulta
    assert consulta.count("%s::vector") == 3
    assert parametros[4] == NOTA_MINIMA
    assert parametros[0] == parametros[1] == parametros[5]
    assert parametros[2:] == (0.25, 50, NOTA_MINIMA, parametros[0], PAGE_SIZE + 1)


def test_filtro_risco_default_oculta_alto_e_so_alto_filtra():
    conexao, cursor_db = _conexao_com_linhas([])
    consultar_ofertas_recentes(conexao, filtro_risco=FILTRO_RISCO_OCULTAR_ALTO)
    consulta = cursor_db.execute.call_args.args[0]
    assert "nivel_risco IS DISTINCT FROM 'alto'" in consulta
    consultar_ofertas_recentes(conexao, filtro_risco=FILTRO_RISCO_SO_ALTO)
    consulta_alto = cursor_db.execute.call_args.args[0]
    assert "nivel_risco = 'alto'" in consulta_alto
    consultar_ofertas_recentes(conexao, filtro_risco=FILTRO_RISCO_TODOS)
    consulta_todos = cursor_db.execute.call_args.args[0]
    assert "nivel_risco IS DISTINCT FROM 'alto'" not in consulta_todos
    assert "nivel_risco = 'alto'" not in consulta_todos


def test_export_shopify_exige_ciente_quando_risco_alto():
    base = {
        "url_canonica_verificada": True,
        "score_auditoria_ia": 9.0,
        "shopify_product_id": None,
        "nivel_risco": "alto",
        "alertas_risco": [{"tipo": "regulatorio", "trecho_ou_motivo": "Exige Inmetro"}],
    }
    assert export_shopify_liberado(base, ciente_risco_alto=False) is False
    assert export_shopify_liberado(base, ciente_risco_alto=True) is True
    medio = {**base, "nivel_risco": "medio"}
    assert export_shopify_liberado(medio, ciente_risco_alto=False) is True
    assert resumo_risco({}) == "Risco ainda sem avaliação"
    assert resumo_risco(base) == "Risco alto"
    assert listar_alertas_risco(base) == ["regulatorio: Exige Inmetro"]


def test_gancho_curto_trunca_texto_longo():
    assert gancho_curto("  medalha  ") == "medalha"
    assert gancho_curto(None) == "—"
    assert gancho_curto("   ") == "—"
    longo = "a" * (GANCHO_LIMITE + 40)
    curto = gancho_curto(longo)
    assert len(curto) <= GANCHO_LIMITE
    assert curto.endswith("…")
    assert curto[:-1] == "a" * (GANCHO_LIMITE - 1)


def test_nichos_concluidos_sao_distintos_e_sem_interpolacao():
    conexao, cursor_db = _conexao_com_linhas([{"nicho": "Fitness e Esportes"}, {"nicho": ""}])

    assert listar_nichos_concluidos(conexao) == ["Fitness e Esportes"]
    cursor_db.execute.assert_called_once_with(NICHOS_CONCLUIDOS_SQL)
    assert "SELECT DISTINCT nicho" in NICHOS_CONCLUIDOS_SQL
    assert "status_qualificacao = 'concluido'" in NICHOS_CONCLUIDOS_SQL
    assert "oferta_canonica_id IS NULL" in NICHOS_CONCLUIDOS_SQL


def test_cards_e_modal_substituem_a_tabela():
    import src.dashboard as dashboard

    fonte_main = inspect.getsource(dashboard.main)
    fonte_lista = inspect.getsource(dashboard._painel_ofertas)
    fonte_cards = inspect.getsource(_mostrar_cards)
    fonte_dialogo = inspect.getsource(_corpo_dialogo)
    fonte_abertura = inspect.getsource(_dialogo_oferta)
    fonte_filtro = inspect.getsource(_sincronizar_filtro)

    assert "st.dataframe" not in fonte_main
    assert "st.dataframe" not in fonte_lista
    assert "st.pills" in fonte_filtro
    assert "format_func=texto_literal" in fonte_filtro
    assert "_sincronizar_filtro" in fonte_lista
    assert "_dialogo_oferta" in fonte_lista
    assert "st.columns(3" in fonte_cards
    assert "border=True" in fonte_cards
    assert 'height="stretch"' in fonte_cards
    assert "rotulo_acessivel_detalhes" in fonte_cards
    assert "ESTIMATIVA_SOURCING" in inspect.getsource(dashboard._mostrar_margem)
    assert 'st.expander("Transcrição do Criativo")' in fonte_dialogo
    assert "_mostrar_margem" in fonte_dialogo
    assert "_mostrar_margem" in fonte_cards
    assert "Assistir vídeo" not in fonte_dialogo
    assert "st.video" not in fonte_dialogo
    assert "html_player" in fonte_dialogo
    player = inspect.getsource(dashboard.html_player)
    assert "ALTURA_VIDEO" in player
    assert "LARGURA_VIDEO" in player
    assert "object-fit: contain" in player
    assert "<video controls" in player
    assert "1,5×" in player
    assert "currentTime += 1/30" in player
    assert 'height="stretch"' in fonte_dialogo
    assert 'width="stretch"' not in fonte_dialogo
    assert "st.columns(3" in fonte_dialogo
    assert "st.columns(2" in fonte_dialogo
    assert "_link_loja" in fonte_dialogo
    assert "noopener noreferrer" in inspect.getsource(dashboard._link_loja)
    assert "texto_comercial" in fonte_dialogo
    assert "st.text(nicho)" in fonte_cards
    assert "st.text(rotulo_nicho(oferta))" in fonte_dialogo
    assert "st.text(linha)" in inspect.getsource(dashboard._escrever_angulos)
    assert 'st.markdown(f"**{nicho}**")' not in fonte_cards
    assert "url_leitura" in fonte_dialogo
    assert "rotulo_acessivel_detalhes(oferta)" in fonte_abertura
    assert 'st.dialog(titulo, width="large")' in fonte_abertura
    assert '@st.dialog("Oferta"' not in fonte_abertura
    assert 'aria-live="polite"' in inspect.getsource(html_regiao_viva)
    assert "data-oferta-card" in fonte_cards
    assert "Selecionar a oferta" in fonte_cards
    assert "_aplicar_lote" in fonte_lista
    assert "_definir_triagem_lote" in inspect.getsource(dashboard._aplicar_lote)
    assert "LEGENDA_ATALHOS" in fonte_lista
    assert 'oferta["estado_triagem"]' in fonte_lista
    assert 'estado_triagem") == "testando"' in fonte_dialogo
    assert "O ângulo desta oferta ainda está sendo gerado." in fonte_dialogo
    assert "Também neste produto" in fonte_dialogo
    assert "texto_criativos" in fonte_cards


def test_grupo_mostra_preco_brl_da_irma_e_conta_criativos():
    oferta = {
        "id": 1,
        "preco_oferta_estimado": None,
        "preco_moeda": None,
        "dados_comerciais_ausentes": True,
    }
    aplicar_grupo_na_oferta(
        oferta,
        [
            {"id": 1, "url_destino": "https://loja.example/a", "preco_moeda": None},
            {
                "id": 9,
                "url_destino": "https://loja.example/b",
                "preco_oferta_estimado": 39.9,
                "preco_moeda": "BRL",
            },
        ],
    )

    assert oferta["criativos"] == 2
    assert texto_criativos(2) == "2 criativos"
    assert texto_criativos(1) is None
    assert oferta["preco_moeda"] == "BRL"
    assert oferta["preco_oferta_estimado"] == 39.9
    assert oferta["dados_comerciais_ausentes"] is False
    assert oferta["destinos_irmas"] == ["https://loja.example/b"]
    assert texto_comercial(oferta) == "R$ 39,90"
    assert rotulo_margem(70, oferta["preco_moeda"]) == "Margem alta: 70%"


def test_cogs_e_depoimento_aparecem_no_cartao():
    oferta = {
        "cogs_estimado": "8.50",
        "cogs_moeda": "CNY",
        "fornecedor_origem": "1688",
        "preco_moeda": "BRL",
        "provas_sociais": [{"estrelas": 5, "texto": "Chegou inteiro"}, {"estrelas": 4, "texto": "ruim"}],
    }

    assert texto_cogs(oferta) == "CN¥ 8.50"
    assert rotulo_cogs(oferta) == "COGS 1688"
    assert texto_provas(oferta["provas_sociais"]) == "1 depoimento 5 estrelas"
    assert "_legenda_provas" in inspect.getsource(_mostrar_cards)
    assert "texto_provas" in inspect.getsource(_legenda_provas)
    assert "_escrever_fornecedor" in inspect.getsource(_corpo_dialogo)
    assert "ESTIMATIVA_SOURCING" in inspect.getsource(_mostrar_margem)
    irma = {
        "id": 9,
        "cogs_estimado": None,
        "provas_sociais": None,
        "preco_moeda": "BRL",
        "preco_oferta_estimado": 10,
    }
    aplicar_grupo_na_oferta(
        irma,
        [
            {"id": 9, "url_destino": "https://loja.example/b"},
            {
                "id": 1,
                "url_destino": "https://loja.example/a",
                "cogs_estimado": 8.5,
                "cogs_moeda": "CNY",
                "fornecedor_origem": "1688",
                "provas_sociais": [{"estrelas": 5, "texto": "ok"}],
            },
        ],
    )
    assert irma["cogs_moeda"] == "CNY"
    assert irma["provas_sociais"][0]["texto"] == "ok"
    assert irma["preco_moeda"] == "BRL"


def test_regiao_viva_anuncia_contagem_e_bloqueio_da_cota():
    bloqueio = texto_bloqueio_cota()
    assert "12" in bloqueio
    assert texto_regiao_viva(busca_limitada=True, total=4, em_busca=True, frase="sono", tem_mais=False) == bloqueio
    assert texto_regiao_viva(busca_limitada=False, total=0, em_busca=False, frase="", tem_mais=False) == (
        "Nenhuma oferta concluída encontrada."
    )
    assert (
        texto_regiao_viva(busca_limitada=False, total=3, em_busca=False, frase="", tem_mais=True)
        == "3 ofertas concluídas. Há mais ofertas."
    )
    assert texto_regiao_viva(busca_limitada=False, total=2, em_busca=True, frase="sono", tem_mais=False) == (
        '2 ofertas para "sono".'
    )
    html_anuncio = html_regiao_viva('2 ofertas para "a<b>"')
    assert 'aria-live="polite"' in html_anuncio
    assert 'role="status"' in html_anuncio
    assert "a&lt;b&gt;" in html_anuncio
    assert "<b>" not in html_anuncio


def test_lote_grava_o_mesmo_estado_numa_transacao():
    cursor = MagicMock()
    conexao = MagicMock()
    conexao.cursor.return_value.__enter__.return_value = cursor

    _definir_triagem_lote(conexao, [3, 8, True], "estrelada")

    conexao.transaction.assert_called_once()
    assert cursor.execute.call_count == 1
    consulta, params = cursor.execute.call_args.args
    assert "unnest" in consulta
    assert "ON CONFLICT (oferta_id)" in consulta
    assert params == {"ids": [3, 8], "estado": "estrelada"}
    conexao.commit.assert_not_called()

    cursor.reset_mock()
    _definir_triagem_lote(conexao, [], "estrelada")
    _definir_triagem_lote(conexao, [1], "arquivada")
    cursor.execute.assert_not_called()


def test_atalho_do_card_focado_usa_s_d_e_t():
    import src.dashboard as dashboard

    html_atalho = dashboard._html_atalhos_triagem()
    assert 's: "Salvar"' in html_atalho
    assert 'd: "Descartar"' in html_atalho
    assert 't: "Testando"' in html_atalho
    assert 'querySelectorAll("[data-oferta-card]")' in html_atalho
    assert "stVerticalBlockBorderWrapper" not in html_atalho
    assert "pointerdown" in html_atalho
    assert "window.__atalhosTriagem" in html_atalho
    assert "textarea" in html_atalho
    assert "[data-testid='stDialog']" in html_atalho
    assert "prenderFoco" in html_atalho
    assert "return;" in html_atalho.split("if (dialogo)")[1][:180]
    assert "unsafe_allow_javascript=True" in inspect.getsource(dashboard._registrar_atalhos_triagem)


def test_mesma_frase_reusa_o_vetor_sem_gastar_cota(monkeypatch):
    import src.dashboard as dashboard

    vetor = [0.3] * DIMENSAO_EMBEDDING
    historico = [0.0] * LIMITE_EMBEDDING_POR_MINUTO
    estado = {
        "ofertas_frase": "pet shop",
        "ofertas_vetor": list(vetor),
        "embedding_buscas_em": list(historico),
        "ofertas_modo": "busca",
    }
    monkeypatch.setattr(dashboard.st, "session_state", estado)
    embedding = MagicMock()
    monkeypatch.setattr(dashboard, "gerar_embedding_busca", embedding)

    _aplicar_busca("  Pet Shop ", agora=10.0)

    embedding.assert_not_called()
    assert estado["embedding_buscas_em"] == historico
    assert estado["busca_limitada"] is False
    assert estado["ofertas_vetor"] == vetor
    assert estado["ofertas_modo"] == "busca"
    assert estado["ofertas_inicializadas"] is False


def test_cursor_da_busca_reusa_o_vetor_sem_novo_embedding(monkeypatch):
    import src.dashboard as dashboard

    vetor = [0.2] * DIMENSAO_EMBEDDING
    estado = {
        "ofertas_modo": "busca",
        "ofertas_frase": "pet shop",
        "ofertas_vetor": vetor,
        "ofertas_cursor": None,
        "ofertas_resultados": [],
        "ofertas_tem_mais": True,
        "ofertas_inicializadas": False,
    }
    monkeypatch.setattr(dashboard.st, "session_state", estado)
    embedding = MagicMock()
    monkeypatch.setattr(dashboard, "gerar_embedding_busca", embedding)
    linhas = [{"id": 1, "distancia": 0.1, "data_ultima_captura": None}]
    conexao, cursor_db = _conexao_com_linhas(linhas)

    _carregar_proxima_pagina(conexao, None)

    embedding.assert_not_called()
    consulta, parametros = cursor_db.execute.call_args_list[0].args
    assert "JOIN oferta_vetor AS vetor" in consulta
    assert "oferta_canonica_id" in cursor_db.execute.call_args_list[1].args[0]
    assert parametros[0] == _vetor_para_pg_teste(vetor)
    assert estado["ofertas_cursor"] == (0.1, 1)


def _vetor_para_pg_teste(vetor):
    return "[" + ",".join(format(valor, ".17g") for valor in vetor) + "]"


def test_operacao_compara_p95_de_sete_dias_e_mantem_o_mes():
    assert "percentile_cont(0.95)" in SQL_OPERACAO_P95
    assert "INTERVAL '7 days'" in SQL_OPERACAO_P95
    assert "INTERVAL '14 days'" in SQL_OPERACAO_P95
    assert "analise_concluida_em" in SQL_OPERACAO_P95
    assert "date_trunc('month', CURRENT_TIMESTAMP)" in SQL_OPERACAO_TOKENS
    assert "modelo_ia" in SQL_OPERACAO_PRECOS
    assert texto_p95_usd(None) == "sem amostras"
    assert texto_p95_usd("0.00185") == "US$ 0.001850"
    assert texto_comparacao_p95("0.002000", "0.001000") == "Diferença do p95: +0.001000 USD."
    assert texto_comparacao_p95(None, "0.1") is None
    assert (
        texto_precos_janela([{"modelo_ia": "gemini-3.8-flash", "versao_preco_ia": "2026-10", "total": 2}])
        == "Preços usados nestes 14 dias: gemini-3.8-flash 2026-10 (2)."
    )


def test_texto_funil_pendentes_explica_lista_vazia_e_some_quando_ha_concluidas():
    from src.dashboard import texto_funil_pendentes

    faixas = {"prontas": 12, "medias": 40, "baixas": 900, "total": 952}
    texto = texto_funil_pendentes(faixas, 1)
    assert "952 ofertas aguardam análise" in texto
    assert "12 com score para o Gemini" in texto
    assert texto_funil_pendentes(faixas, 500) is None
    assert texto_funil_pendentes({"prontas": 0, "medias": 0, "baixas": 0, "total": 0}, 0) is None
    assert texto_funil_pendentes(None, 0) is None


def test_dashboard_usa_conexoes_curtas_sem_autocommit_nem_cache_global(monkeypatch):
    import src.dashboard as dashboard

    assert not hasattr(dashboard, "init_connection")

    criadas: list[MagicMock] = []
    chamadas_kwargs: list[dict] = []

    def fake_connect(_url, **kwargs):
        chamadas_kwargs.append(kwargs)
        conn = MagicMock()
        conn.closed = False
        criadas.append(conn)
        return conn

    monkeypatch.setenv("POSTGRES_URL", "postgresql://readonly:pass@postgres:5432/mineracao_fb")
    monkeypatch.setattr(dashboard.psycopg, "connect", fake_connect)

    with dashboard.abrir_conexao() as c1:
        pass
    with dashboard.abrir_conexao() as c2:
        pass

    assert c1 is not c2
    assert len(criadas) == 2
    assert all(kw["autocommit"] is False for kw in chamadas_kwargs)
    assert all(kw["prepare_threshold"] is None for kw in chamadas_kwargs)
    c1.close.assert_called_once()
    c2.close.assert_called_once()

    with pytest.raises(RuntimeError, match="falha"):
        with dashboard.abrir_conexao() as c3:
            raise RuntimeError("falha")

    c3.rollback.assert_called()
    c3.close.assert_called_once()


def test_definir_triagem_executa_delete_e_insert_em_transacao_unica():
    import src.dashboard as dashboard

    cursor = MagicMock()
    cursor.rowcount = 0
    conn = MagicMock()
    conn.cursor.return_value.__enter__.return_value = cursor

    dashboard._definir_triagem(conn, 42, "estrelada")

    assert cursor.execute.call_count == 3
    assert "DELETE FROM triagem_oferta" in cursor.execute.call_args_list[0].args[0]
    assert "INSERT INTO triagem_oferta" in cursor.execute.call_args_list[1].args[0]
    assert "INSERT INTO integracao_evento" in cursor.execute.call_args_list[2].args[0]
    conn.commit.assert_called_once()
    conn.rollback.assert_not_called()

    # Se o INSERT falhar após o DELETE, faz rollback e nunca faz commit
    cursor_erro = MagicMock()
    cursor_erro.rowcount = 0
    cursor_erro.execute.side_effect = [None, RuntimeError("falha no insert")]
    conn_erro = MagicMock()
    conn_erro.cursor.return_value.__enter__.return_value = cursor_erro

    with pytest.raises(RuntimeError, match="falha no insert"):
        dashboard._definir_triagem(conn_erro, 42, "estrelada")

    conn_erro.commit.assert_not_called()
    conn_erro.rollback.assert_called_once()


def test_solicitar_exportacao_shopify_faz_commit_e_rollback_em_erro():
    import src.dashboard as dashboard

    cursor = MagicMock()
    conn = MagicMock()
    conn.cursor.return_value.__enter__.return_value = cursor

    dashboard.solicitar_exportacao_shopify(conn, 77)
    conn.commit.assert_called_once()
    conn.rollback.assert_not_called()

    cursor_erro = MagicMock()
    cursor_erro.execute.side_effect = RuntimeError("erro banco")
    conn_erro = MagicMock()
    conn_erro.cursor.return_value.__enter__.return_value = cursor_erro

    with pytest.raises(RuntimeError, match="erro banco"):
        dashboard.solicitar_exportacao_shopify(conn_erro, 77)
    conn_erro.commit.assert_not_called()
    conn_erro.rollback.assert_called_once()


def test_rotulo_vezes_visto_tolera_ausente_e_formata_maior_que_um():
    from src.dashboard import rotulo_vezes_visto

    assert rotulo_vezes_visto(None) is None
    assert rotulo_vezes_visto({}) is None
    assert rotulo_vezes_visto({"vezes_visto": None}) is None
    assert rotulo_vezes_visto({"vezes_visto": 1}) is None
    assert rotulo_vezes_visto({"vezes_visto": 4}) == "Visto 4x"


def test_solicitar_cogs_manual_enfileira_evento_e_valida_entradas():
    import src.dashboard as dashboard

    cursor = MagicMock()
    conn = MagicMock()
    conn.cursor.return_value.__enter__.return_value = cursor

    dashboard.solicitar_cogs_manual(conn, 88, 15.5, "usd", "https://fornecedor.example/p")
    conn.commit.assert_called_once()
    conn.rollback.assert_not_called()
    sql, params = cursor.execute.call_args.args
    assert "INSERT INTO integracao_evento" in sql
    assert params["oferta_id"] == 88
    assert params["cogs_valor"] == "15.50"
    assert params["cogs_moeda"] == "USD"
    assert params["fornecedor_url"] == "https://fornecedor.example/p"

    with pytest.raises(ValueError):
        dashboard.solicitar_cogs_manual(conn, 88, 0, "USD", None)
    with pytest.raises(ValueError):
        dashboard.solicitar_cogs_manual(conn, 88, 10, "EUR", None)
    with pytest.raises(ValueError):
        dashboard.solicitar_cogs_manual(conn, 88, 10, "USD", "ftp://invalido.example")


def test_formulario_cogs_manual_renderiza_e_submete_no_card(monkeypatch):
    import src.dashboard as dashboard

    enfileirados: list[tuple] = []
    mensagens: list[tuple[str, str]] = []
    reruns: list[bool] = []

    class _Ctx:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    class _StFalso:
        def expander(self, _label, **_kwargs):
            return _Ctx()

        def form(self, **_kwargs):
            return _Ctx()

        def number_input(self, _label, **kwargs):
            return kwargs["value"]

        def selectbox(self, _label, options, index=0, **_kwargs):
            return options[index]

        def text_input(self, _label, value="", **_kwargs):
            return value

        def form_submit_button(self, _label):
            return True

        def success(self, texto):
            mensagens.append(("success", texto))

        def warning(self, texto):
            mensagens.append(("warning", texto))

        def rerun(self):
            reruns.append(True)

    conn = MagicMock()
    conn.__enter__.return_value = conn
    conn.__exit__.return_value = False
    monkeypatch.setattr(dashboard, "st", _StFalso())
    monkeypatch.setattr(dashboard, "abrir_conexao", lambda: conn)
    monkeypatch.setattr(
        dashboard,
        "solicitar_cogs_manual",
        lambda _conn, oid, val, moeda, url, limpar_fornecedor_url=False: enfileirados.append(
            (oid, val, moeda, url, limpar_fornecedor_url)
        ),
    )

    dashboard._mostrar_formulario_cogs_manual(
        {"id": 31, "cogs_estimado": 12.5, "cogs_moeda": "USD", "fornecedor_url": "https://cdn.example/f"}
    )
    assert enfileirados == [(31, 12.5, "USD", "https://cdn.example/f", False)]
    assert mensagens and mensagens[0][0] == "success"
    assert reruns == [True]


def test_escrever_trends_exibe_indice_medio_12m_junto_com_variacao_30d(monkeypatch):
    import src.dashboard as dashboard

    captions: list[str] = []

    class _Ctx:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    class _StTrends:
        def container(self, **_kwargs):
            return _Ctx()

        def markdown(self, _txt):
            pass

        def caption(self, txt):
            captions.append(str(txt))

        def line_chart(self, _data):
            pass

    monkeypatch.setattr(dashboard, "st", _StTrends())
    dashboard._escrever_trends(
        {
            "trends_status": "consultado",
            "trends_selo": "em_alta",
            "trends_termo": "brinco argola",
            "trends_indice_12m": 34.5,
            "trends_variacao_30d": 42,
            "trends_serie": [{"mes": "2026-12", "indice": 40}],
        }
    )
    assert any("Índice médio 12 meses: 34.5" in c for c in captions)
    assert any("Variação 30 dias: 42%" in c for c in captions)

    captions.clear()
    dashboard._escrever_trends(
        {
            "trends_status": "consultado",
            "trends_selo": "estavel",
            "trends_termo": "brinco argola",
            "trends_indice_12m": None,
            "trends_variacao_30d": None,
        }
    )
    assert not any("Índice médio 12 meses" in c for c in captions)


def test_resumo_trends_suporta_ruido_e_emergente():
    from src.dashboard import resumo_trends

    assert resumo_trends({"trends_status": "consultado", "trends_selo": "ruido"}) == "Ruído (base baixa)"
    assert resumo_trends({"trends_status": "consultado", "trends_selo": "emergente"}) == "Emergente"


def test_links_pesquisa_assistida_gera_atalhos_seguros_e_filtra_ip_privado():
    from src.dashboard import links_pesquisa_assistida

    links = links_pesquisa_assistida(
        {
            "url_imagem_criativo": "https://cdn.example/produto.jpg",
            "trends_termo": "organizador mala compressao",
        }
    )
    rotulos = [rotulo for rotulo, _url in links]
    assert rotulos == ["Google Lens", "AliExpress", "Mercado Livre BR", "Shopee BR"]
    assert links[0][1].startswith("https://lens.google.com/uploadbyurl?url=https%3A%2F%2Fcdn.example")
    assert "organizador%20mala%20compressao" in links[1][1]
    assert links[2][1] == "https://lista.mercadolivre.com.br/organizador-mala-compressao"
    assert "organizador%20mala%20compressao" in links[3][1]

    links_privado = links_pesquisa_assistida(
        {
            "url_imagem_criativo": "http://127.0.0.1/interna.jpg",
            "termos_busca": ["luminaria monitor"],
        }
    )
    assert [rotulo for rotulo, _url in links_privado] == ["AliExpress", "Mercado Livre BR", "Shopee BR"]


def test_aplicar_grupo_conta_dominios_unicos_e_destaca_tres_ou_mais():
    from src.dashboard import aplicar_grupo_na_oferta, rotulo_dominios_grupo

    oferta_1 = {"id": 1, "url_destino": "https://www.lojaA.com.br/products/a"}
    aplicar_grupo_na_oferta(
        oferta_1,
        [
            {"id": 1, "url_destino": "https://www.lojaA.com.br/products/a"},
            {"id": 2, "url_destino": "https://lojaa.com.br/products/b"},
        ],
    )
    assert oferta_1["dominios_unicos"] == 1
    assert rotulo_dominios_grupo(oferta_1) is None

    oferta_2 = {"id": 10, "url_destino": "https://lojaA.com.br/p/1"}
    aplicar_grupo_na_oferta(
        oferta_2,
        [
            {"id": 10, "url_destino": "https://lojaA.com.br/p/1"},
            {"id": 11, "url_destino": "https://www.lojaB.com.br/p/2"},
        ],
    )
    assert oferta_2["dominios_unicos"] == 2
    assert rotulo_dominios_grupo(oferta_2) == ("2 domínios", "estimativa")

    oferta_3 = {"id": 20, "url_destino": "https://lojaA.com.br/p/1"}
    aplicar_grupo_na_oferta(
        oferta_3,
        [
            {"id": 20, "url_destino": "https://lojaA.com.br/p/1"},
            {"id": 21, "url_destino": "https://lojaB.com.br/p/2"},
            {"id": 22, "url_destino": "https://lojaC.com.br/p/3"},
        ],
    )
    assert oferta_3["dominios_unicos"] == 3
    assert rotulo_dominios_grupo(oferta_3) == ("3 domínios (validado)", "alta")
