"""Comprehensive test suite for MySivi Ad Intelligence pipeline."""

from __future__ import annotations

import asyncio
import csv
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pymupdf
import pytest
from fastapi import HTTPException
from fastapi.responses import FileResponse

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

import app.main as app_main
from app.collector import (
    ApifyAdCollector,
    CollectionError,
    deduplicate_ads,
    import_manual_ads,
    normalize_raw_ad,
)
from app.config import Settings
from app.gemini_analyzer import GeminiAnalysisError, analyze_ad_with_gemini, analyze_single_ad
from app.main import (
    AnalyzeOneRequest,
    RunPipelineRequest,
    app,
    download_csv,
    download_json,
    download_pdf,
    get_ad_detail,
    get_latest,
    health,
    import_endpoint,
    list_runs,
    run_pipeline_endpoint,
    status,
)
from app.media_processor import ProcessedMedia
from app.models import NormalizedAd
from app.pipeline import run_full_pipeline
from app.scoring import (
    aggregate_insights,
    calculate_total_score,
    compute_delivery_signal,
    rank_analysed_ads,
    validate_and_clamp_rubric,
)
from app.storage import IntelligenceStore


def _temp_settings(tmp_path: Path, **overrides) -> Settings:
    data_dir = tmp_path / "data"
    (data_dir / "raw").mkdir(parents=True, exist_ok=True)
    (data_dir / "normalized").mkdir(parents=True, exist_ok=True)
    # Copy demo_ads.json into temp data_dir
    demo_src = PROJECT_ROOT / "data" / "demo_ads.json"
    (data_dir / "demo_ads.json").write_text(demo_src.read_text(encoding="utf-8"), encoding="utf-8")

    s = Settings(
        data_mode="demo",
        data_dir=data_dir,
        reports_dir=tmp_path / "reports",
        exports_dir=tmp_path / "exports",
        sqlite_db_path=tmp_path / "data" / "test.db",
        gemini_rate_limit_delay_seconds=0.0,
        **overrides,
    )
    s.ensure_directories()
    return s


# ---------------------------------------------------------------------------
# 1. Normalization, Deduplication & Missing Fields
# ---------------------------------------------------------------------------

def test_normalization_and_missing_fields():
    raw_apify = {
        "ad_archive_id": "99887766",
        "page_name": "MySivi Official",
        "page_id": "12345",
        "snapshot": {
            "body": {"text": "Speak English confidently in 15 mins!"},
            "title": "Practice with AI",
            "cta_text": "Download",
            "display_format": "video",
            "videos": [{"video_hd_url": "https://cdn.example.com/ad.mp4"}],
        },
        "publisher_platform": ["FACEBOOK", "INSTAGRAM"],
        "start_date": "2026-11-01",
    }
    env = normalize_raw_ad(raw_apify, collected_at="2026-12-01T00:00:00Z")
    ad = env.ad

    assert ad.ad_id == "99887766"
    assert ad.page_name == "MySivi Official"
    assert ad.primary_text == "Speak English confidently in 15 mins!"
    assert ad.headline == "Practice with AI"
    assert ad.cta == "Download"
    assert ad.format == "video"
    assert ad.media_type == "video"
    assert ad.platforms == ["facebook", "instagram"]
    assert ad.impressions_range is None
    assert ad.spend_range is None
    assert env.missing_fields == []

    # Missing fields test
    incomplete = normalize_raw_ad({"id": "INC_1", "primary_text": "Only text"})
    assert "headline" in incomplete.missing_fields
    assert "cta" in incomplete.missing_fields
    assert "creative_url" in incomplete.missing_fields


def test_deduplication():
    a1 = normalize_raw_ad({"ad_id": "A1", "page_name": "MySivi", "primary_text": "Hello world"})
    a2 = normalize_raw_ad({"ad_id": "A1", "page_name": "MySivi", "primary_text": "Hello world"})
    a3 = normalize_raw_ad({"ad_id": "A2", "page_name": "MySivi", "primary_text": "Hello world"})
    a4 = normalize_raw_ad({"ad_id": "A3", "page_name": "MySivi", "primary_text": "Different copy"})

    unique, dups = deduplicate_ads([a1, a2, a3, a4])
    assert len(unique) == 2
    assert dups == 2


