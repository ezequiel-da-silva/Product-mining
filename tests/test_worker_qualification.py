import hashlib
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest
from celery.exceptions import Retry

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

with patch("psycopg_pool.ConnectionPool"):
    from src.worker_qualification import (
        _abrir_stream_video,
        _calcular_score,
        _enviar_stream_multipart,
        _extrair_payload,
        _host_video_permitido,
        _pode_despachar_ia,
        _upload_video_r2,
        avaliar_oferta,
    )


def test_revisao_nao_le_pagina_sem_candidata(monkeypatch):
    import src.worker_qualification as worker

    cursor = MagicMock()
    cursor.fetchall.return_value = []
    conexao = MagicMock()
    conexao.cursor.return_value.__enter__.return_value = cursor
    pool = MagicMock()
    pool.connection.return_value.__enter__.return_value = conexao
    monkeypatch.setattr(worker, "get_pool", lambda: pool)
    monkeypatch.setenv("ATIVAR_SOURCING_HTTP", "true")
    buscar = MagicMock()
    monkeypatch.setattr(worker, "aplicar_preco_lido", buscar)

    assert worker.revisar_concluidas() == {
        "agrupadas": 0,
        "precos_consultados": 0,
        "fornecedores_consultados": 0,
    }

    buscar.assert_not_called()
    consultas = [chamada.args[0] for chamada in cursor.execute.call_args_list]
    assert any("preco_pagina_consultado_em IS NULL" in consulta for consulta in consultas)
    assert any("oferta_canonica_id IS NULL" in consulta for consulta in consultas)
    assert any("fornecedor_consultado_em IS NULL" in consulta for consulta in consultas)


def _pool_com_linhas(linhas):
    cursor = MagicMock()
    cursor.fetchall.return_value = linhas
    conexao = MagicMock()
    conexao.cursor.return_value.__enter__.return_value = cursor
    pool = MagicMock()
    pool.connection.return_value.__enter__.return_value = conexao
    return pool, cursor


def test_drenagem_sem_candidata_nao_despacha(monkeypatch):
    import src.worker_qualification as worker

    pool, cursor = _pool_com_linhas([])
    monkeypatch.setattr(worker, "get_pool", lambda: pool)
    send_task = MagicMock()
    monkeypatch.setattr(worker.app, "send_task", send_task)

    assert worker.drenar_pendentes() == {
        "lidas": 0,
        "despachadas": 0,
        "duplicadas": 0,
        "bloqueadas": 0,
    }

    send_task.assert_not_called()
    consulta, params = cursor.execute.call_args.args
    assert "status_qualificacao = 'pendente'" in consulta
    assert "score >= %(limiar)s" in consulta
    assert "url_video_r2 IS NOT NULL" in consulta
    assert params == {"limiar": worker.DESPACHO_IMEDIATO}


