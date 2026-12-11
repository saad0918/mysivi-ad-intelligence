"""Gemini multimodal creative analyzer with strict JSON validation, retries, and Demo Mode."""

from __future__ import annotations

import json
import re
import time
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from .config import Settings
from .media_processor import ProcessedMedia, build_default_video_insights, process_ad_media
from .models import (
    AdRecordEnvelope,
    AnalysedAdRecord,
    RubricBreakdown,
    StructuredAdAnalysis,
)
from .scoring import calculate_total_score, compute_delivery_signal, validate_and_clamp_rubric


class GeminiResponseEnvelope(BaseModel):
    """Strict wrapper validated from Gemini JSON output."""

    analysis: StructuredAdAnalysis
    rubric: dict[str, Any] = Field(default_factory=dict)


class GeminiAnalysisError(RuntimeError):
    """Raised when Gemini API fails after controlled retries."""


SYSTEM_PROMPT = """You are a senior performance creative strategist and growth analyst.
Analyze the provided Meta Ad strictly from the observed ad copy, metadata, OCR text, and any attached image/video media.

CRITICAL RULES:
1. NEVER invent claims, impression numbers, CTR, spend, or product features not present in the ad.
2. Separate observed facts from inferred insights; cite exact quotes or visual cues in `evidence`.
3. If hook, body, or CTA cannot be confidently identified from the provided material, return "Not identifiable".
4. If video media was NOT provided (text/metadata only or thumbnail only), explicitly state that in `video_insights.limitations` and do NOT claim to have watched the video.
5. Score each rubric criterion strictly within its maximum points and provide concrete evidence per criterion:
   - hook_clarity: 0..20
   - value_proposition: 0..15
   - audience_relevance: 0..15
   - persuasive_structure: 0..15
   - cta_clarity: 0..10
   - trust_and_proof: 0..10
   - creative_originality: 0..10
   - message_simplicity: 0..5

Return ONLY valid JSON matching:
{
  "analysis": {
    "ad_id": "<string>",
    "hook": "<string>",
    "body": "<string>",
    "cta": "<string>",
    "hook_type": "<string>",
    "marketing_angle": "<string>",
    "target_audience": "<string>",
    "pain_point": "<string>",
    "value_proposition": "<string>",
    "emotional_trigger": "<string>",
    "funnel_stage": "Awareness | Consideration | Conversion | Not identifiable",
    "proof_type": "<string>",
    "offer": "<string>",
    "language": "<string>",
    "creative_format": "<string>",
    "creative_strengths": ["..."],
    "creative_weaknesses": ["..."],
    "potential_improvements": ["..."],
    "video_insights": { ... },
    "confidence": 0.0,
    "evidence": ["..."]
  },
  "rubric": {
    "hook_clarity": {"score": 0, "rationale": "...", "evidence": ["..."]},
    "value_proposition": {"score": 0, "rationale": "...", "evidence": ["..."]},
    "audience_relevance": {"score": 0, "rationale": "...", "evidence": ["..."]},
    "persuasive_structure": {"score": 0, "rationale": "...", "evidence": ["..."]},
    "cta_clarity": {"score": 0, "rationale": "...", "evidence": ["..."]},
    "trust_and_proof": {"score": 0, "rationale": "...", "evidence": ["..."]},
    "creative_originality": {"score": 0, "rationale": "...", "evidence": ["..."]},
    "message_simplicity": {"score": 0, "rationale": "...", "evidence": ["..."]}
  }
}"""


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    """Parse JSON safely, stripping optional markdown code fences."""
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return json.loads(cleaned)


def _split_sentences(text: str) -> list[str]:
    cleaned = re.sub(r"^\[SYNTHETIC DEMO\]\s*", "", text.strip())
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+", cleaned) if p.strip()]
    return parts