# ---------------------------------------------------------------------------
# 2. Scoring, Delivery Signal Separation & Ranking
# ---------------------------------------------------------------------------

def test_score_clamping_and_total():
    raw_rubric = {
        "hook_clarity": {"score": 25, "rationale": "Over max", "evidence": ["q1"]},  # clamps to 20
        "value_proposition": {"score": 12, "rationale": "Clear", "evidence": ["q2"]},
        "audience_relevance": {"score": -3, "rationale": "Negative clamps", "evidence": []},  # clamps to 0
        "persuasive_structure": {"score": 10, "rationale": "Good"},
        "cta_clarity": {"score": 8, "rationale": "Direct"},
        "trust_and_proof": {"score": 6, "rationale": "Demo"},
        "creative_originality": {"score": 7, "rationale": "Fresh"},
        "message_simplicity": {"score": 5, "rationale": "Concise"},
    }
    rubric = validate_and_clamp_rubric(raw_rubric)
    assert rubric.hook_clarity.score == 20.0
    assert rubric.audience_relevance.score == 0.0
    assert calculate_total_score(rubric) == 68.0


def test_delivery_signal_separation():
    ad = NormalizedAd(ad_id="D1", start_date="2026-10-01", impressions_range=None, spend_range=None)
    signal = compute_delivery_signal(ad)
    assert signal.has_impression_data is False
    assert signal.has_spend_data is False
    assert signal.active_days is not None and signal.active_days > 0
    assert "do NOT measure conversion rate" in signal.note


def test_ranking_adapts_fewer_than_three(tmp_path: Path):
    settings = _temp_settings(tmp_path)
    _, envelopes, _ = import_manual_ads(
        [
            {
                "ad_id": "SHORT_1",
                "page_name": "MySivi",
                "primary_text": "Hesitating in interviews? Practice 15 mins daily with MySivi AI tutor. Free 7-day trial.",
                "headline": "Speak Confidently",
                "cta": "Download",
                "format": "video",
            },
            {
                "ad_id": "SHORT_2",
                "page_name": "MySivi",
                "primary_text": "Practice English.",
                "format": "image",
            },
        ]
    )
    records = [analyze_single_ad(env, settings, use_gemini=False) for env in envelopes]
    ranked = rank_analysed_ads(records)
    assert ranked[0].ad.ad_id == "SHORT_1"
    assert ranked[0].rank == 1
    assert ranked[1].rank == 2

    agg = aggregate_insights(ranked)
    assert len(agg.top_ads) == 2
    assert len(agg.bottom_ads) == 2
    assert agg.best_ad is not None and agg.best_ad.winner_ad_id == "SHORT_1"


# ---------------------------------------------------------------------------
# 3. Gemini Malformed JSON, Retry Logic & API Failure Handling
# ---------------------------------------------------------------------------

