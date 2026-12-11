"""Modular pipeline orchestrator for collection, analysis, scoring, insights, and reporting."""

from __future__ import annotations

import time
import uuid
from typing import Any, Literal

from .collector import ApifyAdCollector, CollectionError, import_manual_ads, load_demo_ads
from .config import Settings
from .gemini_analyzer import analyze_single_ad
from .insights import generate_growth_recommendations
from .models import (
    AdRecordEnvelope,
    AggregateInsights,
    AnalysedAdRecord,
    ExecutionSummary,
    utc_now_iso,
)
from .report_generator import export_csv_table, export_json_bundle, generate_pdf_report
from .scoring import aggregate_insights, rank_analysed_ads
from .storage import IntelligenceStore


def new_execution_id() -> str:
    return f"exec_{uuid.uuid4().hex[:10]}"


def run_collection_stage(
    settings: Settings,
    store: IntelligenceStore,
    *,
    mode: Literal["demo", "live", "import"] = "demo",
    imported_payload: Any | None = None,
    execution_id: str | None = None,
) -> tuple[ExecutionSummary, list[AdRecordEnvelope]]:
    """Stage A: Collect, normalize, deduplicate, and persist raw/normalized ads."""
    exec_id = execution_id or new_execution_id()
    summary = ExecutionSummary(
        execution_id=exec_id,
        mode=mode,
        started_at=utc_now_iso(),
        status="running",
    )

    if mode == "demo":
        raw_items, envelopes, dup_count = load_demo_ads(
            settings.data_dir / "demo_ads.json", max_ads=settings.max_ads
        )
    elif mode == "import":
        if imported_payload is None:
            raise CollectionError("Import mode requires an uploaded or pasted JSON payload.")
        raw_items, envelopes, dup_count = import_manual_ads(
            imported_payload, max_ads=settings.max_ads
        )
    else:
        collector = ApifyAdCollector(settings)
        raw_items, envelopes, dup_count, _meta = collector.collect()

    normalized_dicts = [env.ad.model_dump() for env in envelopes]
    raw_path, norm_path = store.save_raw_and_normalized(
        exec_id, raw_items, normalized_dicts, mode=mode, envelopes=envelopes
    )

    summary.ads_collected = len(envelopes)
    summary.ads_deduplicated = dup_count
    summary.raw_file_path = str(raw_path)
    summary.normalized_file_path = str(norm_path)
    if not envelopes:
        summary.warnings.append("Zero ads returned after normalization and deduplication.")
    return summary, envelopes


def run_analysis_stage(
    settings: Settings,
    envelopes: list[AdRecordEnvelope],
    summary: ExecutionSummary,
    *,
    use_gemini: bool = False,
) -> list[AnalysedAdRecord]:
    """Stage B: Classify media, extract creative fields, validate JSON, and score deterministically."""
    analysed: list[AnalysedAdRecord] = []
    for idx, env in enumerate(envelopes):
        rec = analyze_single_ad(env, settings, use_gemini=use_gemini)
        if rec.error_message:
            summary.error_count += 1
            summary.errors.append(f"{env.ad.ad_id}: {rec.error_message}")
        analysed.append(rec)

        # Free-tier pacing delay between live Gemini calls
        if use_gemini and idx < len(envelopes) - 1 and settings.gemini_rate_limit_delay_seconds > 0:
            time.sleep(settings.gemini_rate_limit_delay_seconds)

    ranked = rank_analysed_ads(analysed)
    summary.ads_analysed = len(ranked)
    return ranked


def run_reporting_stage(
    settings: Settings,
    store: IntelligenceStore,
    summary: ExecutionSummary,
    ranked_records: list[AnalysedAdRecord],
    *,
    use_gemini: bool = False,
) -> tuple[ExecutionSummary, AggregateInsights]:
    """Stage C: Aggregate patterns, synthesize growth hypotheses, export PDF/JSON/CSV."""
    aggregates = aggregate_insights(ranked_records)
    aggregates.growth_recommendations = generate_growth_recommendations(
        ranked_records, aggregates, settings, use_gemini=use_gemini
    )

    pdf_path = settings.reports_dir / f"mysivi_ad_intelligence_{summary.execution_id}.pdf"
    latest_pdf = settings.reports_dir / "latest_report.pdf"
    json_path = settings.exports_dir / f"mysivi_analysis_{summary.execution_id}.json"
    latest_json = settings.exports_dir / "latest_analysis.json"
    csv_path = settings.exports_dir / f"mysivi_ads_{summary.execution_id}.csv"
    latest_csv = settings.exports_dir / "latest_ads.csv"

    summary.completed_at = utc_now_iso()
    summary.status = "completed_with_errors" if summary.error_count > 0 else "completed"
    summary.pdf_report_path = str(pdf_path)
    summary.json_export_path = str(json_path)
    summary.csv_export_path = str(csv_path)

    generate_pdf_report(pdf_path, summary=summary, records=ranked_records, aggregates=aggregates)
    generate_pdf_report(latest_pdf, summary=summary, records=ranked_records, aggregates=aggregates)

    export_json_bundle(json_path, summary=summary, records=ranked_records, aggregates=aggregates)
    export_json_bundle(latest_json, summary=summary, records=ranked_records, aggregates=aggregates)

    export_csv_table(csv_path, ranked_records)
    export_csv_table(latest_csv, ranked_records)

    store.save_run_result(summary, ranked_records, aggregates)
    return summary, aggregates


def run_full_pipeline(
    settings: Settings,
    store: IntelligenceStore,
    *,
    mode: Literal["demo", "live", "import"] = "demo",
    imported_payload: Any | None = None,
    use_gemini: bool | None = None,
) -> tuple[ExecutionSummary, list[AnalysedAdRecord], AggregateInsights]:
    """Execute Stages A -> B -> C end-to-end."""
    summary, envelopes = run_collection_stage(
        settings,
        store,
        mode=mode,
        imported_payload=imported_payload,
    )

    if use_gemini is None:
        gemini_enabled = mode != "demo" and settings.has_gemini_credentials
    else:
        gemini_enabled = use_gemini

    if mode != "demo" and not settings.has_gemini_credentials and use_gemini is not False:
        summary.warnings.append(
            "GEMINI_API_KEY not set; ran deterministic creative extraction & heuristic scoring locally."
        )

    ranked = run_analysis_stage(settings, envelopes, summary, use_gemini=gemini_enabled)
    summary, aggregates = run_reporting_stage(
        settings, store, summary, ranked, use_gemini=gemini_enabled
    )
    return summary, ranked, aggregates
