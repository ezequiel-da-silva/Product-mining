"""Validador de URL oficial, reputação de fornecedor, preço isca e marcas registradas."""

from __future__ import annotations

import re
import statistics
from decimal import Decimal
from typing import Callable, Iterable
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import requests
from core.http_seguro import abrir_requisicao_fixada, host_publico, resolver_publico
from pydantic import BaseModel, ConfigDict, Field

OFFICIAL_ALLOWED_DOMAINS: frozenset[str] = frozenset(
    {
        "1688.com",
        "detail.1688.com",
        "aliexpress.com",
        "pt.aliexpress.com",
        "alibaba.com",
        "mercadolivre.com.br",
        "shopee.com.br",
    }
)

PROTECTED_BRANDS: frozenset[str] = frozenset(
    {
        "nike",
        "adidas",
        "apple",
        "iphone",
        "airpods",
        "dyson",
        "stanley",
        "la roche-posay",
        "laroche-posay",
        "rolex",
        "louis vuitton",
        "gucci",
        "prada",
        "chanel",
        "samsung",
        "sony",
        "nintendo",
        "jbl",
        "lego",
        "ray-ban",
    }
)

RECOGNIZED_BADGES: frozenset[str] = frozenset(
    {"choice", "top brand", "poderoso comerciante 1688", "super merchant", "official store"}
)

_TRACKING_PARAM_PREFIXES = ("utm_", "spm", "aff_", "algo_", "pvid", "scm", "sk", "clickid")
_BAIT_KEYWORDS = re.compile(
    r"\b(cabo|adesivo|pel[ií]cula|caixa\s+vazia|somente\s+tampa|acess[oó]rio\s+avulso|pe[cç]a\s+reposi[cç][aã]o)\b",
    re.IGNORECASE,
)


class SupplierMetrics(BaseModel):
    model_config = ConfigDict(frozen=True)

    store_age_months: int = Field(ge=0)
    positive_rating_pct: Decimal = Field(ge=Decimal("0"), le=Decimal("100"))
    confirmed_orders: int = Field(ge=0)
    badges: tuple[str, ...] = ()


class LinkAuthenticationResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    url_canonica_verificada: bool
    canonical_supplier_url: str | None
    fornecedor_score_confianca: Decimal
    motivo_bloqueio_url: str | None = None


def is_official_domain(hostname: str | None) -> bool:
    if not hostname:
        return False
    host = hostname.strip().lower().rstrip(".")
    return host in OFFICIAL_ALLOWED_DOMAINS or any(host.endswith(f".{domain}") for domain in OFFICIAL_ALLOWED_DOMAINS)


def clean_canonical_url(url: str) -> str:
    parts = urlsplit(url.strip())
    kept_query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=False)
        if not k.lower().startswith(_TRACKING_PARAM_PREFIXES)
    ]
    return urlunsplit(
        (
            "https",
            (parts.hostname or "").lower().rstrip("."),
            parts.path.rstrip("/") or "/",
            urlencode(kept_query),
            "",
        )
    )


def _fetch_hop(
    current: str,
    hostname: str,
    *,
    timeout: tuple[int, int],
    http_get: Callable[..., requests.Response] | None,
    host_checker: Callable[[str], bool] | None,
    resolver: Callable[[str], list[str] | None],
) -> tuple[requests.Response | None, str | None]:
    if http_get is None:
        if host_checker is not None and not host_checker(hostname):
            return None, "Host privado ou não resolvível bloqueado (SSRF)."
        ips = resolver(hostname)
        if not ips:
            return None, "Host privado ou não resolvível bloqueado (SSRF)."
        try:
            resp = abrir_requisicao_fixada(current, hostname, ips[0], timeout=timeout, stream=False)
            return resp, None
        except requests.exceptions.SSLError:
            return None, "Certificado SSL inválido."
        except (requests.RequestException, ValueError) as exc:
            return None, f"Falha de rede ao resolver URL: {exc}"

    checker = host_checker if host_checker is not None else host_publico
    if not checker(hostname):
        return None, "Host privado ou não resolvível bloqueado (SSRF)."
    try:
        return http_get(current, allow_redirects=False, timeout=timeout, verify=True), None
    except requests.exceptions.SSLError:
        return None, "Certificado SSL inválido."
    except requests.RequestException as exc:
        return None, f"Falha de rede ao resolver URL: {exc}"


def resolve_and_validate_url(
    url: str,
    *,
    max_redirects: int = 5,
    timeout: tuple[int, int] = (4, 10),
    http_get: Callable[..., requests.Response] | None = None,
    host_checker: Callable[[str], bool] | None = None,
    resolver: Callable[[str], list[str] | None] = resolver_publico,
) -> tuple[str | None, str | None]:
    """Resolve 301/302 com IP pinning, verificação SSL ativa, trava SSRF e whitelist de domínios."""
    current = url.strip()
    for _ in range(max_redirects + 1):
        parsed = urlsplit(current)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return None, "URL inválida ou protocolo não permitido."

        resp, fetch_err = _fetch_hop(
            current,
            parsed.hostname,
            timeout=timeout,
            http_get=http_get,
            host_checker=host_checker,
            resolver=resolver,
        )
        if fetch_err or resp is None:
            return None, fetch_err or "Falha de rede ao resolver URL."

        try:
            if resp.status_code in {301, 302, 303, 307, 308}:
                location = resp.headers.get("Location")
                if not location:
                    return None, "Redirecionamento HTTP sem cabeçalho Location."
                current = urljoin(current, location)
                continue

            if resp.status_code >= 400:
                return None, f"Fornecedor retornou HTTP {resp.status_code}."
        finally:
            close = getattr(resp, "close", None)
            if callable(close):
                close()

        final_host = urlsplit(current).hostname
        if not is_official_domain(final_host):
            return None, f"Domínio fora da whitelist oficial: {final_host}"
        return clean_canonical_url(current), None

    return None, "Limite de redirecionamentos HTTP excedido."