def test_gemini_malformed_json_then_retry_succeeds(tmp_path: Path):
    settings = _temp_settings(tmp_path, gemini_api_key="test-key", gemini_max_retries=3)
    env = normalize_raw_ad(
        {
            "ad_id": "GEM_1",
            "page_name": "MySivi",
            "primary_text": "Speak English confidently in interviews.",
            "headline": "MySivi AI",
            "cta": "Download",
            "format": "image",
        }
    )
    media = ProcessedMedia(media_class="image")

    valid_payload = {
        "analysis": {
            "ad_id": "GEM_1",
            "hook": "Speak English confidently in interviews.",
            "body": "Practice daily with MySivi AI.",
            "cta": "Download",
            "hook_type": "Benefit Hook",
            "marketing_angle": "Interview Confidence",
            "target_audience": "Job seekers",
            "pain_point": "Interview hesitation",
            "value_proposition": "AI speaking practice",
            "emotional_trigger": "Confidence",
            "funnel_stage": "Conversion",
            "proof_type": "None",
            "offer": "Not identifiable",
            "language": "English",
            "creative_format": "Static Image",
            "creative_strengths": ["Clear hook"],
            "creative_weaknesses": ["No social proof"],
            "potential_improvements": ["Add user testimonial"],
            "video_insights": {},
            "confidence": 0.85,
            "evidence": ["Hook quote"],
        },
        "rubric": {
            "hook_clarity": {"score": 16, "rationale": "Strong", "evidence": ["Hook quote"]},
            "value_proposition": {"score": 12, "rationale": "Clear", "evidence": ["Headline"]},
            "audience_relevance": {"score": 12, "rationale": "Relevant", "evidence": ["Job seekers"]},
            "persuasive_structure": {"score": 11, "rationale": "Structured", "evidence": []},
            "cta_clarity": {"score": 8, "rationale": "Direct", "evidence": ["Download"]},
            "trust_and_proof": {"score": 3, "rationale": "No proof", "evidence": []},
            "creative_originality": {"score": 6, "rationale": "Standard", "evidence": []},
            "message_simplicity": {"score": 4, "rationale": "Concise", "evidence": []},
        },
    }

    calls = {"count": 0}

    class FakeModels:
        def generate_content(self, **kwargs):
            calls["count"] += 1
            if calls["count"] == 1:
                return SimpleNamespace(text="{not valid json!!")
            return SimpleNamespace(text=json.dumps(valid_payload))

    fake_client = SimpleNamespace(models=FakeModels())
    analysis, rubric = analyze_ad_with_gemini(env, media, settings, genai_client=fake_client)
    assert calls["count"] == 2
    assert analysis.ad_id == "GEM_1"
    assert calculate_total_score(rubric) == 72.0


def test_gemini_persistent_failure_falls_back_gracefully(tmp_path: Path):
    settings = _temp_settings(tmp_path, gemini_api_key="test-key", gemini_max_retries=2)
    env = normalize_raw_ad({"ad_id": "FAIL_1", "primary_text": "Test ad copy", "format": "image"})

    class FailingModels:
        def generate_content(self, **kwargs):
            raise RuntimeError("429 Resource Exhausted")

    fake_client = SimpleNamespace(models=FailingModels())
    with pytest.raises(GeminiAnalysisError):
        analyze_ad_with_gemini(env, ProcessedMedia(media_class="image"), settings, genai_client=fake_client)

    # Full single-ad wrapper degrades gracefully with error_message recorded
    rec = analyze_single_ad(env, settings, use_gemini=True, genai_client=fake_client)
    assert rec.analysis_status == "partial"
    assert rec.analysis_source == "fallback_partial"
    assert rec.error_message is not None


def test_apify_api_failure_reports_cleanly(tmp_path: Path):
    settings = _temp_settings(tmp_path, apify_api_token="bad-token")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "Invalid token"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    collector = ApifyAdCollector(settings, http_client=client)
    with pytest.raises(CollectionError, match="authentication/permission failed"):
        collector.collect()


# ---------------------------------------------------------------------------
# 4. Full Demo Mode, PDF Generation, JSON & CSV Exports
# ---------------------------------------------------------------------------

def test_demo_mode_pdf_json_csv_exports(tmp_path: Path):
    settings = _temp_settings(tmp_path)
    store = IntelligenceStore(settings.sqlite_db_path, settings.data_dir)
    summary, records, aggregates = run_full_pipeline(settings, store, mode="demo", use_gemini=False)

    assert summary.mode == "demo"
    assert summary.ads_collected == 7
    assert summary.ads_analysed == 7
    assert all(r.is_synthetic for r in records)

    # Verify PDF exists and is multi-page readable PDF with standalone cover page
    pdf_path = Path(summary.pdf_report_path)
    assert pdf_path.exists()
    doc = pymupdf.open(pdf_path)
    assert len(doc) >= 4
    page1_text = doc[0].get_text()
    page2_text = doc[1].get_text()
    assert "COMPETITIVE AD INTELLIGENCE REPORT" in page1_text
    assert "2. Executive Summary" not in page1_text
    assert page2_text.lstrip().startswith("2. Executive Summary")
    full_text = "\n".join(page.get_text() for page in doc)
    assert "DEMO MODE NOTICE" in full_text
    assert "Best Advertisement Deep Dive" in full_text
    assert "DEMO_MYSIVI_001" in full_text
    assert "Weaknesses: None noted" not in full_text

    # Verify JSON export
    json_path = Path(summary.json_export_path)
    assert json_path.exists()
    exported_json = json.loads(json_path.read_text(encoding="utf-8"))
    assert len(exported_json["ads"]) == 7
    assert exported_json["aggregate_insights"]["best_ad"]["winner_ad_id"] == records[0].ad.ad_id

    # Verify CSV export
    csv_path = Path(summary.csv_export_path)
    assert csv_path.exists()
    with csv_path.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 7
    assert rows[0]["rank"] == "1"


