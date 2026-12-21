"""Calculadora pura de impostos de importação BR (PF Remessa Conforme vs. CNPJ) e margem líquida."""

from __future__ import annotations

import os
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Literal

from src.financial.financial_calculator import FinancialParameters

CENTAVO = Decimal("0.01")
CEM = Decimal("100")
UM = Decimal("1")
ZERO = Decimal("0")
TETO_PRC_ISENCAO_II_USD = Decimal("50.00")
TETO_PRC_USD = Decimal("3000.00")
ALIQUOTA_II_PADRAO = Decimal("0.60")

TOOLTIP_META_ADS_BR = (
    "O Gerenciador de Anúncios exibe o gasto sem o repasse fiscal BR. "
    "No modo pós-pago com taxa de 12,15%, o CPA real pago é CPA alvo ÷ 0,8785 (+13,83%)."
)


def _q2(valor: Decimal) -> Decimal:
    return valor.quantize(CENTAVO, rounding=ROUND_HALF_UP)


def _decimal_env(nome: str, padrao: str) -> Decimal:
    bruto = os.environ.get(nome, "").strip()
    if not bruto:
        return Decimal(padrao)
    try:
        valor = Decimal(bruto.replace(",", "."))
    except InvalidOperation:
        return Decimal(padrao)
    if not valor.is_finite() or valor < ZERO:
        return Decimal(padrao)
    return valor


def _fracao_pct(valor: Decimal) -> Decimal:
    """Aceita tanto percentual (ex.: 17 ou 12.15) quanto fração (ex.: 0.17)."""
    if valor >= UM:
        return valor / CEM
    return valor


@dataclass(frozen=True)
class ParametrosFiscaisBR:
    icms_pct: Decimal = Decimal("0.17")
    prc_desconto_fixo_usd: Decimal = Decimal("30.00")
    taxa_meta_ads_pct: Decimal = Decimal("0.1215")
    gateway_pct: Decimal = Decimal("0.05")
    imposto_operacao_pct: Decimal = Decimal("0.04")
    usd_to_brl: Decimal = Decimal("5.80")
    frete_medio_brl: Decimal = Decimal("22.00")

    @classmethod
    def de_ambiente(cls, financeiros: FinancialParameters | None = None) -> "ParametrosFiscaisBR":
        base = financeiros or FinancialParameters()
        icms = _fracao_pct(_decimal_env("ICMS_IMPORTACAO_PCT", "17"))
        if icms >= UM:
            icms = Decimal("0.17")
        taxa_meta = _fracao_pct(_decimal_env("TAXA_META_ADS_BR_PCT", "12.15"))
        if taxa_meta >= UM:
            taxa_meta = Decimal("0.1215")
        gateway = _fracao_pct(_decimal_env("GATEWAY_CHECKOUT_PCT", "5"))
        if gateway >= UM:
            gateway = Decimal("0.05")
        imposto_op = _fracao_pct(_decimal_env("IMPOSTO_OPERACAO_BR_PCT", "4"))
        if imposto_op >= UM:
            imposto_op = Decimal("0.04")
        return cls(
            icms_pct=icms,
            prc_desconto_fixo_usd=_decimal_env("PRC_DESCONTO_FIXO_USD", "30"),
            taxa_meta_ads_pct=taxa_meta,
            gateway_pct=gateway,
            imposto_operacao_pct=imposto_op,
            usd_to_brl=base.usd_to_brl,
            frete_medio_brl=base.frete_medio_brl,
        )


@dataclass(frozen=True)
class ResultadoTributarioUSD:
    regime: Literal["pf_prc", "cnpj_fora_prc"]
    valor_aduaneiro_usd: Decimal
    ii_usd: Decimal
    icms_usd: Decimal
    total_impostos_usd: Decimal
    custo_aterrissado_usd: Decimal
    carga_efetiva_pct: Decimal


@dataclass(frozen=True)
class CenarioMargemBR:
    regime: Literal["pf_prc", "cnpj_fora_prc"]
    rotulo: str
    tributacao_usd: ResultadoTributarioUSD
    custo_aterrissado_brl: Decimal
    impostos_importacao_brl: Decimal
    gateway_brl: Decimal
    imposto_operacao_brl: Decimal
    cpa_alvo_brl: Decimal
    cpa_real_brl: Decimal
    margem_liquida_brl: Decimal
    margem_liquida_pct: Decimal


def calcular_cpa_real_meta(
    cpa_alvo_brl: Decimal,
    taxa_meta_ads_pct: Decimal = Decimal("0.1215"),
) -> Decimal:
    """Repasse fiscal Meta Ads BR no modo pós-pago: cpa_alvo / (1 - taxa)."""
    if cpa_alvo_brl <= ZERO:
        return ZERO.quantize(CENTAVO)
    taxa = _fracao_pct(taxa_meta_ads_pct)
    if taxa < ZERO or taxa >= UM:
        raise ValueError("taxa_meta_ads_pct deve estar entre 0 e 100%.")
    return _q2(cpa_alvo_brl / (UM - taxa))