def _detect_language(text: str) -> str:
    lower = text.lower()
    hinglish_markers = ["mein", "karo", "hai", "nahi", "aap", "kaise", "roz", "sirf", "se ", "pe "]
    hits = sum(1 for m in hinglish_markers if m in lower)
    if hits >= 2:
        return "Hinglish"
    if any("\u0900" <= ch <= "\u097f" for ch in text):
        return "Hindi"
    if text.strip():
        return "English"
    return "Not identifiable"


def analyze_ad_demo(envelope: AdRecordEnvelope, media: ProcessedMedia) -> tuple[StructuredAdAnalysis, RubricBreakdown]:
    """Deterministic, zero-API-cost creative extraction & scoring for Demo Mode or fallback."""
    ad = envelope.ad
    raw_primary = ad.primary_text or ""
    sentences = _split_sentences(raw_primary)
    combined_text = " ".join(
        filter(None, [raw_primary, ad.headline, ad.description, media.ocr_text or ""])
    )
    lower = combined_text.lower()

    # Hook / Body / CTA extraction strictly from observed copy
    if len(sentences) >= 2:
        hook = sentences[0]
        body = " ".join(sentences[1:])
    elif len(sentences) == 1 and len(sentences[0].split()) > 8:
        hook = sentences[0]
        body = ad.description or ad.headline or "Not identifiable"
    elif ad.headline.strip():
        hook = ad.headline.strip()
        body = sentences[0] if sentences else (ad.description or "Not identifiable")
    else:
        hook = "Not identifiable"
        body = sentences[0] if sentences else "Not identifiable"

    cta = ad.cta.strip() if ad.cta.strip() else "Not identifiable"
    if cta == "Not identifiable" and any(w in lower for w in ["try ", "start ", "download", "sign up"]):
        cta = "Inferred from copy (no button CTA captured)"

    language = _detect_language(combined_text)

    # Hook type
    if hook == "Not identifiable":
        hook_type = "Not identifiable"
    elif "?" in hook:
        hook_type = "Question / Pain-Point Hook"
    elif hook.startswith("'") or "how " in lower[:60] or "story" in lower:
        hook_type = "Story / Testimonial Hook"
    elif "don't" in lower or "still memorizing" in lower or "vs" in lower:
        hook_type = "Contrarian / Comparison Hook"
    else:
        hook_type = "Benefit / Statement Hook"

    # Creative format
    if "testimonial" in lower or "riya" in lower or "story" in lower:
        creative_format = "Testimonial Video" if media.media_class == "video" else "Testimonial"
    elif media.media_class == "video" and media.storyboard and "demonstration" in json.dumps(media.storyboard).lower():
        creative_format = "Demo Video"
    elif media.media_class == "carousel":
        creative_format = "Carousel"
    elif media.media_class == "video":
        creative_format = "Video"
    elif media.media_class == "image":
        creative_format = "Static Image"
    else:
        creative_format = "Not identifiable"

    # Audience, Pain Point, Angle, Offer, Proof, Funnel
    if "interview" in lower:
        target_audience = "Job seekers preparing for English interviews in India"
        pain_point = "Getting stuck or nervous while speaking English in interviews"
        marketing_angle = "Interview Readiness & Career Confidence"
    elif "meeting" in lower or "client" in lower or "office" in lower:
        target_audience = "Working professionals handling office meetings and client calls"
        pain_point = "Hesitation and staying silent in workplace English conversations"
        marketing_angle = "Workplace Fluency & Professional Growth"
    elif "memorizing" in lower or "traditional apps" in lower:
        target_audience = "App learners frustrated with passive vocabulary/grammar drills"
        pain_point = "Knowing rules/words but failing to speak fluently in real conversations"
        marketing_angle = "Active AI Speaking vs Passive Learning"
    elif "grammar" in lower:
        target_audience = "Indian learners with basic grammar seeking spoken confidence"
        pain_point = "Knowing grammar theoretically without spoken fluency"
        marketing_angle = "Structured Step-by-Step Fluency"
    else:
        target_audience = "General English learners in India" if combined_text.strip() else "Not identifiable"
        pain_point = "Low spoken English confidence" if "english" in lower else "Not identifiable"
        marketing_angle = "Generic Practice Reminder" if combined_text.strip() else "Not identifiable"

    if "7-day" in lower or "7 din" in lower:
        offer = "7-day free trial"
    elif "50% off" in lower:
        offer = "50% off launch pass"
    elif "free" in lower and ("session" in lower or "assessment" in lower):
        offer = "Free first speaking session / assessment"
    else:
        offer = "No explicit offer stated"

    if "rated 4." in lower or "stars" in lower:
        proof_type = "User Rating Claim"
    elif "riya" in lower or "jaipur" in lower:
        proof_type = "User Transformation Story"
    elif media.storyboard and "Screen recording" in json.dumps(media.storyboard):
        proof_type = "Product Demonstration"
    else:
        proof_type = "None"

    if cta in ("Download", "Install Now", "Get Offer", "Sign Up"):
        funnel_stage = "Conversion"
    elif cta in ("Learn More", "Watch More"):
        funnel_stage = "Awareness" if "watch more" in cta.lower() else "Consideration"
    else:
        funnel_stage = "Not identifiable"

    if "fear" in lower or "darti" in lower or "atak" in lower or "hesitate" in lower:
        emotional_trigger = "Fear of hesitation / Aspiration for confidence"
    elif "dream" in lower or "confident" in lower or "fluent" in lower:
        emotional_trigger = "Confidence & Career Aspiration"
    else:
        emotional_trigger = "Curiosity / Self-improvement" if combined_text.strip() else "Not identifiable"

    value_prop = (
        ad.headline.strip()
        if ad.headline.strip()
        else (sentences[1] if len(sentences) > 1 else "Not identifiable")
    )

    video_insights = build_default_video_insights(media).model_dump()

    # Deterministic heuristic rubric scoring grounded strictly in observed text/media cues
    evidence: list[str] = []
    if hook != "Not identifiable":
        evidence.append(f"Hook copy: \"{hook}\"")
    if ad.headline:
        evidence.append(f"Headline: \"{ad.headline}\"")
    if cta != "Not identifiable":
        evidence.append(f"CTA: \"{cta}\"")
    if media.ocr_text:
        evidence.append(f"Image overlay text: \"{media.ocr_text}\"")
    if media.storyboard:
        evidence.append(f"Video storyboard 0-3s: \"{media.storyboard.get('opening_3s_hook', '')}\"")

    has_strong_hook = hook != "Not identifiable" and len(hook.split()) >= 5
    hook_score = 17.5 if (has_strong_hook and ("?" in hook or media.storyboard)) else (14.5 if has_strong_hook else 6.0)
    if language == "Hinglish" and hook != "Not identifiable":
        hook_score = min(20.0, hook_score + 1.5)

    vp_score = 13.5 if (ad.headline and ("15 min" in lower or "3 min" in lower or "24/7" in lower or "4 simple steps" in lower)) else (10.5 if ad.headline else 4.0)
    aud_score = 13.5 if any(k in lower for k in ["interview", "meeting", "client", "jaipur", "indian"]) else (10.5 if "english" in lower else 4.5)
    struct_score = 13.5 if (len(sentences) >= 2 and offer != "No explicit offer stated") else (10.5 if len(sentences) >= 2 else 4.0)
    cta_score = 9.0 if (ad.cta.strip() and offer != "No explicit offer stated") else (7.0 if ad.cta.strip() else 1.5)
    proof_score = 8.5 if proof_type in ("Product Demonstration", "User Transformation Story") else (7.0 if proof_type == "User Rating Claim" else 2.0)
    orig_score = 8.5 if (creative_format in ("Demo Video", "Testimonial Video", "Carousel") or "vs" in lower or "tap" in lower) else (6.5 if len(sentences) >= 2 else 3.0)
    simp_score = 4.5 if (15 <= len(raw_primary.split()) <= 55 and ad.headline) else (3.5 if raw_primary else 2.0)

    raw_rubric = {
        "hook_clarity": {
            "score": hook_score,
            "rationale": "Evaluated hook specificity, pattern-interrupt phrasing, and opening visual cue.",
            "evidence": [hook] if hook != "Not identifiable" else ["No distinct hook identified."],
        },
        "value_proposition": {
            "score": vp_score,
            "rationale": "Evaluated clarity of product mechanism (AI speaking partner) and tangible outcome.",
            "evidence": [value_prop] if value_prop != "Not identifiable" else ["Headline missing."],
        },
        "audience_relevance": {
            "score": aud_score,
            "rationale": "Evaluated specificity of Indian learner persona and real-life speaking scenario.",
            "evidence": [target_audience],
        },
        "persuasive_structure": {
            "score": struct_score,
            "rationale": "Evaluated problem -> mechanism -> proof/offer progression.",
            "evidence": [f"Offer: {offer}", f"Angle: {marketing_angle}"],
        },
        "cta_clarity": {
            "score": cta_score,
            "rationale": "Evaluated presence of explicit button CTA and friction-reducing next step.",
            "evidence": [f"Button CTA: {cta}"],
        },
        "trust_and_proof": {
            "score": proof_score,
            "rationale": "Evaluated demonstrable UI proof, learner transformation story, or social proof.",
            "evidence": [f"Proof type observed: {proof_type}"],
        },
        "creative_originality": {
            "score": orig_score,
            "rationale": "Evaluated format differentiation and contrast vs generic English-learning ads.",
            "evidence": [f"Format: {creative_format}"],
        },
        "message_simplicity": {
            "score": simp_score,
            "rationale": "Evaluated scannability, word count balance, and single core takeaway.",
            "evidence": [f"Primary text word count: {len(raw_primary.split())}"],
        },
    }
    rubric = validate_and_clamp_rubric(raw_rubric)

    strengths: list[str] = []
    weaknesses: list[str] = []
    improvements: list[str] = []

    if hook_score >= 16:
        strengths.append("Specific relatable opening hook targeting spoken hesitation.")
    else:
        weaknesses.append("Opening hook is generic or lacks an immediate pattern interrupt.")
        improvements.append("Open the first line or 3 seconds with a sharp, relatable speaking scenario.")

    if proof_type == "None":
        weaknesses.append("No social proof, learner outcome metric, or live product demo included.")
        improvements.append("Add a 5-second AI feedback screen recording or verified learner outcome.")
    else:
        strengths.append(f"Incorporates {proof_type.lower()} to reinforce credibility.")

    if ad.cta.strip():
        strengths.append(f"Explicit '{ad.cta}' CTA matches funnel intent.")
    else:
        weaknesses.append("Missing explicit CTA button text and headline in scraped metadata.")
        improvements.append("Ensure headline and clear action-oriented CTA button are configured.")

    if proof_type in ("Product Demonstration", "User Transformation Story") and "rated" not in lower and "stars" not in lower:
        weaknesses.append(
            "Observable creative gap: relies on qualitative demo/story without quantitative learner counts or third-party social proof."
        )
        improvements.append("Test adding a verified user rating or concrete learner milestone badge alongside the primary demo.")

    if offer == "No explicit offer stated":
        weaknesses.append("Observable creative gap: no explicit low-friction trial, assessment, or introductory offer stated in copy.")
        improvements.append("Test pairing the hook with a concrete micro-offer (e.g., free 3-minute fluency check or first AI session free).")

    if media.limitations:
        weaknesses.append(
            f"Observability limitation (not a creative flaw): {media.limitations[0]} "
            "Campaign metrics (CTR, CPA, conversions) are also unavailable in Meta Ad Library."
        )
    elif not weaknesses:
        weaknesses.append(
            "Insufficient observable evidence in scraped text/metadata to identify further creative weaknesses; "
            "live ad delivery metrics (CTR, CPA, conversions) are unavailable in Meta Ad Library."
        )

    if not improvements:
        improvements.append("Test a 3-second alternate hook variation while holding the core value proposition constant.")

    confidence = round(min(0.95, 0.45 + 0.1 * len(evidence) - 0.08 * len(envelope.missing_fields)), 2)
    confidence = max(0.2, confidence)

    analysis = StructuredAdAnalysis(
        ad_id=ad.ad_id,
        hook=hook,
        body=body,
        cta=cta,
        hook_type=hook_type,
        marketing_angle=marketing_angle,
        target_audience=target_audience,
        pain_point=pain_point,
        value_proposition=value_prop,
        emotional_trigger=emotional_trigger,
        funnel_stage=funnel_stage,
        proof_type=proof_type,
        offer=offer,
        language=language,
        creative_format=creative_format,
        creative_strengths=strengths,
        creative_weaknesses=weaknesses,
        potential_improvements=improvements,
        video_insights=video_insights,
        confidence=confidence,
        evidence=evidence,
    )
    return analysis, rubric


