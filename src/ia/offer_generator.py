"""Geração estruturada (Pydantic v2) da oferta Hormozi e objeções Belfort."""

from __future__ import annotations

import os
from decimal import Decimal
from typing import Literal, Protocol

from google import genai
from google.genai import types
from pydantic import BaseModel, ConfigDict, Field

DEFAULT_GENERATOR_MODEL = "gemini-3.8-flash"


def get_generator_model() -> str:
    return os.environ.get("GEMINI_MODEL_GENERATOR", "").strip() or DEFAULT_GENERATOR_MODEL


class HormoziBonusSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=3, max_length=120)
    perceivedValueBrl: float = Field(gt=0)
    description: str = Field(min_length=10, max_length=300)


class OfertaHormoziSchema(BaseModel):
    """Contrato exato do metafield custom.oferta_hormozi no storefront next-dato."""

    model_config = ConfigDict(extra="forbid")

    headline: str = Field(min_length=10, max_length=160)
    valueProposition: str = Field(min_length=20, max_length=600)
    anchorPriceBrl: float = Field(gt=0)
    bonuses: list[HormoziBonusSchema] = Field(min_length=1, max_length=4)
    guaranteeTitle: str = Field(min_length=5, max_length=120)
    guaranteeDetails: str = Field(min_length=15, max_length=400)


class ObjecaoBelfortSchema(BaseModel):
    """Item exato do metafield custom.objecoes_belfort no storefront next-dato."""

    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=10, max_length=220)
    answer: str = Field(min_length=20, max_length=600)


class GeneratedOfferBundle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    oferta_hormozi: OfertaHormoziSchema
    objecoes_belfort: list[ObjecaoBelfortSchema] = Field(min_length=5, max_length=8)
    ciclo_recompra_dias: Literal[0, 30, 60, 90]
    pontos_resgate: int = Field(default=0, ge=0)


class StructuredLLMClient(Protocol):
    def generate_json(self, *, prompt: str, schema: type[BaseModel], model: str) -> str: ...


class GeminiStructuredClient:
    def __init__(self, api_key: str) -> None:
        self._client = genai.Client(api_key=api_key)

    def generate_json(self, *, prompt: str, schema: type[BaseModel], model: str) -> str:
        response = self._client.models.generate_content(
            model=model,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=schema,
                temperature=0.2,
                thinking_config=types.ThinkingConfig(thinking_budget=0),
            ),
        )
        return response.text or ""


def build_offer_prompt(
    *,
    product_title: str,
    product_specs: str,
    ad_transcript: str,
    sale_price_brl: Decimal,
    cogs_usd: Decimal,
) -> str:
    return (
        "Você é copywriter sênior de e-commerce brasileiro (PT-BR natural, sem tradução literal).\n"
        "Regras obrigatórias:\n"
        "1. Baseie-se APENAS nas especificações reais fornecidas; não invente recursos.\n"
        "2. Proibido fazer promessas médicas, curativas ou proibidas pela ANVISA/Meta/Google Ads.\n"
        "3. Defina anchorPriceBrl coerente (entre 1.25x e 2.2x do preço de venda).\n"
        "4. Gere no mínimo 5 objeções reais de compra (estilo Linha Reta) com respostas factuais.\n"
        "5. Sugira ciclo_recompra_dias em {0, 30, 60, 90} (0 para bens duráveis sem refil).\n\n"
        f"Produto: {product_title}\n"
        f"Especificações reais: {product_specs}\n"
        f"Transcrição do criativo: {ad_transcript}\n"
        f"Preço de venda planejado (BRL): {sale_price_brl}\n"
        f"COGS unitário (USD): {cogs_usd}\n"
    )


def generate_structured_offer(
    *,
    llm: StructuredLLMClient,
    product_title: str,
    product_specs: str,
    ad_transcript: str,
    sale_price_brl: Decimal,
    cogs_usd: Decimal,
    model: str | None = None,
) -> GeneratedOfferBundle:
    prompt = build_offer_prompt(
        product_title=product_title,
        product_specs=product_specs,
        ad_transcript=ad_transcript,
        sale_price_brl=sale_price_brl,
        cogs_usd=cogs_usd,
    )
    resolved_model = (model or "").strip() or get_generator_model()
    raw = llm.generate_json(prompt=prompt, schema=GeneratedOfferBundle, model=resolved_model)
    return GeneratedOfferBundle.model_validate_json(raw)