def test_drenagem_despacha_trinca_uma_vez(monkeypatch):
    import src.worker_qualification as worker

    pool, _cursor = _pool_com_linhas(
        [
            {
                "id": 42,
                "url_video_r2": "https://cdn.test/video.mp4",
                "copy_texto": "Copy",
                "phash_criativo": "ab" * 32,
                "phash_perceptual": None,
                "falhas_ia": 0,
                "falhas_ia_em": None,
            }
        ]
    )
    monkeypatch.setattr(worker, "get_pool", lambda: pool)
    monkeypatch.setattr(worker, "_pode_despachar_ia", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(worker, "_deve_analisar", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(worker, "_url_video_ja_analisada", lambda *_args, **_kwargs: False)
    send_task = MagicMock()
    monkeypatch.setattr(worker.app, "send_task", send_task)

    assert worker.drenar_pendentes()["despachadas"] == 1
    send_task.assert_called_once_with(
        "src.worker_ia.processar_anuncio_multimodal",
        args=[42, "https://cdn.test/video.mp4", "Copy"],
        queue="ai_multimodal_queue",
    )


def test_drenagem_nao_publica_duplicata_nem_falha(monkeypatch):
    import src.worker_qualification as worker

    linha = {
        "id": 42,
        "url_video_r2": "https://cdn.test/video.mp4",
        "copy_texto": "Copy",
        "phash_criativo": "ab" * 32,
        "phash_perceptual": None,
        "falhas_ia": 5,
        "falhas_ia_em": None,
    }
    pool, _cursor = _pool_com_linhas([linha])
    monkeypatch.setattr(worker, "get_pool", lambda: pool)
    send_task = MagicMock()
    monkeypatch.setattr(worker.app, "send_task", send_task)
    monkeypatch.setattr(worker, "_deve_analisar", lambda *_args, **_kwargs: False)

    assert worker.drenar_pendentes() == {
        "lidas": 1,
        "despachadas": 0,
        "duplicadas": 0,
        "bloqueadas": 1,
    }

    pool, _cursor = _pool_com_linhas([linha])
    monkeypatch.setattr(worker, "get_pool", lambda: pool)
    monkeypatch.setattr(worker, "_pode_despachar_ia", lambda *_args, **_kwargs: True)
    assert worker.drenar_pendentes() == {
        "lidas": 1,
        "despachadas": 0,
        "duplicadas": 1,
        "bloqueadas": 0,
    }
    send_task.assert_not_called()


def test_pool_nao_e_criado_na_importacao():
    import src.worker_qualification as worker

    assert worker.pool_db is None


def test_extrair_payload_mapeia_snapshot_e_video():
    payload = {
        "ad_archive_id": "ad-123",
        "page_id": "page-456",
        "ad_delivery_start_time": 123456,
        "videos": [{"video_hd_url": "https://video.fbcdn.net/ad.mp4"}],
        "snapshot": {
            "body": {"text": "Texto do anúncio"},
            "cta_type": "SHOP_NOW",
            "cards": [{"link_url": "https://loja.example/produto"}],
        },
    }

    campos = _extrair_payload(payload)

    assert campos["ad_id"] == "ad-123"
    assert campos["url_destino"] == "https://loja.example/produto"
    assert campos["copy_texto"] == "Texto do anúncio"
    assert campos["tipo_cta"] == "SHOP_NOW"
    assert campos["video_url"] == "https://video.fbcdn.net/ad.mp4"
    assert campos["url_imagem_criativo"] is None


def test_extrair_payload_guarda_a_imagem_https_do_criativo():
    payload = {
        "snapshot": {
            "link_url": "https://loja.example/produto",
            "images": [{"original_image_url": "https://scontent.xx.fbcdn.net/foto.jpg"}],
            "cards": [{"original_image_url": "http://inseguro.example/a.jpg"}],
        }
    }

    assert _extrair_payload(payload)["url_imagem_criativo"] == "https://scontent.xx.fbcdn.net/foto.jpg"


def test_calcular_score_ignora_a_idade_do_anuncio():
    campos = {
        "video_url": "https://video.fbcdn.net/ad.mp4",
        "tipo_cta": "COMPRAR_AGORA",
        "ad_delivery_start_time": datetime(2020, 1, 1, tzinfo=timezone.utc),
        "url_destino": "https://loja.myshopify.com/checkout",
    }
    recente = {**campos, "ad_delivery_start_time": datetime(2026, 10, 29, tzinfo=timezone.utc)}

    assert _calcular_score(campos) == 55
    assert _calcular_score(recente) == 55


def test_host_video_exige_https_e_cdn_meta():
    assert _host_video_permitido("https://scontent.fbcdn.net/video.mp4")
    assert not _host_video_permitido("http://scontent.fbcdn.net/video.mp4")
    assert not _host_video_permitido("https://127.0.0.1/video.mp4")


def test_video_meta_rejeita_ip_privado(monkeypatch):
    import socket

    def _dns(*_args, **_kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.1", 443))]

    monkeypatch.setattr(socket, "getaddrinfo", _dns)
    with patch("src.worker_qualification.abrir_requisicao_fixada") as get_video:
        with pytest.raises(ValueError, match="não público"):
            _abrir_stream_video("https://scontent.fbcdn.net/video.mp4")

    get_video.assert_not_called()


def test_video_redirect_para_host_nao_permitido_nao_e_seguido(monkeypatch):
    import socket

    redirect = MagicMock()
    redirect.is_redirect = True
    redirect.headers = {"Location": "http://127.0.0.1/private"}

    def _dns(*_args, **_kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", 443))]

    monkeypatch.setattr(socket, "getaddrinfo", _dns)
    with patch("src.worker_qualification.abrir_requisicao_fixada", return_value=redirect) as get_video:
        with pytest.raises(ValueError, match="não é permitido"):
            _abrir_stream_video("https://scontent.fbcdn.net/video.mp4")

    get_video.assert_called_once()
    redirect.close.assert_called_once()


def test_video_download_usa_ip_pinning_sem_segunda_resolucao_dns(monkeypatch):
    import socket

    import requests
    import urllib3.util.connection as conexao_urllib

    consultas: list[str] = []

    def _dns(host, _port, *_args, **_kwargs):
        consultas.append(host)
        if host == "scontent.fbcdn.net":
            ip = "1.1.1.1" if consultas.count("scontent.fbcdn.net") == 1 else "169.254.169.254"
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0))]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (host, 0))]

    destinos: list[str] = []

    def _criar(address, *_args, **_kwargs):
        destinos.append(address[0])
        raise OSError("sem rede")

    monkeypatch.setattr(socket, "getaddrinfo", _dns)
    monkeypatch.setattr(conexao_urllib, "create_connection", _criar)

    with pytest.raises(requests.RequestException):
        _abrir_stream_video("https://scontent.fbcdn.net/video.mp4")

    assert destinos == ["1.1.1.1"]
    assert consultas.count("scontent.fbcdn.net") == 1


def test_video_download_rejeita_dominio_fora_da_allowlist_e_ip_privado_fbsbx(monkeypatch):
    import socket

    with patch("src.worker_qualification.resolver_publico") as resolver:
        with pytest.raises(ValueError, match="não é permitido"):
            _abrir_stream_video("https://cdn.atacante.example/video.mp4")
    resolver.assert_not_called()

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *_args, **_kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.10", 443))],
    )
    with patch("src.worker_qualification.abrir_requisicao_fixada") as get_video:
        with pytest.raises(ValueError, match="não público"):
            _abrir_stream_video("https://video.fbsbx.com/clip.mp4")
    get_video.assert_not_called()


