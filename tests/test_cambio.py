"""Testes unitários do desacoplamento de venda_brl e cogs_brl em cambio e operacao."""

from datetime import date
from decimal import Decimal
from unittest.mock import MagicMock

from src.cambio import completar_brl
from src.operacao import _preencher_brl_pendente


class _CursorOfertaMemoria:
    """Simula uma linha de ofertas e paridade_cambio para validar COALESCE e idempotência."""

    def __init__(self, *, taxas: list[dict] | None = None, oferta: dict | None = None):
        self.taxas = taxas or []
        self.oferta = oferta or {
            "id": 42,
            "venda_brl": None,
            "cogs_brl": None,
            "paridade_vigencia": None,
            "paridade_fonte": None,
        }
        self.rowcount = 0
        self.ultimo_sql = ""
        self.ultimo_params: dict = {}
        self._resultado: list[dict] = []

    def execute(self, sql: str, params: dict | None = None) -> None:
        self.ultimo_sql = sql
        self.ultimo_params = params or {}
        if "FROM paridade_cambio" in sql:
            fonte_esperada = "bacen" if "fonte = 'bacen'" in sql else "awesomeapi"
            self._resultado = [t for t in self.taxas if t.get("fonte") == fonte_esperada]
            self.rowcount = len(self._resultado)
            return
        if "UPDATE ofertas" in sql:
            venda_novo = self.ultimo_params.get("venda")
            cogs_novo = self.ultimo_params.get("cogs")
            pode_venda = self.oferta["venda_brl"] is None and venda_novo is not None
            pode_cogs = self.oferta["cogs_brl"] is None and cogs_novo is not None
            if self.oferta["id"] == self.ultimo_params.get("id") and (pode_venda or pode_cogs):
                if self.oferta["venda_brl"] is None and venda_novo is not None:
                    self.oferta["venda_brl"] = venda_novo
                if self.oferta["cogs_brl"] is None and cogs_novo is not None:
                    self.oferta["cogs_brl"] = cogs_novo
                if self.ultimo_params.get("vigencia") is not None:
                    self.oferta["paridade_vigencia"] = self.ultimo_params["vigencia"]
                if self.ultimo_params.get("fonte") is not None:
                    self.oferta["paridade_fonte"] = self.ultimo_params["fonte"]
                self.rowcount = 1
            else:
                self.rowcount = 0

    def fetchall(self) -> list[dict]:
        return list(self._resultado)


def test_completar_brl_so_venda_brl_grava_venda_e_mantem_cogs_nulo():
    cur = _CursorOfertaMemoria(
        taxas=[{"moeda_origem": "USD", "taxa": Decimal("5.50"), "fonte": "bacen"}],
    )

    assert completar_brl(cur, 42, Decimal("149.90"), "BRL", None, None) is True
    assert cur.oferta["venda_brl"] == Decimal("149.90")
    assert cur.oferta["cogs_brl"] is None
    assert cur.oferta["paridade_fonte"] is None
    assert cur.oferta["paridade_vigencia"] is None
    assert "COALESCE(venda_brl, %(venda)s::numeric)" in cur.ultimo_sql
    assert "COALESCE(cogs_brl, %(cogs)s::numeric)" in cur.ultimo_sql
    assert "COALESCE(%(vigencia)s::date, paridade_vigencia)" in cur.ultimo_sql
    assert "COALESCE(%(fonte)s::text, paridade_fonte)" in cur.ultimo_sql


def test_completar_brl_query_nao_usa_is_null_sem_cast_explicito():
    import re

    cur = _CursorOfertaMemoria()
    assert completar_brl(cur, 42, Decimal("100.00"), "BRL", None, None) is True
    assert re.search(r"%\([^)]+\)s\s+IS\s+(?:NOT\s+)?NULL", cur.ultimo_sql, re.IGNORECASE) is None
    assert "%(venda)s::numeric IS NOT NULL" in cur.ultimo_sql
    assert "%(cogs)s::numeric IS NOT NULL" in cur.ultimo_sql


def test_completar_brl_preenche_cogs_usd_depois_sem_sobrescrever_venda_brl():
    cur = _CursorOfertaMemoria(
        taxas=[{"moeda_origem": "USD", "taxa": Decimal("5.20"), "fonte": "bacen"}],
    )

    assert completar_brl(cur, 42, Decimal("199.00"), "BRL", None, None) is True
    assert cur.oferta["venda_brl"] == Decimal("199.00")
    assert cur.oferta["cogs_brl"] is None
    assert cur.oferta["paridade_fonte"] is None

    assert completar_brl(cur, 42, Decimal("250.00"), "BRL", Decimal("10.00"), "USD") is True
    assert cur.oferta["venda_brl"] == Decimal("199.00")
    assert cur.oferta["cogs_brl"] == Decimal("52.00")
    assert cur.oferta["paridade_fonte"] == "bacen"
    assert isinstance(cur.oferta["paridade_vigencia"], date)


