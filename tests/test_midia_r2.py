from unittest.mock import MagicMock

import pytest
from src.midia_r2 import (
    TTL_EXPORT_SHOPIFY_SEGUNDOS,
    TTL_LEITURA_SEGUNDOS,
    TTL_MAXIMO_SIGV4_SEGUNDOS,
    referencia_armazenada,
    url_leitura,
)


def _sem_publico(nome: str) -> str:
    if nome == "CLOUDFLARE_R2_PUBLIC_URL":
        return ""
    return {
        "CLOUDFLARE_R2_ACCOUNT_ID": "acc",
        "CLOUDFLARE_R2_ACCESS_KEY": "key",
        "CLOUDFLARE_R2_SECRET_KEY": "secret",
        "CLOUDFLARE_R2_BUCKET": "bucket",
    }.get(nome, "")


def test_sem_dominio_publico_a_referencia_e_a_chave(monkeypatch):
    monkeypatch.setattr("src.midia_r2.ler_segredo", lambda nome: "" if nome == "CLOUDFLARE_R2_PUBLIC_URL" else "x")

    assert referencia_armazenada("videos/ad-1.mp4") == "videos/ad-1.mp4"


def test_dominio_publico_nao_entra_na_chave(monkeypatch):
    monkeypatch.setattr(
        "src.midia_r2.ler_segredo",
        lambda nome: "https://cdn.example" if nome == "CLOUDFLARE_R2_PUBLIC_URL" else "",
    )

    assert referencia_armazenada("videos/ad-1.mp4") == "videos/ad-1.mp4"


def test_leitura_assina_a_chave_por_poucos_minutos(monkeypatch):
    monkeypatch.setattr("src.midia_r2.ler_segredo", _sem_publico)
    cliente = MagicMock()
    cliente.generate_presigned_url.return_value = (
        "https://acc.r2.cloudflarestorage.com/videos/ad-1.mp4?X-Amz-Expires=300"
    )
    monkeypatch.setattr("src.midia_r2.boto3.client", lambda *_args, **_kwargs: cliente)

    assert url_leitura("videos/ad-1.mp4").startswith("https://")
    cliente.generate_presigned_url.assert_called_once()
    assert cliente.generate_presigned_url.call_args.kwargs["ExpiresIn"] == TTL_LEITURA_SEGUNDOS
    assert cliente.generate_presigned_url.call_args.kwargs["Params"]["Key"] == "videos/ad-1.mp4"
    assert TTL_LEITURA_SEGUNDOS == 300


def test_url_publica_e_assinada_pela_chave(monkeypatch):
    monkeypatch.setattr("src.midia_r2.ler_segredo", _sem_publico)
    cliente = MagicMock()
    cliente.generate_presigned_url.return_value = (
        "https://acc.r2.cloudflarestorage.com/videos/ad-1.mp4?X-Amz-Expires=300"
    )
    monkeypatch.setattr("src.midia_r2.boto3.client", lambda *_args, **_kwargs: cliente)

    assert url_leitura("https://cdn.example/videos/ad-1.mp4").startswith("https://")
    assert cliente.generate_presigned_url.call_args.kwargs["Params"]["Key"] == "videos/ad-1.mp4"
    assert cliente.generate_presigned_url.call_args.kwargs["ExpiresIn"] == TTL_LEITURA_SEGUNDOS


def test_url_https_legada_sem_credencial_continua_legivel(monkeypatch):
    monkeypatch.setattr("src.midia_r2.ler_segredo", lambda _nome: "")
    legado = "https://acc.r2.cloudflarestorage.com/bucket/videos/ad-1.mp4?X-Amz-Expires=604800"

    assert url_leitura(legado) == legado


def test_worker_nao_grava_presign_de_sete_dias(monkeypatch):
    import src.worker_qualification as worker

    monkeypatch.setattr("src.midia_r2.ler_segredo", lambda _nome: "")
    cliente = MagicMock()

    assert worker._url_r2(cliente, "bucket", "videos/ad-1.mp4") == "videos/ad-1.mp4"
    cliente.generate_presigned_url.assert_not_called()


def test_fotos_assinadas_usa_ttl_de_export_e_valida_limite(monkeypatch):
    from src.loja import fotos_assinadas

    monkeypatch.setattr("src.midia_r2.ler_segredo", _sem_publico)
    cliente = MagicMock()
    cliente.generate_presigned_url.return_value = "https://acc.r2.cloudflarestorage.com/reviews/1/a.webp?sig=1"
    monkeypatch.setattr("src.midia_r2.boto3.client", lambda *_args, **_kwargs: cliente)

    chave = "reviews/1/" + "a" * 32 + ".webp"
    urls = fotos_assinadas([{"foto_url": chave}])

    assert len(urls) == 1
    assert TTL_LEITURA_SEGUNDOS < TTL_EXPORT_SHOPIFY_SEGUNDOS <= TTL_MAXIMO_SIGV4_SEGUNDOS
    assert cliente.generate_presigned_url.call_args.kwargs["ExpiresIn"] == TTL_EXPORT_SHOPIFY_SEGUNDOS

    with pytest.raises(ValueError):
        url_leitura(chave, ttl_segundos=0)
    with pytest.raises(ValueError):
        url_leitura(chave, ttl_segundos=TTL_MAXIMO_SIGV4_SEGUNDOS + 1)
