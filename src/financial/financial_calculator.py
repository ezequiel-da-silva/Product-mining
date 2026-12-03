"""Cálculo puro de unit economics, travas financeiras e atualização de câmbio."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from src.cambio import coletar_paridades

CENTAVO = Decimal("0.01")
TAXA_PRECISAO = Decimal("0.0001")
UM = Decimal("1")
ZERO = Decimal("0")


class FinancialParameters(BaseModel):
    model_config = ConfigDict(frozen=True)

    simples_nacional_pct: Decimal = Field(default=Decimal("0.0600"), ge=ZERO, lt=UM)
    gateway_antecipacao_pct: Decimal = Field(default=Decimal("0.0599"), ge=ZERO, lt=UM)
    gateway_fixo_brl: Decimal = Field(default=Decimal("1.00"), ge=ZERO)
    frete_medio_brl: Decimal = Field(default=Decimal("22.00"), ge=ZERO)
    reserva_devolucao_pct: Decimal = Field(default=Decimal("0.0300"), ge=ZERO, lt=UM)
    remessa_conforme_teto_usd: Decimal = Field(default=Decimal("50.00"), gt=ZERO)
    min_net_margin_post_cac: Decimal = Field(default=Decimal("0.2000"), gt=ZERO, lt=UM)
    cny_to_usd: Decimal = Field(default=Decimal("0.138000"), gt=ZERO)
    usd_to_brl: Decimal = Field(default=Decimal("5.800000"), gt=ZERO)


class UnitEconomicsResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    cogs_usd: Decimal
    cogs_brl: Decimal
    suggested_price_brl: Decimal
    variable_fees_brl: Decimal
    contribution_margin_brl: Decimal
    contribution_margin_pct: Decimal
    max_cpa_brl: Decimal
    estimated_cac_brl: Decimal
    net_profit_post_cac_brl: Decimal
    net_margin_post_cac_pct: Decimal
    approved: bool
    block_reasons: tuple[str, ...] = ()


def _q2(valor: Decimal) -> Decimal:
    return valor.quantize(CENTAVO, rounding=ROUND_HALF_UP)


def _q4(valor: Decimal) -> Decimal:
    return valor.quantize(TAXA_PRECISAO, rounding=ROUND_HALF_UP)


def convert_supplier_cost_to_usd(
    cost: Decimal,
    currency: Literal["USD", "CNY", "BRL"],
    params: FinancialParameters,
) -> Decimal:
    if cost <= ZERO:
        raise ValueError("Custo do fornecedor deve ser positivo.")
    if currency == "USD":
        return _q2(cost)
    if currency == "CNY":
        return _q2(cost * params.cny_to_usd)
    return _q2(cost / params.usd_to_brl)


def calculate_unit_economics(
    *,
    cogs_usd: Decimal,
    params: FinancialParameters,
    sale_price_brl: Decimal | None = None,
    estimated_cac_brl: Decimal | None = None,
    target_markup: Decimal = Decimal("3.0"),
    kit_viable: bool = False,
) -> UnitEconomicsResult:
    """Calcula unit economics e aplica travas hard de Remessa Conforme e margem pós-CAC."""
    if cogs_usd <= ZERO:
        raise ValueError("cogs_usd deve ser maior que zero.")

    cogs_usd_q = _q2(cogs_usd)
    cogs_brl = _q2(cogs_usd_q * params.usd_to_brl)

    variable_rate = (
        params.simples_nacional_pct
        + params.gateway_antecipacao_pct
        + params.reserva_devolucao_pct
    )
    if variable_rate >= UM:
        raise ValueError("Soma de alíquotas variáveis não pode ser >= 100%.")

    fixed_cost = cogs_brl + params.frete_medio_brl + params.gateway_fixo_brl
    denominator = UM - variable_rate - params.min_net_margin_post_cac
    if denominator <= ZERO:
        raise ValueError("Soma de alíquotas variáveis e margem mínima não pode ser >= 100%.")

    min_viable_price = fixed_cost / denominator
    raw_suggested = max(cogs_brl * target_markup, min_viable_price)
    suggested_price_brl = _q2(raw_suggested)
    price = _q2(sale_price_brl) if sale_price_brl is not None else suggested_price_brl

    if price <= ZERO:
        raise ValueError("sale_price_brl deve ser maior que zero.")

    variable_fees_brl = _q2(price * variable_rate + params.gateway_fixo_brl)
    contribution_margin_brl = _q2(price - cogs_brl - params.frete_medio_brl - variable_fees_brl)
    contribution_margin_pct = _q4(contribution_margin_brl / price)

    target_net_profit = _q2(price * params.min_net_margin_post_cac)
    max_cpa_brl = _q2(max(ZERO, contribution_margin_brl - target_net_profit))

    cac = _q2(estimated_cac_brl) if estimated_cac_brl is not None else _q2(price * Decimal("0.25"))
    net_profit_post_cac_brl = _q2(contribution_margin_brl - cac)
    net_margin_post_cac_pct = _q4(net_profit_post_cac_brl / price)

    reasons: list[str] = []
    if cogs_usd_q > params.remessa_conforme_teto_usd and not kit_viable:
        reasons.append(
            f"COGS unitário (US$ {cogs_usd_q}) excede teto Remessa Conforme "
            f"(US$ {params.remessa_conforme_teto_usd}) sem viabilidade de kit."
        )
    if net_margin_post_cac_pct < params.min_net_margin_post_cac:
        reasons.append(
            f"Margem líquida pós-CAC ({net_margin_post_cac_pct * 100:.2f}%) "
            f"abaixo do mínimo ({params.min_net_margin_post_cac * 100:.2f}%)."
        )

    return UnitEconomicsResult(
        cogs_usd=cogs_usd_q,
        cogs_brl=cogs_brl,
        suggested_price_brl=suggested_price_brl,
        variable_fees_brl=variable_fees_brl,
        contribution_margin_brl=contribution_margin_brl,
        contribution_margin_pct=contribution_margin_pct,
        max_cpa_brl=max_cpa_brl,
        estimated_cac_brl=cac,
        net_profit_post_cac_brl=net_profit_post_cac_brl,
        net_margin_post_cac_pct=net_margin_post_cac_pct,
        approved=len(reasons) == 0,
        block_reasons=tuple(reasons),
    )


def load_financial_parameters(cur) -> FinancialParameters:
    cur.execute(
        """
        SELECT simples_nacional_pct, gateway_antecipacao_pct, gateway_fixo_brl,
               frete_medio_brl, reserva_devolucao_pct, remessa_conforme_teto_usd,
               min_net_margin_post_cac, cny_to_usd, usd_to_brl
        FROM financial_parameters
        WHERE id = 1
        """
    )
    row = cur.fetchone()
    if not row:
        return FinancialParameters()
    return FinancialParameters.model_validate(row)


def update_daily_fx_rates(cur, vigencia: date | None = None) -> tuple[Decimal, Decimal] | None:
    """Atualiza CNY->USD e USD->BRL usando a coleta segura Bacen/AwesomeAPI."""
    dia = vigencia or datetime.now(timezone.utc).date()
    paridades = coletar_paridades(dia)
    mapa = {moeda: taxa for moeda, taxa, _fonte in paridades}
    usd_brl = mapa.get("USD")
    cny_brl = mapa.get("CNY")
    if usd_brl is None or cny_brl is None or usd_brl <= ZERO:
        return None
    cny_usd = (cny_brl / usd_brl).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
    usd_brl_q = usd_brl.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
    cur.execute(
        """
        UPDATE financial_parameters
        SET cny_to_usd = %(cny_usd)s,
            usd_to_brl = %(usd_brl)s,
            fx_updated_at = CURRENT_TIMESTAMP,
            updated_at = CURRENT_TIMESTAMP
        WHERE id = 1
        """,
        {"cny_usd": cny_usd, "usd_to_brl": usd_brl_q},
    )
    return cny_usd, usd_brl_q
