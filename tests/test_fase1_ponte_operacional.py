from __future__ import annotations

import json
from decimal import Decimal
from unittest.mock import MagicMock

import pytest
from src.financial.financial_calculator import (
    FinancialParameters,
    calculate_unit_economics,
)
from src.ia.offer_auditor_judge import audit_generated_offer
from src.ia.offer_generator import (
    GeneratedOfferBundle,
    HormoziBonusSchema,
    ObjecaoBelfortSchema,
    OfertaHormoziSchema,
    generate_structured_offer,
)
from src.integrations import shopify_exporter
from src.integrations.shopify_exporter import (
    ShopifyExportError,
    ShopifyExportPayload,
    ShopifyGraphQLExporter,
    build_metafields_input,
    resolve_shopify_admin_token,
    resolve_shopify_store_domain,
    shopify_configurada,
)
from src.qualification.link_authenticator import (
    SupplierMetrics,
    authenticate_supplier_link,
)
from src.tasks.celery_supplier_monitor import SupplierSnapshot, evaluate_active_suppliers


def _sample_bundle(
    anchor: float = 249.90,
    headline: str = "Organize sua cozinha em 5 minutos",
) -> GeneratedOfferBundle:
    return GeneratedOfferBundle(
        oferta_hormozi=OfertaHormoziSchema(
            headline=headline,
            valueProposition="Conjunto hermético modular que mantém alimentos frescos por mais tempo.",
            anchorPriceBrl=anchor,
            bonuses=[
                HormoziBonusSchema(
                    title="Guia de organização semanal",
                    perceivedValueBrl=39.90,
                    description="Checklist prático em PDF para organizar despensa e geladeira.",
                )
            ],
            guaranteeTitle="Garantia incondicional de 30 dias",
            guaranteeDetails="Teste em casa por 30 dias; se não gostar, devolvemos 100% do valor.",
        ),
        objecoes_belfort=[
            ObjecaoBelfortSchema(
                question=f"Pergunta real de compra número {i} sobre durabilidade?",
                answer=f"Resposta factual detalhada número {i} explicando o material livre de BPA.",
            )
            for i in range(1, 6)
        ],
        ciclo_recompra_dias=0,
        pontos_resgate=150,
    )


def test_trava_margem_liquida_abaixo_de_20_porcento() -> None:
    params = FinancialParameters(usd_to_brl=Decimal("5.80"), min_net_margin_post_cac=Decimal("0.20"))
    result = calculate_unit_economics(
        cogs_usd=Decimal("15.00"),
        params=params,
        sale_price_brl=Decimal("139.90"),
        estimated_cac_brl=Decimal("35.00"),
    )
    assert result.approved is False
    assert result.net_margin_post_cac_pct < Decimal("0.20")
    assert any("Margem líquida pós-CAC" in r for r in result.block_reasons)


def test_trava_remessa_conforme_acima_de_50_usd() -> None:
    params = FinancialParameters(usd_to_brl=Decimal("5.80"), remessa_conforme_teto_usd=Decimal("50.00"))
    result = calculate_unit_economics(
        cogs_usd=Decimal("55.00"),
        params=params,
        sale_price_brl=Decimal("999.90"),
        estimated_cac_brl=Decimal("50.00"),
        kit_viable=False,
    )
    assert result.approved is False
    assert any("Remessa Conforme" in r for r in result.block_reasons)


def test_whitelist_redirect_url_oficial_e_limpeza_canonica() -> None:
    resp_301 = MagicMock(
        status_code=301,
        headers={"Location": "https://pt.aliexpress.com/item/100500123.html?utm_source=fb&spm=abc"},
    )
    resp_200 = MagicMock(status_code=200, headers={})
    fake_get = MagicMock(side_effect=[resp_301, resp_200])

    res = authenticate_supplier_link(
        raw_url="https://aliexpress.com/e/_shortlink",
        metrics=SupplierMetrics(
            store_age_months=24,
            positive_rating_pct=Decimal("97.4"),
            confirmed_orders=450,
            badges=("Choice",),
        ),
        scraped_price=Decimal("45.00"),
        similar_sku_prices=[Decimal("42.00"), Decimal("48.00"), Decimal("50.00")],
        title="Pote Hermético Empilhável 12 Peças",
        http_get=fake_get,
        host_checker=lambda _h: True,
    )
    assert res.url_canonica_verificada is True
    assert res.canonical_supplier_url == "https://pt.aliexpress.com/item/100500123.html"
    assert res.fornecedor_score_confianca == Decimal("76.80")


