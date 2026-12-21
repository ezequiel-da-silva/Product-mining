"""Testes unitários de coleta Prometheus em src/metricas.py."""

from __future__ import annotations

import sys
import types
from unittest.mock import MagicMock

from src import metricas


def _instalar_redis_falso(monkeypatch, cliente):
    mod = types.ModuleType("redis")
    redis_cls = MagicMock()
    redis_cls.from_url.return_value = cliente
    mod.Redis = redis_cls
    monkeypatch.setitem(sys.modules, "redis", mod)
    return redis_cls


def _instalar_psycopg_falso(monkeypatch, conectador):
    mod = types.ModuleType("psycopg")
    mod.connect = conectador
    monkeypatch.setitem(sys.modules, "psycopg", mod)


def test_coletar_com_redis_normal_e_sem_ai_dead_letter(monkeypatch):
    cliente = MagicMock()
    profundidades = {
        "qualification_queue": 3,
        "ai_multimodal_queue": 1,
        "lifecycle_queue": 0,
        "trends_queue": 2,
    }
    consultadas: list[str] = []

    def _llen(fila: str) -> int:
        consultadas.append(fila)
        return profundidades[fila]

    cliente.llen.side_effect = _llen
    cliente.zrange.return_value = [b"1:1:a", b"2:0:b", b"3:0:c", b"4:1:d"]
    _instalar_redis_falso(monkeypatch, cliente)

    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/0")
    monkeypatch.delenv("POSTGRES_URL", raising=False)
    monkeypatch.delenv("POSTGRES_APP_URL", raising=False)

    texto = metricas.coletar()

    assert "ai_dead_letter" not in metricas.FILAS
    assert "ai_dead_letter" not in consultadas
    assert consultadas == list(metricas.FILAS)
    assert 'celery_fila_profundidade{fila="qualification_queue"} 3' in texto
    assert 'celery_fila_profundidade{fila="ai_multimodal_queue"} 1' in texto
    assert "egress_bloqueio_ratio 0.5000" in texto


def test_coletar_com_egress_janela_vazia(monkeypatch):
    cliente = MagicMock()
    cliente.llen.return_value = 0
    cliente.zrange.return_value = []
    _instalar_redis_falso(monkeypatch, cliente)

    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/0")
    monkeypatch.delenv("POSTGRES_URL", raising=False)
    monkeypatch.delenv("POSTGRES_APP_URL", raising=False)

    texto = metricas.coletar()
    assert "egress_bloqueio_ratio 0" in texto
    assert "ai_dead_letter" not in texto


def test_coletar_com_redis_indisponivel_nao_falha(monkeypatch):
    def _explodir(*_args, **_kwargs):
        raise ConnectionError("redis fora")

    mod = types.ModuleType("redis")
    mod.Redis = MagicMock()
    mod.Redis.from_url.side_effect = _explodir
    monkeypatch.setitem(sys.modules, "redis", mod)

    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/0")
    monkeypatch.delenv("POSTGRES_URL", raising=False)
    monkeypatch.delenv("POSTGRES_APP_URL", raising=False)

    texto = metricas.coletar()
    assert texto == "\n"


def test_coletar_consulta_falha_ia_definitiva(monkeypatch):
    cur = MagicMock()
    cur.fetchone.return_value = (7,)
    conn = MagicMock()
    conn.__enter__.return_value = conn
    conn.cursor.return_value.__enter__.return_value = cur

    consultas: list[str] = []

    def _exec(sql: str):
        consultas.append(sql)

    cur.execute.side_effect = _exec
    _instalar_psycopg_falso(monkeypatch, lambda *_args, **_kwargs: conn)

    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.delenv("POSTGRES_URL", raising=False)
    monkeypatch.setenv("POSTGRES_APP_URL", "postgresql://pipeline_writer:x@pgbouncer:6432/mineracao_fb")

    texto = metricas.coletar()
    assert "falha_ia_definitiva_pendentes 7" in texto
    assert any("falha_ia_definitiva" in q and "estado = 'pendente'" in q for q in consultas)


def test_coletar_falha_ia_definitiva_indisponivel_nao_falha(monkeypatch):
    def _erro(*_args, **_kwargs):
        raise RuntimeError("pg fora")

    _instalar_psycopg_falso(monkeypatch, _erro)
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.delenv("POSTGRES_URL", raising=False)
    monkeypatch.setenv("POSTGRES_APP_URL", "postgresql://pipeline_writer:x@pgbouncer:6432/mineracao_fb")

    assert metricas.coletar() == "\n"
