import json
import os
import socket
import sys
from unittest.mock import MagicMock, patch

import pytest
from celery.exceptions import Retry
from google.genai.errors import ClientError

# Adiciona a raiz ao path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))


def _passthrough_task(*decorator_args, **_decorator_kwargs):
    def decorator(fun):
        return fun

    if decorator_args and callable(decorator_args[0]):
        return decorator_args[0]
    return decorator


_celery_app = MagicMock()
_celery_app.task.side_effect = _passthrough_task

# Mock do Celery, BD e Gemini antes da importação para evitar erros de ambiente
with (
    patch("core.celery_app.app", _celery_app),
    patch("psycopg_pool.ConnectionPool"),
    patch("google.genai.Client"),
):
    from src.worker_ia import (
        _baixar_video_temporario,
        _enquadrar_nicho,
        _hash_texto_embedding,
        _texto_do_angulo,
        _texto_embedding,
        instrucao_angulo,
        instrucao_sistema,
        persistir_resultado_ia,
    )

VIDEO_R2_URL = "https://account.r2.cloudflarestorage.com/video.mp4"


def _assert_dead_letter(send_task, *, com_analise: bool) -> None:
    """Falha definitiva não publica mais na fila órfã ai_dead_letter do Redis."""
    _ = com_analise
    send_task.assert_not_called()


def _dns(ip: str):
    def resolve(*_args, **_kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443))]

    return resolve


def test_enquadrar_nicho_guarda_texto_livre_em_outros():
    canonico = _enquadrar_nicho({"nicho": "  pet "})
    assert canonico["nicho"] == "Pet"
    assert canonico["sub_nicho"] is None

    livre = _enquadrar_nicho({"nicho": "Pet Shop"})
    assert livre["nicho"] == "Outros"
    assert livre["sub_nicho"] == "Pet Shop"


def _dados_analise():
    return {
        "transcricao_video": "Texto transcrito",
        "gancho_3s": "Abertura rápida",
        "nicho": "Saúde e Beleza",
        "gatilho_mental": "Escassez",
        "tipo_angulo": "demonstracao",
        "objecoes_quebradas": ["Caro"],
        "angulos_alternativos": [],
        "termos_busca": ["serum facial"],
        "nivel_risco": "baixo",
        "alertas_risco": [],
    }


def _pool(monkeypatch, cursor):
    import src.worker_ia as worker

    connection = MagicMock()
    connection.cursor.return_value.__enter__.return_value = cursor
    pool = MagicMock()
    pool.connection.return_value.__enter__.return_value = connection
    monkeypatch.setattr(worker, "pool_db", pool)
    return connection


@patch("src.worker_ia.pool_db")
def test_persistir_resultado_ia_mock(mock_pool_db):
    """Simula o pool do PostgreSQL e valida a execução da query de update."""
    # Configura mocks para connection() e cursor()
    mock_conn = MagicMock()
    mock_cursor = MagicMock()

    # Simula o comportamento dos context managers (with...)
    mock_pool_db.connection.return_value.__enter__.return_value = mock_conn
    mock_conn.cursor.return_value.__enter__.return_value = mock_cursor

    dados_mock = {
        "transcricao_video": "Texto transcrito",
        "gancho_3s": "Abertura rápida",
        "nicho": "Saúde e Beleza",
        "gatilho_mental": "Escassez",
        "tipo_angulo": "demonstracao",
        "preco_oferta_estimado": 99.90,
        "preco_moeda": "BRL",
        "margem_estimada_pct": 60,
        "objecoes_quebradas": ["Caro"],
        "angulos_alternativos": [],
    }
    embedding_mock = [0.15, -0.02, 0.88]
    mock_cursor.rowcount = 1
    mock_cursor.fetchall.return_value = []

    # Executa a função
    persisted = persistir_resultado_ia(
        oferta_id=42,
        dados=dados_mock,
        embedding=embedding_mock,
        token="token-1",
    )
    assert persisted is True

    # Asserções principais: garante que execute() e commit() foram chamados
    assert mock_cursor.execute.called, "O cursor.execute não foi chamado."
    assert mock_conn.commit.called, "O conn.commit não foi chamado."

    # A consulta de preço antecede o UPDATE. Os parâmetros ficam na gravação.
    chamadas_update = [
        chamada.args
        for chamada in mock_cursor.execute.call_args_list
        if "custo_tokens_ia = %(custo)s" in chamada.args[0]
    ]
    assert len(chamadas_update) == 1
    args_chamada = chamadas_update[0]
    parametros_sql = args_chamada[1]

    assert parametros_sql["id"] == 42
    assert parametros_sql["nicho"] == "Saúde e Beleza"
    assert parametros_sql["tipo_angulo"] == "demonstracao"
    assert "tipo_angulo = %(tipo_angulo)s" in args_chamada[0]
    assert parametros_sql["sub_nicho"] is None
    assert "sub_nicho = %(sub_nicho)s" in args_chamada[0]
    assert parametros_sql["preco"] == 99.90
    assert parametros_sql["moeda"] == "BRL"
    assert parametros_sql["angulos"] == "[]"
    assert "preco_moeda = %(moeda)s" in args_chamada[0]
    assert parametros_sql["embedding"] == "[0.15,-0.02,0.88]"
    assert parametros_sql["embedding_texto_hash"] == _hash_texto_embedding(_texto_embedding(dados_mock))
    assert parametros_sql["token"] == "token-1"
    assert parametros_sql["bonus"] == 25
    assert parametros_sql["teto"] == 100
    assert "processamento_token = %(token)s" in args_chamada[0]
    assert "custo_tokens_ia = %(custo)s" in args_chamada[0]
    assert "analise_concluida_em = CURRENT_TIMESTAMP" in args_chamada[0]
    assert parametros_sql["custo"] is None
    assert parametros_sql["modelo"] == "gemini-3.8-flash"
    assert parametros_sql["versao_preco"] is None