def compute_supplier_trust_score(metrics: SupplierMetrics) -> tuple[Decimal, str | None]:
    """Pontua 0–100 e exige loja >= 1 ano, avaliação >= 95% (ou selo) e vendas mínimas."""
    normalized_badges = {b.strip().lower() for b in metrics.badges}
    has_badge = bool(normalized_badges & RECOGNIZED_BADGES)

    if metrics.store_age_months < 12:
        return Decimal("0.00"), "Loja com menos de 1 ano de operação."
    if metrics.positive_rating_pct < Decimal("95.0") and not has_badge:
        return Decimal("0.00"), "Avaliação positiva < 95% e sem selo oficial reconhecido."
    if metrics.confirmed_orders < 50:
        return Decimal("0.00"), "Volume insuficiente de vendas confirmadas (< 50)."

    age_pts = min(Decimal("30"), Decimal(metrics.store_age_months) * Decimal("0.8"))
    rating_pts = min(Decimal("40"), max(Decimal("0"), (metrics.positive_rating_pct - Decimal("90")) * Decimal("4")))
    orders_pts = min(Decimal("20"), Decimal(metrics.confirmed_orders) / Decimal("25"))
    badge_pts = Decimal("10") if has_badge else Decimal("0")
    total = min(Decimal("100.00"), (age_pts + rating_pts + orders_pts + badge_pts).quantize(Decimal("0.01")))
    return total, None


def detect_bait_price(
    scraped_price: Decimal,
    similar_sku_prices: Iterable[Decimal],
    variant_label: str = "",
) -> str | None:
    """Rejeita preço isca (>= 75% abaixo da mediana dos SKUs similares)."""
    valid_prices = [p for p in similar_sku_prices if p > 0]
    if not valid_prices:
        return None
    median_price = Decimal(str(statistics.median(valid_prices)))
    if median_price <= 0:
        return None
    if scraped_price <= median_price * Decimal("0.25"):
        extra = f" ({variant_label})" if _BAIT_KEYWORDS.search(variant_label) else ""
        return (
            f"Preço isca detectado{extra}: {scraped_price} está >= 75% abaixo "
            f"da mediana dos SKUs similares ({median_price})."
        )
    return None


def detect_protected_brand(*texts: str | None) -> str | None:
    joined = " ".join(t for t in texts if t).lower()
    for brand in PROTECTED_BRANDS:
        if re.search(rf"(?<!\w){re.escape(brand)}(?!\w)", joined):
            return f"Propriedade intelectual / possível réplica detectada: marca '{brand}'."
    return None


def authenticate_supplier_link(
    *,
    raw_url: str,
    metrics: SupplierMetrics,
    scraped_price: Decimal,
    similar_sku_prices: Iterable[Decimal],
    title: str,
    description: str = "",
    ocr_text: str = "",
    variant_label: str = "",
    http_get: Callable[..., requests.Response] | None = None,
    host_checker: Callable[[str], bool] | None = None,
) -> LinkAuthenticationResult:
    brand_block = detect_protected_brand(title, description, ocr_text)
    if brand_block:
        return LinkAuthenticationResult(
            url_canonica_verificada=False,
            canonical_supplier_url=None,
            fornecedor_score_confianca=Decimal("0.00"),
            motivo_bloqueio_url=brand_block,
        )

    canonical_url, url_error = resolve_and_validate_url(
        raw_url,
        http_get=http_get,
        host_checker=host_checker,
    )
    if url_error or not canonical_url:
        return LinkAuthenticationResult(
            url_canonica_verificada=False,
            canonical_supplier_url=None,
            fornecedor_score_confianca=Decimal("0.00"),
            motivo_bloqueio_url=url_error or "URL não autenticada.",
        )

    bait_block = detect_bait_price(scraped_price, similar_sku_prices, variant_label=variant_label)
    if bait_block:
        return LinkAuthenticationResult(
            url_canonica_verificada=False,
            canonical_supplier_url=canonical_url,
            fornecedor_score_confianca=Decimal("0.00"),
            motivo_bloqueio_url=bait_block,
        )

    trust_score, rep_error = compute_supplier_trust_score(metrics)
    if rep_error:
        return LinkAuthenticationResult(
            url_canonica_verificada=False,
            canonical_supplier_url=canonical_url,
            fornecedor_score_confianca=trust_score,
            motivo_bloqueio_url=rep_error,
        )

    return LinkAuthenticationResult(
        url_canonica_verificada=True,
        canonical_supplier_url=canonical_url,
        fornecedor_score_confianca=trust_score,
        motivo_bloqueio_url=None,
    )
