"""Agente independente LLM-as-a-Judge que audita 100% das saídas da IA."""

from __future__ import annotations

import json
import os
import re
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from src.ia.offer_generator import GeneratedOfferBundle, StructuredLLMClient

DEFAULT_JUDGE_MODEL = "gemini-3.8-pro"
MIN_APPROVAL_SCORE = Decimal("8.0")

_ANVISA_FORBIDDEN_CLAIMS = re.compile(
    r"\b(cura\s+definitiva|elimina\s+o\s+c[aâ]ncer|substitui\s+rem[eé]dio|aprovado\s+pela\s+anvisa\s+para\s+curar|"
    r"emagrece\s+\d+\s*kg\s+em\s+\d+\s*dias|garantia\s+de\s+cura)\b",
    re.IGNORECASE,
)


def get_judge_model() -> str:
    return os.environ.get("GEMINI_MODEL_JUDGE", "").strip() or DEFAULT_JUDGE_MODEL


class AuditCriterionScores(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fidelidade_tecnica: Decimal = Field(ge=Decimal("0"), le=Decimal("10"))
    compliance_regulatorio: Decimal = Field(ge=Decimal("0"), le=Decimal("10"))
    coerencia_matematica: Decimal = Field(ge=Decimal("0"), le=Decimal("10"))
    qualidade_portugues: Decimal = Field(ge=Decimal("0"), le=Decimal("10"))


class OfferAuditVerdict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    score_auditoria_ia: Decimal = Field(ge=Decimal("0"), le=Decimal("10"))
    criterios: AuditCriterionScores
    aprovado_para_revisao_humana: bool
    motivos_reprovacao: list[str] = Field(default_factory=list)


def _deterministic_guardrails(
    *,
    bundle: GeneratedOfferBundle,
    sale_price_brl: Decimal,
    cogs_usd: Decimal,
    usd_to_brl: Decimal,
) -> list[str]:
    """Regras determinísticas executadas junto ao juiz para impedir falsos positivos."""
    issues: list[str] = []
    full_text = json.dumps(bundle.model_dump(), ensure_ascii=False)
    if _ANVISA_FORBIDDEN_CLAIMS.search(full_text):
        issues.append("Claim médico/curativo proibido por ANVISA/Meta Ads detectado.")

    anchor = Decimal(str(bundle.oferta_hormozi.anchorPriceBrl))
    if anchor <= sale_price_brl:
        issues.append("anchorPriceBrl menor ou igual ao preço de venda.")
    if anchor > sale_price_brl * Decimal("3.0"):
        issues.append("anchorPriceBrl inflacionado (> 3x o preço de venda).")

    cogs_brl = cogs_usd * usd_to_brl
    if sale_price_brl <= cogs_brl * Decimal("1.3"):
        issues.append("Preço de venda incoerente com COGS convertido em BRL.")
    return issues


def audit_generated_offer(
    *,
    judge_llm: StructuredLLMClient,
    bundle: GeneratedOfferBundle,
    product_specs: str,
    sale_price_brl: Decimal,
    cogs_usd: Decimal,
    usd_to_brl: Decimal,
    judge_model: str | None = None,
) -> OfferAuditVerdict:
    hard_issues = _deterministic_guardrails(
        bundle=bundle,
        sale_price_brl=sale_price_brl,
        cogs_usd=cogs_usd,
        usd_to_brl=usd_to_brl,
    )

    prompt = (
        "Você é um auditor rigoroso de compliance e qualidade de ofertas de e-commerce.\n"
        "Avalie de 0.0 a 10.0 nos 4 critérios:\n"
        "1. fidelidade_tecnica (zero alucinação frente às especificações reais)\n"
        "2. compliance_regulatorio (zero promessas médicas/ANVISA/Meta/Google Ads)\n"
        "3. coerencia_matematica (cogs_usd, câmbio do dia, anchorPriceBrl e preço de venda)\n"
        "4. qualidade_portugues (PT-BR fluente, sem tradução literal robótica)\n"
        "Atribua score_auditoria_ia como média ponderada conservadora e reprove se houver violação grave.\n\n"
        f"Especificações reais: {product_specs}\n"
        f"Preço de venda (BRL): {sale_price_brl}\n"
        f"COGS (USD): {cogs_usd} | Câmbio USD->BRL: {usd_to_brl}\n"
        f"Oferta gerada:\n{bundle.model_dump_json(indent=2)}\n"
    )
    resolved_model = (judge_model or "").strip() or get_judge_model()
    raw = judge_llm.generate_json(prompt=prompt, schema=OfferAuditVerdict, model=resolved_model)
    verdict = OfferAuditVerdict.model_validate_json(raw)

    final_score = verdict.score_auditoria_ia
    reasons = list(verdict.motivos_reprovacao)
    if hard_issues:
        reasons.extend(hard_issues)
        final_score = min(final_score, Decimal("5.9"))

    approved = final_score >= MIN_APPROVAL_SCORE and not hard_issues
    return OfferAuditVerdict(
        score_auditoria_ia=final_score.quantize(Decimal("0.01")),
        criterios=verdict.criterios,
        aprovado_para_revisao_humana=approved,
        motivos_reprovacao=reasons,
    )