def test_bloqueio_marca_registrada_e_preco_isca() -> None:
    metrics = SupplierMetrics(store_age_months=24, positive_rating_pct=Decimal("98.0"), confirmed_orders=200)

    brand_res = authenticate_supplier_link(
        raw_url="https://pt.aliexpress.com/item/1.html",
        metrics=metrics,
        scraped_price=Decimal("80.00"),
        similar_sku_prices=[Decimal("80.00")],
        title="Copo Térmico Stanley Original 1.2L",
        host_checker=lambda _h: True,
    )
    assert brand_res.url_canonica_verificada is False
    assert "stanley" in (brand_res.motivo_bloqueio_url or "").lower()

    resp_200 = MagicMock(status_code=200, headers={})
    bait_res = authenticate_supplier_link(
        raw_url="https://pt.aliexpress.com/item/2.html",
        metrics=metrics,
        scraped_price=Decimal("9.90"),
        similar_sku_prices=[Decimal("89.90"), Decimal("94.90"), Decimal("99.90")],
        title="Mini Aspirador Portátil Sem Fio",
        variant_label="somente cabo USB",
        http_get=MagicMock(return_value=resp_200),
        host_checker=lambda _h: True,
    )
    assert bait_res.url_canonica_verificada is False
    assert "Preço isca" in (bait_res.motivo_bloqueio_url or "")


def test_modelos_lidos_de_env_e_reprovacao_auditor_abaixo_de_8(monkeypatch) -> None:
    monkeypatch.setenv("GEMINI_MODEL_GENERATOR", "gemini-custom-gen")
    monkeypatch.setenv("GEMINI_MODEL_JUDGE", "gemini-custom-judge")

    bundle = _sample_bundle()
    fake_gen = MagicMock()
    fake_gen.generate_json.return_value = bundle.model_dump_json()

    generated = generate_structured_offer(
        llm=fake_gen,
        product_title="Kit Potes",
        product_specs="Kit 6 potes acrílicos 500ml.",
        ad_transcript="Organize sua cozinha.",
        sale_price_brl=Decimal("149.90"),
        cogs_usd=Decimal("8.00"),
    )
    assert generated.ciclo_recompra_dias == 0
    assert fake_gen.generate_json.call_args.kwargs["model"] == "gemini-custom-gen"

    fake_judge = MagicMock()
    fake_judge.generate_json.return_value = json.dumps(
        {
            "score_auditoria_ia": "7.2",
            "criterios": {
                "fidelidade_tecnica": "6.5",
                "compliance_regulatorio": "8.0",
                "coerencia_matematica": "8.0",
                "qualidade_portugues": "6.5",
            },
            "aprovado_para_revisao_humana": False,
            "motivos_reprovacao": ["Texto com tradução literal robótica."],
        }
    )

    verdict = audit_generated_offer(
        judge_llm=fake_judge,
        bundle=bundle,
        product_specs="Kit 6 potes acrílicos 500ml.",
        sale_price_brl=Decimal("149.90"),
        cogs_usd=Decimal("8.00"),
        usd_to_brl=Decimal("5.80"),
    )
    assert fake_judge.generate_json.call_args.kwargs["model"] == "gemini-custom-judge"
    assert verdict.aprovado_para_revisao_humana is False
    assert verdict.score_auditoria_ia < Decimal("8.0")


