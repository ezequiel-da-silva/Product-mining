"""Verificações estáticas leves da ponte CDP e do isolamento de rede no docker-compose.yml."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def test_cdp_bridge_remove_redes_privadas_amplas_e_restringe_ao_adaptador_wsl() -> None:
    script = (ROOT / "infra" / "cdp-bridge.ps1").read_text(encoding="utf-8")

    # Nenhuma permissão aberta para 10.0.0.0/8, 172.16.0.0/12 ou 192.168.0.0/16
    for proibido in (
        "10, 0, 0, 0",
        "172, 16, 0, 0",
        "192, 168, 0, 0",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
    ):
        assert proibido not in script

    # Resolução dinâmica do adaptador virtual WSL/Rancher e validação pela sub-rede ativa
    assert "Get-NetIPAddress" in script
    assert "vEthernet (WSL" in script
    assert "PrefixLength" in script
    assert "IPAddress.IsLoopback" in script
    assert "NaRede(remoto, redeWsl, prefixoWsl)" in script


def test_compose_isola_dashboard_ui_da_rede_borda_e_publica_em_loopback() -> None:
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    services = compose["services"]
    networks = compose["networks"]

    # painel permanece não-interna (saída externa para gemini-embedding-2 + 127.0.0.1:8501)
    assert networks["painel"].get("internal") is not True
    # dados e db_painel são estritamente internas
    assert networks["dados"].get("internal") is True
    assert networks["db_painel"].get("internal") is True

    dashboard = services["dashboard-ui"]
    dashboard_nets = set(dashboard.get("networks", []))
    assert "borda" not in dashboard_nets
    assert dashboard_nets == {"painel", "db_painel"}

    # Nenhum worker de raspagem/pipeline compartilha rede com o dashboard-ui
    for svc_name in (
        "ad-producer",
        "worker-qualification",
        "worker-trends",
        "worker-ia",
        "celery-beat",
        "worker-lifecycle",
    ):
        svc_nets = set(services[svc_name].get("networks", []))
        assert dashboard_nets.isdisjoint(svc_nets), f"{svc_name} não deve compartilhar rede com dashboard-ui"

    # postgres permanece apenas em redes internas (sem painel e sem borda)
    postgres_nets = set(services["postgres"].get("networks", []))
    assert postgres_nets == {"dados", "db_painel"}
    assert "painel" not in postgres_nets
    assert "borda" not in postgres_nets
    assert any(str(port).startswith("127.0.0.1:") for port in dashboard.get("ports", []))

    # celery-beat é apenas scheduler (sem segredos Shopify/R2/DB) e worker-lifecycle consome lifecycle_queue
    beat = services["celery-beat"]
    assert " beat " in f" {beat['command']} "
    assert "worker" not in beat["command"]
    beat_env = " ".join(beat.get("environment") or [])
    assert "SHOPIFY_" not in beat_env
    assert "POSTGRES_URL" not in beat_env
    assert set(beat.get("networks", [])) == {"dados"}

    lifecycle = services["worker-lifecycle"]
    assert "-Q lifecycle_queue" in lifecycle["command"]
    assert "--concurrency=2" in lifecycle["command"]
    lifecycle_env = " ".join(lifecycle.get("environment") or [])
    assert "SHOPIFY_STORE_DOMAIN" in lifecycle_env
    assert "lifecycle_writer" in lifecycle_env

    # Dockerfile mantém --server.address=0.0.0.0 para não quebrar port-forward 127.0.0.1:<porta>:<porta>
    dockerfile = (ROOT / "docker" / "streamlit.Dockerfile").read_text(encoding="utf-8")
    assert "--server.address=0.0.0.0" in dockerfile