def test_avaliar_oferta_recusa_url_destino_http():
    from src.worker_qualification import avaliar_oferta

    resultado = avaliar_oferta.run(
        {
            "ad_id": "ad-http-1",
            "snapshot": {"link_url": "http://loja.example/produto"},
        }
    )
    assert resultado == {"status": "invalid_destination"}


def test_video_existente_no_r2_calcula_phash_sem_reupload_e_deduplica(monkeypatch):
    import hashlib

    import src.worker_qualification as worker

    for key, val in {
        "CLOUDFLARE_R2_ACCOUNT_ID": "acc",
        "CLOUDFLARE_R2_ACCESS_KEY": "key",
        "CLOUDFLARE_R2_SECRET_KEY": "sec",
        "CLOUDFLARE_R2_BUCKET": "bucket-test",
    }.items():
        monkeypatch.setenv(key, val)

    payload_bytes = b"conteudo-video-mp4-teste"
    expected_sha256 = hashlib.sha256(payload_bytes).hexdigest()
    expected_visual = "1010" * 16

    fake_client = MagicMock()
    fake_response = MagicMock()
    fake_response.headers = {"Content-Length": str(len(payload_bytes))}
    fake_response.raw = MagicMock()
    fake_response.iter_content.return_value = [payload_bytes]
    fake_response.__enter__.return_value = fake_response
    fake_response.__exit__.return_value = False

    captura = MagicMock()
    captura.fechar.return_value = expected_visual

    monkeypatch.setattr(worker, "_criar_cliente_r2", lambda: fake_client)
    monkeypatch.setattr(worker, "_url_video_existente", lambda *_a: "https://cdn.test/videos/ad-99.mp4")
    monkeypatch.setattr(worker, "_hashes_video_existente", lambda _url: (None, None))
    monkeypatch.setattr(worker, "_abrir_stream_video", lambda _url: fake_response)
    monkeypatch.setattr(worker, "CapturaQuadro", lambda: captura)
    monkeypatch.setattr(worker, "ColetorVisao", MagicMock)

    url_r2, digest, visual = _upload_video_r2("https://scontent.fbcdn.net/video.mp4", "ad-99")

    assert url_r2 == "https://cdn.test/videos/ad-99.mp4"
    assert digest == expected_sha256
    assert visual == expected_visual
    fake_client.create_multipart_upload.assert_not_called()
    fake_client.put_object.assert_not_called()

    # Caminho com hashes já persistidos: reaproveita sem baixar novamente
    abrir_mock = MagicMock()
    monkeypatch.setattr(worker, "_hashes_video_existente", lambda _url: (expected_sha256, expected_visual))
    monkeypatch.setattr(worker, "_abrir_stream_video", abrir_mock)

    url_r2_cache, digest_cache, visual_cache = _upload_video_r2("https://scontent.fbcdn.net/video.mp4", "ad-99")
    assert (url_r2_cache, digest_cache, visual_cache) == (
        "https://cdn.test/videos/ad-99.mp4",
        expected_sha256,
        expected_visual,
    )
    abrir_mock.assert_not_called()

    # Verifica que avaliar_oferta executa deduplicação visual com o pHash devolvido
    deve_analisar = MagicMock(return_value=False)
    monkeypatch.setattr(
        worker,
        "_persistir_oferta",
        lambda *_a: {"id": 500, "score": 65, "status_qualificacao": "pendente", "phash_criativo": None},
    )
    monkeypatch.setattr(worker, "_gravar_visao", MagicMock())
    monkeypatch.setattr(worker, "_deve_analisar", deve_analisar)
    monkeypatch.setattr(worker, "_copiar_enriquecimento", lambda *_a: True)

    res = worker.avaliar_oferta.run(
        {
            "ad_archive_id": "ad-99",
            "snapshot": {
                "link_url": "https://loja.example/produto",
                "videos": [{"video_hd_url": "https://scontent.fbcdn.net/video.mp4"}],
            },
        }
    )
    assert res["status"] == "duplicate_creative"
    deve_analisar.assert_called_once_with(expected_sha256, 500, expected_visual)


def test_upload_r2_sem_credenciais_nao_faz_requisicao(monkeypatch):
    for key in (
        "CLOUDFLARE_R2_ACCOUNT_ID",
        "CLOUDFLARE_R2_ACCESS_KEY",
        "CLOUDFLARE_R2_SECRET_KEY",
        "CLOUDFLARE_R2_BUCKET",
    ):
        monkeypatch.delenv(key, raising=False)

    with patch("src.worker_qualification.requests.get") as get_video:
        assert _upload_video_r2(
            "https://scontent.fbcdn.net/video.mp4",
            "ad-123",
        ) == (None, None, None)

    get_video.assert_not_called()


def test_upload_stream_multipart_divide_em_partes(monkeypatch):
    import src.worker_qualification as worker

    monkeypatch.setattr(worker, "R2_MULTIPART_PART_BYTES", 4)
    response = MagicMock()
    response.headers = {}
    response.iter_content.return_value = [b"1234", b"567"]
    client = MagicMock()
    client.create_multipart_upload.return_value = {"UploadId": "upload-1"}
    client.upload_part.side_effect = [{"ETag": "etag-1"}, {"ETag": "etag-2"}]

    digest, visual = _enviar_stream_multipart(client, "bucket", "videos/ad.mp4", response)

    assert [call.kwargs["Body"] for call in client.upload_part.call_args_list] == [
        b"1234",
        b"567",
    ]
    client.complete_multipart_upload.assert_called_once()
    client.abort_multipart_upload.assert_not_called()
    assert digest == hashlib.sha256(b"1234567").hexdigest()
    assert visual is None


