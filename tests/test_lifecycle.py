import os
import sys
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.lifecycle import (  # noqa: E402
    OFERTA_ELEGIVEL_TRAVADA_SQL,
    OFERTAS_FRACAS_SQL,
    SQL_APLICAR_FADIGA,
    TAMANHO_LOTE_EXPIRACAO,
    _apagar_objeto,
    _aplicar_fadiga,
    _chave_objeto_r2,
    _expirar_uma,
    _ofertas_fracas,
    expirar_ofertas_fracas,
)


def test_chave_de_video_publico_ou_pre_assinado():
    assert _chave_objeto_r2("https://cdn.example/videos/ad-1.mp4") == "videos/ad-1.mp4"
    assert _chave_objeto_r2("videos/ad-1.mp4") == "videos/ad-1.mp4"
    assinada = "https://account.r2.cloudflarestorage.com/bucket/videos/ad_1.mp4?X-Amz-Algorithm=AWS4"
    assert _chave_objeto_r2(assinada) == "videos/ad_1.mp4"
    assert _chave_objeto_r2("https://cdn.example/other/file.mp4") is None


def test_selecao_limita_ofertas_fracas_e_antigas():
    consulta = " ".join(OFERTAS_FRACAS_SQL.split())

    assert "score < 40" in consulta
    assert "INTERVAL '30 days'" in consulta
    assert "status_qualificacao <> 'processando_ia'" in consulta
    assert "LIMIT %s" in consulta
    assert TAMANHO_LOTE_EXPIRACAO > 0


def _pool_com_cursor(monkeypatch, cursor):
    import src.lifecycle as lifecycle

    conexao = MagicMock()
    conexao.cursor.return_value.__enter__.return_value = cursor
    pool = MagicMock()
    pool.connection.return_value.__enter__.return_value = conexao
    monkeypatch.setattr(lifecycle, "pool_db", pool)
    return conexao


def test_oferta_nao_e_expirada_se_deixou_de_ser_elegivel(monkeypatch):
    cursor = MagicMock()
    cursor.fetchone.return_value = None
    conexao = _pool_com_cursor(monkeypatch, cursor)

    assert _expirar_uma({"id": 7}, MagicMock()) is False

    assert "FOR UPDATE SKIP LOCKED" in OFERTA_ELEGIVEL_TRAVADA_SQL
    conexao.rollback.assert_called_once()
    assert not any("DELETE FROM ofertas" in call.args[0] for call in cursor.execute.call_args_list)


def test_url_compartilhada_preserva_o_arquivo(monkeypatch):
    cursor = MagicMock()
    cursor.fetchone.side_effect = [
        {"id": 7, "url_video_r2": "https://cdn/videos/a.mp4"},
        {"id": 8},
    ]
    conexao = _pool_com_cursor(monkeypatch, cursor)
    apagar_objeto = MagicMock()
    monkeypatch.setattr("src.lifecycle._apagar_objeto", apagar_objeto)
    cursor.rowcount = 1

    resultado = _expirar_uma({"id": 7}, MagicMock())

    assert resultado is True
    apagar_objeto.assert_not_called()
    assert any("DELETE FROM ofertas" in call.args[0] for call in cursor.execute.call_args_list)
    conexao.commit.assert_called_once()


def test_commit_no_postgres_ocorre_antes_de_qualquer_delete_no_r2(monkeypatch):
    ordem: list[str] = []
    chave_review = "reviews/8/" + "a" * 32 + ".webp"
    cursor = MagicMock()
    cursor.fetchone.side_effect = [
        {
            "id": 8,
            "url_video_r2": "https://cdn.example/videos/ad-8.mp4",
            "provas_sociais": [{"foto_url": chave_review}],
        },
        None,  # vídeo não compartilhado
        None,  # review não compartilhada
    ]
    cursor.rowcount = 1
    conexao = _pool_com_cursor(monkeypatch, cursor)

    def registrar_execute(sql, _params=None):
        if "DELETE FROM ofertas" in sql:
            ordem.append("sql:delete")

    cursor.execute.side_effect = registrar_execute
    conexao.commit.side_effect = lambda: ordem.append("db:commit")

    def registrar_r2(_cliente, chave):
        ordem.append(f"r2:delete:{chave}")
        return True

    monkeypatch.setattr("src.lifecycle._apagar_objeto", registrar_r2)

    assert _expirar_uma({"id": 8}, MagicMock()) is True
    assert ordem == [
        "sql:delete",
        "db:commit",
        "r2:delete:videos/ad-8.mp4",
        f"r2:delete:{chave_review}",
    ]
    conexao.rollback.assert_not_called()


