"""Trends sem rede: selo, falha graciosa e legenda do painel."""

from datetime import datetime, timedelta
from unittest.mock import MagicMock

from src.dashboard import render_shopify_export_controls, resumo_trends
from src.trends import (
    TrendsIndisponivel,
    TrendsLimite,
    classificar_serie,
    consultar_trends,
    primeiro_termo,
    serie_de_quadro,
)


def _dias(inicio: datetime, quantidade: int, valor_de) -> list[tuple[datetime, float]]:
    return [(inicio + timedelta(days=dia), float(valor_de(dia))) for dia in range(quantidade)]


def test_serie_em_alta_quando_os_ultimos_30_dias_sobem():
    inicio = datetime(2026, 1, 1)
    pontos = _dias(inicio, 120, lambda dia: 40 if dia >= 90 else 20)
    resultado = classificar_serie(pontos)
    assert resultado["selo"] == "em_alta"
    assert resultado["variacao"] >= 25
    assert resultado["serie"][-1]["indice"] >= resultado["serie"][0]["indice"]


def test_serie_sazonal_quando_o_pico_ja_passou():
    pontos = [(datetime(2025, mes, 15), 80.0 if mes == 3 else 10.0) for mes in range(1, 13)]
    resultado = classificar_serie(pontos)
    assert resultado["selo"] == "sazonal"
    assert resultado["variacao"] is None
    assert len(resultado["serie"]) == 12


def test_serie_estavel_quando_nao_ha_pico_nem_subida():
    pontos = _dias(datetime(2026, 6, 1), 90, lambda _dia: 30)
    assert classificar_serie(pontos)["selo"] == "estavel"


def test_em_alta_vence_sazonal():
    pontos = [(datetime(2025, mes, 1), 10.0) for mes in range(1, 11)]
    pontos.append((datetime(2025, 3, 1), 200.0))
    pontos.extend(_dias(datetime(2025, 11, 1), 30, lambda _dia: 20))
    pontos.extend(_dias(datetime(2025, 12, 1), 31, lambda _dia: 50))
    assert classificar_serie(pontos)["selo"] == "em_alta"


def test_quadro_ignora_coluna_que_nao_e_numero():
    class _Coluna:
        def __init__(self, pares):
            self._pares = pares

        def items(self):
            return iter(self._pares)

    class _Quadro:
        empty = False
        columns = ["suporte monitor", "isPartial"]

        def __getitem__(self, nome):
            if nome == "isPartial":
                return _Coluna([(datetime(2026, 1, 1), False)])
            return _Coluna([(datetime(2026, 1, 1), 12), (datetime(2026, 1, 8), 18)])

    pontos = serie_de_quadro(_Quadro(), "suporte monitor")
    assert pontos == [(datetime(2026, 1, 1), 12.0), (datetime(2026, 1, 8), 18.0)]


def test_primeiro_termo_le_lista_ou_json():
    assert primeiro_termo([" suporte monitor ", "braço articulado"]) == "suporte monitor"
    assert primeiro_termo('["racao caes"]') == "racao caes"
    assert primeiro_termo([]) is None
    assert primeiro_termo("{") is None


def _pool(monkeypatch, linhas):
    import src.trends as trends

    cursor = MagicMock()
    cursor.fetchall.return_value = linhas
    conexao = MagicMock()
    conexao.cursor.return_value.__enter__.return_value = cursor
    pool = MagicMock()
    pool.connection.return_value.__enter__.return_value = conexao
    monkeypatch.setattr(trends, "get_pool", lambda: pool)
    monkeypatch.setattr(trends.time, "sleep", lambda _segundos: None)
    return cursor


def test_429_nao_grava_e_interrompe(monkeypatch):
    import src.trends as trends

    cursor = _pool(
        monkeypatch,
        [{"id": 7, "termos_busca": ["suporte monitor"]}, {"id": 8, "termos_busca": ["outro"]}],
    )

    def estoura(_termo):
        raise TrendsLimite

    monkeypatch.setattr(trends, "consultar_interesse", estoura)

    assert consultar_trends() == {"consultadas": 0, "interrompido": "429"}
    gravacoes = [chamada for chamada in cursor.execute.call_args_list if "trends_status" in chamada.args[0]]
    assert gravacoes == []
    consulta = cursor.execute.call_args_list[0].args[0]
    assert "oferta_canonica_id IS NULL" in consulta
    assert "score > 40" in consulta
    assert "venda_brl IS NOT NULL" in consulta
    assert "fornecedor_consultado_em IS NOT NULL" in consulta


def test_serie_vazia_grava_indisponivel_e_segue(monkeypatch):
    import src.trends as trends

    cursor = _pool(monkeypatch, [{"id": 7, "termos_busca": ["suporte monitor"]}])
    monkeypatch.setattr(trends, "consultar_interesse", lambda _termo: [])

    assert consultar_trends() == {"consultadas": 1, "interrompido": None}
    gravacao = next(chamada for chamada in cursor.execute.call_args_list if "trends_status" in chamada.args[0])
    assert gravacao.args[1]["status"] == "trends_indisponivel"
    assert gravacao.args[1]["termo"] == "suporte monitor"
    assert gravacao.args[1]["selo"] is None


def test_erro_do_trends_grava_indisponivel(monkeypatch):
    import src.trends as trends

    cursor = _pool(monkeypatch, [{"id": 3, "termos_busca": '["racao caes"]'}])

    def falha(_termo):
        raise TrendsIndisponivel

    monkeypatch.setattr(trends, "consultar_interesse", falha)
    assert consultar_trends()["interrompido"] is None
    gravacao = next(chamada for chamada in cursor.execute.call_args_list if "trends_status" in chamada.args[0])
    assert gravacao.args[1]["status"] == "trends_indisponivel"
    assert gravacao.args[1]["termo"] == "racao caes"


def test_painel_nao_usa_o_selo_para_bloquear_a_shopify():
    assert resumo_trends({}) == "Trends ainda não consultado"
    assert resumo_trends({"trends_status": "trends_indisponivel"}) == "Trends indisponível"
    assert resumo_trends({"trends_status": "consultado", "trends_selo": "em_alta"}) == "Em Alta"
    assert "trends" not in render_shopify_export_controls.__code__.co_names
