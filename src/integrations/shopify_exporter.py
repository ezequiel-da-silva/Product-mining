"""Exportação idempotente de rascunho na Shopify via Admin GraphQL API."""

from __future__ import annotations

import html
import json
import os
import re
import time
from decimal import Decimal
from typing import Any, Callable
from urllib.parse import urlsplit

import requests
from core.secrets import ler_segredo
from pydantic import BaseModel, ConfigDict, Field
from src.ia.offer_generator import ObjecaoBelfortSchema, OfertaHormoziSchema

DEFAULT_SHOPIFY_API_VERSION = "2026-07"
_DOMINIO_SHOPIFY = re.compile(r"^[a-z0-9][a-z0-9-]*\.myshopify\.com$")
_MARGEM_RENOVACAO_SEGUNDOS = 600

# domínio -> (token, expira em segundos desde a época). Vive só no processo.
_TOKEN_CACHE: dict[str, tuple[str, float]] = {}


def get_shopify_api_version() -> str:
    return os.environ.get("SHOPIFY_ADMIN_API_VERSION", "").strip() or DEFAULT_SHOPIFY_API_VERSION


def normalizar_dominio_shopify(bruto: str) -> str:
    """Aceita só domínio *.myshopify.com (nu ou https://), sem userinfo, porta nem path."""
    texto = (bruto or "").strip()
    if not texto:
        return ""
    if "://" in texto:
        parsed = urlsplit(texto)
        if parsed.scheme.lower() != "https":
            return ""
    else:
        parsed = urlsplit(f"https://{texto}")
    if parsed.username is not None or parsed.password is not None:
        return ""
    try:
        if parsed.port is not None:
            return ""
    except ValueError:
        return ""
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        return ""
    host = (parsed.hostname or "").lower()
    return host if _DOMINIO_SHOPIFY.fullmatch(host) else ""


def resolve_shopify_store_domain() -> str:
    """Prefere SHOPIFY_STORE_DOMAIN e cai em LOJA_SHOPIFY_DOMINIO. Só aceita *.myshopify.com."""
    bruto = ler_segredo("SHOPIFY_STORE_DOMAIN").strip() or ler_segredo("LOJA_SHOPIFY_DOMINIO").strip()
    return normalizar_dominio_shopify(bruto)


def _token_estatico() -> str:
    return ler_segredo("SHOPIFY_ADMIN_TOKEN").strip()


def _par_client_credentials() -> tuple[str, str]:
    return ler_segredo("SHOPIFY_CLIENT_ID").strip(), ler_segredo("SHOPIFY_API_SECRET_KEY").strip()


def shopify_configurada() -> bool:
    """Loja de destino ligada, domínio válido e credencial (token estático ou par client_credentials)."""
    if os.environ.get("LOJA_DESTINO", "").strip() != "shopify":
        return False
    if not resolve_shopify_store_domain():
        return False
    if _token_estatico():
        return True
    client_id, client_secret = _par_client_credentials()
    return bool(client_id and client_secret)


def invalidar_token_em_cache(shop_domain: str) -> None:
    _TOKEN_CACHE.pop(shop_domain.strip().rstrip("/").lower(), None)


def resolve_shopify_admin_token(
    shop_domain: str,
    http_post: Callable[..., requests.Response] = requests.post,
) -> str:
    """Token estático, ou token obtido e renovado por client_credentials (cache até 10 min antes de expirar)."""
    estatico = _token_estatico()
    if estatico:
        return estatico

    client_id, client_secret = _par_client_credentials()
    if not client_id or not client_secret:
        raise ShopifyExportError("Configure SHOPIFY_ADMIN_TOKEN ou o par SHOPIFY_CLIENT_ID + SHOPIFY_API_SECRET_KEY.")

    dominio = normalizar_dominio_shopify(shop_domain)
    if not dominio:
        # O segredo só sai para um domínio *.myshopify.com.
        raise ShopifyExportError("Domínio da loja inválido: use o formato nome.myshopify.com.")

    em_cache = _TOKEN_CACHE.get(dominio)
    if em_cache and em_cache[1] > time.time():
        return em_cache[0]

    resp = http_post(
        f"https://{dominio}/admin/oauth/access_token",
        json={
            "client_id": client_id,
            "client_secret": client_secret,
            "grant_type": "client_credentials",
        },
        timeout=(4, 10),
        allow_redirects=False,
    )
    if resp.status_code != 200:
        raise ShopifyExportError(f"Falha OAuth client_credentials: HTTP {resp.status_code}.")
    try:
        corpo = resp.json()
        token = str(corpo["access_token"]).strip()
        expira_em = int(corpo.get("expires_in", 86400))
    except (ValueError, KeyError, TypeError) as erro:
        raise ShopifyExportError("Resposta OAuth da Shopify sem access_token válido.") from erro
    if not token:
        raise ShopifyExportError("Resposta OAuth da Shopify sem access_token válido.")
    _TOKEN_CACHE[dominio] = (token, time.time() + max(60, expira_em - _MARGEM_RENOVACAO_SEGUNDOS))
    return token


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

