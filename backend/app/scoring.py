"""Deterministic creative quality scoring, delivery signal separation, and ranking engine."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from typing import Any

from .models import (
    AggregateInsights,
    AnalysedAdRecord,
    CriterionScore,
    NormalizedAd,
    ObservedDeliverySignal,
    RubricBreakdown,
    WinnerDeepDive,
)

RUBRIC_SPEC: list[tuple[str, str, float]] = [
    ("hook_clarity", "A. Hook clarity and attention potential", 20.0),
    ("value_proposition", "B. Value proposition clarity", 15.0),
    ("audience_relevance", "C. Audience relevance", 15.0),
    ("persuasive_structure", "D. Persuasive structure", 15.0),
    ("cta_clarity", "E. CTA clarity", 10.0),
    ("trust_and_proof", "F. Trust and proof", 10.0),
    ("creative_originality", "G. Creative originality", 10.0),
    ("message_simplicity", "H. Message simplicity", 5.0),
]


def validate_and_clamp_rubric(raw_rubric: dict[str, Any]) -> RubricBreakdown:
    """Enforce exact criterion caps (0..max_score) and build a validated RubricBreakdown."""
    validated: dict[str, CriterionScore] = {}
    for key, label, max_pts in RUBRIC_SPEC:
        entry = raw_rubric.get(key) if isinstance(raw_rubric.get(key), dict) else {}
        raw_score = entry.get("score", 0.0)
        try:
            numeric = float(raw_score)
        except (TypeError, ValueError):
            numeric = 0.0
        clamped = round(max(0.0, min(max_pts, numeric)), 2)
        rationale = str(entry.get("rationale") or "No rationale provided.").strip()
        ev_raw = entry.get("evidence") or []
        evidence = [str(item).strip() for item in ev_raw if str(item).strip()]
        validated[key] = CriterionScore(
            criterion_key=key,
            criterion_name=label,
            score=clamped,
            max_score=max_pts,
            rationale=rationale,
            evidence=evidence,
        )
    return RubricBreakdown(**validated)


def calculate_total_score(rubric: RubricBreakdown) -> float:
    """Compute final weighted score programmatically out of 100."""
    total = sum(c.score for c in rubric.criteria_list())
    return round(min(100.0, max(0.0, total)), 2)


def compute_delivery_signal(ad: NormalizedAd, reference_dt: datetime | None = None) -> ObservedDeliverySignal:
    """Compute purely factual observed delivery/longevity signals without fabricating performance."""
    ref = reference_dt or datetime.now(timezone.utc)
    active_days: int | None = None
    tier: str = "unavailable"

    if ad.start_date:
        for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%SZ"):
            try:
                parsed = datetime.strptime(ad.start_date[:19], fmt[: len(ad.start_date[:19])]) if "T" in ad.start_date else datetime.strptime(ad.start_date[:10], "%Y-%m-%d")
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                delta = (ref - parsed).days
                if delta >= 0:
                    active_days = delta
                    if delta < 14:
                        tier = "new_under_14d"
                    elif delta <= 45:
                        tier = "moderate_14_45d"
                    else:
                        tier = "long_running_45d_plus"
                break
            except ValueError:
                continue

    return ObservedDeliverySignal(
        has_impression_data=ad.impressions_range is not None,
        has_spend_data=ad.spend_range is not None,
        impressions_range=ad.impressions_range,
        spend_range=ad.spend_range,
        active_days=active_days,
        longevity_tier=tier,  # type: ignore[arg-type]
    )


def rank_analysed_ads(records: list[AnalysedAdRecord]) -> list[AnalysedAdRecord]:
    """Deterministically rank ads by creative quality score descending (tie-break by ad_id)."""
    sorted_records = sorted(
        records,
        key=lambda r: (-r.total_creative_score, r.ad.ad_id),
    )
    for idx, rec in enumerate(sorted_records, start=1):
        rec.rank = idx
    return sorted_records


def _summarize_short(rec: AnalysedAdRecord) -> dict[str, Any]:
    return {
        "rank": rec.rank,
        "ad_id": rec.ad.ad_id,
        "page_name": rec.ad.page_name,
        "creative_format": rec.analysis.creative_format,
        "hook": rec.analysis.hook,
        "cta": rec.analysis.cta,
        "marketing_angle": rec.analysis.marketing_angle,
        "funnel_stage": rec.analysis.funnel_stage,
        "language": rec.analysis.language,
        "total_creative_score": rec.total_creative_score,
        "ad_library_url": rec.ad.ad_library_url,
        "is_synthetic": rec.is_synthetic,
    }


def _top_counts(values: list[str], limit: int = 5) -> list[dict[str, Any]]:
    filtered = [v for v in values if v and v != "Not identifiable"]
    counts = Counter(filtered).most_common(limit)
    return [{"label": label, "count": count} for label, count in counts]


def _dist(values: list[str]) -> dict[str, int]:
    cleaned = [v or "Not identifiable" for v in values]
    return dict(Counter(cleaned))


def aggregate_insights(ranked_records: list[AnalysedAdRecord]) -> AggregateInsights:
    """Compute winner deep dive, top/bottom slices, and cross-ad patterns deterministically."""
    if not ranked_records:
        return AggregateInsights(total_ads_analysed=0, average_creative_score=0.0)

    avg_score = round(
        sum(r.total_creative_score for r in ranked_records) / len(ranked_records), 2
    )
    winner = ranked_records[0]

    # Identify strongest and weakest criteria for the winner
    sorted_criteria = sorted(
        winner.rubric.criteria_list(),
        key=lambda c: c.score / c.max_score if c.max_score else 0.0,
        reverse=True,
    )
    top_two = sorted_criteria[:2]
    lowest_one = sorted_criteria[-1]

    why_first = (
        f"Ranked #1 deterministically with {winner.total_creative_score}/100. "
        f"Led on {top_two[0].criterion_name} ({top_two[0].score}/{top_two[0].max_score}) "
        f"and {top_two[1].criterion_name} ({top_two[1].score}/{top_two[1].max_score})."
    )

    learnings = list(winner.analysis.creative_strengths[:3]) or [
        "Clear pairing of specific user pain point with concrete product demonstration."
    ]
    weaknesses = list(winner.analysis.creative_weaknesses[:3]) or [
        f"Lowest relative criterion: {lowest_one.criterion_name} ({lowest_one.score}/{lowest_one.max_score})."
    ]
    rec_exp = (
        winner.analysis.potential_improvements[0]
        if winner.analysis.potential_improvements
        else f"Test a variation strengthening {lowest_one.criterion_name} while keeping the existing hook."
    )

    best_ad = WinnerDeepDive(
        winner_ad_id=winner.ad.ad_id,
        ad_library_url=winner.ad.ad_library_url,
        page_name=winner.ad.page_name,
        creative_format=winner.analysis.creative_format,
        hook=winner.analysis.hook,
        body=winner.analysis.body,
        cta=winner.analysis.cta,
        total_creative_score=winner.total_creative_score,
        criterion_breakdown=winner.rubric.criteria_list(),
        why_it_ranked_first=why_first,
        what_competitors_can_learn=learnings,
        potential_weaknesses=weaknesses,
        recommended_experiment=rec_exp,
    )

    top_n = min(3, len(ranked_records))
    top_ads = [_summarize_short(r) for r in ranked_records[:top_n]]
    bottom_ads = [_summarize_short(r) for r in reversed(ranked_records[-top_n:])]

    # Patterns across top half vs full set
    half = max(1, len(ranked_records) // 2)
    top_half = ranked_records[:half]
    top_angles = Counter(r.analysis.marketing_angle for r in top_half if r.analysis.marketing_angle != "Not identifiable")
    top_hooks = Counter(r.analysis.hook_type for r in top_half if r.analysis.hook_type != "Not identifiable")
    top_proofs = Counter(r.analysis.proof_type for r in top_half if r.analysis.proof_type not in ("None", "Not identifiable"))

    common_winning_patterns: list[str] = []
    if top_hooks:
        hk, cnt = top_hooks.most_common(1)[0]
        common_winning_patterns.append(
            f"Top-scoring ads frequently open with '{hk}' hooks ({cnt}/{len(top_half)} top-half ads)."
        )
    if top_angles:
        ang, cnt = top_angles.most_common(1)[0]
        common_winning_patterns.append(
            f"Dominant persuasion angle among top scorers: '{ang}' ({cnt}/{len(top_half)} top-half ads)."
        )
    if top_proofs:
        pf, cnt = top_proofs.most_common(1)[0]
        common_winning_patterns.append(
            f"Higher-scoring creatives include explicit proof ('{pf}', {cnt}/{len(top_half)} top-half ads)."
        )
    else:
        common_winning_patterns.append(
            "Even top-scoring ads under-utilize quantitative third-party proof, creating an opportunity."
        )

    # Audience positioning & gaps
    audiences = [r.analysis.target_audience for r in ranked_records if r.analysis.target_audience != "Not identifiable"]
    audience_patterns = [f"{aud} ({cnt} ads)" for aud, cnt in Counter(audiences).most_common(4)]

    gaps: list[str] = []
    no_proof_count = sum(1 for r in ranked_records if r.analysis.proof_type in ("None", "Not identifiable", ""))
    if no_proof_count > 0:
        gaps.append(
            f"{no_proof_count}/{len(ranked_records)} ads lack concrete social proof, user metrics, or live demos."
        )
    missing_cta_count = sum(1 for r in ranked_records if r.analysis.cta == "Not identifiable")
    if missing_cta_count > 0:
        gaps.append(f"{missing_cta_count}/{len(ranked_records)} ads have no identifiable CTA.")
    languages = set(r.analysis.language for r in ranked_records if r.analysis.language != "Not identifiable")
    if len(languages) <= 1:
        gaps.append("Limited language diversity detected; regional/Hinglish variants are largely untested in this set.")
    formats = Counter(r.analysis.creative_format for r in ranked_records)
    if formats.get("carousel", 0) <= 1:
        gaps.append("Carousel / multi-card educational breakdowns are underrepresented relative to single-asset ads.")

    has_impressions = any(r.delivery_signal.has_impression_data for r in ranked_records)
    ranking_note = (
        "Ranked deterministically by Creative Quality Score (0-100) only because Meta Ad Library impression "
        "ranges were unavailable in the collected dataset. Creative Quality Score is a heuristic, NOT actual conversion performance."
        if not has_impressions
        else "Creative Quality Score (0-100) is separated from Observed Delivery Signals; neither guarantees conversion rate."
    )

    return AggregateInsights(
        total_ads_analysed=len(ranked_records),
        average_creative_score=avg_score,
        best_ad=best_ad,
        top_ads=top_ads,
        bottom_ads=bottom_ads,
        common_winning_patterns=common_winning_patterns,
        most_frequent_hooks=_top_counts([r.analysis.hook_type for r in ranked_records]),
        most_frequent_ctas=_top_counts([r.analysis.cta for r in ranked_records]),
        audience_positioning_patterns=audience_patterns,
        creative_format_distribution=_dist([r.analysis.creative_format for r in ranked_records]),
        marketing_angle_distribution=_dist([r.analysis.marketing_angle for r in ranked_records]),
        funnel_stage_distribution=_dist([r.analysis.funnel_stage for r in ranked_records]),
        language_distribution=_dist([r.analysis.language for r in ranked_records]),
        creative_gaps_and_opportunities=gaps,
        ranking_methodology_note=ranking_note,
    )
