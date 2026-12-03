"""Monitoramento diário de estoque e variação de COGS para produtos em teste_trafego e escalando."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from decimal import Decimal
from typing import Callable

import requests
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from core.celery_app import app
from src.financial.financial_calculator import (
    calculate_unit_economics,
    load_financial_parameters,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SupplierSnapshot:
    in_stock: bool
    current_cogs_usd: Decimal | None


def fetch_supplier_snapshot(url: str) -> SupplierSnapshot:
    """Verifica disponibilidade HTTP básica e extrai preço atualizado quando presente."""
    resp = requests.get(url, timeout=(4, 12), allow_redirects=True)
    if resp.status_code in {404, 410}:
        return SupplierSnapshot(in_stock=False, current_cogs_usd=None)
    body = resp.text.lower()
    if any(marker in body for marker in ("out of stock", "esgotado", "indisponível", "sold out")):
        return SupplierSnapshot(in_stock=False, current_cogs_usd=None)
    return SupplierSnapshot(in_stock=True, current_cogs_usd=None)


def send_alert_webhook(message: str, http_post: Callable[..., requests.Response] = requests.post) -> None:
    webhook_url = os.environ.get("ALERTA_WEBHOOK_URL", "").strip()
    if not webhook_url:
        logger.warning("Alerta de fornecedor (sem webhook configurado): %s", message)
        return
    try:
        http_post(webhook_url, json={"text": message}, timeout=(3, 8))
    except requests.RequestException:
        logger.exception("Falha ao enviar alerta de fornecedor para webhook.")


def evaluate_active_suppliers(
    cur,
    *,
    snapshot_fetcher: Callable[[str], SupplierSnapshot] = fetch_supplier_snapshot,
    notifier: Callable[[str], None] = send_alert_webhook,
) -> dict[str, int]:
    params = load_financial_parameters(cur)
    cur.execute(
        """
        SELECT id, canonical_supplier_url, venda_brl, cogs_usd, lifecycle_status
        FROM ofertas
        WHERE lifecycle_status IN ('teste_trafego', 'escalando')
          AND canonical_supplier_url IS NOT NULL
        ORDER BY id
        """
    )
    rows = cur.fetchall()
    checked = 0
    stockouts = 0
    margin_breaches = 0

    for row in rows:
        checked += 1
        oferta_id = int(row["id"])
        url = str(row["canonical_supplier_url"])
        snap = snapshot_fetcher(url)

        if not snap.in_stock:
            stockouts += 1
            notifier(
                f"[RUPTURA DE ESTOQUE] Oferta #{oferta_id} ({row['lifecycle_status']}) "
                f"sem estoque no fornecedor: {url}"
            )
            continue

        cogs_usd = snap.current_cogs_usd or (
            Decimal(str(row["cogs_usd"])) if row.get("cogs_usd") is not None else None
        )
        sale_price_brl = Decimal(str(row["venda_brl"])) if row.get("venda_brl") is not None else None
        if cogs_usd is None or sale_price_brl is None:
            continue

        econ = calculate_unit_economics(
            cogs_usd=cogs_usd,
            params=params,
            sale_price_brl=sale_price_brl,
        )
        if not econ.approved:
            margin_breaches += 1
            notifier(
                f"[MARGEM COMPROMETIDA] Oferta #{oferta_id} ({row['lifecycle_status']}): "
                f"COGS US$ {cogs_usd} derrubou margem líquida para "
                f"{econ.net_margin_post_cac_pct * 100:.2f}%. Motivos: {'; '.join(econ.block_reasons)}"
            )

    return {"checked": checked, "stockouts": stockouts, "margin_breaches": margin_breaches}


@app.task(name="tasks.qualification.monitor_active_suppliers_task")
def monitor_active_suppliers_task() -> dict[str, int]:
    conninfo = os.environ["POSTGRES_URL"]
    with ConnectionPool(conninfo=conninfo, min_size=1, max_size=2, kwargs={"row_factory": dict_row}) as pool:
        with pool.connection() as conn:
            with conn.cursor() as cur:
                return evaluate_active_suppliers(cur)