# ---------------------------------------------------------------------------
# 5. FastAPI Endpoints & n8n Workflow JSON Integrity
# ---------------------------------------------------------------------------

def test_fastapi_endpoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Test FastAPI route registration, OpenAPI schema, handlers, exports, and error handling
    without spinning up Windows asyncio socketpair() loops incompatible with restricted sandboxes."""
    isolated_settings = _temp_settings(tmp_path)
    isolated_store = IntelligenceStore(isolated_settings.sqlite_db_path, isolated_settings.data_dir)
    monkeypatch.setattr(app_main, "settings", isolated_settings)
    monkeypatch.setattr(app_main, "store", isolated_store)

    # 1. Verify OpenAPI & registered routes
    schema = app.openapi()
    registered_paths = set(schema["paths"].keys())
    for expected in (
        "/api/health",
        "/api/status",
        "/api/run-pipeline",
        "/api/collect",
        "/api/collect/store",
        "/api/import",
        "/api/analyze-one",
        "/api/report",
        "/api/latest",
        "/api/ads/{ad_id}",
        "/api/runs",
        "/api/exports/pdf",
        "/api/exports/json",
        "/api/exports/csv",
    ):
        assert expected in registered_paths

    # 2. Health & status (ensure no secret leakage)
    assert health() == {"status": "ok", "service": "mysivi-ad-intelligence"}
    st = status()
    assert st["credentials"]["apify_configured"] is False
    assert st["credentials"]["gemini_configured"] is False

    # 3. Missing credentials in live mode returns clean HTTP 400
    with pytest.raises(HTTPException) as exc_live:
        run_pipeline_endpoint(RunPipelineRequest(mode="live"))
    assert exc_live.value.status_code == 400

    # 4. Run demo pipeline through endpoint handler
    data = run_pipeline_endpoint(RunPipelineRequest(mode="demo"))
    assert data["execution_summary"]["ads_analysed"] == 7
    assert data["aggregate_insights"]["best_ad"]["winner_ad_id"] == data["ads"][0]["ad"]["ad_id"]

    # 5. Latest, runs, single ad detail & 404
    latest_data = get_latest()
    assert len(latest_data["ads"]) == 7
    assert len(list_runs()) == 1
    ad_detail = get_ad_detail("DEMO_MYSIVI_001")
    assert ad_detail["ad"]["ad_id"] == "DEMO_MYSIVI_001"
    with pytest.raises(HTTPException) as exc_404:
        get_ad_detail("NON_EXISTENT_AD")
    assert exc_404.value.status_code == 404

    # 6. Single-ad n8n analysis endpoint & manual import endpoint
    single = app_main.analyze_one_endpoint(
        AnalyzeOneRequest(
            ad={"ad_id": "N8N_1", "primary_text": "Practice English daily with MySivi.", "cta": "Try Free"},
            is_synthetic=True,
            source_label="demo_synthetic",
            use_gemini=False,
        )
    )
    assert single["ad"]["ad_id"] == "N8N_1"

    imported = import_endpoint(
        [{"ad_id": "IMP_1", "page_name": "MySivi", "primary_text": "Speak English confidently!", "cta": "Download"}]
    )
    assert imported["execution_summary"]["mode"] == "import"
    assert imported["execution_summary"]["ads_analysed"] == 1

    # 7. Export FileResponse checks
    pdf_resp = download_pdf()
    json_resp = download_json()
    csv_resp = download_csv()
    assert isinstance(pdf_resp, FileResponse) and Path(pdf_resp.path).exists()
    assert isinstance(json_resp, FileResponse) and Path(json_resp.path).exists()
    assert isinstance(csv_resp, FileResponse) and Path(csv_resp.path).exists()


def test_object_valued_impressions_and_spend_regression(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Ensure object-valued impressions_range and spend_range work across backend, exports, and App.jsx."""
    isolated_settings = _temp_settings(tmp_path)
    isolated_store = IntelligenceStore(isolated_settings.sqlite_db_path, isolated_settings.data_dir)
    monkeypatch.setattr(app_main, "settings", isolated_settings)
    monkeypatch.setattr(app_main, "store", isolated_store)

    imp_obj = {"lower_bound": "1000", "upper_bound": "5000"}
    spend_obj = {"lower_bound": "500", "upper_bound": "1500", "currency": "INR"}

    res = import_endpoint(
        [
            {
                "ad_id": "OBJ_RANGE_1",
                "page_name": "MySivi",
                "primary_text": "Practice English daily with MySivi AI tutor.",
                "headline": "Speak Fluently",
                "cta": "Download",
                "impressions_range": imp_obj,
                "spend_range": spend_obj,
                "format": "image",
            }
        ]
    )
    ad_rec = res["ads"][0]
    assert ad_rec["ad"]["impressions_range"] == imp_obj
    assert ad_rec["ad"]["spend_range"] == spend_obj
    assert ad_rec["delivery_signal"]["has_impression_data"] is True
    assert ad_rec["delivery_signal"]["has_spend_data"] is True

    # Verify PDF, JSON, CSV exports succeed with dict ranges
    pdf_resp = download_pdf()
    assert Path(pdf_resp.path).exists()
    csv_text = Path(download_csv().path).read_text(encoding="utf-8")
    assert "OBJ_RANGE_1" in csv_text

    # Verify App.jsx uses safe formatRangeValue helper instead of raw object JSX interpolation
    app_jsx = (PROJECT_ROOT / "dashboard" / "src" / "App.jsx").read_text(encoding="utf-8")
    assert "function formatRangeValue" in app_jsx
    assert "formatRangeValue(selectedAd.ad.impressions_range)" in app_jsx
    assert "formatRangeValue(selectedAd.ad.spend_range)" in app_jsx