def test_monitor_fornecedores_alerta_ruptura_e_queda_de_margem() -> None:
    cur = MagicMock()
    cur.fetchone.return_value = None
    cur.fetchall.return_value = [
        {
            "id": 10,
            "canonical_supplier_url": "https://pt.aliexpress.com/item/10.html",
            "venda_brl": Decimal("149.90"),
            "cogs_usd": Decimal("8.00"),
            "lifecycle_status": "teste_trafego",
        },
        {
            "id": 11,
            "canonical_supplier_url": "https://pt.aliexpress.com/item/11.html",
            "venda_brl": Decimal("129.90"),
            "cogs_usd": Decimal("15.00"),
            "lifecycle_status": "escalando",
        },
    ]
    alerts: list[str] = []

    def fake_fetch(url: str) -> SupplierSnapshot:
        if "10.html" in url:
            return SupplierSnapshot(in_stock=False, current_cogs_usd=None)
        return SupplierSnapshot(in_stock=True, current_cogs_usd=Decimal("16.50"))

    stats = evaluate_active_suppliers(cur, snapshot_fetcher=fake_fetch, notifier=alerts.append)
    assert stats == {"checked": 2, "stockouts": 1, "margin_breaches": 1}
    assert any("RUPTURA DE ESTOQUE" in a for a in alerts)
    assert any("MARGEM COMPROMETIDA" in a for a in alerts)


def test_payload_graphql_5_metafields_e_versao_api_por_env(monkeypatch) -> None:
    monkeypatch.delenv("SHOPIFY_ADMIN_API_VERSION", raising=False)
    exporter_default = ShopifyGraphQLExporter(shop_domain="minha-loja.myshopify.com", admin_token="shpat_test")
    assert exporter_default.api_version == "2026-07"

    monkeypatch.setenv("SHOPIFY_ADMIN_API_VERSION", "2026-10")
    bundle = _sample_bundle()
    payload = ShopifyExportPayload(
        oferta_id=837,
        title="Kit Potes Herméticos Modulares",
        description_html="<p>Organização prática.</p>",
        price_brl=Decimal("149.90"),
        sku="OFERTA-837",
        image_urls=("https://cdn.example.com/foto1.webp",),
        oferta_hormozi=bundle.oferta_hormozi,
        objecoes_belfort=tuple(bundle.objecoes_belfort),
        cogs_usd=Decimal("9.50"),
        ciclo_recompra_dias=0,
        pontos_resgate=150,
    )

    metafields = build_metafields_input("gid://shopify/Product/123", payload)
    keys = {(m["namespace"], m["key"], m["type"]) for m in metafields}
    assert keys == {
        ("custom", "oferta_hormozi", "json"),
        ("custom", "objecoes_belfort", "json"),
        ("custom", "cogs_usd", "number_decimal"),
        ("custom", "ciclo_recompra_dias", "number_integer"),
        ("custom", "pontos_resgate", "number_integer"),
    }

    fake_post = MagicMock(
        side_effect=[
            MagicMock(
                status_code=200,
                json=lambda: {
                    "data": {
                        "productCreate": {
                            "product": {
                                "id": "gid://shopify/Product/123",
                                "status": "DRAFT",
                                "variants": {"nodes": [{"id": "gid://shopify/ProductVariant/456"}]},
                            },
                            "userErrors": [],
                        }
                    }
                },
            ),
            MagicMock(
                status_code=200,
                json=lambda: {
                    "data": {
                        "productVariantsBulkUpdate": {
                            "productVariants": [
                                {
                                    "id": "gid://shopify/ProductVariant/456",
                                    "price": "149.90",
                                    "inventoryPolicy": "CONTINUE",
                                }
                            ],
                            "userErrors": [],
                        }
                    }
                },
            ),
            MagicMock(
                status_code=200,
                json=lambda: {"data": {"metafieldsSet": {"metafields": [], "userErrors": []}}},
            ),
        ]
    )

    exporter = ShopifyGraphQLExporter(
        shop_domain="minha-loja.myshopify.com",
        admin_token="shpat_test",
        http_post=fake_post,
    )
    assert exporter.api_version == "2026-10"
    product_id = exporter.export_draft_product(payload)
    assert product_id == "gid://shopify/Product/123"
    assert fake_post.call_count == 3
    assert "/admin/api/2026-10/graphql.json" in fake_post.call_args_list[0].args[0]


DOMINIO = "loja-teste.myshopify.com"
SEGREDO = "shpss_segredo_super_secreto"