def test_falha_no_r2_nao_reverte_postgres_nem_impede_demais_chaves(monkeypatch):
    review_1 = "reviews/9/" + "b" * 32 + ".webp"
    review_2 = "reviews/9/" + "c" * 32 + ".webp"
    cursor = MagicMock()
    cursor.fetchone.side_effect = [
        {
            "id": 9,
            "url_video_r2": "https://cdn.example/videos/ad-9.mp4",
            "provas_sociais": [{"foto_url": review_1}, {"foto_url": review_2}],
        },
        None,  # vídeo não compartilhado
        None,  # review 1 não compartilhada
        None,  # review 2 não compartilhada
    ]
    cursor.rowcount = 1
    conexao = _pool_com_cursor(monkeypatch, cursor)

    chaves_tentadas: list[str] = []

    def apagar_com_falha(_cliente, chave):
        chaves_tentadas.append(chave)
        if chave == "videos/ad-9.mp4":
            return False
        if chave == review_1:
            raise RuntimeError("timeout R2")
        return True

    monkeypatch.setattr("src.lifecycle._apagar_objeto", apagar_com_falha)

    assert _expirar_uma({"id": 9}, MagicMock()) is True
    assert chaves_tentadas == ["videos/ad-9.mp4", review_1, review_2]
    conexao.commit.assert_called_once()
    conexao.rollback.assert_not_called()


def test_expiracao_respeita_limite_de_lote_configurado(monkeypatch):
    import src.lifecycle as lifecycle

    cursor = MagicMock()
    cursor.fetchall.return_value = [{"id": 1}]
    conexao = _pool_com_cursor(monkeypatch, cursor)

    assert _ofertas_fracas(limite=15) == [{"id": 1}]
    consulta, params = cursor.execute.call_args.args
    assert consulta == OFERTAS_FRACAS_SQL
    assert params == (15,)
    conexao.commit.assert_called_once()

    limites_vistos: list[int] = []

    def fake_ofertas(limite=TAMANHO_LOTE_EXPIRACAO):
        limites_vistos.append(limite)
        return [] if len(limites_vistos) > 1 else [{"id": 10}, {"id": 11}]

    monkeypatch.setattr(lifecycle, "_aplicar_fadiga", MagicMock())
    monkeypatch.setattr(lifecycle, "_ofertas_fracas", fake_ofertas)
    monkeypatch.setattr(lifecycle, "_expirar_uma", lambda *_args: True)

    assert expirar_ofertas_fracas(limite_lote=15) == {"status": "expired", "removidas": 2}
    assert limites_vistos == [15, 15]


def test_migracao_003_higieniza_antes_das_constraints():
    caminho = os.path.join(
        os.path.dirname(__file__),
        "..",
        "infra",
        "migrations",
        "003_ofertas_constraints.sql",
    )
    with open(caminho, encoding="utf-8") as arquivo:
        sql = arquivo.read()

    posicao_status = sql.index("SET status_qualificacao = 'pendente'")
    posicao_score = sql.index("LEAST(GREATEST(COALESCE(score, 0), 0), 120)")
    posicao_margem = sql.index("LEAST(GREATEST(margem_estimada_pct, 0), 100)")
    posicao_preco = sql.index("SET preco_oferta_estimado = 0")
    posicao_constraint = sql.index("ADD CONSTRAINT")

    assert posicao_status < posicao_score < posicao_margem < posicao_preco < posicao_constraint
    assert "margem_estimada_pct IS NOT NULL" in sql
    assert "preco_oferta_estimado < 0" in sql


def test_fadiga_desconta_so_os_dias_novos(monkeypatch):
    cursor = MagicMock()
    conexao = _pool_com_cursor(monkeypatch, cursor)

    _aplicar_fadiga()

    consulta, params = cursor.execute.call_args.args
    texto = " ".join(consulta.split())
    assert consulta == SQL_APLICAR_FADIGA
    assert params == {"dias": 14, "pontos": 5}
    assert "fadiga_dias" in texto
    assert "86400" in texto
    assert "aplicado.dias > 0" in texto
    conexao.commit.assert_called_once()


def test_expiracao_esvazia_o_criterio_e_para_sem_progresso(monkeypatch):
    import src.lifecycle as lifecycle

    lotes = [[{"id": 1}, {"id": 2}], [{"id": 3, "url_video_r2": "https://cdn/videos/a.mp4"}], []]
    monkeypatch.setattr(lifecycle, "_aplicar_fadiga", MagicMock())
    monkeypatch.setattr(lifecycle, "_ofertas_fracas", lambda *_args: lotes.pop(0) if lotes else [{"id": 9}])
    monkeypatch.setattr(lifecycle, "_expirar_uma", lambda *_args: True)
    cliente = MagicMock()
    monkeypatch.setattr(lifecycle, "_criar_cliente_r2", lambda: cliente)

    assert expirar_ofertas_fracas() == {"status": "expired", "removidas": 3}

    travados = [{"id": 4}]
    monkeypatch.setattr(lifecycle, "_ofertas_fracas", lambda *_args: travados)
    monkeypatch.setattr(lifecycle, "_expirar_uma", lambda *_args: False)

    assert expirar_ofertas_fracas() == {"status": "expired", "removidas": 0}


