"""Repeatable local demo runner executing the full MySivi pipeline with zero paid API calls."""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.config import get_settings
from app.pipeline import run_full_pipeline
from app.storage import IntelligenceStore


def main() -> int:
    settings = get_settings()
    store = IntelligenceStore(settings.sqlite_db_path, settings.data_dir)
    summary, records, aggregates = run_full_pipeline(
        settings, store, mode="demo", use_gemini=False
    )

    print("=== MySivi Ad Intelligence Demo Run Complete ===")
    print(f"Execution ID    : {summary.execution_id}")
    print(f"Mode            : {summary.mode} (Synthetic Demo Data Only)")
    print(f"Ads Collected   : {summary.ads_collected} (Deduplicated: {summary.ads_deduplicated})")
    print(f"Ads Analysed    : {summary.ads_analysed}")
    print(f"Error Count     : {summary.error_count}")
    if aggregates.best_ad:
        print(
            f"Top-Ranked Ad   : {aggregates.best_ad.winner_ad_id} "
            f"({aggregates.best_ad.total_creative_score:.1f}/100, {aggregates.best_ad.creative_format})"
        )
    print(f"PDF Report      : {summary.pdf_report_path}")
    print(f"JSON Export     : {summary.json_export_path}")
    print(f"CSV Export      : {summary.csv_export_path}")
    print(f"SQLite Database : {settings.sqlite_db_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