@pytest.fixture
def ambiente_oauth(monkeypatch):
    shopify_exporter._TOKEN_CACHE.clear()
    monkeypatch.setattr(shopify_exporter, "ler_segredo", lambda nome, *a, **k: __import__("os").environ.get(nome, ""))
    for nome in (
        "SHOPIFY_ADMIN_TOKEN",
        "SHOPIFY_STORE_DOMAIN",
        "LOJA_SHOPIFY_DOMINIO",
        "SHOPIFY_CLIENT_ID",
        "SHOPIFY_API_SECRET_KEY",
        "LOJA_DESTINO",
    ):
        monkeypatch.delenv(nome, raising=False)
    monkeypatch.setenv("SHOPIFY_CLIENT_ID", "client-id-1")
    monkeypatch.setenv("SHOPIFY_API_SECRET_KEY", SEGREDO)
    yield
    shopify_exporter._TOKEN_CACHE.clear()


def _resposta_oauth(token="shpat_novo", expires_in=86400, status=200):
    resp = MagicMock(status_code=status, text=f"corpo com {SEGREDO}")
    resp.json.return_value = {"access_token": token, "expires_in": expires_in}
    return resp


def test_token_estatico_vence_e_nao_usa_rede(ambiente_oauth, monkeypatch) -> None:
    monkeypatch.setenv("SHOPIFY_ADMIN_TOKEN", "shpat_estatico")
    post = MagicMock()
    assert resolve_shopify_admin_token(DOMINIO, http_post=post) == "shpat_estatico"
    post.assert_not_called()


def test_client_credentials_busca_uma_vez_e_usa_cache(ambiente_oauth) -> None:
    post = MagicMock(return_value=_resposta_oauth("shpat_a"))
    assert resolve_shopify_admin_token(DOMINIO, http_post=post) == "shpat_a"
    assert resolve_shopify_admin_token(DOMINIO, http_post=post) == "shpat_a"
    assert post.call_count == 1
    args, kwargs = post.call_args
    assert args[0] == f"https://{DOMINIO}/admin/oauth/access_token"
    assert kwargs["json"] == {
        "client_id": "client-id-1",
        "client_secret": SEGREDO,
        "grant_type": "client_credentials",
    }
    assert kwargs["allow_redirects"] is False
    assert kwargs["timeout"] == (4, 10)


def test_token_expirado_e_renovado(ambiente_oauth, monkeypatch) -> None:
    post = MagicMock(side_effect=[_resposta_oauth("shpat_1"), _resposta_oauth("shpat_2")])
    agora = [1_000_000.0]
    monkeypatch.setattr(shopify_exporter.time, "time", lambda: agora[0])
    assert resolve_shopify_admin_token(DOMINIO, http_post=post) == "shpat_1"
    agora[0] += 86400 - 599  # dentro dos 10 minutos finais: já deve renovar
    assert resolve_shopify_admin_token(DOMINIO, http_post=post) == "shpat_2"
    assert post.call_count == 2


def test_sem_credenciais_levanta_erro_claro(ambiente_oauth, monkeypatch) -> None:
    monkeypatch.delenv("SHOPIFY_CLIENT_ID")
    post = MagicMock()
    with pytest.raises(ShopifyExportError, match="SHOPIFY_ADMIN_TOKEN ou o par SHOPIFY_CLIENT_ID"):
        resolve_shopify_admin_token(DOMINIO, http_post=post)
    post.assert_not_called()


@pytest.mark.parametrize("dominio", ["evil.com", "loja.myshopify.com.evil.com", "http://169.254.169.254", ""])
def test_dominio_fora_de_myshopify_e_rejeitado_sem_rede(ambiente_oauth, dominio) -> None:
    post = MagicMock()
    with pytest.raises(ShopifyExportError):
        resolve_shopify_admin_token(dominio, http_post=post)
    post.assert_not_called()


def test_erro_oauth_nao_vaza_segredo(ambiente_oauth) -> None:
    post = MagicMock(return_value=_resposta_oauth(status=403))
    with pytest.raises(ShopifyExportError) as erro:
        resolve_shopify_admin_token(DOMINIO, http_post=post)
    assert "403" in str(erro.value)
    assert SEGREDO not in str(erro.value)
    assert "client-id-1" not in str(erro.value)