def calcular_imposto_importacao_usd(
    valor_aduaneiro_usd: Decimal,
    *,
    regime: Literal["pf_prc", "cnpj_fora_prc"],
    icms_pct: Decimal = Decimal("0.17"),
    prc_desconto_fixo_usd: Decimal = Decimal("30.00"),
) -> ResultadoTributarioUSD:
    """Calcula II + ICMS por dentro para PF Remessa Conforme ou CNPJ/Fora PRC."""
    if valor_aduaneiro_usd <= ZERO:
        raise ValueError("valor_aduaneiro_usd deve ser maior que zero.")
    icms = _fracao_pct(icms_pct)
    if icms < ZERO or icms >= UM:
        raise ValueError("icms_pct deve estar entre 0 e 100%.")

    if regime == "pf_prc":
        if valor_aduaneiro_usd <= TETO_PRC_ISENCAO_II_USD:
            ii_bruto = ZERO
        else:
            ii_bruto = max(ZERO, valor_aduaneiro_usd * ALIQUOTA_II_PADRAO - prc_desconto_fixo_usd)
    else:
        ii_bruto = valor_aduaneiro_usd * ALIQUOTA_II_PADRAO

    base_icms = valor_aduaneiro_usd + ii_bruto
    icms_bruto = (base_icms / (UM - icms)) * icms
    total_impostos_bruto = ii_bruto + icms_bruto
    carga_efetiva = (total_impostos_bruto / valor_aduaneiro_usd) * CEM

    return ResultadoTributarioUSD(
        regime=regime,
        valor_aduaneiro_usd=_q2(valor_aduaneiro_usd),
        ii_usd=_q2(ii_bruto),
        icms_usd=_q2(icms_bruto),
        total_impostos_usd=_q2(total_impostos_bruto),
        custo_aterrissado_usd=_q2(valor_aduaneiro_usd + total_impostos_bruto),
        carga_efetiva_pct=_q2(carga_efetiva),
    )


def simular_cenarios_br(
    *,
    venda_brl: Decimal,
    cogs_brl: Decimal,
    frete_brl: Decimal | None = None,
    cpa_alvo_brl: Decimal = ZERO,
    params: ParametrosFiscaisBR | None = None,
) -> dict[str, CenarioMargemBR]:
    """Compara PF Remessa Conforme vs. CNPJ/Fora PRC para uma oferta em BRL."""
    if venda_brl <= ZERO or cogs_brl <= ZERO:
        raise ValueError("venda_brl e cogs_brl devem ser maiores que zero.")
    cfg = params or ParametrosFiscaisBR.de_ambiente()
    frete = cfg.frete_medio_brl if frete_brl is None else max(ZERO, frete_brl)
    valor_aduaneiro_usd = (cogs_brl + frete) / cfg.usd_to_brl
    gateway_brl = _q2(venda_brl * cfg.gateway_pct)
    imposto_op_brl = _q2(venda_brl * cfg.imposto_operacao_pct)
    cpa_real_brl = calcular_cpa_real_meta(cpa_alvo_brl, cfg.taxa_meta_ads_pct)

    rotulos: tuple[tuple[Literal["pf_prc", "cnpj_fora_prc"], str], ...] = (
        ("pf_prc", "PF — Remessa Conforme"),
        ("cnpj_fora_prc", "CNPJ / Fora PRC"),
    )
    resultado: dict[str, CenarioMargemBR] = {}
    for regime, rotulo in rotulos:
        trib = calcular_imposto_importacao_usd(
            valor_aduaneiro_usd,
            regime=regime,
            icms_pct=cfg.icms_pct,
            prc_desconto_fixo_usd=cfg.prc_desconto_fixo_usd,
        )
        custo_aterrissado_brl = _q2(trib.custo_aterrissado_usd * cfg.usd_to_brl)
        impostos_imp_brl = _q2(trib.total_impostos_usd * cfg.usd_to_brl)
        liquida = _q2(venda_brl - custo_aterrissado_brl - gateway_brl - imposto_op_brl - cpa_real_brl)
        liquida_pct = _q2((liquida / venda_brl) * CEM)
        resultado[regime] = CenarioMargemBR(
            regime=regime,
            rotulo=rotulo,
            tributacao_usd=trib,
            custo_aterrissado_brl=custo_aterrissado_brl,
            impostos_importacao_brl=impostos_imp_brl,
            gateway_brl=gateway_brl,
            imposto_operacao_brl=imposto_op_brl,
            cpa_alvo_brl=_q2(max(ZERO, cpa_alvo_brl)),
            cpa_real_brl=cpa_real_brl,
            margem_liquida_brl=liquida,
            margem_liquida_pct=liquida_pct,
        )
    return resultado