def test_persistencia_usa_upsert_e_incrementa_avistamentos(monkeypatch):
    import src.worker_qualification as worker

    mock_conn = MagicMock()
    mock_cursor = MagicMock()
    mock_cursor.fetchone.return_value = {
        "id": 42,
        "score": 55,
        "status_qualificacao": "pendente",
    }
    mock_conn.cursor.return_value.__enter__.return_value = mock_cursor
    mock_pool = MagicMock()
    mock_pool.connection.return_value.__enter__.return_value = mock_conn
    monkeypatch.setattr(worker, "pool_db", mock_pool)

    result = worker._persistir_oferta(
        {
            "url_destino": "https://loja.example/produto",
            "page_id": "page-1",
            "copy_texto": "Copy",
            "tipo_cta": "SHOP_NOW",
        },
        55,
        "https://cdn.example/videos/ad-1.mp4",
        "ab" * 32,
    )

    query, parameters = mock_cursor.execute.call_args.args
    assert "ON CONFLICT (url_destino) DO UPDATE" in query
    assert "vezes_avistado = ofertas.vezes_avistado + 1" in query
    assert "COALESCE(EXCLUDED.phash_criativo, ofertas.phash_criativo)" in query
    assert "COALESCE(EXCLUDED.phash_perceptual, ofertas.phash_perceptual)" in query
    assert "ofertas.fadiga_dias * %(pontos_fadiga)s" in query
    assert "fadiga_dias = 0" in query
    assert parameters["pontos_fadiga"] == 5
    assert parameters["teto_score"] == 100
    assert parameters["score"] == 55
    assert parameters["url_video_r2"] == "https://cdn.example/videos/ad-1.mp4"
    assert parameters["phash_criativo"] == "ab" * 32
    assert result["id"] == 42
    mock_conn.commit.assert_called_once()


def test_score_50_com_video_persistido_despacha_para_ia(monkeypatch, caplog):
    import src.worker_qualification as worker

    payload = {
        "ad_archive_id": "ad-123",
        "ad_delivery_start_time": None,
        "videos": [{"video_hd_url": "https://video.fbcdn.net/ad.mp4"}],
        "snapshot": {
            "link_url": "https://loja.myshopify.com/checkout",
            "cta_type": "LEARN_MORE",
            "body": {"text": "Copy"},
        },
    }
    monkeypatch.setattr(worker, "_upload_video_r2", lambda *_: ("https://cdn.test/video.mp4", None, None))
    monkeypatch.setattr(
        worker,
        "_persistir_oferta",
        lambda *_: {
            "id": 42,
            "score": 55,
            "status_qualificacao": "pendente",
            "vezes_avistado": 2,
            "falhas_ia": 0,
        },
    )
    monkeypatch.setattr(worker, "_url_video_ja_analisada", lambda *_args: False)
    send_task = MagicMock()
    monkeypatch.setattr(worker.app, "send_task", send_task)

    with caplog.at_level(logging.INFO):
        result = avaliar_oferta.run(payload)

    assert result["oferta_id"] == 42
    send_task.assert_called_once_with(
        "src.worker_ia.processar_anuncio_multimodal",
        args=[42, "https://cdn.test/video.mp4", "Copy"],
        queue="ai_multimodal_queue",
    )
    assert "motivo=avistamentos" in caplog.text


def test_primeiro_avistamento_nao_despacha_ia(monkeypatch):
    import src.worker_qualification as worker

    payload = _payload_qualificacao()
    payload["snapshot"]["link_url"] = "https://loja.example/produto"
    monkeypatch.setattr(worker, "_upload_video_r2", lambda *_: ("https://cdn.test/video.mp4", None, None))
    monkeypatch.setattr(
        worker,
        "_persistir_oferta",
        lambda *_: {
            "id": 42,
            "score": 30,
            "status_qualificacao": "pendente",
            "phash_criativo": None,
            "falhas_ia": 0,
            "vezes_avistado": 1,
        },
    )
    send_task = MagicMock()
    monkeypatch.setattr(worker.app, "send_task", send_task)

    result = avaliar_oferta.run(payload)

    assert result["status"] == "qualified"
    send_task.assert_not_called()


def test_trio_despacha_no_primeiro_avistamento(monkeypatch, caplog):
    import src.worker_qualification as worker

    monkeypatch.setattr(worker, "_upload_video_r2", lambda *_: ("https://cdn.test/video.mp4", None, None))
    monkeypatch.setattr(
        worker,
        "_persistir_oferta",
        lambda *_: {
            "id": 42,
            "score": 55,
            "status_qualificacao": "pendente",
            "phash_criativo": None,
            "falhas_ia": 0,
            "vezes_avistado": 1,
        },
    )
    monkeypatch.setattr(worker, "_url_video_ja_analisada", lambda *_args: False)
    send_task = MagicMock()
    monkeypatch.setattr(worker.app, "send_task", send_task)

    with caplog.at_level(logging.INFO):
        result = avaliar_oferta.run(_payload_qualificacao())

    assert result["status"] == "qualified"
    send_task.assert_called_once_with(
        "src.worker_ia.processar_anuncio_multimodal",
        args=[42, "https://cdn.test/video.mp4", "Copy"],
        queue="ai_multimodal_queue",
    )
    assert "motivo=score_55" in caplog.text


