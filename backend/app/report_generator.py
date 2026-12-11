"""Polished multi-page PDF report generator (PyMuPDF + Matplotlib) and JSON/CSV exporters."""

from __future__ import annotations

import base64
import csv
import html
import io
import json
from pathlib import Path
from typing import Any

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pymupdf

from .models import AggregateInsights, AnalysedAdRecord, ExecutionSummary, utc_now_iso


def _esc(val: Any) -> str:
    return html.escape(str(val if val is not None else ""))


def _fig_to_data_uri(fig: plt.Figure) -> str:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=150, bbox_inches="tight")
    plt.close(fig)
    encoded = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def _build_score_chart(records: list[AnalysedAdRecord]) -> str:
    if not records:
        return ""
    labels = [r.ad.ad_id for r in reversed(records)]
    scores = [r.total_creative_score for r in reversed(records)]
    colors = ["#0f766e" if s >= 75 else ("#2563eb" if s >= 60 else "#d97706") for s in scores]

    fig, ax = plt.subplots(figsize=(7.2, max(2.4, 0.42 * len(labels) + 0.8)))
    bars = ax.barh(labels, scores, color=colors, height=0.6)
    ax.set_xlim(0, 108)
    ax.set_xlabel("Creative Quality Score (0-100 Heuristic)")
    ax.set_title("Deterministic Creative Quality Score by Ad ID", fontsize=11, fontweight="bold")
    ax.grid(axis="x", linestyle="--", alpha=0.35)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    for bar, score in zip(bars, scores):
        ax.text(score + 1.5, bar.get_y() + bar.get_height() / 2, f"{score:.1f}", va="center", fontsize=8.5)
    return _fig_to_data_uri(fig)


def _build_distribution_chart(aggregates: AggregateInsights) -> str:
    fmt_dist = aggregates.creative_format_distribution
    angle_dist = aggregates.marketing_angle_distribution
    if not fmt_dist and not angle_dist:
        return ""

    fig, axes = plt.subplots(1, 2, figsize=(8.2, 3.0))
    if fmt_dist:
        axes[0].bar(list(fmt_dist.keys()), list(fmt_dist.values()), color="#2563eb")
        axes[0].set_title("Creative Format Distribution", fontsize=10, fontweight="bold")
        axes[0].tick_params(axis="x", rotation=25, labelsize=8)
        axes[0].grid(axis="y", linestyle="--", alpha=0.3)
    if angle_dist:
        keys = [k[:24] + ("..." if len(k) > 24 else "") for k in angle_dist.keys()]
        axes[1].barh(keys, list(angle_dist.values()), color="#0f766e")
        axes[1].set_title("Marketing Angle Distribution", fontsize=10, fontweight="bold")
        axes[1].tick_params(axis="y", labelsize=8)
        axes[1].grid(axis="x", linestyle="--", alpha=0.3)
    for ax in axes:
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
    fig.tight_layout()
    return _fig_to_data_uri(fig)


