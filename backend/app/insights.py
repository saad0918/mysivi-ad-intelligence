"""Dataset-derived growth strategy recommendations & hypothesis generator (Section 9)."""

from __future__ import annotations

import json
import re
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from .config import Settings
from .models import AggregateInsights, AnalysedAdRecord, GrowthRecommendation


class GeminiGrowthEnvelope(BaseModel):
    recommendations: list[GrowthRecommendation] = Field(default_factory=list)


def generate_deterministic_recommendations(
    records: list[AnalysedAdRecord],
    aggregates: AggregateInsights,
) -> list[GrowthRecommendation]:
    """Derive grounded growth recommendations strictly from observed ad dataset patterns."""
    if not records:
        return []

    recs: list[GrowthRecommendation] = []
    all_ids = [r.ad.ad_id for r in records]

    # 1. Social proof & verification gap
    no_proof = [
        r.ad.ad_id for r in records if r.analysis.proof_type in ("None", "Not identifiable", "")
    ]
    if no_proof:
        recs.append(
            GrowthRecommendation(
                id="REC_01",
                area="Social Proof & Outcome Verification",
                observed_pattern=(
                    f"{len(no_proof)} of {len(records)} analysed ads lack explicit proof mechanisms "
                    "(no demo clip, learner outcome, or third-party rating)."
                ),
                supporting_ad_ids=no_proof[:5],
                marketing_hypothesis=(
                    "HYPOTHESIS: Adding observable proof (a 5-second live AI pronunciation feedback clip "
                    "or specific learner improvement story) may reduce skepticism among Indian English learners."
                ),
                suggested_experiment=(
                    "A/B test the current top-scoring ad copy against a variant inserting a 5-second UI screen "
                    "capture of instant grammar + fluency scoring."
                ),
                proposed_creative_hook="Watch AI fix a real interview answer in 10 seconds — no teacher judgment.",
                proposed_cta="Try Free",
                success_metric="Thumbstop rate (3-second video views / impressions) and App Install CVR",
                why_it_might_work=(
                    "Language learners often distrust generic 'speak fluent English' promises; showing the actual "
                    "conversational feedback loop makes the mechanism concrete."
                ),
                confidence_level="medium",
                is_hypothesis=True,
            )
        )

    # 2. Language localization (Hinglish / Bilingual vs English-only)
    hinglish_ads = [r for r in records if r.analysis.language in ("Hinglish", "Hindi")]
    english_ads = [r for r in records if r.analysis.language == "English"]
    if hinglish_ads and english_ads:
        avg_hinglish = round(sum(r.total_creative_score for r in hinglish_ads) / len(hinglish_ads), 1)
        avg_english = round(sum(r.total_creative_score for r in english_ads) / len(english_ads), 1)
        recs.append(
            GrowthRecommendation(
                id="REC_02",
                area="Bilingual Hinglish Localization",
                observed_pattern=(
                    f"Hinglish/Hindi ads ({len(hinglish_ads)}) averaged {avg_hinglish}/100 creative score vs "
                    f"{avg_english}/100 for English-only ads ({len(english_ads)})."
                ),
                supporting_ad_ids=[r.ad.ad_id for r in hinglish_ads[:3]] + [r.ad.ad_id for r in english_ads[:2]],
                marketing_hypothesis=(
                    "HYPOTHESIS: Opening hooks in conversational Hinglish with clear English headline reinforcement "
                    "may improve relatability for Tier-2/3 career and interview segments."
                ),
                suggested_experiment=(
                    "Run a matched-creative split test keeping visuals identical while swapping English-only opening "
                    "copy for conversational Hinglish captions."
                ),
                proposed_creative_hook="Interview mein answer aata hai, par English bolte waqt atak jaate ho?",
                proposed_cta="Download",
                success_metric="Link CTR and Cost per First Speaking Session Completed",
                why_it_might_work=(
                    "Learners struggling with spoken English confidence often process emotional hooks faster in "
                    "conversational Hinglish before transitioning into English practice."
                ),
                confidence_level="medium",
                is_hypothesis=True,
            )
        )

    # 3. Offer & CTA clarity for incomplete/weak-CTA ads
    weak_cta_ads = [
        r.ad.ad_id
        for r in records
        if r.analysis.cta == "Not identifiable" or r.rubric.cta_clarity.score < 7.0
    ]
    if weak_cta_ads:
        recs.append(
            GrowthRecommendation(
                id="REC_03",
                area="Low-Friction Offer & CTA Clarity",
                observed_pattern=(
                    f"{len(weak_cta_ads)} ad(s) scored below 7/10 on CTA clarity or lacked a clear risk-free trial offer."
                ),
                supporting_ad_ids=weak_cta_ads[:5],
                marketing_hypothesis=(
                    "HYPOTHESIS: Pairing a direct action CTA ('Install Now' / 'Sign Up') with a specific micro-commitment "
                    "('3-minute fluency check' or 'first AI roleplay free') may lift click-to-trial conversion."
                ),
                suggested_experiment=(
                    "Replace generic 'Learn More' / missing CTAs with a 3-minute free fluency check landing experience."
                ),
                proposed_creative_hook="Check your English fluency score in 3 minutes — private AI practice, zero judgment.",
                proposed_cta="Sign Up",
                success_metric="Landing Page -> Trial Activation Rate",
                why_it_might_work=(
                    "Lowering perceived commitment from 'learn English' to a 3-minute diagnostic reduces friction."
                ),
                confidence_level="high",
                is_hypothesis=True,
            )
        )

    # 4. Differentiation vs passive vocabulary/grammar apps & format diversity
    carousel_count = aggregates.creative_format_distribution.get("Carousel", 0) + aggregates.creative_format_distribution.get("carousel", 0)
    recs.append(
        GrowthRecommendation(
            id="REC_04",
            area="Differentiation & Format Expansion (AI Roleplay vs Passive Apps)",
            observed_pattern=(
                f"Only {carousel_count} carousel/step-by-step breakdown observed across {len(records)} ads; "
                "most creatives focus on single-frame pain points."
            ),
            supporting_ad_ids=all_ids[:4],
            marketing_hypothesis=(
                "HYPOTHESIS: Explicitly contrasting active AI voice roleplay (interview/client-call simulation) "
                "against passive flashcard tapping in carousel or split-screen video ads may improve high-intent signups."
            ),
            suggested_experiment=(
                "Launch a 4-card carousel or 20s split-screen Reels ad contrasting 'Tap Vocabulary Quizzes' vs "
                "'Speak in Live AI Office Roleplays'."
            ),
            proposed_creative_hook="Grammar rules yaad hain, par client call pe bolna mushkil lagta hai?",
            proposed_cta="Try Free",
            success_metric="Cost per Activated Trial User & Day-1 Speaking Session Retention",
            why_it_might_work=(
                "Positions MySivi specifically around active speaking output rather than competing head-on with generic quiz apps."
            ),
            confidence_level="medium",
            is_hypothesis=True,
        )
    )

    return recs