def test_score_75_despacha_no_primeiro_avistamento(monkeypatch, caplog):
    import src.worker_qualification as worker

    monkeypatch.setattr(worker, "_calcular_score", lambda *_args: 75)
    monkeypatch.setattr(worker, "_upload_video_r2", lambda *_: ("https://cdn.test/video.mp4", None, None))
    monkeypatch.setattr(
        worker,
        "_persistir_oferta",
        lambda *_: {
            "id": 42,
            "score": 75,
            "status_qualificacao": "pendente",
            "phash_criativo": None,
            "falhas_ia": 0,
            "vezes_avistado": 1,
        },
    )
    monkeypatch.setattr(worker, "_url_video_ja_analisada", lambda *_args: False)
    send_task = MagicMock()
    monkeypatch.setattr(worker.app, "send_task", send_task)

    with caplog.at_level(logging.INFO):
        result = avaliar_oferta.run(_payload_qualificacao())

    assert result["status"] == "qualified"
    send_task.assert_called_once_with(
        "src.worker_ia.processar_anuncio_multimodal",
        args=[42, "https://cdn.test/video.mp4", "Copy"],
        queue="ai_multimodal_queue",
    )
    assert "motivo=score_55" in caplog.text


def test_url_de_video_ja_analisada_nao_despacha_ia(monkeypatch):
    import src.worker_qualification as worker

    monkeypatch.setattr(worker, "_upload_video_r2", lambda *_: ("https://cdn.test/video.mp4", None, None))
    monkeypatch.setattr(
        worker,
        "_persistir_oferta",
        lambda *_: {
            "id": 42,
            "score": 55,
            "status_qualificacao": "pendente",
            "phash_criativo": None,
            "falhas_ia": 0,
            "vezes_avistado": 2,
        },
    )
    cursor = MagicMock()
    cursor.fetchone.return_value = (1,)
    conexao = MagicMock()
    conexao.cursor.return_value.__enter__.return_value = cursor
    pool = MagicMock()
    pool.connection.return_value.__enter__.return_value = conexao
    monkeypatch.setattr(worker, "get_pool", lambda: pool)
    copiar = MagicMock(return_value=True)
    monkeypatch.setattr(worker, "_copiar_enriquecimento", copiar)
    send_task = MagicMock()
    monkeypatch.setattr(worker.app, "send_task", send_task)

    result = avaliar_oferta.run(_payload_qualificacao())

    assert result == {"status": "duplicate_video_url", "oferta_id": 42, "score": 55, "enriquecida": True}
    send_task.assert_not_called()
    copiar.assert_called_once_with(42, "https://cdn.test/video.mp4", None, None)
    consulta, params = cursor.execute.call_args_list[1].args
    assert "url_video_r2 = %(url)s" in consulta
    assert "processando_ia" in consulta
    assert "id < %(id)s" in consulta
    assert "falhas_ia < 5" in consulta
    assert params == {"url": "https://cdn.test/video.mp4", "id": 42}


def test_copiar_enriquecimento_so_conclui_pendente_a_partir_de_irma_concluida(monkeypatch):
    import src.worker_qualification as worker

    cursor = MagicMock()
    cursor.rowcount = 1
    conexao = MagicMock()
    conexao.cursor.return_value.__enter__.return_value = cursor
    pool = MagicMock()
    pool.connection.return_value.__enter__.return_value = conexao
    cursor.fetchone.return_value = {"url_destino": "https://loja.example/produto"}
    monkeypatch.setattr(worker, "qualificar_pagina", MagicMock(return_value=True))
    monkeypatch.setattr(worker, "get_pool", lambda: pool)

    assert worker._copiar_enriquecimento(42, "https://cdn.test/video.mp4", "cd" * 32) is True

    consulta, params = cursor.execute.call_args_list[0].args
    consulta = " ".join(consulta.split())
    assert "destino.status_qualificacao = 'pendente'" in consulta
    assert "status_qualificacao = 'pendente_lp'" in consulta
    assert "AND status_qualificacao = 'concluido'" in consulta
    assert "embedding_analise = origem.embedding_analise" in consulta
    assert "sub_nicho = origem.sub_nicho" in consulta
    assert "LEAST(destino.score + %(bonus)s, %(teto)s)" in consulta
    assert "preco_oferta_estimado" not in consulta
    assert "bit_count(phash_perceptual #" in consulta
    assert "phash_perceptual IS NOT NULL" in consulta
    assert "margem_estimada_pct" not in consulta
    assert params["id"] == 42
    assert params["bonus"] == 25
    assert params["teto"] == 100
    worker.qualificar_pagina.assert_called_once()