def export_json_bundle(
    output_path: Path,
    *,
    summary: ExecutionSummary,
    records: list[AnalysedAdRecord],
    aggregates: AggregateInsights,
) -> Path:
    """Write complete structured analysis, scoring, and insights bundle to JSON."""
    payload = {
        "execution_summary": summary.model_dump(),
        "aggregate_insights": aggregates.model_dump(),
        "ads": [r.model_dump() for r in records],
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return output_path


def export_csv_table(output_path: Path, records: list[AnalysedAdRecord]) -> Path:
    """Write flat ranked ad analysis & rubric breakdown table to CSV."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "rank",
        "ad_id",
        "source_label",
        "is_synthetic",
        "page_name",
        "creative_format",
        "language",
        "funnel_stage",
        "marketing_angle",
        "hook_type",
        "hook",
        "body",
        "cta",
        "offer",
        "proof_type",
        "total_creative_score",
        "hook_clarity_20",
        "value_proposition_15",
        "audience_relevance_15",
        "persuasive_structure_15",
        "cta_clarity_10",
        "trust_and_proof_10",
        "creative_originality_10",
        "message_simplicity_5",
        "active_days",
        "longevity_tier",
        "impressions_range",
        "spend_range",
        "confidence",
        "ad_library_url",
        "start_date",
        "collected_at",
    ]
    with output_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for r in records:
            writer.writerow(
                {
                    "rank": r.rank,
                    "ad_id": r.ad.ad_id,
                    "source_label": r.source_label,
                    "is_synthetic": r.is_synthetic,
                    "page_name": r.ad.page_name,
                    "creative_format": r.analysis.creative_format,
                    "language": r.analysis.language,
                    "funnel_stage": r.analysis.funnel_stage,
                    "marketing_angle": r.analysis.marketing_angle,
                    "hook_type": r.analysis.hook_type,
                    "hook": r.analysis.hook,
                    "body": r.analysis.body,
                    "cta": r.analysis.cta,
                    "offer": r.analysis.offer,
                    "proof_type": r.analysis.proof_type,
                    "total_creative_score": r.total_creative_score,
                    "hook_clarity_20": r.rubric.hook_clarity.score,
                    "value_proposition_15": r.rubric.value_proposition.score,
                    "audience_relevance_15": r.rubric.audience_relevance.score,
                    "persuasive_structure_15": r.rubric.persuasive_structure.score,
                    "cta_clarity_10": r.rubric.cta_clarity.score,
                    "trust_and_proof_10": r.rubric.trust_and_proof.score,
                    "creative_originality_10": r.rubric.creative_originality.score,
                    "message_simplicity_5": r.rubric.message_simplicity.score,
                    "active_days": r.delivery_signal.active_days,
                    "longevity_tier": r.delivery_signal.longevity_tier,
                    "impressions_range": json.dumps(r.ad.impressions_range) if r.ad.impressions_range else "",
                    "spend_range": json.dumps(r.ad.spend_range) if r.ad.spend_range else "",
                    "confidence": r.analysis.confidence,
                    "ad_library_url": r.ad.ad_library_url,
                    "start_date": r.ad.start_date,
                    "collected_at": r.ad.collected_at,
                }
            )
    return output_path


def generate_pdf_report(
    output_path: Path,
    *,
    summary: ExecutionSummary,
    records: list[AnalysedAdRecord],
    aggregates: AggregateInsights,
) -> Path:
    """Render all 15 required report sections into a styled multi-page PDF via PyMuPDF Story."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    score_chart = _build_score_chart(records)
    dist_chart = _build_distribution_chart(aggregates)

    collection_date = records[0].ad.collected_at[:19].replace("T", " ") + " UTC" if records else summary.started_at
    analysis_date = (summary.completed_at or utc_now_iso())[:19].replace("T", " ") + " UTC"
    is_demo = summary.mode == "demo" or any(r.is_synthetic for r in records)

    mode_banner = (
        '<div class="banner-demo"><strong>DEMO MODE NOTICE:</strong> This report was generated using '
        'clearly labelled synthetic example ads (<code>DEMO_MYSIVI_*</code>) to demonstrate the full '
        'pipeline without paid Apify or Gemini API calls. These are NOT real Meta Ad Library advertisements.</div>'
        if is_demo
        else '<div class="banner-live"><strong>LIVE / IMPORTED DATASET:</strong> Generated from collected Meta Ad Library records.</div>'
    )

    best = aggregates.best_ad
    best_html = "<p>No ads available for winner deep dive.</p>"
    if best:
        crit_rows = "".join(
            f"<tr><td>{_esc(c.criterion_name)}</td><td>{c.score:.1f} / {c.max_score:.0f}</td>"
            f"<td>{_esc(c.rationale)}</td></tr>"
            for c in best.criterion_breakdown
        )
        learn_items = "".join(f"<li>{_esc(x)}</li>" for x in best.what_competitors_can_learn)
        weak_items = "".join(f"<li>{_esc(x)}</li>" for x in best.potential_weaknesses)
        best_html = f"""
        <div class="card">
          <h3>Winner: {_esc(best.winner_ad_id)} ({best.total_creative_score:.1f} / 100)</h3>
          <p><strong>Page:</strong> {_esc(best.page_name)} | <strong>Format:</strong> {_esc(best.creative_format)} |
             <strong>CTA:</strong> {_esc(best.cta)}</p>
          <p><strong>Ad Library Link:</strong> <span class="mono">{_esc(best.ad_library_url)}</span></p>
          <p><strong>Hook:</strong> {_esc(best.hook)}</p>
          <p><strong>Body:</strong> {_esc(best.body)}</p>
          <p><strong>Why It Ranked First:</strong> {_esc(best.why_it_ranked_first)}</p>
          <table>
            <thead><tr><th>Criterion</th><th>Score</th><th>Rationale</th></tr></thead>
            <tbody>{crit_rows}</tbody>
          </table>
          <p><strong>What Competitors Can Learn:</strong></p><ul>{learn_items}</ul>
          <p><strong>Potential Weaknesses:</strong></p><ul>{weak_items}</ul>
          <p><strong>Recommended Experiment:</strong> {_esc(best.recommended_experiment)}</p>
        </div>
        """

    ads_summary_rows = "".join(
        f"<tr><td>#{r.rank}</td><td class='mono'>{_esc(r.ad.ad_id)}</td><td>{_esc(r.analysis.creative_format)}</td>"
        f"<td>{_esc(r.analysis.language)}</td><td>{_esc(r.analysis.funnel_stage)}</td>"
        f"<td><strong>{r.total_creative_score:.1f}</strong></td><td>{_esc(r.delivery_signal.longevity_tier)}</td></tr>"
        for r in records
    )

    hook_body_cta_rows = "".join(
        f"<tr><td class='mono'>{_esc(r.ad.ad_id)}</td><td>{_esc(r.analysis.hook)}</td>"
        f"<td>{_esc(r.analysis.body[:180])}{'...' if len(r.analysis.body) > 180 else ''}</td>"
        f"<td>{_esc(r.analysis.cta)}</td></tr>"
        for r in records
    )

    breakdown_cards = ""
    for r in records:
        vi = r.analysis.video_insights or {}
        vi_note = (
            f"<p><strong>Video Coverage:</strong> {_esc(vi.get('analysis_coverage', 'not_applicable'))} "
            f"— {_esc(vi.get('limitations') or vi.get('opening_3s_hook', ''))}</p>"
            if r.analysis.creative_format.lower().find("video") >= 0 or r.ad.media_type == "video"
            else ""
        )
        breakdown_cards += f"""
        <div class="card">
          <h4>#{r.rank} — {_esc(r.ad.ad_id)} | Score: {r.total_creative_score:.1f}/100 | {_esc(r.analysis.creative_format)}</h4>
          <p><strong>Angle:</strong> {_esc(r.analysis.marketing_angle)} | <strong>Audience:</strong> {_esc(r.analysis.target_audience)} |
             <strong>Proof:</strong> {_esc(r.analysis.proof_type)} | <strong>Offer:</strong> {_esc(r.analysis.offer)}</p>
          <p><strong>Original Primary Text:</strong> {_esc(r.ad.primary_text or 'Not available')}</p>
          <p><strong>Extracted Hook:</strong> {_esc(r.analysis.hook)}<br/>
             <strong>Extracted CTA:</strong> {_esc(r.analysis.cta)} | <strong>Confidence:</strong> {r.analysis.confidence:.2f}</p>
          {vi_note}
          <p><strong>Strengths:</strong> {_esc('; '.join(r.analysis.creative_strengths) or 'None noted')}<br/>
             <strong>Weaknesses:</strong> {_esc('; '.join(r.analysis.creative_weaknesses) or 'Insufficient observable evidence in available creative metadata to flag specific weaknesses (note: CTR and conversion metrics are unavailable in Meta Ad Library).')}</p>
        </div>
        """

    top_rows = "".join(
        f"<li><strong>#{item['rank']} {_esc(item['ad_id'])}</strong> ({item['total_creative_score']:.1f}/100) — "
        f"{_esc(item['creative_format'])} | CTA: {_esc(item['cta'])} | Hook: {_esc(item['hook'][:90])}</li>"
        for item in aggregates.top_ads
    )

    pattern_items = "".join(f"<li>{_esc(p)}</li>" for p in aggregates.common_winning_patterns)
    gap_items = "".join(f"<li>{_esc(g)}</li>" for g in aggregates.creative_gaps_and_opportunities)
    hook_freq = ", ".join(f"{h['label']} ({h['count']})" for h in aggregates.most_frequent_hooks) or "N/A"
    cta_freq = ", ".join(f"{c['label']} ({c['count']})" for c in aggregates.most_frequent_ctas) or "N/A"

    rec_cards = ""
    exp_rows = ""
    for rec in aggregates.growth_recommendations:
        rec_cards += f"""
        <div class="card">
          <h4>{_esc(rec.id)}: {_esc(rec.area)} <span class="badge">HYPOTHESIS ({_esc(rec.confidence_level).upper()})</span></h4>
          <p><strong>Observed Pattern:</strong> {_esc(rec.observed_pattern)} (Ads: {_esc(', '.join(rec.supporting_ad_ids))})</p>
          <p><strong>Marketing Hypothesis:</strong> {_esc(rec.marketing_hypothesis)}</p>
          <p><strong>Why It Might Work:</strong> {_esc(rec.why_it_might_work)}</p>
        </div>
        """
        exp_rows += (
            f"<tr><td>{_esc(rec.id)}</td><td>{_esc(rec.suggested_experiment)}</td>"
            f"<td>{_esc(rec.proposed_creative_hook)}</td><td>{_esc(rec.proposed_cta)}</td>"
            f"<td>{_esc(rec.success_metric)}</td></tr>"
        )

    appendix_rows = "".join(
        f"<tr><td class='mono'>{_esc(r.ad.ad_id)}</td><td>{_esc(r.source_label)}</td>"
        f"<td>{_esc(r.ad.start_date or 'N/A')}</td><td class='mono'>{_esc(r.ad.ad_library_url)}</td></tr>"
        for r in records
    )

    html_doc = f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8"/>
<style>
  body {{ font-family: Helvetica, Arial, sans-serif; font-size: 9.5pt; line-height: 1.42; color: #1e293b; }}
  h1 {{ font-size: 22pt; color: #0f172a; margin-bottom: 6pt; }}
  h2 {{ font-size: 13.5pt; color: #0f766e; border-bottom: 1.5pt solid #cbd5e1; padding-bottom: 3pt; margin-top: 14pt; }}
  h3 {{ font-size: 11pt; color: #0f172a; margin-top: 8pt; }}
  h4 {{ font-size: 10pt; color: #1e3a8a; margin: 4pt 0; }}
  .cover {{ background-color: #f8fafc; border: 1.5pt solid #cbd5e1; padding: 22pt; margin-bottom: 14pt; }}
  .subtitle {{ font-size: 11.5pt; color: #475569; margin-bottom: 14pt; }}
  .meta-box {{ background-color: #ffffff; border: 1pt solid #e2e8f0; padding: 10pt; margin-top: 10pt; }}
  .banner-demo {{ background-color: #fef3c7; border: 1pt solid #f59e0b; padding: 8pt; margin: 10pt 0; color: #78350f; }}
  .banner-live {{ background-color: #dcfce7; border: 1pt solid #22c55e; padding: 8pt; margin: 10pt 0; color: #14532d; }}
  .disclaimer {{ background-color: #f1f5f9; border-left: 3pt solid #64748b; padding: 8pt; margin: 8pt 0; font-size: 8.8pt; }}
  .card {{ border: 1pt solid #cbd5e1; background-color: #ffffff; padding: 8pt; margin: 7pt 0; }}
  .badge {{ background-color: #e0f2fe; color: #0369a1; padding: 1pt 5pt; font-size: 8pt; }}
  .mono {{ font-family: Courier, monospace; font-size: 8pt; }}
  table {{ width: 100%; border-collapse: collapse; margin: 7pt 0; font-size: 8.3pt; }}
  th {{ background-color: #0f172a; color: #ffffff; text-align: left; padding: 5pt; border: 0.5pt solid #334155; }}
  td {{ padding: 4.5pt; border: 0.5pt solid #cbd5e1; vertical-align: top; }}
  .pagebreak {{ page-break-before: always; }}
  img.chart {{ width: 100%; max-width: 500pt; margin: 6pt 0; }}
</style>
</head>
<body>

  <!-- 1. Cover Page -->
  <div class="cover">
    <p style="color:#0f766e; font-weight:bold; letter-spacing:1pt;">COMPETITIVE AD INTELLIGENCE REPORT</p>
    <h1>MySivi Meta Ad Library Creative Analysis</h1>
    <p class="subtitle">Automated Creative Extraction, Deterministic Rubric Scoring &amp; Growth Experiment Pipeline</p>
    {mode_banner}
    <div class="meta-box">
      <p><strong>Target Brand &amp; Geography:</strong> MySivi | India | Active Ads</p>
      <p><strong>Execution ID:</strong> <span class="mono">{_esc(summary.execution_id)}</span> | <strong>Mode:</strong> {_esc(summary.mode.upper())}</p>
      <p><strong>Collection Date:</strong> {_esc(collection_date)} | <strong>Analysis Date:</strong> {_esc(analysis_date)}</p>
      <p><strong>Ads Collected:</strong> {summary.ads_collected} | <strong>Ads Analysed:</strong> {summary.ads_analysed} | <strong>Errors:</strong> {summary.error_count}</p>
    </div>
    <div class="disclaimer">
      <strong>Important Heuristic Disclaimer:</strong> Creative quality scores (0-100) are structured heuristics derived from
      ad copy, creative format, and rubric evidence. They do NOT measure actual conversion rate, CTR, CPA, or ROAS.
      Active duration or missing impression ranges must never be equated with conversion performance.
    </div>
  </div>

  <div class="pagebreak"></div>

  <!-- 2. Executive Summary -->
  <h2>2. Executive Summary</h2>
  <p>This report evaluates <strong>{aggregates.total_ads_analysed}</strong> advertisements associated with the MySivi Meta Ad Library dataset
     with an average deterministic creative quality score of <strong>{aggregates.average_creative_score:.1f} / 100</strong>.
     {f"The highest-scoring creative is <strong>{_esc(best.winner_ad_id)}</strong> ({best.total_creative_score:.1f}/100, {_esc(best.creative_format)})." if best else ""}</p>
  <p>{_esc(aggregates.ranking_methodology_note)}</p>
  {f'<img class="chart" src="{score_chart}"/>' if score_chart else ''}

  <!-- 3. Methodology & 4. Data Collection Limitations -->
  <h2>3. Methodology</h2>
  <p>The pipeline executes three modular stages orchestrated via n8n and Python FastAPI: (A) Meta Ad Library collection/normalization/deduplication,
     (B) media classification, OCR/video coverage verification, and strict JSON creative extraction, and (C) programmatic 100-point rubric scoring,
     pattern aggregation, and hypothesis-driven growth synthesis.</p>

  <h2>4. Data Collection Limitations</h2>
  <ul>
    <li>Meta Ad Library does not publicly expose conversion rate, CTR, CPA, or ROAS; impression and spend ranges are often unavailable outside political/special ad categories.</li>
    <li>Missing fields (such as absent headlines, CTAs, or inaccessible video streams) are explicitly flagged rather than fabricated.</li>
    <li>When direct video binaries cannot be retrieved, video analysis is strictly labelled <em>text_and_metadata_only</em> or <em>partial_frames_or_transcript</em>.</li>
  </ul>

  <!-- 5. Ads Analysed -->
  <h2>5. Ads Analysed</h2>
  <table>
    <thead><tr><th>Rank</th><th>Ad ID</th><th>Format</th><th>Language</th><th>Funnel</th><th>Score</th><th>Longevity Signal</th></tr></thead>
    <tbody>{ads_summary_rows}</tbody>
  </table>

  <div class="pagebreak"></div>

  <!-- 6. Ad-by-Ad Creative Breakdown -->
  <h2>6. Ad-by-Ad Creative Breakdown</h2>
  {breakdown_cards}

  <!-- 7. Hook, Body, CTA Table -->
  <h2>7. Hook, Body &amp; CTA Table</h2>
  <table>
    <thead><tr><th>Ad ID</th><th>Extracted Hook</th><th>Extracted Body</th><th>CTA</th></tr></thead>
    <tbody>{hook_body_cta_rows}</tbody>
  </table>

  <div class="pagebreak"></div>

  <!-- 8. Top-Ranked Advertisements & 9. Best Advertisement Deep Dive -->
  <h2>8. Top-Ranked Advertisements</h2>
  <ol>{top_rows}</ol>

  <h2>9. Best Advertisement Deep Dive</h2>
  {best_html}

  <!-- 10. Scoring Methodology -->
  <h2>10. Scoring Methodology</h2>
  <p>Every ad is evaluated across 8 weighted criteria totalling 100 points, computed programmatically from validated criterion scores:</p>
  <table>
    <thead><tr><th>Criterion</th><th>Max Points</th><th>What Is Evaluated</th></tr></thead>
    <tbody>
      <tr><td>A. Hook clarity and attention potential</td><td>20</td><td>Scroll-stopping opening copy or 0-3s visual pattern interrupt</td></tr>
      <tr><td>B. Value proposition clarity</td><td>15</td><td>Clarity of core benefit and AI speaking mechanism</td></tr>
      <tr><td>C. Audience relevance</td><td>15</td><td>Specificity to Indian learners' real speaking contexts</td></tr>
      <tr><td>D. Persuasive structure</td><td>15</td><td>Logical problem -> solution -> proof -> offer flow</td></tr>
      <tr><td>E. CTA clarity</td><td>10</td><td>Explicit action button and friction-free next step</td></tr>
      <tr><td>F. Trust and proof</td><td>10</td><td>Product demos, learner stories, ratings, or verifiable evidence</td></tr>
      <tr><td>G. Creative originality</td><td>10</td><td>Format contrast and differentiation from generic drills</td></tr>
      <tr><td>H. Message simplicity</td><td>5</td><td>Conciseness and single clear takeaway</td></tr>
    </tbody>
  </table>

  <div class="pagebreak"></div>

  <!-- 11. Creative Patterns -->
  <h2>11. Creative Patterns</h2>
  <p><strong>Most Frequent Hook Types:</strong> {_esc(hook_freq)}</p>
  <p><strong>Most Frequent CTAs:</strong> {_esc(cta_freq)}</p>
  <ul>{pattern_items}</ul>
  {f'<img class="chart" src="{dist_chart}"/>' if dist_chart else ''}

  <!-- 12. Strategic Insights -->
  <h2>12. Strategic Insights &amp; Creative Gaps</h2>
  <ul>{gap_items}</ul>
  {rec_cards}

  <!-- 13. Growth Experiments & 14. Recommendations -->
  <h2>13. Growth Experiments</h2>
  <table>
    <thead><tr><th>ID</th><th>Suggested Experiment</th><th>Proposed Hook</th><th>Proposed CTA</th><th>Success Metric</th></tr></thead>
    <tbody>{exp_rows}</tbody>
  </table>

  <h2>14. Prioritized Recommendations</h2>
  <p>All recommendations above are <strong>hypotheses</strong> grounded in the analysed dataset and should be validated via controlled Meta A/B tests measuring activation and cost per completed speaking session.</p>

  <!-- 15. Appendix -->
  <h2>15. Appendix: Ad IDs &amp; Source Links</h2>
  <table>
    <thead><tr><th>Ad ID</th><th>Source</th><th>Start Date</th><th>Meta Ad Library URL</th></tr></thead>
    <tbody>{appendix_rows}</tbody>
  </table>

</body>
</html>
"""

    mediabox = pymupdf.paper_rect("a4")
    where = mediabox + (36, 36, -36, -36)
    story = pymupdf.Story(html=html_doc)
    writer = pymupdf.DocumentWriter(str(output_path))
    more = 1
    while more:
        device = writer.begin_page(mediabox)
        more, _ = story.place(where)
        story.draw(device, None)
        writer.end_page()
    writer.close()
    return output_path
