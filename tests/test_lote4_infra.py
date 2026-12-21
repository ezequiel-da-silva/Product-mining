"""Verificações estáticas do healthcheck e hardening do PgBouncer no docker-compose.yml."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def test_pgbouncer_possui_healthcheck_e_hardening_no_compose() -> None:
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    services = compose["services"]
    pgbouncer = services["pgbouncer"]

    assert pgbouncer.get("read_only") is True
    assert "ALL" in (pgbouncer.get("cap_drop") or [])
    assert "no-new-privileges:true" in (pgbouncer.get("security_opt") or [])
    assert any(str(mount).startswith("/tmp") for mount in (pgbouncer.get("tmpfs") or []))

    hc = pgbouncer.get("healthcheck")
    assert isinstance(hc, dict)
    hc_test = " ".join(hc.get("test") or [])
    assert "pg_isready" in hc_test
    # Sem senha exposta em argumentos de linha de comando
    assert "PIPELINE_DB_PASSWORD" not in hc_test
    assert "LIFECYCLE_DB_PASSWORD" not in hc_test
    assert "-W" not in hc_test


def test_servicos_dependentes_do_pgbouncer_exigem_service_healthy() -> None:
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    services = compose["services"]

    dependentes = [
        nome
        for nome, cfg in services.items()
        if isinstance(cfg.get("depends_on"), dict) and "pgbouncer" in cfg["depends_on"]
    ]
    assert set(dependentes) == {
        "worker-qualification",
        "worker-trends",
        "worker-ia",
        "worker-lifecycle",
        "metricas",
    }
    for nome in dependentes:
        assert services[nome]["depends_on"]["pgbouncer"]["condition"] == "service_healthy"