def test_copiar_enriquecimento_sem_irma_concluida_nao_conclui(monkeypatch):
    import src.worker_qualification as worker

    cursor = MagicMock()
    cursor.rowcount = 0
    cursor.fetchone.return_value = None
    conexao = MagicMock()
    conexao.cursor.return_value.__enter__.return_value = cursor
    pool = MagicMock()
    pool.connection.return_value.__enter__.return_value = conexao
    monkeypatch.setattr(worker, "get_pool", lambda: pool)

    assert worker._copiar_enriquecimento(42, "https://cdn.test/video.mp4", None) is False


def test_mesmo_digest_concluido_nao_despacha_ia(monkeypatch):
    import src.worker_qualification as worker

    payload = {
        "ad_archive_id": "ad-456",
        "ad_delivery_start_time": None,
        "videos": [{"video_hd_url": "https://video.fbcdn.net/ad.mp4"}],
        "snapshot": {
            "link_url": "https://outra.myshopify.com/checkout",
            "cta_type": "LEARN_MORE",
            "body": {"text": "Copy"},
        },
    }
    digest = "cd" * 32
    monkeypatch.setattr(worker, "_upload_video_r2", lambda *_: ("https://cdn.test/video.mp4", digest, None))
    monkeypatch.setattr(
        worker,
        "_persistir_oferta",
        lambda *_: {"id": 99, "score": 55, "status_qualificacao": "pendente"},
    )
    monkeypatch.setattr(worker, "_deve_analisar", lambda *_args: False)
    copiar = MagicMock(return_value=False)
    monkeypatch.setattr(worker, "_copiar_enriquecimento", copiar)
    send_task = MagicMock()
    monkeypatch.setattr(worker.app, "send_task", send_task)

    result = avaliar_oferta.run(payload)

    assert result["status"] == "duplicate_creative"
    assert result["oferta_id"] == 99
    assert result["enriquecida"] is False
    copiar.assert_called_once_with(99, "https://cdn.test/video.mp4", digest, None)
    send_task.assert_not_called()


def test_recaptura_usa_phash_persistido_para_deduplicar(monkeypatch):
    import src.worker_qualification as worker

    monkeypatch.setattr(worker, "_upload_video_r2", lambda *_: ("https://cdn.test/video.mp4", None, None))
    monkeypatch.setattr(
        worker,
        "_persistir_oferta",
        lambda *_: {
            "id": 99,
            "score": 55,
            "status_qualificacao": "pendente",
            "phash_criativo": "cd" * 32,
            "falhas_ia": 0,
        },
    )
    deve_analisar = MagicMock(return_value=False)
    monkeypatch.setattr(worker, "_deve_analisar", deve_analisar)
    monkeypatch.setattr(worker, "_copiar_enriquecimento", lambda *_args: True)
    send_task = MagicMock()
    monkeypatch.setattr(worker.app, "send_task", send_task)

    result = avaliar_oferta.run(_payload_qualificacao())

    assert result == {"status": "duplicate_creative", "oferta_id": 99, "score": 55, "enriquecida": True}
    deve_analisar.assert_called_once_with("cd" * 32, 99, None)
    send_task.assert_not_called()


@pytest.mark.parametrize(
    ("status", "falhas_ia"),
    [("concluido", 0), ("processando_ia", 0), ("pendente", 3)],
)
def test_oferta_nao_e_redespachada_quando_nao_esta_elegivel(monkeypatch, status, falhas_ia):
    import src.worker_qualification as worker

    monkeypatch.setattr(worker, "_upload_video_r2", lambda *_: ("https://cdn.test/video.mp4", None, None))
    monkeypatch.setattr(
        worker,
        "_persistir_oferta",
        lambda *_: {
            "id": 42,
            "score": 55,
            "status_qualificacao": status,
            "phash_criativo": None,
            "falhas_ia": falhas_ia,
        },
    )
    send_task = MagicMock()
    monkeypatch.setattr(worker.app, "send_task", send_task)

    result = avaliar_oferta.run(_payload_qualificacao())

    assert result["status"] == "qualified"
    send_task.assert_not_called()


def test_pode_despachar_ia_libera_apos_espera_com_teto():
    agora = datetime(2026, 10, 24, tzinfo=timezone.utc)

    assert _pode_despachar_ia({"falhas_ia": 3, "falhas_ia_em": agora - timedelta(days=8)}, agora) is True
    assert _pode_despachar_ia({"falhas_ia": 3, "falhas_ia_em": agora - timedelta(days=1)}, agora) is False
    assert _pode_despachar_ia({"falhas_ia": 5, "falhas_ia_em": agora - timedelta(days=30)}, agora) is False
    assert _pode_despachar_ia({"falhas_ia": 0, "falhas_ia_em": None}, agora) is True
    assert _pode_despachar_ia({"falhas_ia": 3, "falhas_ia_em": None}, agora) is False


