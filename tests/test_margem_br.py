"""Testes unitários da calculadora fiscal BR (PF Remessa Conforme, CNPJ e Meta Ads BR)."""

from decimal import Decimal

from src.margem_br import (
    ParametrosFiscaisBR,
    calcular_cpa_real_meta,
    calcular_imposto_importacao_usd,
    simular_cenarios_br,
)


def test_pf_remessa_conforme_ate_50_usd_icms_17_e_20():
    res_17 = calcular_imposto_importacao_usd(
        Decimal("50.00"),
        regime="pf_prc",
        icms_pct=Decimal("0.17"),
    )
    assert res_17.ii_usd == Decimal("0.00")
    assert res_17.carga_efetiva_pct == Decimal("20.48")
    assert res_17.icms_usd == Decimal("10.24")
    assert res_17.custo_aterrissado_usd == Decimal("60.24")

    res_20 = calcular_imposto_importacao_usd(
        Decimal("50.00"),
        regime="pf_prc",
        icms_pct=Decimal("0.20"),
    )
    assert res_20.ii_usd == Decimal("0.00")
    assert res_20.carga_efetiva_pct == Decimal("25.00")
    assert res_20.icms_usd == Decimal("12.50")
    assert res_20.custo_aterrissado_usd == Decimal("62.50")


def test_pf_remessa_conforme_100_usd_ii_30_mais_icms_por_dentro():
    res = calcular_imposto_importacao_usd(
        Decimal("100.00"),
        regime="pf_prc",
        icms_pct=Decimal("0.17"),
        prc_desconto_fixo_usd=Decimal("30.00"),
    )
    # II = 60% * 100 - 30 = 30.00; ICMS por dentro sobre 130.00 = (130 / 0.83) * 0.17 = 26.63
    assert res.ii_usd == Decimal("30.00")
    assert res.icms_usd == Decimal("26.63")
    assert res.total_impostos_usd == Decimal("56.63")
    assert res.custo_aterrissado_usd == Decimal("156.63")
    assert res.carga_efetiva_pct == Decimal("56.63")


def test_cnpj_fora_prc_icms_17_e_20():
    res_17 = calcular_imposto_importacao_usd(
        Decimal("50.00"),
        regime="cnpj_fora_prc",
        icms_pct=Decimal("0.17"),
    )
    assert res_17.ii_usd == Decimal("30.00")
    assert res_17.carga_efetiva_pct == Decimal("92.77")

    res_20 = calcular_imposto_importacao_usd(
        Decimal("50.00"),
        regime="cnpj_fora_prc",
        icms_pct=Decimal("0.20"),
    )
    assert res_20.ii_usd == Decimal("30.00")
    assert res_20.icms_usd == Decimal("20.00")
    assert res_20.carga_efetiva_pct == Decimal("100.00")
    assert res_20.custo_aterrissado_usd == Decimal("100.00")


def test_repasse_meta_ads_br_pos_pago():
    assert calcular_cpa_real_meta(Decimal("100.00"), Decimal("0.1215")) == Decimal("113.83")
    assert calcular_cpa_real_meta(Decimal("100.00"), Decimal("12.15")) == Decimal("113.83")
    assert calcular_cpa_real_meta(Decimal("0.00")) == Decimal("0.00")


def test_simular_cenarios_br_compara_pf_prc_e_cnpj():
    cfg = ParametrosFiscaisBR(
        icms_pct=Decimal("0.17"),
        prc_desconto_fixo_usd=Decimal("30.00"),
        taxa_meta_ads_pct=Decimal("0.1215"),
        gateway_pct=Decimal("0.05"),
        imposto_operacao_pct=Decimal("0.04"),
        usd_to_brl=Decimal("5.80"),
        frete_medio_brl=Decimal("22.00"),
    )
    cenarios = simular_cenarios_br(
        venda_brl=Decimal("199.90"),
        cogs_brl=Decimal("58.00"),
        cpa_alvo_brl=Decimal("35.00"),
        params=cfg,
    )
    pf = cenarios["pf_prc"]
    cnpj = cenarios["cnpj_fora_prc"]
    assert pf.cpa_real_brl == Decimal("39.84")
    assert cnpj.cpa_real_brl == Decimal("39.84")
    assert pf.impostos_importacao_brl < cnpj.impostos_importacao_brl
    assert pf.margem_liquida_brl > cnpj.margem_liquida_brl
    assert pf.gateway_brl == Decimal("10.00")
    assert pf.imposto_operacao_brl == Decimal("8.00")
