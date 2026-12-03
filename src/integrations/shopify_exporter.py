"""Exportação idempotente de rascunho na Shopify via Admin GraphQL API."""

from __future__ import annotations

import json
import os
from decimal import Decimal
from typing import Any, Callable

import requests
from pydantic import BaseModel, ConfigDict, Field

from src.ia.offer_generator import ObjecaoBelfortSchema, OfertaHormoziSchema

DEFAULT_SHOPIFY_API_VERSION = "2026-07"


def get_shopify_api_version() -> str:
    return os.environ.get("SHOPIFY_ADMIN_API_VERSION", "").strip() or DEFAULT_SHOPIFY_API_VERSION


MUTATION_PRODUCT_CREATE = """
mutation ProductCreate($input: ProductInput!, $media: [CreateMediaInput!]) {
  productCreate(input: $input, media: $media) {
    product {
      id
      status
      variants(first: 1) {
        nodes {
          id
        }
      }
    }
    userErrors {
      field
      message
    }
  }
}
"""

MUTATION_VARIANT_UPDATE = """
mutation ProductVariantsBulkUpdate($productId: ID!, $variants: [ProductVariantsBulkInput!]!) {
  productVariantsBulkUpdate(productId: $productId, variants: $variants) {
    productVariants {
      id
      price
      inventoryPolicy
    }
    userErrors {
      field
      message
    }
  }
}
"""

MUTATION_METAFIELDS_SET = """
mutation MetafieldsSet($metafields: [MetafieldsSetInput!]!) {
  metafieldsSet(metafields: $metafields) {
    metafields {
      namespace
      key
      type
    }
    userErrors {
      field
      message
    }
  }
}
"""


class ShopifyExportPayload(BaseModel):
    model_config = ConfigDict(frozen=True)

    oferta_id: int
    title: str = Field(min_length=3, max_length=255)
    description_html: str
    price_brl: Decimal = Field(gt=Decimal("0"))
    sku: str
    image_urls: tuple[str, ...] = ()
    oferta_hormozi: OfertaHormoziSchema
    objecoes_belfort: tuple[ObjecaoBelfortSchema, ...] = Field(min_length=5)
    cogs_usd: Decimal = Field(gt=Decimal("0"))
    ciclo_recompra_dias: int
    pontos_resgate: int = Field(ge=0)


class ShopifyExportError(RuntimeError):
    pass


def build_metafields_input(owner_id: str, payload: ShopifyExportPayload) -> list[dict[str, str]]:
    """Monta os 5 metafields exatos exigidos pelo storefront next-dato."""
    return [
        {
            "ownerId": owner_id,
            "namespace": "custom",
            "key": "oferta_hormozi",
            "type": "json",
            "value": payload.oferta_hormozi.model_dump_json(),
        },
        {
            "ownerId": owner_id,
            "namespace": "custom",
            "key": "objecoes_belfort",
            "type": "json",
            "value": json.dumps(
                [item.model_dump() for item in payload.objecoes_belfort],
                ensure_ascii=False,
            ),
        },
        {
            "ownerId": owner_id,
            "namespace": "custom",
            "key": "cogs_usd",
            "type": "number_decimal",
            "value": f"{payload.cogs_usd.quantize(Decimal('0.01'))}",
        },
        {
            "ownerId": owner_id,
            "namespace": "custom",
            "key": "ciclo_recompra_dias",
            "type": "number_integer",
            "value": str(payload.ciclo_recompra_dias),
        },
        {
            "ownerId": owner_id,
            "namespace": "custom",
            "key": "pontos_resgate",
            "type": "number_integer",
            "value": str(payload.pontos_resgate),
        },
    ]


class ShopifyGraphQLExporter:
    def __init__(
        self,
        *,
        shop_domain: str,
        admin_token: str,
        api_version: str | None = None,
        http_post: Callable[..., requests.Response] = requests.post,
    ) -> None:
        resolved_version = (api_version or "").strip() or get_shopify_api_version()
        self.api_version = resolved_version
        self._endpoint = f"https://{shop_domain.strip().rstrip('/')}/admin/api/{resolved_version}/graphql.json"
        self._headers = {
            "X-Shopify-Access-Token": admin_token.strip(),
            "Content-Type": "application/json",
        }
        self._http_post = http_post

    def _graphql(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        resp = self._http_post(
            self._endpoint,
            json={"query": query, "variables": variables},
            headers=self._headers,
            timeout=(4, 15),
        )
        if resp.status_code != 200:
            raise ShopifyExportError(f"Shopify GraphQL HTTP {resp.status_code}: {resp.text[:300]}")
        body = resp.json()
        if body.get("errors"):
            raise ShopifyExportError(f"Shopify GraphQL errors: {body['errors']}")
        return body["data"]

    def export_draft_product(self, payload: ShopifyExportPayload) -> str:
        media = [
            {"originalSource": url, "mediaContentType": "IMAGE"}
            for url in payload.image_urls[:8]
        ]
        created = self._graphql(
            MUTATION_PRODUCT_CREATE,
            {
                "input": {
                    "title": payload.title,
                    "descriptionHtml": payload.description_html,
                    "status": "DRAFT",
                },
                "media": media or None,
            },
        )["productCreate"]

        if created.get("userErrors"):
            raise ShopifyExportError(f"productCreate userErrors: {created['userErrors']}")

        product = created["product"]
        product_id: str = product["id"]
        variants = product.get("variants", {}).get("nodes", [])
        if variants:
            variant_update = self._graphql(
                MUTATION_VARIANT_UPDATE,
                {
                    "productId": product_id,
                    "variants": [
                        {
                            "id": variants[0]["id"],
                            "price": str(payload.price_brl.quantize(Decimal("0.01"))),
                            "inventoryPolicy": "CONTINUE",
                            "inventoryItem": {"sku": payload.sku},
                        }
                    ],
                },
            )["productVariantsBulkUpdate"]
            if variant_update.get("userErrors"):
                raise ShopifyExportError(f"variantUpdate userErrors: {variant_update['userErrors']}")

        mf_result = self._graphql(
            MUTATION_METAFIELDS_SET,
            {"metafields": build_metafields_input(product_id, payload)},
        )["metafieldsSet"]
        if mf_result.get("userErrors"):
            raise ShopifyExportError(f"metafieldsSet userErrors: {mf_result['userErrors']}")

        return product_id