def test_oferta_pendente_mais_antiga_nao_despacha_ia(monkeypatch):
    import src.worker_qualification as worker

    payload = {
        "ad_archive_id": "ad-789",
        "ad_delivery_start_time": None,
        "videos": [{"video_hd_url": "https://video.fbcdn.net/ad.mp4"}],
        "snapshot": {
            "link_url": "https://terceira.myshopify.com/checkout",
            "cta_type": "LEARN_MORE",
            "body": {"text": "Copy"},
        },
    }
    digest = "ab" * 32
    monkeypatch.setattr(worker, "_upload_video_r2", lambda *_: ("https://cdn.test/video.mp4", digest, None))
    monkeypatch.setattr(
        worker,
        "_persistir_oferta",
        lambda *_: {"id": 99, "score": 55, "status_qualificacao": "pendente"},
    )
    cursor = MagicMock()
    cursor.fetchone.return_value = {
        "id": 10,
        "score": 55,
        "status_qualificacao": "pendente",
        "url_video_r2": "https://cdn.test/antiga.mp4",
    }
    conexao = MagicMock()
    conexao.cursor.return_value.__enter__.return_value = cursor
    pool = MagicMock()
    pool.connection.return_value.__enter__.return_value = conexao
    monkeypatch.setattr(worker, "get_pool", lambda: pool)
    monkeypatch.setattr(worker, "_copiar_enriquecimento", lambda *_args: False)
    send_task = MagicMock()
    monkeypatch.setattr(worker.app, "send_task", send_task)

    result = avaliar_oferta.run(payload)

    assert result["status"] == "duplicate_creative"
    assert result["oferta_id"] == 99
    send_task.assert_not_called()
    lock_sql = cursor.execute.call_args_list[0].args[0]
    consulta = cursor.execute.call_args_list[1].args[0]
    assert "pg_advisory_xact_lock" in lock_sql
    assert "processando_ia" in consulta
    assert "score >= 50" in consulta
    assert cursor.execute.call_args_list[1].args[1] == {
        "phash": digest,
        "visual": None,
        "limiar": 8,
        "id": 99,
    }
    assert "bit_count" in consulta
    assert "phash_criativo = %(phash)s" in consulta


def _payload_qualificacao():
    return {
        "ad_archive_id": "ad-456",
        "ad_delivery_start_time": None,
        "videos": [{"video_hd_url": "https://video.fbcdn.net/ad.mp4"}],
        "snapshot": {
            "link_url": "https://loja.myshopify.com/checkout",
            "cta_type": "LEARN_MORE",
            "body": {"text": "Copy"},
        },
    }


def _falha_na_persistencia(monkeypatch):
    import src.worker_qualification as worker

    monkeypatch.setattr(worker, "_upload_video_r2", lambda *_args: (None, None, None))

    def _falha(*_args, **_kwargs):
        raise RuntimeError("banco fora")

    monkeypatch.setattr(worker, "_persistir_oferta", _falha)
    send_task = MagicMock()
    monkeypatch.setattr(worker.app, "send_task", send_task)
    return send_task


def test_qualificacao_descarta_na_ultima_tentativa(monkeypatch, caplog):
    send_task = _falha_na_persistencia(monkeypatch)
    avaliar_oferta.push_request(retries=3)
    try:
        with caplog.at_level(logging.ERROR):
            result = avaliar_oferta.run(_payload_qualificacao())
    finally:
        avaliar_oferta.pop_request()

    assert result["status"] == "discarded"
    assert result["ad_id"] == "ad-456"
    assert result["url_destino"] == "https://loja.myshopify.com/checkout"
    assert result["motivo"] == "RuntimeError"
    assert "ad-456" in caplog.text
    assert "https://loja.myshopify.com/checkout" in caplog.text
    send_task.assert_not_called()


def test_qualificacao_retenta_antes_do_descarte(monkeypatch):
    send_task = _falha_na_persistencia(monkeypatch)
    monkeypatch.setattr(avaliar_oferta, "retry", MagicMock(side_effect=Retry("retry")))
    avaliar_oferta.push_request(retries=0)
    try:
        with pytest.raises(Retry):
            avaliar_oferta.run(_payload_qualificacao())
    finally:
        avaliar_oferta.pop_request()

    avaliar_oferta.retry.assert_called_once()
    send_task.assert_not_called()


def _campos(url, cta="Comprar agora", video="https://video.fbcdn.net/ad.mp4"):
    return {"video_url": video, "tipo_cta": cta, "url_destino": url}


def test_loja_com_dominio_proprio_e_path_de_produto_pontua():
    assert _calcular_score(_campos("https://www.sallve.com.br/products/spray-corporal")) == 55
    assert _calcular_score(_campos("https://loja.exemplo.com.br/produto/serum-c")) == 55


def test_ver_detalhes_conta_como_cta_comercial():
    assert _calcular_score(_campos("https://www.losskin.com.br/products/kit", cta="Ver detalhes")) == 55


def test_bilheteria_e_evento_zeram_o_score():
    assert _calcular_score(_campos("https://checkout2.bilheteriadigital.com/vintage-culture")) == 0
    assert _calcular_score(_campos("https://www.ticketsports.com.br/e/corrida")) == 0
    assert _calcular_score(_campos("https://www.sympla.com.br/evento/x")) == 0


def test_perfil_social_e_marketplace_ficam_no_teto_baixo():
    assert _calcular_score(_campos("https://instagram.com/dra.fulana", cta="Acessar o perfil do Instagram")) == 10
    assert _calcular_score(_campos("https://wa.me/5511999999999")) == 10
    assert _calcular_score(_campos("https://lista.mercadolivre.com.br/_CustId_1")) == 10


def test_checkout_generico_sem_loja_nao_pontua_como_loja():
    assert _calcular_score(_campos("https://pagina.exemplo.com/checkout")) == 30


