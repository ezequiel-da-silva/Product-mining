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
    assert resultado["variacao"] is not None
    assert resultado["variacao"] < 0
    assert len(resultado["serie"]) == 12


def test_serie_base_baixa_classifica_como_ruido_sem_explodir_variacao():
    # 11 meses 0.0 + dez = 33.33 (20520/24281) -> ruido
    pontos_33 = [(datetime(2026, mes, 15), 0.0 if mes < 12 else 33.33) for mes in range(1, 13)]
    res_33 = classificar_serie(pontos_33)
    assert res_33["selo"] == "ruido"
    assert res_33["indice"] < 5.0

    # 11 meses 0.0 + dez = 64.67 (21725) -> ruido (pico único em dez sem continuidade)
    pontos_64 = [(datetime(2026, mes, 15), 0.0 if mes < 12 else 64.67) for mes in range(1, 13)]
    res_64 = classificar_serie(pontos_64)
    assert res_64["selo"] == "ruido"

    # Série esparsa (26378): set/out/nov = 0.0 e dez = 34.67 -> ruido
    valores_26378 = [0.0, 0.0, 0.0, 0.0, 14.2, 44.75, 0.0, 11.0, 0.0, 0.0, 0.0, 34.67]
    pontos_26378 = [(datetime(2026, mes, 15), valores_26378[mes - 1]) for mes in range(1, 13)]
    res_26378 = classificar_serie(pontos_26378)
    assert res_26378["selo"] == "ruido"


def test_series_reais_persistente_estavel_semanal_emergente_e_fevereiro():
    # Série persistente 21190 (nov = 46.0, dez = 33.67) -> em_alta
    valores_21190 = [0.0, 36.0, 23.6, 13.0, 38.8, 21.5, 0.0, 38.4, 31.0, 0.0, 46.0, 33.67]
    pontos_21190 = [(datetime(2026, mes, 15), valores_21190[mes - 1]) for mes in range(1, 13)]
    res_21190 = classificar_serie(pontos_21190)
    assert res_21190["selo"] == "em_alta"

    # Série estável 20687 (media_12m ~ 69.11, variação baixa) -> estavel
    valores_20687 = [76.5, 74.25, 64.6, 60.5, 66.2, 78.25, 59.0, 63.2, 74.25, 71.5, 78.8, 62.33]
    pontos_20687 = [(datetime(2026, mes, 15), valores_20687[mes - 1]) for mes in range(1, 13)]
    res_20687 = classificar_serie(pontos_20687)
    assert res_20687["selo"] == "estavel"

    # Série semanal recém-emergente: 0 por ~10 meses + 3 das últimas 4 semanas >= 15 (media_12m baixa) -> emergente
    inicio = datetime(2026, 1, 4)
    pontos_semanais = [(inicio + timedelta(weeks=sem), 0.0) for sem in range(44)] + [
        (inicio + timedelta(weeks=44), 5.0),
        (inicio + timedelta(weeks=45), 20.0),
        (inicio + timedelta(weeks=46), 25.0),
        (inicio + timedelta(weeks=47), 30.0),
    ]
    res_sem = classificar_serie(pontos_semanais)
    assert res_sem["selo"] == "emergente"

    # Série mensal terminando em fevereiro (31 dias após jan) continua usando os 2 últimos baldes (jan + fev)
    pontos_fev = [(datetime(2025, mes, 15), 20.0) for mes in range(3, 13)] + [
        (datetime(2026, 1, 15), 40.0),
        (datetime(2026, 2, 15), 42.0),
    ]
    res_fev = classificar_serie(pontos_fev)
    # Se janeiro tivesse sido cortado pelo timedelta(days=30), persistente seria False (len(recente) == 1)
    assert res_fev["selo"] == "em_alta"
    assert res_fev["variacao"] == round(((40.0 + 42.0) / 2 - res_fev["indice"]) / res_fev["indice"] * 100, 2)