def generate_growth_recommendations(
    records: list[AnalysedAdRecord],
    aggregates: AggregateInsights,
    settings: Settings,
    *,
    use_gemini: bool = False,
    genai_client: Any | None = None,
) -> list[GrowthRecommendation]:
    """Generate dataset-derived recommendations using Gemini (if live) or deterministic logic."""
    if not use_gemini or (not settings.has_gemini_credentials and genai_client is None):
        return generate_deterministic_recommendations(records, aggregates)

    from google import genai
    from google.genai import types

    client = genai_client or genai.Client(api_key=settings.gemini_api_key)
    compact_ads = [
        {
            "ad_id": r.ad.ad_id,
            "score": r.total_creative_score,
            "format": r.analysis.creative_format,
            "hook": r.analysis.hook,
            "hook_type": r.analysis.hook_type,
            "marketing_angle": r.analysis.marketing_angle,
            "target_audience": r.analysis.target_audience,
            "proof_type": r.analysis.proof_type,
            "offer": r.analysis.offer,
            "cta": r.analysis.cta,
            "language": r.analysis.language,
            "weaknesses": r.analysis.creative_weaknesses,
        }
        for r in records
    ]
    prompt = (
        "Based ONLY on the analysed ad records and pattern summary below, generate 4 to 6 actionable "
        "growth recommendations for MySivi. Every recommendation MUST reference actual supporting_ad_ids from "
        "the dataset and be framed explicitly as a testable marketing hypothesis (is_hypothesis=true). "
        "Do NOT assume angles not grounded in the dataset or claim guaranteed conversion outcomes.\n\n"
        f"AGGREGATE_PATTERNS:\n{json.dumps(aggregates.model_dump(exclude={'growth_recommendations'}), ensure_ascii=False)}\n\n"
        f"ANALYSED_ADS:\n{json.dumps(compact_ads, ensure_ascii=False)}"
    )

    try:
        resp = client.models.generate_content(
            model=settings.gemini_model,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                temperature=0.2,
            ),
        )
        raw_text = (getattr(resp, "text", None) or "").strip()
        if raw_text.startswith("```"):
            raw_text = re.sub(r"^```(?:json)?\s*", "", raw_text)
            raw_text = re.sub(r"\s*```$", "", raw_text)
        data = json.loads(raw_text)
        if isinstance(data, list):
            data = {"recommendations": data}
        validated = GeminiGrowthEnvelope.model_validate(data)
        for idx, rec in enumerate(validated.recommendations, start=1):
            rec.is_hypothesis = True
            if not rec.id:
                rec.id = f"REC_{idx:02d}"
        if validated.recommendations:
            return validated.recommendations
    except (json.JSONDecodeError, ValidationError, Exception):
        pass

    return generate_deterministic_recommendations(records, aggregates)