def test_dominio_prefere_novo_nome_e_cai_no_antigo(ambiente_oauth, monkeypatch) -> None:
    monkeypatch.setenv("LOJA_SHOPIFY_DOMINIO", "https://antiga.myshopify.com/")
    assert resolve_shopify_store_domain() == "antiga.myshopify.com"
    monkeypatch.setenv("SHOPIFY_STORE_DOMAIN", DOMINIO)
    assert resolve_shopify_store_domain() == DOMINIO
    monkeypatch.setenv("SHOPIFY_STORE_DOMAIN", "site.example.com")
    assert resolve_shopify_store_domain() == ""


def test_shopify_configurada_exige_destino_dominio_e_credencial(ambiente_oauth, monkeypatch) -> None:
    assert shopify_configurada() is False
    monkeypatch.setenv("LOJA_DESTINO", "shopify")
    assert shopify_configurada() is False  # sem domínio
    monkeypatch.setenv("SHOPIFY_STORE_DOMAIN", DOMINIO)
    assert shopify_configurada() is True  # par client_credentials
    monkeypatch.delenv("SHOPIFY_API_SECRET_KEY")
    assert shopify_configurada() is False
    monkeypatch.setenv("SHOPIFY_ADMIN_TOKEN", "shpat_x")
    assert shopify_configurada() is True


def test_graphql_401_descarta_token_e_repete_uma_vez(ambiente_oauth, monkeypatch) -> None:
    monkeypatch.setenv("SHOPIFY_STORE_DOMAIN", DOMINIO)
    oauth = MagicMock(side_effect=[_resposta_oauth("shpat_velho"), _resposta_oauth("shpat_fresco")])
    exporter = ShopifyGraphQLExporter.from_env(http_post=oauth)
    respostas = [
        MagicMock(status_code=401, text="unauthorized"),
        MagicMock(status_code=200, json=lambda: {"data": {"ok": True}}),
    ]
    tokens_usados: list[str] = []

    def graphql(url, **kwargs):
        tokens_usados.append(kwargs["headers"]["X-Shopify-Access-Token"])
        return respostas[len(tokens_usados) - 1]

    exporter._http_post = graphql
    assert exporter._graphql("query { x }", {}) == {"ok": True}
    assert tokens_usados == ["shpat_velho", "shpat_fresco"]
    assert oauth.call_count == 2


def test_graphql_escapa_html_em_description_html() -> None:
    bundle = _sample_bundle()
    payload = ShopifyExportPayload(
        oferta_id=900,
        title="Suporte Monitor",
        description_html='Linha 1\n<script>alert(1)</script><img src="x" onerror=alert(2)>',
        price_brl=Decimal("149.90"),
        sku="OFERTA-900",
        image_urls=(),
        oferta_hormozi=bundle.oferta_hormozi,
        objecoes_belfort=tuple(bundle.objecoes_belfort),
        cogs_usd=Decimal("9.50"),
        ciclo_recompra_dias=0,
        pontos_resgate=150,
    )
    fake_post = MagicMock(
        side_effect=[
            MagicMock(
                status_code=200,
                json=lambda: {
                    "data": {
                        "productCreate": {
                            "product": {
                                "id": "gid://shopify/Product/900",
                                "status": "DRAFT",
                                "variants": {"nodes": []},
                            },
                            "userErrors": [],
                        }
                    }
                },
            ),
            MagicMock(
                status_code=200,
                json=lambda: {"data": {"metafieldsSet": {"metafields": [], "userErrors": []}}},
            ),
        ]
    )
    exporter = ShopifyGraphQLExporter(
        shop_domain="minha-loja.myshopify.com",
        admin_token="shpat_test",
        http_post=fake_post,
    )
    exporter.export_draft_product(payload)
    variaveis = fake_post.call_args_list[0].kwargs["json"]["variables"]
    desc = variaveis["input"]["descriptionHtml"]
    assert "<script>" not in desc
    assert "<img" not in desc
    assert "Linha 1<br>" in desc
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in desc
    assert "&lt;img src=&quot;x&quot; onerror=alert(2)&gt;" in desc
