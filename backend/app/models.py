"""Strict Pydantic models for ads, AI analysis, scoring, insights, and pipeline runs."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Section 3: Normalized Ad Schema
# ---------------------------------------------------------------------------

class NormalizedAd(BaseModel):
    """Exact normalized Meta Ad Library schema defined in project specification."""

    ad_id: str
    page_name: str = ""
    page_id: str = ""
    ad_library_url: str = ""
    creative_url: str = ""
    format: str = "unknown"
    primary_text: str = ""
    headline: str = ""
    description: str = ""
    cta: str = ""
    start_date: str = ""
    end_date: str | None = None
    is_active: bool = True
    platforms: list[str] = Field(default_factory=list)
    impressions_range: str | dict[str, Any] | None = None
    spend_range: str | dict[str, Any] | None = None
    media_type: str = "unknown"
    video_url: str | None = None
    image_url: str | None = None
    collected_at: str = Field(default_factory=utc_now_iso)


class AdRecordEnvelope(BaseModel):
    """Wraps a NormalizedAd with collection provenance (demo vs live vs imported)."""

    ad: NormalizedAd
    is_synthetic: bool = False
    source_label: Literal["demo_synthetic", "apify_live", "manual_import"] = "demo_synthetic"
    missing_fields: list[str] = Field(default_factory=list)
    ocr_text: str | None = None
    transcript_text: str | None = None
    media_status: str = "metadata_only"


# ---------------------------------------------------------------------------
# Section 5 & 6: Video Insights + Structured AI Analysis Schema
# ---------------------------------------------------------------------------

class VideoInsights(BaseModel):
    """Structured video creative understanding with honest coverage labeling."""

    analysis_coverage: Literal[
        "not_applicable",
        "full_video",
        "partial_frames_or_transcript",
        "text_and_metadata_only",
    ] = "not_applicable"
    opening_3s_hook: str = "Not identifiable"
    visual_hook: str = "Not identifiable"
    scene_changes_and_storytelling: str = "Not identifiable"
    product_demonstration: str = "Not identifiable"
    spoken_cta: str = "Not identifiable"
    on_screen_cta: str = "Not identifiable"
    pacing_and_structure: str = "Not identifiable"
    subtitles_and_text_overlays: str = "Not identifiable"
    closing_frame_and_conversion: str = "Not identifiable"
    frames_extracted: int = 0
    transcript_available: bool = False
    limitations: str = ""


class CriterionScore(BaseModel):
    """Single scoring rubric criterion with explicit point cap and evidence."""

    criterion_key: str
    criterion_name: str
    score: float = Field(ge=0)
    max_score: float = Field(gt=0)
    rationale: str = ""
    evidence: list[str] = Field(default_factory=list)

    @field_validator("score")
    @classmethod
    def clamp_non_negative(cls, v: float) -> float:
        return round(float(v), 2)


class StructuredAdAnalysis(BaseModel):
    """Strict Gemini output schema from Section 6 plus rubric scores and provenance."""

    ad_id: str
    hook: str = "Not identifiable"
    body: str = "Not identifiable"
    cta: str = "Not identifiable"
    hook_type: str = "Not identifiable"
    marketing_angle: str = "Not identifiable"
    target_audience: str = "Not identifiable"
    pain_point: str = "Not identifiable"
    value_proposition: str = "Not identifiable"
    emotional_trigger: str = "Not identifiable"
    funnel_stage: str = "Not identifiable"
    proof_type: str = "None"
    offer: str = "Not identifiable"
    language: str = "Not identifiable"
    creative_format: str = "Not identifiable"
    creative_strengths: list[str] = Field(default_factory=list)
    creative_weaknesses: list[str] = Field(default_factory=list)
    potential_improvements: list[str] = Field(default_factory=list)
    video_insights: dict[str, Any] = Field(default_factory=dict)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    evidence: list[str] = Field(default_factory=list)


class RubricBreakdown(BaseModel):
    """Eight-criterion explainable scoring breakdown summing to 100 max points."""

    hook_clarity: CriterionScore
    value_proposition: CriterionScore
    audience_relevance: CriterionScore
    persuasive_structure: CriterionScore
    cta_clarity: CriterionScore
    trust_and_proof: CriterionScore
    creative_originality: CriterionScore
    message_simplicity: CriterionScore

    def criteria_list(self) -> list[CriterionScore]:
        return [
            self.hook_clarity,
            self.value_proposition,
            self.audience_relevance,
            self.persuasive_structure,
            self.cta_clarity,
            self.trust_and_proof,
            self.creative_originality,
            self.message_simplicity,
        ]


class ObservedDeliverySignal(BaseModel):
    """Strictly factual delivery/longevity signal, separated from creative quality."""

    has_impression_data: bool = False
    has_spend_data: bool = False
    impressions_range: str | dict[str, Any] | None = None
    spend_range: str | dict[str, Any] | None = None
    active_days: int | None = None
    longevity_tier: Literal["unavailable", "new_under_14d", "moderate_14_45d", "long_running_45d_plus"] = "unavailable"
    note: str = (
        "Observed delivery/longevity signals reflect ad run duration or reported ranges only; "
        "they do NOT measure conversion rate, ROAS, or CTR."
    )


class AnalysedAdRecord(BaseModel):
    """Complete record pairing observed ad facts with validated AI analysis & scores."""

    ad: NormalizedAd
    is_synthetic: bool = False
    source_label: str = "demo_synthetic"
    missing_fields: list[str] = Field(default_factory=list)
    observed_facts: dict[str, Any] = Field(default_factory=dict)
    analysis: StructuredAdAnalysis
    rubric: RubricBreakdown
    total_creative_score: float = Field(ge=0.0, le=100.0)
    rank: int = 0
    delivery_signal: ObservedDeliverySignal = Field(default_factory=ObservedDeliverySignal)
    analysis_source: Literal["gemini_live", "demo_deterministic", "fallback_partial"] = "demo_deterministic"
    analysis_status: Literal["completed", "partial", "failed"] = "completed"
    error_message: str | None = None


# ---------------------------------------------------------------------------
# Section 8 & 9: Ranking Summary & Growth Strategy Insights
# ---------------------------------------------------------------------------

class WinnerDeepDive(BaseModel):
    winner_ad_id: str
    ad_library_url: str
    page_name: str
    creative_format: str
    hook: str
    body: str
    cta: str
    total_creative_score: float
    criterion_breakdown: list[CriterionScore]
    why_it_ranked_first: str
    what_competitors_can_learn: list[str]
    potential_weaknesses: list[str]
    recommended_experiment: str


class GrowthRecommendation(BaseModel):
    id: str
    area: str
    observed_pattern: str
    supporting_ad_ids: list[str]
    marketing_hypothesis: str
    suggested_experiment: str
    proposed_creative_hook: str
    proposed_cta: str
    success_metric: str
    why_it_might_work: str
    confidence_level: Literal["low", "medium", "high"]
    is_hypothesis: bool = True


class AggregateInsights(BaseModel):
    total_ads_analysed: int
    average_creative_score: float
    best_ad: WinnerDeepDive | None = None
    top_ads: list[dict[str, Any]] = Field(default_factory=list)
    bottom_ads: list[dict[str, Any]] = Field(default_factory=list)
    common_winning_patterns: list[str] = Field(default_factory=list)
    most_frequent_hooks: list[dict[str, Any]] = Field(default_factory=list)
    most_frequent_ctas: list[dict[str, Any]] = Field(default_factory=list)
    audience_positioning_patterns: list[str] = Field(default_factory=list)
    creative_format_distribution: dict[str, int] = Field(default_factory=dict)
    marketing_angle_distribution: dict[str, int] = Field(default_factory=dict)
    funnel_stage_distribution: dict[str, int] = Field(default_factory=dict)
    language_distribution: dict[str, int] = Field(default_factory=dict)
    creative_gaps_and_opportunities: list[str] = Field(default_factory=list)
    growth_recommendations: list[GrowthRecommendation] = Field(default_factory=list)
    ranking_methodology_note: str = (
        "Ranked deterministically by Creative Quality Score (0-100) only unless impression ranges are available. "
        "Creative Quality Score is a structured heuristic, NOT actual conversion rate or ROAS."
    )


class ExecutionSummary(BaseModel):
    execution_id: str
    mode: Literal["demo", "live", "import"]
    started_at: str
    completed_at: str | None = None
    status: Literal["running", "completed", "completed_with_errors", "failed"] = "running"
    ads_collected: int = 0
    ads_deduplicated: int = 0
    ads_analysed: int = 0
    error_count: int = 0
    warnings: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    raw_file_path: str | None = None
    normalized_file_path: str | None = None
    pdf_report_path: str | None = None
    json_export_path: str | None = None
    csv_export_path: str | None = None