def _build_gemini_prompt(envelope: AdRecordEnvelope, media: ProcessedMedia) -> str:
    ad = envelope.ad
    observed = {
        "ad_id": ad.ad_id,
        "page_name": ad.page_name,
        "format": ad.format,
        "media_type": ad.media_type,
        "primary_text": ad.primary_text or "MISSING",
        "headline": ad.headline or "MISSING",
        "description": ad.description or "MISSING",
        "cta": ad.cta or "MISSING",
        "platforms": ad.platforms,
        "start_date": ad.start_date or "MISSING",
        "ocr_text": media.ocr_text or "None",
        "transcript_or_storyboard": media.transcript_text or "None",
        "video_analysis_coverage": media.analysis_coverage,
        "media_limitations": media.limitations,
    }
    return (
        "Analyze this Meta advertisement strictly based on the observed fields and any attached media parts.\n"
        f"OBSERVED_AD_RECORD:\n{json.dumps(observed, ensure_ascii=False, indent=2)}"
    )


def analyze_ad_with_gemini(
    envelope: AdRecordEnvelope,
    media: ProcessedMedia,
    settings: Settings,
    genai_client: Any | None = None,
) -> tuple[StructuredAdAnalysis, RubricBreakdown]:
    """Call Google Gemini API with strict JSON schema validation and controlled retries."""
    if not settings.has_gemini_credentials and genai_client is None:
        raise GeminiAnalysisError(
            "GEMINI_API_KEY is missing. Set GEMINI_API_KEY in .env for Live AI analysis or use Demo Mode."
        )

    from google import genai
    from google.genai import types

    client = genai_client or genai.Client(api_key=settings.gemini_api_key)

    parts: list[Any] = [_build_gemini_prompt(envelope, media)]
    if media.image_bytes and media.image_mime_type:
        parts.append(types.Part.from_bytes(data=media.image_bytes, mime_type=media.image_mime_type))
    for frame_bytes in media.video_frames:
        parts.append(types.Part.from_bytes(data=frame_bytes, mime_type="image/jpeg"))
    if media.video_bytes and media.video_mime_type:
        parts.append(types.Part.from_bytes(data=media.video_bytes, mime_type=media.video_mime_type))

    last_error: Exception | None = None
    prompt_parts = list(parts)

    for attempt in range(1, settings.gemini_max_retries + 1):
        try:
            response = client.models.generate_content(
                model=settings.gemini_model,
                contents=prompt_parts,
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM_PROMPT,
                    response_mime_type="application/json",
                    temperature=0.1,
                ),
            )
            raw_text = getattr(response, "text", None) or ""
            parsed_dict = _extract_json_object(raw_text)

            # Support both wrapped {"analysis": ..., "rubric": ...} or flat analysis dict
            if "analysis" not in parsed_dict:
                parsed_dict = {"analysis": parsed_dict, "rubric": parsed_dict.get("rubric", {})}

            parsed_dict["analysis"]["ad_id"] = envelope.ad.ad_id
            validated = GeminiResponseEnvelope.model_validate(parsed_dict)
            rubric = validate_and_clamp_rubric(validated.rubric)

            # Enforce honest video coverage metadata
            if media.media_class == "video":
                vi = validated.analysis.video_insights or {}
                vi.setdefault("analysis_coverage", media.analysis_coverage)
                if media.analysis_coverage == "text_and_metadata_only":
                    vi["analysis_coverage"] = "text_and_metadata_only"
                    vi["limitations"] = "; ".join(media.limitations)
                validated.analysis.video_insights = vi

            return validated.analysis, rubric

        except (json.JSONDecodeError, ValidationError) as exc:
            last_error = exc
            prompt_parts = list(parts) + [
                f"Previous output was invalid JSON or failed schema validation ({exc}). "
                "Return ONLY valid JSON conforming strictly to the required schema."
            ]
        except Exception as exc:
            last_error = exc
            err_str = str(exc).lower()
            if "api_key" in err_str or "401" in err_str or "403" in err_str or "permission" in err_str:
                raise GeminiAnalysisError(f"Gemini authentication/permission error: {exc}") from exc
            if attempt < settings.gemini_max_retries:
                # Exponential backoff for 429 rate limits / transient network errors
                time.sleep(min(8.0, (2 ** (attempt - 1)) * settings.gemini_rate_limit_delay_seconds))
            else:
                break

    raise GeminiAnalysisError(
        f"Gemini analysis failed for ad {envelope.ad.ad_id} after {settings.gemini_max_retries} attempts: {last_error}"
    )