def test_completar_brl_idempotente_quando_ambos_ja_preenchidos():
    cur = _CursorOfertaMemoria(
        taxas=[{"moeda_origem": "USD", "taxa": Decimal("5.20"), "fonte": "bacen"}],
        oferta={
            "id": 42,
            "venda_brl": Decimal("199.00"),
            "cogs_brl": Decimal("52.00"),
            "paridade_vigencia": date(2026, 12, 22),
            "paridade_fonte": "bacen",
        },
    )

    assert completar_brl(cur, 42, Decimal("199.00"), "BRL", Decimal("10.00"), "USD") is False
    assert cur.oferta["venda_brl"] == Decimal("199.00")
    assert cur.oferta["cogs_brl"] == Decimal("52.00")


def test_completar_brl_retorna_false_quando_ambos_nulos():
    cur = _CursorOfertaMemoria()
    assert completar_brl(cur, 42, None, None, None, None) is False
    assert cur.ultimo_sql == "" or "UPDATE ofertas" not in cur.ultimo_sql


def test_preencher_brl_pendente_usa_filtro_desacoplado(monkeypatch):
    import src.operacao as operacao

    cursor = MagicMock()
    cursor.fetchall.return_value = [
        {
            "id": 9,
            "preco_oferta_estimado": Decimal("129.90"),
            "preco_moeda": "BRL",
            "cogs_estimado": None,
            "cogs_moeda": None,
        }
    ]
    chamadas: list[tuple] = []

    def fake_completar(_cur, oferta_id, venda, moeda_venda, cogs, moeda_cogs):
        chamadas.append((oferta_id, venda, moeda_venda, cogs, moeda_cogs))
        return True

    monkeypatch.setattr(operacao, "completar_brl", fake_completar)

    assert _preencher_brl_pendente(cursor) == 1
    sql = cursor.execute.call_args.args[0]
    assert "status_qualificacao = 'concluido'" in sql
    assert "(venda_brl IS NULL AND preco_oferta_estimado IS NOT NULL)" in sql
    assert "(cogs_brl IS NULL AND cogs_estimado IS NOT NULL)" in sql
    assert chamadas == [(9, Decimal("129.90"), "BRL", None, None)]


def test_taxas_do_dia_faz_fallback_para_cotacao_mais_recente_quando_moeda_falta_hoje():
    from src.cambio import taxas_do_dia

    class _CurFallback:
        def __init__(self):
            self._rows = []

        def execute(self, sql: str, params: dict | None = None):
            params = params or {}
            if "DISTINCT ON" in sql:
                assert params["moedas"] == ["CNY"]
                self._rows = [{"moeda_origem": "CNY", "taxa": Decimal("0.72"), "fonte": "awesomeapi"}]
            elif "fonte = 'bacen'" in sql:
                self._rows = [{"moeda_origem": "USD", "taxa": Decimal("5.40"), "fonte": "bacen"}]
            else:
                self._rows = []

        def fetchall(self):
            return list(self._rows)

    taxas, fonte = taxas_do_dia(_CurFallback(), date(2026, 12, 22))
    assert taxas == {"USD": Decimal("5.40"), "CNY": Decimal("0.72")}
    assert fonte == "bacen"


def test_coletar_paridades_complementa_cny_via_awesomeapi_quando_bacen_traz_so_usd():
    import json

    from src.cambio import URL_AWESOME, coletar_paridades

    def buscar_fake(url: str) -> str | None:
        if "olinda.bcb.gov.br" in url and "USD" in url:
            return json.dumps({"value": [{"cotacaoVenda": "5.6635"}]})
        if "olinda.bcb.gov.br" in url and "CNY" in url:
            return json.dumps({"value": []})
        if url == URL_AWESOME:
            return json.dumps({"USDBRL": {"bid": "5.70"}, "CNYBRL": {"bid": "0.86"}})
        return None

    linhas = coletar_paridades(date(2026, 12, 22), buscar=buscar_fake)
    assert linhas == [
        ("USD", Decimal("5.6635"), "bacen"),
        ("CNY", Decimal("0.86"), "awesomeapi"),
    ]


def test_taxas_com_origem_preserva_fonte_e_vigencia_real_por_moeda():
    from src.cambio import taxas_com_origem

    class _CurMisto:
        def __init__(self):
            self._rows = []

        def execute(self, sql: str, params: dict | None = None):
            if "DISTINCT ON" in sql:
                self._rows = [
                    {
                        "moeda_origem": "CNY",
                        "taxa": Decimal("0.86"),
                        "fonte": "awesomeapi",
                        "vigencia": date(2026, 12, 12),
                    }
                ]
            elif "fonte = 'bacen'" in sql:
                self._rows = [
                    {
                        "moeda_origem": "USD",
                        "taxa": Decimal("5.66"),
                        "fonte": "bacen",
                        "vigencia": date(2026, 12, 22),
                    }
                ]
            elif "fonte = 'awesomeapi'" in sql:
                self._rows = []

        def fetchall(self):
            return list(self._rows)

    origens = taxas_com_origem(_CurMisto(), date(2026, 12, 22))
    assert origens["USD"] == (Decimal("5.66"), "bacen", date(2026, 12, 22))
    assert origens["CNY"] == (Decimal("0.86"), "awesomeapi", date(2026, 12, 12))