def test_staged_demo_handoff_and_live_mode_refuses_synthetic_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Test Workflow 01 -> 02 -> 03 staged API handoff and guarantee live mode never falls back to demo ads."""
    isolated_settings = _temp_settings(tmp_path)
    isolated_store = IntelligenceStore(isolated_settings.sqlite_db_path, isolated_settings.data_dir)
    monkeypatch.setattr(app_main, "settings", isolated_settings)
    monkeypatch.setattr(app_main, "store", isolated_store)

    # Empty store in live mode must fail rather than returning synthetic data
    with pytest.raises(HTTPException) as exc_empty:
        app_main.get_latest_collected_endpoint(mode="live")
    assert exc_empty.value.status_code == 400

    # Stage 1 (Workflow 01): Collect demo data
    collected = app_main.collect_endpoint(app_main.CollectRequest(mode="demo"))
    assert collected["execution_summary"]["ads_collected"] == 7

    # Live mode must STILL refuse synthetic demo collection!
    with pytest.raises(HTTPException) as exc_live_refusal:
        app_main.get_latest_collected_endpoint(mode="live")
    assert exc_live_refusal.value.status_code == 400
    assert "refusing to substitute synthetic demo data" in exc_live_refusal.value.detail.lower()

    # Stage 2 (Workflow 02): Read demo collection, analyse 1-by-1, and persist for Workflow 03
    latest_coll = app_main.get_latest_collected_endpoint(mode="demo")
    assert len(latest_coll["envelopes"]) == 7

    analysed_records = [
        app_main.analyze_one_endpoint(
            AnalyzeOneRequest(
                ad=env["ad"],
                is_synthetic=env["is_synthetic"],
                source_label=env["source_label"],
                use_gemini=False,
            )
        )
        for env in latest_coll["envelopes"]
    ]
    stored = app_main.store_analysis_endpoint(
        app_main.StoreAnalysisRequest(
            execution_id="exec_staged_demo",
            mode="demo",
            records=analysed_records,
        )
    )
    assert stored["execution_summary"]["ads_analysed"] == 7

    # Stage 3 (Workflow 03): Read persisted records from /api/latest and generate PDF/JSON/CSV
    latest_analysed = get_latest()
    assert len(latest_analysed["ads"]) == 7
    reported = app_main.report_endpoint(
        app_main.ReportFromRecordsRequest(
            execution_id="exec_staged_report",
            mode="demo",
            records=latest_analysed["ads"],
            use_gemini=False,
        )
    )
    assert reported["execution_summary"]["status"] == "completed"
    assert Path(reported["execution_summary"]["pdf_report_path"]).exists()
    assert Path(reported["execution_summary"]["json_export_path"]).exists()
    assert Path(reported["execution_summary"]["csv_export_path"]).exists()


def test_n8n_workflows_valid_json_and_connections():
    wf_dir = PROJECT_ROOT / "n8n" / "workflows"
    expected_files = [
        "01_data_collection.json",
        "02_creative_analysis.json",
        "03_reporting.json",
    ]
    workflows = {}
    for fname in expected_files:
        content = (wf_dir / fname).read_text(encoding="utf-8")
        assert "AIza" not in content  # No hardcoded Gemini keys
        assert "apify_api_" not in content  # No hardcoded Apify keys
        wf = json.loads(content)
        workflows[fname] = wf

        node_names = {node["name"] for node in wf["nodes"]}
        assert len(node_names) == len(wf["nodes"])

        for node in wf["nodes"]:
            # Security check: nodes must not depend on unrestricted $env access
            node_params_str = json.dumps(node.get("parameters", {}))
            assert "$env." not in node_params_str and "$env[" not in node_params_str

            # Every node with continueErrorOutput must wire both main[0] and main[1]
            if node.get("onError") == "continueErrorOutput":
                branches = wf["connections"].get(node["name"], {}).get("main", [])
                assert len(branches) >= 2 and len(branches[1]) >= 1, (
                    f"{fname}: '{node['name']}' missing connected error output branch"
                )

        for src_name, targets in wf["connections"].items():
            assert src_name in node_names
            for branch in targets.get("main", []):
                for edge in branch:
                    assert edge["node"] in node_names

    # Workflow 01 specific checks: max_polls + timeout + poll counter
    wf1_cfg = next(n for n in workflows["01_data_collection.json"]["nodes"] if n["name"] == "Configuration")
    cfg_names = {a["name"] for a in wf1_cfg["parameters"]["assignments"]["assignments"]}
    assert {"max_polls", "poll_interval_seconds", "http_timeout_ms"}.issubset(cfg_names)

    # Workflow 02 specific checks: reads /api/collected/latest?mode= and persists via /api/analysis/store
    wf2_read = next(n for n in workflows["02_creative_analysis.json"]["nodes"] if n["name"] == "Read Stored Ads")
    assert "/api/collected/latest?mode=" in wf2_read["parameters"]["url"]
    assert "=== 'live' ? 'demo'" not in json.dumps(workflows["02_creative_analysis.json"])
    wf2_persist = next(
        n for n in workflows["02_creative_analysis.json"]["nodes"] if n["name"] == "Persist Analysed Results"
    )
    assert "/api/analysis/store" in wf2_persist["parameters"]["url"]

    # Workflow 03 specific checks: Reporting Error Handler wired
    wf3_names = {n["name"] for n in workflows["03_reporting.json"]["nodes"]}
    assert "Reporting Error Handler" in wf3_names