def analyze_single_ad(
    envelope: AdRecordEnvelope,
    settings: Settings,
    *,
    use_gemini: bool = False,
    genai_client: Any | None = None,
) -> AnalysedAdRecord:
    """Run full media prep + AI extraction + deterministic scoring for one ad."""
    ad = envelope.ad
    media = process_ad_media(envelope, settings)

    observed_facts = {
        "primary_text_present": bool(ad.primary_text.strip()),
        "headline_present": bool(ad.headline.strip()),
        "cta_present": bool(ad.cta.strip()),
        "media_class": media.media_class,
        "ocr_extracted": bool(media.ocr_text),
        "video_coverage": media.analysis_coverage,
        "missing_fields": envelope.missing_fields,
        "limitations": media.limitations,
    }

    analysis_source = "demo_deterministic"
    analysis_status = "completed"
    error_message: str | None = None

    if use_gemini:
        try:
            analysis, rubric = analyze_ad_with_gemini(envelope, media, settings, genai_client=genai_client)
            analysis_source = "gemini_live"
        except GeminiAnalysisError as exc:
            # Graceful degradation: fall back to deterministic local extraction and mark partial/failed error clearly
            analysis, rubric = analyze_ad_demo(envelope, media)
            analysis_source = "fallback_partial"
            analysis_status = "partial"
            error_message = str(exc)
    else:
        analysis, rubric = analyze_ad_demo(envelope, media)

    total_score = calculate_total_score(rubric)
    delivery_signal = compute_delivery_signal(ad)

    return AnalysedAdRecord(
        ad=ad,
        is_synthetic=envelope.is_synthetic,
        source_label=envelope.source_label,
        missing_fields=envelope.missing_fields,
        observed_facts=observed_facts,
        analysis=analysis,
        rubric=rubric,
        total_creative_score=total_score,
        delivery_signal=delivery_signal,
        analysis_source=analysis_source,  # type: ignore[arg-type]
        analysis_status=analysis_status,  # type: ignore[arg-type]
        error_message=error_message,
    )