def test_reprocesso_funil_descarta_evento_e_escolhe_as_melhores():
    from src.reprocesso_funil import reclassificar

    linhas = [
        {
            "id": 1,
            "url_destino": "https://checkout2.bilheteriadigital.com/x",
            "tipo_cta": "Comprar agora",
            "url_video_r2": "https://r2/x.mp4",
            "score": 55,
        },
        {
            "id": 2,
            "url_destino": "https://loja.exemplo.com/products/a",
            "tipo_cta": "Comprar agora",
            "url_video_r2": "https://r2/a.mp4",
            "score": 30,
        },
        {
            "id": 3,
            "url_destino": "https://instagram.com/perfil",
            "tipo_cta": "Saiba mais",
            "url_video_r2": "https://r2/b.mp4",
            "score": 30,
        },
        {
            "id": 4,
            "url_destino": "https://loja.exemplo.com/products/b",
            "tipo_cta": "Comprar agora",
            "url_video_r2": None,
            "score": 15,
        },
    ]
    plano = reclassificar(linhas, lote=5)
    assert plano["descartar"] == [1]
    assert [linha["id"] for linha in plano["despachar"]] == [2]
    assert plano["novos_scores"][2] == 55
    assert plano["novos_scores"][3] == 10
    assert plano["elegiveis"] == 1


def test_lote_revisao_respeita_padrao_e_variavel_de_ambiente(monkeypatch):
    from src import worker_qualification as wq

    monkeypatch.delenv("LOTE_REVISAO_CONCLUIDAS", raising=False)
    assert wq._lote_revisao() == 5

    monkeypatch.setenv("LOTE_REVISAO_CONCLUIDAS", "3")
    assert wq._lote_revisao() == 3

    monkeypatch.setenv("LOTE_REVISAO_CONCLUIDAS", "0")
    assert wq._lote_revisao() == 1

    monkeypatch.setenv("LOTE_REVISAO_CONCLUIDAS", "invalido")
    assert wq._lote_revisao() == 5


def test_on_conflict_url_destino_incrementa_vezes_visto():
    import inspect

    from src import worker_qualification as wq

    fonte = inspect.getsource(wq._persistir_oferta)
    assert "ON CONFLICT (url_destino) DO UPDATE" in fonte
    assert "vezes_visto = COALESCE(ofertas.vezes_visto, 1) + 1" in fonte


def test_ativar_sourcing_http_false_bloqueia_chamadas_em_revisar_concluidas_e_fornecedores(monkeypatch):
    from unittest.mock import MagicMock

    from src import worker_qualification as wq

    monkeypatch.delenv("ATIVAR_SOURCING_HTTP", raising=False)
    chamou_fornecedor = []
    monkeypatch.setattr(wq, "ids_para_agrupar", lambda _cur, _lim: [])
    monkeypatch.setattr(wq, "listar_precos_ausentes", lambda _cur, _lim: [])
    monkeypatch.setattr(wq, "listar_sem_fornecedor", lambda _cur, _lim: chamou_fornecedor.append("listar") or [])
    monkeypatch.setattr(wq, "aplicar_fornecedor", lambda _conn, _linha: chamou_fornecedor.append("aplicar") or True)

    cursor = MagicMock()
    conn = MagicMock()
    conn.cursor.return_value.__enter__.return_value = cursor
    pool = MagicMock()
    pool.connection.return_value.__enter__.return_value = conn
    monkeypatch.setattr(wq, "get_pool", lambda: pool)

    res = wq.revisar_concluidas()
    assert res["fornecedores_consultados"] == 0
    assert chamou_fornecedor == []

    res_rev = wq.revisar_fornecedores()
    assert res_rev == {"lidos": 0, "fila": 0, "status": "desativado"}


def test_calcular_score_penaliza_listagens_buscas_e_afiliados_mas_preserva_produto_em_colecao():
    from src.worker_qualification import TETO_SEM_LOJA, _calcular_score

    def _base(url: str) -> dict:
        return {
            "url_destino": url,
            "video_url": "https://video.fbcdn.net/v/teste.mp4",
            "tipo_cta": "Comprar agora",
        }

    ruidos = [
        "https://loja.exemplo.com.br/collections/brincos",
        "https://loja.exemplo.com.br/colecoes/verao",
        "https://loja.exemplo.com.br/search/?q=MAXI",
        "https://loja.exemplo.com.br/search?q=MAXI",
        "https://loja.exemplo.com.br/busca?q=brinco",
        "https://loja.exemplo.com.br/categoria/joias",
        "https://loja.exemplo.com.br/categorias/pet",
        "https://loja.exemplo.com.br/category/beauty",
        "https://minhaloja.myshopify.com/collections/brincos",
        "https://amzn.to/3xyz123",
        "https://shope.ee/9abc456",
        "https://s.click.aliexpress.com/e/_dAbCdEf",
        "https://meli.la/1AbCdEf",
        "https://linktr.ee/lojateste",
        "https://www.tiktok.com/@lojateste/video/123",
    ]
    for url in ruidos:
        assert _calcular_score(_base(url)) <= TETO_SEM_LOJA, url

    assert _calcular_score(_base("https://loja.exemplo.com.br/collections/verao/products/argola")) == 55
    assert _calcular_score(_base("https://minhaloja.myshopify.com/collections/verao/products/argola")) == 55