@patch("src.worker_ia.requests.get")
def test_baixar_video_limite_excedido_remove_arquivo_temporario(mock_get, tmp_path, monkeypatch):
    import src.worker_ia as worker_ia

    monkeypatch.setattr(worker_ia.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(worker_ia, "MAX_VIDEO_BYTES", 2)
    monkeypatch.setattr(worker_ia.socket, "getaddrinfo", _dns("1.1.1.1"))
    response = MagicMock()
    response.is_redirect = False
    response.__enter__.return_value = response
    response.iter_content.return_value = [b"video"]
    mock_get.return_value = response

    with pytest.raises(ValueError, match="limite máximo seguro"):
        _baixar_video_temporario(VIDEO_R2_URL)

    assert list(tmp_path.iterdir()) == []
    assert mock_get.call_args.kwargs["allow_redirects"] is False


def test_pool_nao_e_criado_na_importacao():
    import src.worker_ia as worker

    assert worker.pool_db is None


def test_reserva_grava_token_exclusivo(monkeypatch):
    import src.worker_ia as worker

    cursor = MagicMock()
    cursor.fetchone.return_value = {"id": 7}
    _pool(monkeypatch, cursor)

    status, remaining, token = worker._reservar_oferta_para_processamento(7)

    query, params = cursor.execute.call_args.args
    assert status == "reserved"
    assert remaining == 0
    assert token in params
    assert "processamento_token = %s" in query


def test_liberacao_exige_o_token_da_execucao(monkeypatch):
    import src.worker_ia as worker

    cursor = MagicMock()
    _pool(monkeypatch, cursor)

    worker._liberar_reserva_erro(7, "token-1")

    query, params = cursor.execute.call_args.args
    assert "processamento_token = %(token)s" in query
    assert "falhas_ia = falhas_ia + %(incremento)s" in query
    assert params == {"incremento": 0, "id": 7, "token": "token-1"}


def test_persistencia_descarta_lease_obsoleto(monkeypatch):
    import src.worker_ia as worker

    cursor = MagicMock()
    cursor.rowcount = 0
    _pool(monkeypatch, cursor)

    persisted = worker.persistir_resultado_ia(7, _dados_analise(), [0.1], "token-antigo")

    assert persisted is False


def test_processamento_descarta_resultado_de_lease_obsoleto(monkeypatch):
    import src.worker_ia as worker

    monkeypatch.setattr(
        worker,
        "_reservar_oferta_para_processamento",
        lambda _oferta_id: ("reserved", 0, "token-1"),
    )
    monkeypatch.setattr(worker, "_baixar_video_temporario", lambda _url: "/tmp/video-inexistente.mp4")
    upload = MagicMock()
    upload.name = "files/video"
    upload.uri = "https://generativelanguage.googleapis.com/v1beta/files/video"
    upload.mime_type = "video/mp4"
    monkeypatch.setattr(worker.cliente_ia.files, "upload", lambda **_kwargs: upload)
    monkeypatch.setattr(worker, "_aguardar_upload_ativo", lambda video: video)
    resposta = MagicMock()
    resposta.text = json.dumps(_dados_analise())
    monkeypatch.setattr(worker.cliente_ia.models, "generate_content", lambda **_kwargs: resposta)
    embedding = MagicMock()
    embedding.embeddings = [MagicMock(values=[0.1] * 768)]
    monkeypatch.setattr(worker, "_embedding_em_cache", lambda *_args: None)
    monkeypatch.setattr(worker.cliente_ia.models, "embed_content", lambda **_kwargs: embedding)
    monkeypatch.setattr(worker.cliente_ia.files, "delete", lambda **_kwargs: None)
    persist = MagicMock(return_value=False)
    monkeypatch.setattr(worker, "persistir_resultado_ia", persist)

    result = worker.processar_anuncio_multimodal(MagicMock(), 7, VIDEO_R2_URL, "copy")

    assert result == {"status": "stale_lease", "oferta_id": 7}
    assert persist.call_args.args[3] == "token-1"


def test_embedding_com_tamanho_errado_vai_para_dlq(monkeypatch):
    import src.worker_ia as worker

    monkeypatch.setattr(
        worker,
        "_reservar_oferta_para_processamento",
        lambda _oferta_id: ("reserved", 0, "token-1"),
    )
    monkeypatch.setattr(worker, "_baixar_video_temporario", lambda _url: "/tmp/video-inexistente.mp4")
    upload = MagicMock()
    upload.name = "files/video"
    upload.uri = "https://generativelanguage.googleapis.com/v1beta/files/video"
    upload.mime_type = "video/mp4"
    monkeypatch.setattr(worker.cliente_ia.files, "upload", lambda **_kwargs: upload)
    monkeypatch.setattr(worker, "_aguardar_upload_ativo", lambda video: video)
    resposta = MagicMock()
    resposta.text = json.dumps(_dados_analise())
    monkeypatch.setattr(worker.cliente_ia.models, "generate_content", lambda **_kwargs: resposta)
    embedding = MagicMock()
    embedding.embeddings = [MagicMock(values=[0.1, 0.2])]
    monkeypatch.setattr(worker, "_embedding_em_cache", lambda *_args: None)
    monkeypatch.setattr(worker.cliente_ia.models, "embed_content", lambda **_kwargs: embedding)
    monkeypatch.setattr(worker.cliente_ia.files, "delete", lambda **_kwargs: None)
    monkeypatch.setattr(worker, "_liberar_reserva_erro", MagicMock())
    send_task = MagicMock()
    monkeypatch.setattr(worker.app, "send_task", send_task)
    task_self = MagicMock()
    task_self.request.retries = 0
    task_self.max_retries = 3

    result = worker.processar_anuncio_multimodal(task_self, 7, VIDEO_R2_URL, "copy")

    assert result == {"status": "dead_letter", "oferta_id": 7}
    task_self.retry.assert_not_called()
    _assert_dead_letter(send_task, com_analise=True)


def test_falha_no_embedding_apos_geracao_retry_leva_a_analise(monkeypatch):
    import src.worker_ia as worker

    monkeypatch.setattr(
        worker,
        "_reservar_oferta_para_processamento",
        lambda _oferta_id: ("reserved", 0, "token-1"),
    )
    monkeypatch.setattr(worker, "_baixar_video_temporario", lambda _url: "/tmp/video-inexistente.mp4")
    upload = MagicMock()
    upload.name = "files/video"
    monkeypatch.setattr(worker.cliente_ia.files, "upload", lambda **_kwargs: upload)
    monkeypatch.setattr(worker, "_aguardar_upload_ativo", lambda video: video)
    monkeypatch.setattr(worker, "_parte_video", lambda _video: "video")
    resposta = MagicMock()
    resposta.text = json.dumps(_dados_analise())
    monkeypatch.setattr(worker.cliente_ia.models, "generate_content", lambda **_kwargs: resposta)
    monkeypatch.setattr(worker, "_embedding_em_cache", lambda *_args: None)

    def _quota(**_kwargs):
        raise ClientError(429, {"error": {"message": "quota"}})

    monkeypatch.setattr(worker.cliente_ia.models, "embed_content", _quota)
    monkeypatch.setattr(worker.cliente_ia.files, "delete", lambda **_kwargs: None)
    monkeypatch.setattr(worker, "_liberar_reserva_erro", MagicMock())
    task_self = MagicMock()
    task_self.request.retries = 0
    task_self.max_retries = 3
    task_self.retry.side_effect = Retry("retry")

    with pytest.raises(Retry):
        worker.processar_anuncio_multimodal(task_self, 7, VIDEO_R2_URL, "copy")

    analise = task_self.retry.call_args.kwargs["kwargs"]["analise"]
    assert analise["nicho"] == "Saúde e Beleza"
    worker._liberar_reserva_erro.assert_called_once_with(7, "token-1", False)


def test_retry_com_analise_nao_baixa_nem_chama_gemini(monkeypatch):
    import src.worker_ia as worker

    monkeypatch.setattr(
        worker,
        "_reservar_oferta_para_processamento",
        lambda _oferta_id: ("reserved", 0, "token-1"),
    )
    baixar = MagicMock()
    upload = MagicMock()
    gerar = MagicMock()
    monkeypatch.setattr(worker, "_baixar_video_temporario", baixar)
    monkeypatch.setattr(worker.cliente_ia.files, "upload", upload)
    monkeypatch.setattr(worker.cliente_ia.models, "generate_content", gerar)
    monkeypatch.setattr(worker, "_obter_vetor_embedding", lambda *_args: [0.1] * 768)
    persist = MagicMock(return_value=True)
    monkeypatch.setattr(worker, "persistir_resultado_ia", persist)

    result = worker.processar_anuncio_multimodal(MagicMock(), 7, VIDEO_R2_URL, "copy", analise=_dados_analise())

    assert result["nicho"] == "Saúde e Beleza"
    baixar.assert_not_called()
    upload.assert_not_called()
    gerar.assert_not_called()
    assert persist.call_args.args[3] == "token-1"


def test_falha_antes_da_geracao_faz_retry_sem_analise(monkeypatch):
    import src.worker_ia as worker

    monkeypatch.setattr(
        worker,
        "_reservar_oferta_para_processamento",
        lambda _oferta_id: ("reserved", 0, "token-1"),
    )

    def _falha(_url):
        raise RuntimeError("falha no download")

    monkeypatch.setattr(worker, "_baixar_video_temporario", _falha)
    monkeypatch.setattr(worker, "_liberar_reserva_erro", MagicMock())
    task_self = MagicMock()
    task_self.request.retries = 0
    task_self.max_retries = 3
    task_self.retry.side_effect = Retry("retry")

    with pytest.raises(Retry):
        worker.processar_anuncio_multimodal(task_self, 7, VIDEO_R2_URL, "copy")

    assert "kwargs" not in task_self.retry.call_args.kwargs


def test_parte_video_recorta_os_primeiros_30_segundos():
    import src.worker_ia as worker

    arquivo = MagicMock()
    arquivo.uri = "https://generativelanguage.googleapis.com/v1beta/files/abc"
    arquivo.mime_type = ""

    parte = worker._parte_video(arquivo)

    assert parte.video_metadata.start_offset == "0s"
    assert parte.video_metadata.end_offset == "30s"
    assert parte.file_data.file_uri == arquivo.uri
    assert parte.file_data.mime_type == "video/mp4"


def test_config_geracao_desliga_thinking():
    import src.worker_ia as worker

    config = worker._config_geracao()

    assert config.thinking_config.thinking_budget == 0


def test_registrar_uso_tokens_le_os_contadores(caplog):
    import logging

    import src.worker_ia as worker

    resposta = MagicMock()
    resposta.usage_metadata.prompt_token_count = 120
    resposta.usage_metadata.candidates_token_count = 40
    resposta.usage_metadata.total_token_count = 160

    with caplog.at_level(logging.INFO):
        worker._registrar_uso_tokens(7, resposta)

    assert "Consumo Gemini: prompt=120, completion=40, total=160 tokens." in caplog.text


def test_erro_libera_somente_o_token_da_execucao(monkeypatch):
    import src.worker_ia as worker

    monkeypatch.setattr(
        worker,
        "_reservar_oferta_para_processamento",
        lambda _oferta_id: ("reserved", 0, "token-1"),
    )

    def _falha(_url):
        raise RuntimeError("falha no download")

    monkeypatch.setattr(worker, "_baixar_video_temporario", _falha)
    liberar = MagicMock()
    monkeypatch.setattr(worker, "_liberar_reserva_erro", liberar)
    task_self = MagicMock()
    task_self.request.retries = 0
    task_self.max_retries = 3
    task_self.retry.side_effect = Retry("retry")

    with pytest.raises(Retry):
        worker.processar_anuncio_multimodal(task_self, 7, VIDEO_R2_URL, "copy")

    liberar.assert_called_once_with(7, "token-1", False)
    task_self.retry.assert_called_once()


def test_value_error_vai_para_dlq_sem_retry(monkeypatch):
    import src.worker_ia as worker

    monkeypatch.setattr(
        worker,
        "_reservar_oferta_para_processamento",
        lambda _oferta_id: ("reserved", 0, "token-1"),
    )

    def _falha(_url):
        raise ValueError("vídeo inválido")

    monkeypatch.setattr(worker, "_baixar_video_temporario", _falha)
    monkeypatch.setattr(worker, "_liberar_reserva_erro", MagicMock())
    send_task = MagicMock()
    monkeypatch.setattr(worker.app, "send_task", send_task)
    task_self = MagicMock()
    task_self.request.retries = 0
    task_self.max_retries = 3

    result = worker.processar_anuncio_multimodal(task_self, 7, VIDEO_R2_URL, "copy")

    assert result == {"status": "dead_letter", "oferta_id": 7}
    chamada = worker._liberar_reserva_erro.call_args
    assert chamada.args[:3] == (7, "token-1", True)
    assert isinstance(chamada.args[3], dict)
    task_self.retry.assert_not_called()
    _assert_dead_letter(send_task, com_analise=False)


def test_client_error_400_vai_para_dlq_sem_retry(monkeypatch):
    import src.worker_ia as worker

    monkeypatch.setattr(
        worker,
        "_reservar_oferta_para_processamento",
        lambda _oferta_id: ("reserved", 0, "token-1"),
    )

    def _falha(_url):
        raise ClientError(400, {"error": {"message": "pedido invalido"}})

    monkeypatch.setattr(worker, "_baixar_video_temporario", _falha)
    monkeypatch.setattr(worker, "_liberar_reserva_erro", MagicMock())
    send_task = MagicMock()
    monkeypatch.setattr(worker.app, "send_task", send_task)
    task_self = MagicMock()
    task_self.request.retries = 0
    task_self.max_retries = 3

    result = worker.processar_anuncio_multimodal(task_self, 7, VIDEO_R2_URL, "copy")

    assert result == {"status": "dead_letter", "oferta_id": 7}
    task_self.retry.assert_not_called()
    _assert_dead_letter(send_task, com_analise=False)


def test_client_error_429_faz_retry(monkeypatch):
    import src.worker_ia as worker

    monkeypatch.setattr(
        worker,
        "_reservar_oferta_para_processamento",
        lambda _oferta_id: ("reserved", 0, "token-1"),
    )

    def _falha(_url):
        raise ClientError(429, {"error": {"message": "quota"}})

    monkeypatch.setattr(worker, "_baixar_video_temporario", _falha)
    monkeypatch.setattr(worker, "_liberar_reserva_erro", MagicMock())
    task_self = MagicMock()
    task_self.request.retries = 0
    task_self.max_retries = 3
    task_self.retry.side_effect = Retry("retry")

    with pytest.raises(Retry):
        worker.processar_anuncio_multimodal(task_self, 7, VIDEO_R2_URL, "copy")

    worker._liberar_reserva_erro.assert_called_once_with(7, "token-1", False)
    task_self.retry.assert_called_once()


def test_timeout_na_file_api_faz_retry_em_vez_de_dlq(monkeypatch):
    import src.worker_ia as worker

    monkeypatch.setattr(
        worker,
        "_reservar_oferta_para_processamento",
        lambda _oferta_id: ("reserved", 0, "token-1"),
    )

    def _falha(_url):
        raise TimeoutError("A File API excedeu o limite de 90s.")

    monkeypatch.setattr(worker, "_baixar_video_temporario", _falha)
    monkeypatch.setattr(worker, "_liberar_reserva_erro", MagicMock())
    task_self = MagicMock()
    task_self.request.retries = 0
    task_self.max_retries = 3
    task_self.retry.side_effect = Retry("retry")

    with pytest.raises(Retry):
        worker.processar_anuncio_multimodal(task_self, 7, VIDEO_R2_URL, "copy")

    worker._liberar_reserva_erro.assert_called_once_with(7, "token-1", False)
    task_self.retry.assert_called_once()


@pytest.mark.parametrize(
    "erro",
    [
        ClientError(403, {"error": {"message": "permission denied"}}),
        ClientError(404, {"error": {"message": "model not found"}}),
        ClientError(400, {"error": {"message": "API key not valid"}}),
    ],
)
def test_erro_de_configuracao_nao_penaliza_a_oferta(monkeypatch, erro):
    import src.worker_ia as worker

    monkeypatch.setattr(
        worker,
        "_reservar_oferta_para_processamento",
        lambda _oferta_id: ("reserved", 0, "token-1"),
    )

    def _falha(_url):
        raise erro

    monkeypatch.setattr(worker, "_baixar_video_temporario", _falha)
    monkeypatch.setattr(worker, "_liberar_reserva_erro", MagicMock())
    send_task = MagicMock()
    monkeypatch.setattr(worker.app, "send_task", send_task)
    task_self = MagicMock()
    task_self.request.retries = 0
    task_self.max_retries = 3

    result = worker.processar_anuncio_multimodal(task_self, 7, VIDEO_R2_URL, "copy")

    assert result == {"status": "config_error", "oferta_id": 7}
    worker._liberar_reserva_erro.assert_called_once_with(7, "token-1", False)
    task_self.retry.assert_not_called()
    send_task.assert_not_called()


def test_client_error_400_sem_api_key_continua_permanente(monkeypatch):
    import src.worker_ia as worker

    monkeypatch.setattr(
        worker,
        "_reservar_oferta_para_processamento",
        lambda _oferta_id: ("reserved", 0, "token-1"),
    )

    def _falha(_url):
        raise ClientError(400, {"error": {"message": "pedido invalido"}})

    monkeypatch.setattr(worker, "_baixar_video_temporario", _falha)
    monkeypatch.setattr(worker, "_liberar_reserva_erro", MagicMock())
    send_task = MagicMock()
    monkeypatch.setattr(worker.app, "send_task", send_task)
    task_self = MagicMock()
    task_self.request.retries = 0
    task_self.max_retries = 3

    result = worker.processar_anuncio_multimodal(task_self, 7, VIDEO_R2_URL, "copy")

    assert result == {"status": "dead_letter", "oferta_id": 7}
    chamada = worker._liberar_reserva_erro.call_args
    assert chamada.args[:3] == (7, "token-1", True)
    assert isinstance(chamada.args[3], dict)
    task_self.retry.assert_not_called()
    _assert_dead_letter(send_task, com_analise=False)


def test_ultima_tentativa_transitoria_vai_para_dlq(monkeypatch):
    import src.worker_ia as worker

    monkeypatch.setattr(
        worker,
        "_reservar_oferta_para_processamento",
        lambda _oferta_id: ("reserved", 0, "token-1"),
    )

    def _falha(_url):
        raise RuntimeError("falha no download")

    monkeypatch.setattr(worker, "_baixar_video_temporario", _falha)
    monkeypatch.setattr(worker, "_liberar_reserva_erro", MagicMock())
    send_task = MagicMock()
    monkeypatch.setattr(worker.app, "send_task", send_task)
    task_self = MagicMock()
    task_self.request.retries = 3
    task_self.max_retries = 3

    result = worker.processar_anuncio_multimodal(task_self, 7, VIDEO_R2_URL, "copy")

    assert result == {"status": "dead_letter", "oferta_id": 7}
    chamada = worker._liberar_reserva_erro.call_args
    assert chamada.args[:3] == (7, "token-1", True)
    assert isinstance(chamada.args[3], dict)
    task_self.retry.assert_not_called()
    _assert_dead_letter(send_task, com_analise=False)


def test_download_rejeita_http():
    with patch("src.worker_ia.requests.get") as get_video:
        with pytest.raises(ValueError, match="HTTPS"):
            _baixar_video_temporario("http://account.r2.cloudflarestorage.com/video.mp4")

    get_video.assert_not_called()


def test_download_rejeita_ip_privado(monkeypatch):
    import src.worker_ia as worker

    monkeypatch.setattr(worker.socket, "getaddrinfo", _dns("127.0.0.1"))
    with patch("src.worker_ia.requests.get") as get_video:
        with pytest.raises(ValueError, match="não público"):
            _baixar_video_temporario(VIDEO_R2_URL)

    get_video.assert_not_called()


def test_download_nao_segue_redirect_fora_da_allowlist(monkeypatch):
    import src.worker_ia as worker

    monkeypatch.setattr(worker.socket, "getaddrinfo", _dns("1.1.1.1"))
    redirect = MagicMock()
    redirect.is_redirect = True
    redirect.headers = {"Location": "https://evil.example/video.mp4"}
    with patch("src.worker_ia.requests.get", return_value=redirect) as get_video:
        with pytest.raises(ValueError, match="host permitido"):
            _baixar_video_temporario(VIDEO_R2_URL)

    get_video.assert_called_once()
    redirect.close.assert_called_once()


def test_embedding_valido_no_banco_nao_chama_a_api(monkeypatch):
    import src.worker_ia as worker

    cursor = MagicMock()
    cursor.fetchone.return_value = {"embedding": "[" + ",".join(["0.1"] * 768) + "]"}
    _pool(monkeypatch, cursor)
    embed = MagicMock()
    monkeypatch.setattr(worker.cliente_ia.models, "embed_content", embed)

    vetor = worker._obter_vetor_embedding(7, _dados_analise())

    assert vetor == [0.1] * 768
    embed.assert_not_called()


def test_embedding_ausente_ou_invalido_chama_a_api(monkeypatch):
    import src.worker_ia as worker

    cursor = MagicMock()
    cursor.fetchone.side_effect = [None, {"embedding": "[0.1,0.2]"}]
    _pool(monkeypatch, cursor)
    resposta = MagicMock()
    resposta.embeddings = [MagicMock(values=[0.2] * 768)]
    embed = MagicMock(return_value=resposta)
    monkeypatch.setattr(worker.cliente_ia.models, "embed_content", embed)

    primeiro = worker._obter_vetor_embedding(7, _dados_analise())
    segundo = worker._obter_vetor_embedding(7, _dados_analise())

    assert primeiro == segundo == [0.2] * 768
    assert embed.call_count == 2
    assert embed.call_args.kwargs["config"].task_type == "RETRIEVAL_DOCUMENT"
    assert embed.call_args.kwargs["config"].output_dimensionality == 768


def test_copy_curta_permanece_no_prompt():
    import src.worker_ia as worker

    assert "promessa curta" in worker._obter_prompt_final("promessa curta")


def test_copy_longa_e_cortada_no_prompt(caplog):
    import logging

    import src.worker_ia as worker

    with caplog.at_level(logging.INFO):
        prompt = worker._obter_prompt_final("x" * 2001)

    assert "x" * 2000 in prompt
    assert "x" * 2001 not in prompt
    assert "2001" in caplog.text


def test_download_de_chave_usa_a_url_assinada_na_hora(monkeypatch, tmp_path):
    import src.worker_ia as worker

    assinada = "https://account.r2.cloudflarestorage.com/bucket/videos/ad-1.mp4?X-Amz-Expires=300"
    monkeypatch.setattr(worker, "url_leitura", lambda valor: assinada if valor == "videos/ad-1.mp4" else None)
    monkeypatch.setattr(worker.socket, "getaddrinfo", _dns("1.1.1.1"))
    monkeypatch.setattr(worker.tempfile, "tempdir", str(tmp_path))
    resposta = MagicMock()
    resposta.is_redirect = False
    resposta.__enter__.return_value = resposta
    resposta.iter_content.return_value = [b"video"]
    with patch("src.worker_ia.requests.get", return_value=resposta) as get_video:
        caminho = _baixar_video_temporario("videos/ad-1.mp4")

    assert get_video.call_args.args[0] == assinada
    assert caminho.startswith(str(tmp_path))


def test_custo_soma_preco_versionado_do_modelo_e_do_embedding():
    from decimal import Decimal

    import src.worker_ia as worker

    preco_analise = {
        "versao": "2026-10",
        "usd_por_milhao_prompt": Decimal("0.30"),
        "usd_por_milhao_saida": Decimal("2.50"),
    }
    preco_embedding = {
        "versao": "2026-10",
        "usd_por_milhao_prompt": Decimal("0.15"),
        "usd_por_milhao_saida": Decimal("0"),
    }

    custo, versao = worker.custo_tokens_usd(
        {"prompt": 1000, "saida": 500, "embedding": 2000},
        preco_analise,
        preco_embedding,
    )

    assert custo == Decimal("0.001850")
    assert versao == "2026-10"
    assert worker.custo_tokens_usd({"prompt": 10}, None, preco_embedding) == (None, None)
    sem_tokens, versao_sem_tokens = worker.custo_tokens_usd({}, preco_analise, None)
    assert sem_tokens is None
    assert versao_sem_tokens == "2026-10"


def test_persistir_grava_custo_quando_ha_preco_vigente(monkeypatch):
    from decimal import Decimal

    import src.worker_ia as worker

    cursor = MagicMock()
    cursor.rowcount = 1
    cursor.fetchall.return_value = []
    cursor.fetchone.side_effect = [
        {
            "versao": "2026-10",
            "usd_por_milhao_prompt": Decimal("0.30"),
            "usd_por_milhao_saida": Decimal("2.50"),
        },
        {
            "versao": "2026-10",
            "usd_por_milhao_prompt": Decimal("0.15"),
            "usd_por_milhao_saida": Decimal("0"),
        },
        {"url_destino": None},
        None,
    ]
    _pool(monkeypatch, cursor)

    assert worker.persistir_resultado_ia(
        42,
        _dados_analise() | {"preco_oferta_estimado": 10, "preco_moeda": "USD"},
        [0.1, 0.2, 0.3],
        "token-1",
        {"prompt": 1000, "saida": 500, "embedding": 2000},
    )

    update = next(chamada.args for chamada in cursor.execute.call_args_list if "UPDATE ofertas" in chamada.args[0])
    assert update[1]["custo"] == Decimal("0.001850")
    assert update[1]["versao_preco"] == "2026-10"
    assert update[1]["modelo"] == "gemini-3.8-flash"
    assert "preco_modelo_ia" in cursor.execute.call_args_list[0].args[0]


def test_reprocesso_da_tabela_reusa_analise_e_nao_publica_no_redis(monkeypatch):
    import json

    import src.worker_ia as worker

    monkeypatch.setattr(
        worker,
        "_ler_falha",
        lambda _fid: {
            "id": 99,
            "oferta_id": 7,
            "video_url_r2": VIDEO_R2_URL,
            "ad_copy_texto": "copy",
            "analise": _dados_analise(),
            "uso_tokens": {"prompt": 10, "saida": 2},
            "classe": "estrutural",
            "estado": "em_reprocesso",
        },
    )
    monkeypatch.setattr(worker, "_ler_resposta_bruta", lambda _oid: json.dumps(_dados_analise()))
    atualizar = MagicMock()
    monkeypatch.setattr(worker, "_atualizar_estado_falha", atualizar)
    monkeypatch.setattr(
        worker,
        "_reservar_oferta_para_processamento",
        lambda _oferta_id: ("reserved", 0, "token-1"),
    )
    baixar = MagicMock()
    upload = MagicMock()
    gerar = MagicMock()
    monkeypatch.setattr(worker, "_baixar_video_temporario", baixar)
    monkeypatch.setattr(worker.cliente_ia.files, "upload", upload)
    monkeypatch.setattr(worker.cliente_ia.models, "generate_content", gerar)
    monkeypatch.setattr(worker, "_obter_vetor_embedding", lambda *_args: [0.1] * 768)
    persist = MagicMock(return_value=True)
    monkeypatch.setattr(worker, "persistir_resultado_ia", persist)
    send_task = MagicMock()
    monkeypatch.setattr(worker.app, "send_task", send_task)
    worker._tokens_embedding_pendentes["valor"] = None

    result = worker.reprocessar_falha_da_tabela(MagicMock(), 99)

    assert result["nicho"] == "Saúde e Beleza"
    baixar.assert_not_called()
    upload.assert_not_called()
    gerar.assert_not_called()
    send_task.assert_not_called()
    atualizar.assert_called_once_with(99, "resolvida", False)
    assert persist.call_args.args[4] == {"prompt": 10, "saida": 2}


def test_reprocesso_definitivo_da_tabela_nao_publica_no_redis(monkeypatch):
    import src.worker_ia as worker

    monkeypatch.setattr(
        worker,
        "_ler_falha",
        lambda _fid: {
            "id": 100,
            "oferta_id": 7,
            "video_url_r2": VIDEO_R2_URL,
            "ad_copy_texto": "copy",
            "analise": None,
            "uso_tokens": None,
            "classe": "transporte",
            "estado": "em_reprocesso",
        },
    )
    atualizar = MagicMock()
    monkeypatch.setattr(worker, "_atualizar_estado_falha", atualizar)
    monkeypatch.setattr(
        worker,
        "_reservar_oferta_para_processamento",
        lambda _oferta_id: ("reserved", 0, "token-1"),
    )

    def _falha(_url):
        raise ValueError("vídeo inválido")

    monkeypatch.setattr(worker, "_baixar_video_temporario", _falha)
    monkeypatch.setattr(worker, "_liberar_reserva_erro", MagicMock())
    send_task = MagicMock()
    monkeypatch.setattr(worker.app, "send_task", send_task)
    task_self = MagicMock()
    task_self.request.retries = 0
    task_self.max_retries = 3

    result = worker.reprocessar_falha_da_tabela(task_self, 100)

    assert result == {"status": "dead_letter", "oferta_id": 7}
    send_task.assert_not_called()
    task_self.retry.assert_not_called()
    atualizar.assert_called_once_with(100, "pendente", True)


def test_fila_orfa_ai_dead_letter_foi_aposentada(monkeypatch):
    from pathlib import Path

    from core.celery_app import _beat_schedule, app
    from src import metricas

    assert "src.worker_ia.reprocessar_falha_definitiva" not in app.conf.task_routes
    assert app.conf.task_routes["src.worker_ia.reprocessar_falha_da_tabela"]["queue"] == "ai_multimodal_queue"
    assert app.conf.task_routes["src.worker_ia.gerar_angulos_em_teste"]["queue"] == "ai_multimodal_queue"
    assert app.conf.task_routes["src.worker_ia.gerar_variacoes_copy"]["queue"] == "ai_multimodal_queue"
    assert app.conf.beat_schedule["revisar-concluidas"]["task"] == "tasks.qualification.revisar_concluidas"
    assert app.conf.beat_schedule["avaliar-amostra-ia"]["task"] == "src.worker_ia.avaliar_amostra"
    monkeypatch.delenv("ATIVAR_TAREFAS_IA_SECUNDARIAS", raising=False)
    agenda_padrao = _beat_schedule()
    assert "gerar-angulos-em-teste" not in agenda_padrao
    assert "gerar-variacoes-copy" not in agenda_padrao
    monkeypatch.setenv("ATIVAR_TAREFAS_IA_SECUNDARIAS", "true")
    agenda_ativa = _beat_schedule()
    assert agenda_ativa["gerar-angulos-em-teste"]["task"] == "src.worker_ia.gerar_angulos_em_teste"
    assert agenda_ativa["gerar-variacoes-copy"]["task"] == "src.worker_ia.gerar_variacoes_copy"
    assert "ai_dead_letter" not in {fila.name for fila in app.conf.task_queues}
    assert "ai_dead_letter" not in metricas.FILAS
    compose = Path(__file__).resolve().parents[1].joinpath("docker-compose.yml").read_text(encoding="utf-8")
    assert "-Q ai_multimodal_queue" in compose
    assert "ai_dead_letter" not in compose


def test_angulo_nao_chama_o_modelo_sem_oferta_em_teste(monkeypatch):
    import src.worker_ia as worker

    cursor = MagicMock()
    cursor.fetchall.return_value = []
    _pool(monkeypatch, cursor)
    gerar = MagicMock()
    monkeypatch.setattr(worker.cliente_ia.models, "generate_content", gerar)

    assert worker.gerar_angulos_em_teste() == {"gerados": 0, "candidatas": 0}

    consulta = cursor.execute.call_args.args[0]
    assert "triagem.estado = 'testando'" in consulta
    assert "ofertas.oferta_canonica_id IS NULL" in consulta
    assert "angulos_alternativos = '[]'::jsonb" in consulta
    gerar.assert_not_called()


def test_skills_carregam_persona_e_o_template_do_angulo():
    import inspect

    import src.worker_ia as worker

    assert "Outros" in instrucao_sistema
    assert "BRL ou USD" in instrucao_sistema
    assert "nem fornecedor" in instrucao_angulo
    texto = _texto_do_angulo(
        {
            "nicho": "Casa",
            "sub_nicho": "",
            "gancho_3s": "Gancho",
            "gatilho_mental": "Urgência",
            "tipo_angulo": "demonstracao",
            "transcricao_video": "Fala",
            "copy_texto": "Copy",
        }
    )
    assert "Nicho: Casa" in texto
    assert "Gancho: Gancho" in texto
    assert "Copy: Copy" in texto
    assert "demonstracao" in texto
    assert "nunca o mesmo" in texto
    assert "system_instruction=instrucao_angulo" in inspect.getsource(worker._gerar_angulo)


def test_embedding_novo_guarda_tokens_para_o_custo(monkeypatch):
    import src.worker_ia as worker

    cursor = MagicMock()
    cursor.fetchone.return_value = None
    _pool(monkeypatch, cursor)
    resposta = MagicMock()
    resposta.embeddings = [MagicMock(values=[0.2] * 768)]
    resposta.usage_metadata.prompt_token_count = 320
    monkeypatch.setattr(worker.cliente_ia.models, "embed_content", lambda **_kwargs: resposta)

    vetor = worker._obter_vetor_embedding(7, _dados_analise())

    assert vetor == [0.2] * 768
    assert worker._consumir_tokens_embedding() == 320
    assert worker._consumir_tokens_embedding() is None


def test_chave_sem_credencial_nao_baixa(monkeypatch):
    monkeypatch.setattr("src.midia_r2.ler_segredo", lambda _nome: "")
    with patch("src.worker_ia.requests.get") as get_video:
        with pytest.raises(ValueError, match="resolver"):
            _baixar_video_temporario("videos/ad-1.mp4")

    get_video.assert_not_called()


@pytest.mark.parametrize("codigo", [500, 502, 503, 504, 429])
def test_erro_permanente_retenta_5xx_e_429(codigo):
    import src.worker_ia as worker

    assert worker._erro_permanente(ClientError(codigo, {"error": {"message": "transitorio"}})) is False


@pytest.mark.parametrize("codigo", [400, 404])
def test_erro_permanente_marca_4xx_definitivo(codigo):
    import src.worker_ia as worker

    assert worker._erro_permanente(ClientError(codigo, {"error": {"message": "definitivo"}})) is True


def test_gerar_angulos_em_teste_interrompe_lote_no_429(monkeypatch):
    import src.worker_ia as worker

    ofertas = [{"id": 1}, {"id": 2}, {"id": 3}]
    cursor = MagicMock()
    cursor.fetchall.return_value = ofertas
    _pool(monkeypatch, cursor)

    chamadas: list[int] = []

    def falso_gerar(oferta):
        chamadas.append(int(oferta["id"]))
        if oferta["id"] == 2:
            raise ClientError(429, {"error": {"message": "quota"}})
        return True

    monkeypatch.setattr(worker, "_gerar_angulo", falso_gerar)

    resultado = worker.gerar_angulos_em_teste()

    assert resultado == {"status": "cota", "gerados": 1, "candidatas": 3}
    assert chamadas == [1, 2]


def test_persistir_resultado_ia_usa_booleano_explicito_para_dados_comerciais_ausentes(monkeypatch):
    import src.worker_ia as worker

    monkeypatch.setattr(worker, "aplicar_preco_lido", MagicMock())

    # Caso 1: preco=None -> ausentes=True, sem %(preco)s IS NULL
    cursor_sem_preco = MagicMock()
    cursor_sem_preco.rowcount = 1
    cursor_sem_preco.fetchone.return_value = {"url_destino": "https://loja.example/p"}
    cursor_sem_preco.fetchall.return_value = []
    _pool(monkeypatch, cursor_sem_preco)

    dados_sem_preco = _dados_analise()
    dados_sem_preco["preco_oferta_estimado"] = None
    dados_sem_preco["preco_moeda"] = None

    assert worker.persistir_resultado_ia(10, dados_sem_preco, [0.1] * 768, "tok-1") is True
    sql_sem_preco, params_sem_preco = next(
        call.args for call in cursor_sem_preco.execute.call_args_list if "UPDATE ofertas" in call.args[0]
    )
    assert "%(preco)s IS NULL" not in sql_sem_preco
    assert "dados_comerciais_ausentes = %(ausentes)s" in sql_sem_preco
    assert params_sem_preco["preco"] is None
    assert params_sem_preco["ausentes"] is True

    # Caso 2: preco preenchido -> ausentes=False
    cursor_com_preco = MagicMock()
    cursor_com_preco.rowcount = 1
    cursor_com_preco.fetchone.return_value = {"url_destino": "https://loja.example/p"}
    cursor_com_preco.fetchall.return_value = []
    _pool(monkeypatch, cursor_com_preco)

    dados_com_preco = _dados_analise()
    dados_com_preco["preco_oferta_estimado"] = 49.90
    dados_com_preco["preco_moeda"] = "BRL"

    assert worker.persistir_resultado_ia(11, dados_com_preco, [0.1] * 768, "tok-2") is True
    _sql_com_preco, params_com_preco = next(
        call.args for call in cursor_com_preco.execute.call_args_list if "UPDATE ofertas" in call.args[0]
    )
    assert params_com_preco["preco"] == 49.90
    assert params_com_preco["ausentes"] is False


def test_persistir_resultado_ia_aceita_embedding_nulo(monkeypatch):
    import src.worker_ia as worker

    monkeypatch.setattr(worker, "aplicar_preco_lido", MagicMock())
    cursor = MagicMock()
    cursor.rowcount = 1
    cursor.fetchone.return_value = {"url_destino": "https://loja.example/p"}
    cursor.fetchall.return_value = []
    _pool(monkeypatch, cursor)

    assert worker.persistir_resultado_ia(12, _dados_analise(), None, "tok-null") is True
    _sql, params = next(call.args for call in cursor.execute.call_args_list if "UPDATE ofertas" in call.args[0])
    assert params["embedding"] is None


def test_normalizar_analise_salva_aplica_defaults_em_json_antigo():
    from src.reprocesso_ia import normalizar_analise_salva

    legado = _dados_analise()
    for campo in ("termos_busca", "nivel_risco", "alertas_risco"):
        legado.pop(campo, None)
    normalizado = normalizar_analise_salva(legado)
    assert normalizado is not None
    assert normalizado["termos_busca"] == []
    assert normalizado["nivel_risco"] == "baixo"
    assert normalizado["alertas_risco"] == []
    assert normalizado["nicho"] == "Saúde e Beleza"


def test_recuperar_ofertas_ambiguous_dry_run_e_aplicar_sem_chamar_gemini(monkeypatch):
    import src.reprocesso_ia as reprocesso
    import src.worker_ia as worker

    analise_antiga = _dados_analise()
    analise_antiga["preco_oferta_estimado"] = None
    analise_antiga["preco_moeda"] = None
    for campo in ("termos_busca", "nivel_risco", "alertas_risco"):
        analise_antiga.pop(campo, None)
    candidatas = [
        {
            "falha_id": 102,
            "oferta_id": 501,
            "analise": analise_antiga,
            "uso_tokens": {"prompt": 100, "saida": 20},
            "status_qualificacao": "pendente",
            "linhas_da_oferta": 2,
        },
        {
            "falha_id": 105,
            "oferta_id": 502,
            "analise": analise_antiga,
            "uso_tokens": None,
            "status_qualificacao": "pendente",
            "linhas_da_oferta": 1,
        },
        {
            "falha_id": 109,
            "oferta_id": 503,
            "analise": analise_antiga,
            "uso_tokens": None,
            "status_qualificacao": "concluido",
            "linhas_da_oferta": 1,
        },
    ]

    cursor = MagicMock()
    cursor.fetchall.return_value = candidatas
    cursor.rowcount = 2
    _pool(monkeypatch, cursor)

    gerar = MagicMock()
    embed = MagicMock()
    monkeypatch.setattr(worker.cliente_ia.models, "generate_content", gerar)
    monkeypatch.setattr(worker.cliente_ia.models, "embed_content", embed)
    monkeypatch.setattr(
        worker,
        "_embedding_em_cache",
        lambda _h, oferta_id: [0.2] * 768 if oferta_id == 501 else None,
    )
    persist = MagicMock(return_value=True)
    monkeypatch.setattr(worker, "persistir_resultado_ia", persist)
    monkeypatch.setattr(
        worker,
        "_reservar_oferta_para_processamento",
        lambda oid: ("reserved", 0, f"tok-{oid}"),
    )

    dry = reprocesso.recuperar_ofertas_ambiguous_parameter(aplicar=False, gerar_embedding=False)
    assert dry["modo"] == "dry_run"
    assert dry["ofertas_encontradas"] == 3
    assert dry["linhas_encontradas"] == 4
    assert dry["ofertas_duplicadas"] == 1
    assert dry["ja_concluidas"] == 1
    assert dry["embeddings_em_cache"] == 1
    assert dry["sem_embedding"] == 1
    assert dry["recuperadas"] == 0
    persist.assert_not_called()
    gerar.assert_not_called()
    embed.assert_not_called()

    aplicado = reprocesso.recuperar_ofertas_ambiguous_parameter(aplicar=True, gerar_embedding=False)
    assert aplicado["modo"] == "aplicar"
    assert aplicado["recuperadas"] == 2
    assert aplicado["ja_concluidas"] == 1
    assert aplicado["embeddings_em_cache"] == 1
    assert aplicado["sem_embedding"] == 1
    assert aplicado["embeddings_gerados"] == 0
    assert persist.call_count == 2
    # Oferta 501 recebeu embedding do cache; 502 recebeu None sem chamar embed_content
    assert persist.call_args_list[0].args[2] == [0.2] * 768
    assert persist.call_args_list[1].args[2] is None
    gerar.assert_not_called()
    embed.assert_not_called()
    updates_resolvida = [
        call.args
        for call in cursor.execute.call_args_list
        if "UPDATE falha_ia_definitiva" in call.args[0] and "estado = 'resolvida'" in call.args[0]
    ]
    assert [params["oferta_id"] for _sql, params in updates_resolvida] == [501, 502, 503]


def test_backfill_embeddings_dry_run_aplicar_cache_e_parada_429(monkeypatch):
    import src.reprocesso_ia as reprocesso
    import src.worker_ia as worker

    linhas = [
        {
            "id": 701,
            "transcricao_video": "Texto 1",
            "nicho": "Casa",
            "sub_nicho": None,
            "gatilho_mental": "Praticidade",
            "gancho_3s": "Abertura 1",
            "embedding_texto_hash": None,
        },
        {
            "id": 702,
            "transcricao_video": "Texto 2",
            "nicho": "Gadgets",
            "sub_nicho": None,
            "gatilho_mental": "Curiosidade",
            "gancho_3s": "Abertura 2",
            "embedding_texto_hash": None,
        },
        {
            "id": 703,
            "transcricao_video": "Texto 3",
            "nicho": "Moda",
            "sub_nicho": None,
            "gatilho_mental": "Prova Social",
            "gancho_3s": "Abertura 3",
            "embedding_texto_hash": None,
        },
    ]

    cursor = MagicMock()
    cursor.fetchone.return_value = {"total": 34}
    cursor.fetchall.return_value = linhas
    cursor.rowcount = 1
    _pool(monkeypatch, cursor)

    gerar = MagicMock()
    monkeypatch.setattr(worker.cliente_ia.models, "generate_content", gerar)
    monkeypatch.setattr(
        worker,
        "_embedding_em_cache",
        lambda _h, oferta_id: [0.3] * 768 if oferta_id == 701 else None,
    )
    obter = MagicMock(return_value=[0.4] * 768)
    monkeypatch.setattr(worker, "_obter_vetor_embedding", obter)

    # 1) Dry-run: não grava, não chama API
    dry = reprocesso.backfill_embeddings_concluidas(aplicar=False, lote=50)
    assert dry["modo"] == "dry_run"
    assert dry["total_sem_embedding"] == 34
    assert dry["selecionadas"] == 3
    assert dry["embeddings_em_cache"] == 1
    assert dry["sem_cache"] == 2
    assert dry["atualizadas"] == 0
    obter.assert_not_called()
    gerar.assert_not_called()
    assert not any("UPDATE ofertas" in call.args[0] for call in cursor.execute.call_args_list)

    # 2) Aplicar com sucesso: 701 vem do cache, 702 e 703 chamam _obter_vetor_embedding
    cursor.execute.reset_mock()
    aplicado = reprocesso.backfill_embeddings_concluidas(aplicar=True, lote=50)
    assert aplicado["modo"] == "aplicar"
    assert aplicado["atualizadas"] == 3
    assert aplicado["embeddings_em_cache"] == 1
    assert aplicado["embeddings_gerados"] == 2
    assert aplicado["parou_por_429"] is False
    assert obter.call_count == 2
    gerar.assert_not_called()

    # 3) Parada limpa em HTTP 429: 701 (cache) grava, 702 dá 429 e 703 não é chamada
    cursor.execute.reset_mock()

    class _RateLimitError(Exception):
        code = 429

    def _obter_429(oferta_id, _dados):
        raise _RateLimitError(f"429 RESOURCE_EXHAUSTED na oferta {oferta_id}")

    obter_429 = MagicMock(side_effect=_obter_429)
    monkeypatch.setattr(worker, "_obter_vetor_embedding", obter_429)

    parcial = reprocesso.backfill_embeddings_concluidas(aplicar=True, lote=50)
    assert parcial["parou_por_429"] is True
    assert parcial["atualizadas"] == 1
    assert parcial["embeddings_em_cache"] == 1
    assert parcial["embeddings_gerados"] == 0
    assert obter_429.call_count == 1
    updates = [call.args for call in cursor.execute.call_args_list if "UPDATE ofertas" in call.args[0]]
    assert [params["id"] for _sql, params in updates] == [701]
    gerar.assert_not_called()