QUERY_PRODUCT_VARIANTS = """
query ProductVariants($id: ID!) {
  product(id: $id) {
    id
    variants(first: 1) {
      nodes {
        id
      }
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


def _escape_description_html(texto: str) -> str:
    normalizado = str(texto or "").replace("\r\n", "\n").replace("\r", "\n")
    return html.escape(normalizado, quote=True).replace("\n", "<br>")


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
        renovar_token: Callable[[], str] | None = None,
    ) -> None:
        resolved_version = (api_version or "").strip() or get_shopify_api_version()
        dominio = normalizar_dominio_shopify(shop_domain)
        if not dominio:
            raise ShopifyExportError("Domínio da loja inválido: use o formato nome.myshopify.com.")
        self.api_version = resolved_version
        self._endpoint = f"https://{dominio}/admin/api/{resolved_version}/graphql.json"
        self._headers = {
            "X-Shopify-Access-Token": admin_token.strip(),
            "Content-Type": "application/json",
        }
        self._http_post = http_post
        self._renovar_token = renovar_token

    @classmethod
    def from_env(
        cls,
        *,
        http_post: Callable[..., requests.Response] = requests.post,
    ) -> "ShopifyGraphQLExporter":
        """Domínio e credenciais do ambiente. Sem token estático, o token vem de client_credentials."""
        dominio = resolve_shopify_store_domain()
        if not dominio:
            raise ShopifyExportError("Configure SHOPIFY_STORE_DOMAIN no formato nome.myshopify.com.")
        token = resolve_shopify_admin_token(dominio, http_post=http_post)
        renovar: Callable[[], str] | None = None
        if not _token_estatico():

            def renovar() -> str:
                invalidar_token_em_cache(dominio)
                return resolve_shopify_admin_token(dominio, http_post=http_post)

        return cls(
            shop_domain=dominio,
            admin_token=token,
            http_post=http_post,
            renovar_token=renovar,
        )

    def _graphql(self, query: str, variables: dict[str, Any], _repetiu: bool = False) -> dict[str, Any]:
        resp = self._http_post(
            self._endpoint,
            json={"query": query, "variables": variables},
            headers=self._headers,
            timeout=(4, 15),
            allow_redirects=False,
        )
        if resp.status_code == 401 and self._renovar_token is not None and not _repetiu:
            self._headers["X-Shopify-Access-Token"] = self._renovar_token().strip()
            return self._graphql(query, variables, _repetiu=True)
        if resp.status_code != 200:
            raise ShopifyExportError(f"Shopify GraphQL HTTP {resp.status_code}: {resp.text[:300]}")
        body = resp.json()
        if body.get("errors"):
            raise ShopifyExportError(f"Shopify GraphQL errors: {body['errors']}")
        return body["data"]

    def export_draft_product(
        self,
        payload: ShopifyExportPayload,
        *,
        existing_product_id: str | None = None,
        on_product_created: Callable[[str], None] | None = None,
    ) -> str:
        if existing_product_id:
            product_id = existing_product_id
            existente = self._graphql(QUERY_PRODUCT_VARIANTS, {"id": product_id}).get("product")
            if not isinstance(existente, dict):
                raise ShopifyExportError(f"Produto Shopify não encontrado para retomada: {product_id}")
            variants = existente.get("variants", {}).get("nodes", [])
        else:
            media = [{"originalSource": url, "mediaContentType": "IMAGE"} for url in payload.image_urls[:8]]
            created = self._graphql(
                MUTATION_PRODUCT_CREATE,
                {
                    "input": {
                        "title": payload.title,
                        "descriptionHtml": _escape_description_html(payload.description_html),
                        "status": "DRAFT",
                    },
                    "media": media or None,
                },
            )["productCreate"]

            if created.get("userErrors"):
                raise ShopifyExportError(f"productCreate userErrors: {created['userErrors']}")

            product = created["product"]
            product_id = product["id"]
            if on_product_created is not None:
                on_product_created(product_id)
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