def test_serie_emergente_e_persistencia_para_em_alta():
    # Subida real e persistente com media_12m entre 5 e 15 e media_30d >= 15 -> emergente
    pontos_emergente = [(datetime(2026, mes, 15), 6.0 if mes < 11 else 18.0) for mes in range(1, 13)]
    res_emerg = classificar_serie(pontos_emergente)
    assert res_emerg["selo"] == "emergente"

    # Pico isolado em 1 único ponto dentre 4 semanas recentes não passa persistência de em_alta
    inicio = datetime(2026, 1, 1)
    pontos_pico_unico = _dias(inicio, 116, lambda _dia: 10.0) + [
        (inicio + timedelta(days=116), 9.0),
        (inicio + timedelta(days=117), 9.0),
        (inicio + timedelta(days=118), 9.0),
        (inicio + timedelta(days=119), 50.0),
    ]
    res_pico = classificar_serie(pontos_pico_unico)
    assert res_pico["selo"] != "em_alta"


def test_reprocessar_series_salvas_reclassifica_sem_rede():
    from src.trends import reprocessar_series_salvas

    cursor = MagicMock()
    cursor.fetchall.return_value = [
        {
            "id": 20520,
            "trends_serie": [{"mes": f"2026-{mes:02d}", "indice": 1.0 if mes < 12 else 8.0} for mes in range(1, 13)],
        },
        {
            "id": 27371,
            "trends_serie": [{"mes": f"2026-{mes:02d}", "indice": 20.0 if mes < 11 else 45.0} for mes in range(1, 13)],
        },
    ]
    conn = MagicMock()
    conn.cursor.return_value.__enter__.return_value = cursor

    resumo = reprocessar_series_salvas(conn)
    assert resumo == {"reprocessadas": 2, "por_selo": {"ruido": 1, "em_alta": 1}}
    conn.commit.assert_called_once()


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
    assert "(venda_brl IS NOT NULL OR preco_oferta_estimado IS NOT NULL)" in consulta
    assert "fornecedor_consultado_em IS NOT NULL" in consulta


