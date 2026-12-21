"""Testes unitários do conector Mercado Livre (MLB) sem rede real."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

from core.celery_app import _beat_schedule
from src import mercadolivre as ml


def test_flag_desligada_nao_faz_rede_nem_agenda_no_beat(monkeypatch):
    monkeypatch.delenv("ATIVAR_MERCADO_LIVRE", raising=False)
    chamada_http = MagicMock()
    monkeypatch.setattr(ml, "_requisicao_segura", chamada_http)

    assert ml.coletar_mercado_livre() == {"status": "desativado"}
    chamada_http.assert_not_called()
    assert "coletar-mercado-livre" not in _beat_schedule()

    monkeypatch.setenv("ATIVAR_MERCADO_LIVRE", "true")
    assert _beat_schedule()["coletar-mercado-livre"]["task"] == "tasks.qualification.coletar_mercado_livre"


def test_refresh_oauth_usa_for_update_persiste_antes_do_uso_e_nao_vaza_token(monkeypatch, caplog):
    eventos: list[str] = []
    cur = MagicMock()
    cur.fetchone.return_value = {
        "access_token": "tok-antigo-secreto",
        "refresh_token": "ref-antigo-secreto",
        "expira_em": datetime.now(timezone.utc) - timedelta(minutes=5),
        "status_integracao": "ok",
    }

    def _exec(sql, params=None):
        if "FOR UPDATE" in sql:
            eventos.append("select_for_update")
        elif "UPDATE ml_oauth_estado" in sql:
            eventos.append("update_tokens")
            assert params["access"] == "tok-novo-ultra-secreto"
            assert params["refresh"] == "ref-novo-ultra-secreto"

    cur.execute.side_effect = _exec
    conn = MagicMock()
    conn.cursor.return_value.__enter__.return_value = cur
    conn.commit.side_effect = lambda: eventos.append("commit")

    monkeypatch.setenv("ML_CLIENT_ID", "cid-123")
    monkeypatch.setenv("ML_CLIENT_SECRET", "csec-ultra-secreto")
    monkeypatch.setattr(
        ml,
        "_requisicao_segura",
        lambda *_args, **_kwargs: (
            200,
            {
                "access_token": "tok-novo-ultra-secreto",
                "refresh_token": "ref-novo-ultra-secreto",
                "expires_in": 21600,
            },
        ),
    )

    with caplog.at_level("INFO", logger="src.mercadolivre"):
        token = ml.obter_access_token_valido(conn)

    assert token == "tok-novo-ultra-secreto"
    assert eventos == ["select_for_update", "update_tokens", "commit"]
    texto_logs = "\n".join(caplog.messages)
    for segredo in (
        "tok-antigo-secreto",
        "ref-antigo-secreto",
        "tok-novo-ultra-secreto",
        "ref-novo-ultra-secreto",
        "csec-ultra-secreto",
    ):
        assert segredo not in texto_logs


def test_invalid_grant_marca_reautorizacao_necessaria_sem_loop(monkeypatch):
    cur = MagicMock()
    cur.fetchone.return_value = {
        "access_token": "tok-expirado",
        "refresh_token": "ref-invalido",
        "expira_em": datetime.now(timezone.utc) - timedelta(hours=1),
        "status_integracao": "ok",
    }
    conn = MagicMock()
    conn.cursor.return_value.__enter__.return_value = cur

    monkeypatch.setenv("ML_CLIENT_ID", "cid-123")
    monkeypatch.setenv("ML_CLIENT_SECRET", "csec-123")
    http_mock = MagicMock(return_value=(400, {"error": "invalid_grant"}))
    monkeypatch.setattr(ml, "_requisicao_segura", http_mock)

    assert ml.obter_access_token_valido(conn) is None
    assert http_mock.call_count == 1
    assert any("reautorizacao_necessaria" in c.args[0] for c in cur.execute.call_args_list)
    conn.commit.assert_called_once()


def test_parse_trends_highlights_e_cruzamento_sem_ia():
    trends = ml.parse_trends_ml(
        [{"keyword": "Suporte Articulado Monitor"}, {"keyword": "  "}, {"keyword": "Escova Alisadora"}],
        "MLB1051",
    )
    assert len(trends) == 2
    assert trends[0]["origem"] == "trend"
    assert trends[0]["termo_normalizado"] == "suporte articulado monitor"
    assert trends[0]["posicao"] == 1

    highlights = ml.parse_highlights_ml(
        {"content": [{"id": "MLB12345", "title": "Mini Projetor Portátil", "position": 1}]},
        "MLB1051",
    )
    assert len(highlights) == 1
    assert highlights[0]["origem"] == "highlight"
    assert highlights[0]["item_id_ml"] == "MLB12345"
    assert highlights[0]["termo_normalizado"] == "mini projetor portatil"

    matches = ml.cruzar_ofertas_ml(
        ["Suporte de Monitor", "Escova Alisadora Bivolt"],
        ["Suporte Articulado Monitor", "Escova Alisadora", "Cadeira Gamer"],
    )
    assert matches == ["Suporte Articulado Monitor", "Escova Alisadora"]
