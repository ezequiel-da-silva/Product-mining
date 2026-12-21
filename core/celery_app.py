import os

from celery import Celery
from celery.schedules import crontab
from kombu import Queue


def _task_modules() -> list[str]:
    raw = os.environ.get("CELERY_INCLUDE", "")
    return [item.strip() for item in raw.split(",") if item.strip()]


def _flag_ativa(nome: str, padrao: bool = False) -> bool:
    valor = os.environ.get(nome)
    if valor is None:
        return padrao
    return valor.strip().lower() in {"1", "true", "yes", "on", "sim"}


def _beat_schedule() -> dict:
    agenda = {
        "expirar-ofertas-fracas": {
            "task": "tasks.lifecycle.expirar_ofertas_fracas",
            "schedule": crontab(hour=3, minute=0),
        },
        "revisar-concluidas": {
            "task": "tasks.qualification.revisar_concluidas",
            "schedule": crontab(minute="*/2"),
        },
        "reprocessar-falhas-ia": {
            "task": "tasks.lifecycle.reprocessar_falhas_ia",
            "schedule": crontab(minute="*/5"),
        },
        "alertar-dlq-ia": {
            "task": "tasks.lifecycle.alertar_dlq_ia",
            "schedule": crontab(minute="*/5"),
        },
        "coletar-paridade-cambio": {
            "task": "tasks.lifecycle.coletar_paridade_cambio",
            "schedule": crontab(hour=8, minute=15),
        },
        "enviar-integracao-evento": {
            "task": "tasks.lifecycle.enviar_integracao_evento",
            "schedule": crontab(minute="*/2"),
        },
        "manter-particoes-oferta-vetor": {
            "task": "tasks.lifecycle.manter_particoes_oferta_vetor",
            "schedule": crontab(hour=2, minute=30),
        },
        "reconciliar-orfaos-r2": {
            "task": "tasks.lifecycle.reconciliar_orfaos_r2",
            "schedule": crontab(hour=4, minute=0, day_of_week="sun"),
        },
        "revisar-fornecedores": {
            "task": "tasks.qualification.revisar_fornecedores",
            "schedule": crontab(hour=8, minute=30),
        },
        "monitor-active-suppliers": {
            "task": "tasks.qualification.monitor_active_suppliers_task",
            "schedule": crontab(hour=7, minute=30),
        },
        "avaliar-amostra-ia": {
            "task": "src.worker_ia.avaliar_amostra",
            "schedule": crontab(minute="*/5"),
        },
        "consultar-trends": {
            "task": "tasks.qualification.consultar_trends",
            "schedule": crontab(minute="*/15"),
        },
    }
    if _flag_ativa("ATIVAR_TAREFAS_IA_SECUNDARIAS", padrao=False):
        agenda["gerar-angulos-em-teste"] = {
            "task": "src.worker_ia.gerar_angulos_em_teste",
            "schedule": crontab(minute="*/2"),
        }
        agenda["gerar-variacoes-copy"] = {
            "task": "src.worker_ia.gerar_variacoes_copy",
            "schedule": crontab(minute="*/15"),
        }
    if _flag_ativa("ATIVAR_MERCADO_LIVRE", padrao=False):
        agenda["coletar-mercado-livre"] = {
            "task": "tasks.qualification.coletar_mercado_livre",
            "schedule": crontab(hour=6, minute=30),
        }
    return agenda


app = Celery(
    "spy_pipeline",
    broker=os.environ.get("REDIS_URL"),
    include=_task_modules(),
)

app.conf.update(
    broker_connection_retry_on_startup=True,
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="America/Sao_Paulo",
    enable_utc=True,
    task_routes={
        "tasks.qualification.*": {"queue": "qualification_queue"},
        "src.worker_ia.processar_anuncio_multimodal": {"queue": "ai_multimodal_queue"},
        "src.worker_ia.reprocessar_falha_da_tabela": {"queue": "ai_multimodal_queue"},
        "src.worker_ia.gerar_angulos_em_teste": {"queue": "ai_multimodal_queue"},
        "tasks.lifecycle.expirar_ofertas_fracas": {"queue": "lifecycle_queue"},
        "tasks.lifecycle.reprocessar_falhas_ia": {"queue": "lifecycle_queue"},
        "tasks.lifecycle.alertar_dlq_ia": {"queue": "lifecycle_queue"},
        "tasks.lifecycle.coletar_paridade_cambio": {"queue": "lifecycle_queue"},
        "tasks.lifecycle.enviar_integracao_evento": {"queue": "lifecycle_queue"},
        "tasks.lifecycle.manter_particoes_oferta_vetor": {"queue": "lifecycle_queue"},
        "tasks.lifecycle.reconciliar_orfaos_r2": {"queue": "lifecycle_queue"},
        "tasks.qualification.revisar_fornecedores": {"queue": "qualification_queue"},
        "tasks.qualification.monitor_active_suppliers_task": {"queue": "qualification_queue"},
        "src.worker_ia.avaliar_amostra": {"queue": "ai_multimodal_queue"},
        "tasks.qualification.consultar_trends": {"queue": "trends_queue"},
        "tasks.qualification.coletar_mercado_livre": {"queue": "trends_queue"},
        "src.worker_ia.gerar_variacoes_copy": {"queue": "ai_multimodal_queue"},
    },
    beat_schedule=_beat_schedule(),
    worker_prefetch_multiplier=1,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    task_ignore_result=True,
    task_store_errors_even_if_ignored=True,
    task_queues=(
        Queue("qualification_queue"),
        Queue("ai_multimodal_queue"),
        Queue("lifecycle_queue"),
        Queue("trends_queue"),
    ),
)