def test_expiracao_diaria_usa_a_fila_lifecycle():
    from core.celery_app import app

    agenda = app.conf.beat_schedule["expirar-ofertas-fracas"]

    assert agenda["task"] == "tasks.lifecycle.expirar_ofertas_fracas"
    assert app.conf.task_routes["tasks.lifecycle.expirar_ofertas_fracas"]["queue"] == "lifecycle_queue"


@pytest.mark.parametrize("codigo", ["404", "NoSuchKey", "NotFound"])
def test_codigos_de_objeto_ausente(codigo):
    cliente = MagicMock()
    cliente.delete_object.side_effect = ClientError(
        {"Error": {"Code": codigo, "Message": "ausente"}},
        "DeleteObject",
    )

    assert _apagar_objeto(cliente, "videos/ad-8.mp4") is True


def test_reconciliar_orfaos_r2_paginacao_grace_dry_run_aplicar_e_travas(monkeypatch):
    from datetime import datetime, timedelta, timezone

    import src.lifecycle as lifecycle

    agora = datetime.now(timezone.utc)
    antigo = agora - timedelta(hours=48)
    recente = agora - timedelta(hours=2)

    class _Paginador:
        def paginate(self, Bucket, Prefix):  # noqa: N803
            _ = Bucket
            if Prefix == "videos/":
                return [
                    {"Contents": [{"Key": "videos/ativo1.mp4", "LastModified": antigo}]},
                    {
                        "Contents": [
                            {"Key": "videos/ativo2.mp4", "LastModified": antigo},
                            {"Key": "videos/ativo3.mp4", "LastModified": antigo},
                            {"Key": "videos/ativo4.mp4", "LastModified": antigo},
                            {"Key": "videos/orfao.mp4", "LastModified": antigo},
                            {"Key": "videos/upload_agora.mp4", "LastModified": recente},
                        ]
                    },
                ]
            return [{"Contents": [{"Key": "reviews/1/" + ("a" * 32) + ".webp", "LastModified": antigo}]}]

    cliente = MagicMock()
    cliente.get_paginator.return_value = _Paginador()
    monkeypatch.setattr(lifecycle, "_criar_cliente_r2", lambda: cliente)
    monkeypatch.setattr(lifecycle, "ler_segredo", lambda nome: "bucket-teste" if "BUCKET" in nome else "x")

    # 1) Trava de segurança: 0 referências no banco aborta sem apagar
    monkeypatch.setattr(lifecycle, "_chaves_referenciadas_no_banco", lambda: set())
    abort_zero = lifecycle.reconciliar_orfaos_r2(aplicar=True, grace_horas=24)
    assert abort_zero["abortado"] == "banco_sem_referencias"
    cliente.delete_object.assert_not_called()

    # 2) Dry-run: lista órfão fora do grace, preserva recente e não apaga
    refs = {
        "videos/ativo1.mp4",
        "videos/ativo2.mp4",
        "videos/ativo3.mp4",
        "videos/ativo4.mp4",
        "reviews/1/" + ("a" * 32) + ".webp",
    }
    monkeypatch.setattr(lifecycle, "_chaves_referenciadas_no_banco", lambda: set(refs))
    dry = lifecycle.reconciliar_orfaos_r2(aplicar=False, grace_horas=24, max_delecao_pct=20.0)
    assert dry["modo"] == "dry_run"
    assert dry["abortado"] is None
    assert dry["objetos_listados"] == 7
    assert dry["preservados_grace"] == 1
    assert dry["orfaos_encontrados"] == 1
    assert dry["apagados"] == 0
    cliente.delete_object.assert_not_called()

    # 3) Trava percentual: 1/6 = 16.67% > 10% aborta sem apagar
    abort_pct = lifecycle.reconciliar_orfaos_r2(aplicar=True, grace_horas=24, max_delecao_pct=10.0)
    assert abort_pct["abortado"] == "excedeu_limite_pct"
    cliente.delete_object.assert_not_called()

    # 4) Aplicar com limite 20%: apaga somente o órfão fora do grace
    aplicado = lifecycle.reconciliar_orfaos_r2(aplicar=True, grace_horas=24, max_delecao_pct=20.0)
    assert aplicado["modo"] == "aplicar"
    assert aplicado["abortado"] is None
    assert aplicado["apagados"] == 1
    cliente.delete_object.assert_called_once_with(Bucket="bucket-teste", Key="videos/orfao.mp4")