def test_sql_candidatas_seleciona_preco_estimado_sem_venda_brl_e_rejeita_sem_ambos():
    import sqlite3

    from src.trends import SQL_CANDIDATAS

    assert "(venda_brl IS NOT NULL OR preco_oferta_estimado IS NOT NULL)" in SQL_CANDIDATAS
    sql_sqlite = (
        SQL_CANDIDATAS.replace("jsonb_typeof(termos_busca) = 'array'", "termos_busca LIKE '[%'")
        .replace("jsonb_array_length(termos_busca) >= 1", "length(termos_busca) > 2")
        .replace("%(limite)s", "10")
    )
    conn = sqlite3.connect(":memory:")
    conn.execute(
        """
        CREATE TABLE ofertas (
            id INTEGER PRIMARY KEY,
            termos_busca TEXT,
            oferta_canonica_id INTEGER,
            status_qualificacao TEXT,
            score INTEGER,
            venda_brl REAL,
            preco_oferta_estimado REAL,
            fornecedor_consultado_em TEXT,
            trends_consultado_em TEXT
        )
        """
    )
    conn.executemany(
        """
        INSERT INTO ofertas (
            id, termos_busca, oferta_canonica_id, status_qualificacao, score,
            venda_brl, preco_oferta_estimado, fornecedor_consultado_em, trends_consultado_em
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (1, '["massageador"]', None, "concluido", 70, None, 129.90, "2026-12-22", None),
            (2, '["sem preco"]', None, "concluido", 80, None, None, "2026-12-22", None),
            (3, '["com venda brl"]', None, "concluido", 60, 99.90, None, "2026-12-22", None),
        ],
    )
    ids = [linha[0] for linha in conn.execute(sql_sqlite).fetchall()]
    assert ids == [1, 3]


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


def _instalar_pytrends_falso(monkeypatch, handler):
    import sys
    import types

    class _TooManyRequestsError(Exception):
        pass

    class _ResponseError(Exception):
        pass

    class _TrendReq:
        def __init__(self, **_kwargs):
            self.termo = ""
            self.gprop = ""

        def build_payload(self, termos, **kwargs):
            self.termo = termos[0]
            self.gprop = kwargs.get("gprop", "")

        def interest_over_time(self):
            return handler(self.termo, self.gprop)

    mod_req = types.ModuleType("pytrends.request")
    mod_req.TrendReq = _TrendReq
    mod_exc = types.ModuleType("pytrends.exceptions")
    mod_exc.TooManyRequestsError = _TooManyRequestsError
    mod_exc.ResponseError = _ResponseError
    mod_pkg = types.ModuleType("pytrends")
    mod_pkg.request = mod_req
    mod_pkg.exceptions = mod_exc
    monkeypatch.setitem(sys.modules, "pytrends", mod_pkg)
    monkeypatch.setitem(sys.modules, "pytrends.request", mod_req)
    monkeypatch.setitem(sys.modules, "pytrends.exceptions", mod_exc)
    return _TooManyRequestsError


def _quadro_valido(termo: str):
    class _Coluna:
        def __init__(self, pares):
            self._pares = pares

        def items(self):
            return iter(self._pares)

    class _Quadro:
        empty = False
        columns = [termo]

        def __getitem__(self, _nome):
            return _Coluna([(datetime(2026, 1, 1), 25), (datetime(2026, 2, 1), 40)])

    return _Quadro()


class _QuadroVazio:
    empty = True
    columns = []


def test_froogle_vazio_faz_fallback_para_web_com_sucesso(monkeypatch, caplog):
    import src.trends as trends

    chamadas: list[str] = []
    sleeps: list[int] = []

    def handler(termo: str, gprop: str):
        chamadas.append(gprop)
        if gprop == "froogle":
            return _QuadroVazio()
        return _quadro_valido(termo)

    _instalar_pytrends_falso(monkeypatch, handler)
    cursor = _pool(monkeypatch, [{"id": 11, "termos_busca": ["suporte monitor"]}])
    monkeypatch.setattr(trends.time, "sleep", lambda s: sleeps.append(s))

    with caplog.at_level("INFO", logger="src.trends"):
        res = consultar_trends()

    assert res == {"consultadas": 1, "interrompido": None}
    assert chamadas == ["froogle", ""]
    assert sleeps == [trends.PAUSA_FALLBACK_SEGUNDOS]
    assert any("origem=web" in msg for msg in caplog.messages)
    gravacao = next(c for c in cursor.execute.call_args_list if "trends_status" in c.args[0])
    assert gravacao.args[1]["status"] == "consultado"


def test_froogle_e_web_vazios_gravam_trends_indisponivel(monkeypatch):
    chamadas: list[str] = []

    def handler(_termo: str, gprop: str):
        chamadas.append(gprop)
        return _QuadroVazio()

    _instalar_pytrends_falso(monkeypatch, handler)
    cursor = _pool(monkeypatch, [{"id": 12, "termos_busca": ["termo raro"]}])

    res = consultar_trends()
    assert res == {"consultadas": 1, "interrompido": None}
    assert chamadas == ["froogle", ""]
    gravacao = next(c for c in cursor.execute.call_args_list if "trends_status" in c.args[0])
    assert gravacao.args[1]["status"] == "trends_indisponivel"


def test_429_no_froogle_nao_tenta_web_e_nao_grava(monkeypatch):
    chamadas: list[str] = []

    def handler(_termo: str, gprop: str):
        chamadas.append(gprop)
        raise err_429("rate limit")

    err_429 = _instalar_pytrends_falso(monkeypatch, handler)
    cursor = _pool(monkeypatch, [{"id": 13, "termos_busca": ["suporte monitor"]}])

    assert consultar_trends() == {"consultadas": 0, "interrompido": "429"}
    assert chamadas == ["froogle"]
    assert not any("trends_consultado_em = CURRENT_TIMESTAMP" in c.args[0] for c in cursor.execute.call_args_list)


def test_429_no_fallback_web_nao_grava_trends_consultado_em(monkeypatch):
    chamadas: list[str] = []

    def handler(_termo: str, gprop: str):
        chamadas.append(gprop)
        if gprop == "froogle":
            return _QuadroVazio()
        raise err_429("rate limit web")

    err_429 = _instalar_pytrends_falso(monkeypatch, handler)
    cursor = _pool(monkeypatch, [{"id": 14, "termos_busca": ["suporte monitor"]}])

    assert consultar_trends() == {"consultadas": 0, "interrompido": "429"}
    assert chamadas == ["froogle", ""]
    assert not any("trends_consultado_em = CURRENT_TIMESTAMP" in c.args[0] for c in cursor.execute.call_args_list)
