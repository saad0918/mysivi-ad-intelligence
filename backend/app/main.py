"""FastAPI service powering the MySivi Ad Intelligence dashboard and n8n workflows."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .collector import CollectionError, deduplicate_ads, import_manual_ads, normalize_raw_ad
from .config import PROJECT_ROOT, Settings, get_settings
from .gemini_analyzer import analyze_single_ad
from .models import AdRecordEnvelope, AnalysedAdRecord, ExecutionSummary, utc_now_iso
from .pipeline import (
    new_execution_id,
    run_analysis_stage,
    run_collection_stage,
    run_full_pipeline,
    run_reporting_stage,
)
from .storage import IntelligenceStore

settings: Settings = get_settings()
store = IntelligenceStore(settings.sqlite_db_path, settings.data_dir)

app = FastAPI(
    title="MySivi Ad Intelligence API",
    description="Competitive Meta Ad Library intelligence, deterministic creative scoring, and PDF/CSV/JSON reporting.",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class RunPipelineRequest(BaseModel):
    mode: Literal["demo", "live", "import"] = "demo"
    use_gemini: bool | None = None
    imported_payload: Any | None = None


class CollectRequest(BaseModel):
    mode: Literal["demo", "live", "import"] = "demo"
    imported_payload: Any | None = None


class StoreNormalizedRequest(BaseModel):
    execution_id: str | None = None
    mode: Literal["demo", "live", "import"] = "live"
    ads: list[dict[str, Any]] = Field(default_factory=list)


class StoreAnalysisRequest(BaseModel):
    execution_id: str | None = None
    mode: Literal["demo", "live", "import"] = "live"
    records: list[AnalysedAdRecord] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


class AnalyzeOneRequest(BaseModel):
    ad: dict[str, Any]
    is_synthetic: bool = False
    source_label: Literal["demo_synthetic", "apify_live", "manual_import"] = "apify_live"
    use_gemini: bool = False


class ReportFromRecordsRequest(BaseModel):
    execution_id: str | None = None
    mode: Literal["demo", "live", "import"] = "live"
    records: list[AnalysedAdRecord] = Field(default_factory=list)
    use_gemini: bool = False


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "mysivi-ad-intelligence"}


@app.get("/api/status")
def status() -> dict[str, Any]:
    latest_summary, _, _ = store.get_latest_run()
    return {
        "default_mode": settings.data_mode,
        "target_url": settings.target_ad_library_url,
        "max_ads": settings.max_ads,
        "credentials": {
            "apify_configured": settings.has_apify_credentials,
            "gemini_configured": settings.has_gemini_credentials,
            "gemini_model": settings.gemini_model,
        },
        "free_tier_notes": {
            "apify": "Apify offers a limited monthly free platform credit ($5/mo); individual Meta Ad Library actors may consume credits quickly or require paid subscriptions.",
            "gemini": "Google Gemini API free tier enforces RPM/RPD rate limits and a 20 MB inline media limit; demo mode runs with zero API calls.",
        },
        "latest_run": latest_summary.model_dump() if latest_summary else None,
    }


@app.post("/api/run-pipeline")
def run_pipeline_endpoint(req: RunPipelineRequest) -> dict[str, Any]:
    try:
        summary, records, aggregates = run_full_pipeline(
            settings,
            store,
            mode=req.mode,
            imported_payload=req.imported_payload,
            use_gemini=req.use_gemini,
        )
    except CollectionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {
        "execution_summary": summary.model_dump(),
        "aggregate_insights": aggregates.model_dump(),
        "ads": [r.model_dump() for r in records],
    }


@app.post("/api/collect")
def collect_endpoint(req: CollectRequest) -> dict[str, Any]:
    try:
        summary, envelopes = run_collection_stage(
            settings,
            store,
            mode=req.mode,
            imported_payload=req.imported_payload,
        )
    except CollectionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {
        "execution_summary": summary.model_dump(),
        "envelopes": [e.model_dump() for e in envelopes],
    }


@app.post("/api/collect/store")
def store_normalized_endpoint(req: StoreNormalizedRequest) -> dict[str, Any]:
    """Endpoint for n8n Workflow 01 to persist already-normalized ads."""
    exec_id = req.execution_id or new_execution_id()
    envelopes = [
        normalize_raw_ad(item, default_source="demo_synthetic" if req.mode == "demo" else "apify_live")
        for item in req.ads
    ]
    unique, dup_count = deduplicate_ads(envelopes)
    raw_path, norm_path = store.save_raw_and_normalized(
        exec_id,
        req.ads,
        [u.ad.model_dump() for u in unique],
        mode=req.mode,
        envelopes=unique,
    )
    return {
        "execution_id": exec_id,
        "mode": req.mode,
        "ads_stored": len(unique),
        "duplicates_removed": dup_count,
        "raw_file_path": str(raw_path),
        "normalized_file_path": str(norm_path),
        "envelopes": [u.model_dump() for u in unique],
    }


@app.get("/api/collected/latest")
def get_latest_collected_endpoint(
    mode: Literal["demo", "live", "import"] | None = None,
) -> dict[str, Any]:
    """Retrieve the most recent normalized collection for Workflow 02 without substituting demo data in live mode."""
    latest = store.get_latest_collection()
    if mode == "live":
        if not latest or latest.get("mode") == "demo":
            raise HTTPException(
                status_code=400,
                detail=(
                    "Live mode selected, but no live/imported normalized collection is available. "
                    "Run Workflow 01 in live mode or import real ads; refusing to substitute synthetic demo data."
                ),
            )
        envelopes = latest.get("envelopes") or []
        if not envelopes or any(bool(e.get("is_synthetic")) for e in envelopes):
            raise HTTPException(
                status_code=400,
                detail=(
                    "Live mode refused synthetic demo records in latest collection. "
                    "Collect real ads via Workflow 01 or /api/import."
                ),
            )
        return latest

    if latest and (mode is None or latest.get("mode") == mode):
        return latest

    if mode == "demo":
        summary, envelopes = run_collection_stage(settings, store, mode="demo")
        return {
            "execution_id": summary.execution_id,
            "mode": "demo",
            "collected_at": summary.started_at,
            "raw_file_path": summary.raw_file_path,
            "normalized_file_path": summary.normalized_file_path,
            "envelopes": [e.model_dump() for e in envelopes],
        }

    raise HTTPException(status_code=404, detail="No normalized collection found. Run Workflow 01 first.")


@app.post("/api/analysis/store")
def store_analysis_endpoint(req: StoreAnalysisRequest) -> dict[str, Any]:
    """Persist Workflow 02 analysed records into SQLite so Workflow 03 can read and report on them."""
    from .scoring import aggregate_insights, rank_analysed_ads

    exec_id = req.execution_id or new_execution_id()
    ranked = rank_analysed_ads(req.records)
    aggregates = aggregate_insights(ranked)
    error_count = len(req.errors) + sum(1 for r in ranked if r.error_message)
    summary = ExecutionSummary(
        execution_id=exec_id,
        mode=req.mode,
        started_at=utc_now_iso(),
        completed_at=utc_now_iso(),
        status="completed_with_errors" if error_count > 0 else "completed",
        ads_collected=len(ranked),
        ads_analysed=len(ranked),
        error_count=error_count,
        errors=req.errors,
    )
    store.save_run_result(summary, ranked, aggregates)
    return {
        "execution_summary": summary.model_dump(),
        "aggregate_insights": aggregates.model_dump(),
        "ads": [r.model_dump() for r in ranked],
    }


@app.post("/api/import")
def import_endpoint(payload: Any) -> dict[str, Any]:
    """Import manually exported JSON and execute full analysis + reporting pipeline."""
    try:
        summary, records, aggregates = run_full_pipeline(
            settings,
            store,
            mode="import",
            imported_payload=payload,
        )
    except CollectionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {
        "execution_summary": summary.model_dump(),
        "aggregate_insights": aggregates.model_dump(),
        "ads": [r.model_dump() for r in records],
    }


@app.post("/api/analyze-one")
def analyze_one_endpoint(req: AnalyzeOneRequest) -> dict[str, Any]:
    """Analyze & score a single ad (used inside n8n Workflow 02 loop)."""
    env = normalize_raw_ad(req.ad, default_source=req.source_label)
    env.is_synthetic = req.is_synthetic
    env.source_label = req.source_label
    use_gemini = req.use_gemini and settings.has_gemini_credentials
    rec = analyze_single_ad(env, settings, use_gemini=use_gemini)
    return rec.model_dump()


@app.post("/api/report")
def report_endpoint(req: ReportFromRecordsRequest) -> dict[str, Any]:
    """Rank analysed records, compute insights, and generate PDF/JSON/CSV (used by n8n Workflow 03)."""
    from .scoring import rank_analysed_ads

    exec_id = req.execution_id or new_execution_id()
    ranked = rank_analysed_ads(req.records)
    summary = ExecutionSummary(
        execution_id=exec_id,
        mode=req.mode,
        started_at=utc_now_iso(),
        ads_collected=len(ranked),
        ads_analysed=len(ranked),
        error_count=sum(1 for r in ranked if r.error_message),
    )
    use_gemini = req.use_gemini and settings.has_gemini_credentials
    summary, aggregates = run_reporting_stage(
        settings, store, summary, ranked, use_gemini=use_gemini
    )
    return {
        "execution_summary": summary.model_dump(),
        "aggregate_insights": aggregates.model_dump(),
        "ads": [r.model_dump() for r in ranked],
    }


@app.get("/api/latest")
def get_latest() -> dict[str, Any]:
    summary, records, aggregates = store.get_latest_run()
    if not summary:
        return {"execution_summary": None, "aggregate_insights": None, "ads": []}
    return {
        "execution_summary": summary.model_dump(),
        "aggregate_insights": aggregates.model_dump() if aggregates else None,
        "ads": [r.model_dump() for r in records],
    }


@app.get("/api/ads/{ad_id}")
def get_ad_detail(ad_id: str) -> dict[str, Any]:
    _, records, _ = store.get_latest_run()
    for r in records:
        if r.ad.ad_id == ad_id:
            return r.model_dump()
    raise HTTPException(status_code=404, detail=f"Ad '{ad_id}' not found in latest run.")


@app.get("/api/runs")
def list_runs() -> list[dict[str, Any]]:
    return [r.model_dump() for r in store.list_runs()]


@app.get("/api/exports/pdf")
def download_pdf() -> FileResponse:
    path = settings.reports_dir / "latest_report.pdf"
    if not path.exists():
        raise HTTPException(status_code=404, detail="No PDF report generated yet. Run analysis first.")
    return FileResponse(path, media_type="application/pdf", filename="mysivi_ad_intelligence_report.pdf")


@app.get("/api/exports/json")
def download_json() -> FileResponse:
    path = settings.exports_dir / "latest_analysis.json"
    if not path.exists():
        raise HTTPException(status_code=404, detail="No JSON export generated yet. Run analysis first.")
    return FileResponse(path, media_type="application/json", filename="mysivi_ad_intelligence.json")


@app.get("/api/exports/csv")
def download_csv() -> FileResponse:
    path = settings.exports_dir / "latest_ads.csv"
    if not path.exists():
        raise HTTPException(status_code=404, detail="No CSV export generated yet. Run analysis first.")
    return FileResponse(path, media_type="text/csv", filename="mysivi_ad_intelligence.csv")


# Mount built React dashboard if available
dashboard_dist = PROJECT_ROOT / "dashboard" / "dist"
if dashboard_dist.exists():
    app.mount("/", StaticFiles(directory=str(dashboard_dist), html=True), name="dashboard")
