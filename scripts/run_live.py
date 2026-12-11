"""CLI runner for Live Apify+Gemini mode or Manual JSON Import mode."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.collector import CollectionError
from app.config import get_settings
from app.pipeline import run_full_pipeline
from app.storage import IntelligenceStore


def main() -> int:
    parser = argparse.ArgumentParser(description="Run MySivi Ad Intelligence in live or import mode.")
    parser.add_argument("--import-file", type=Path, help="Path to manually exported Meta Ad Library JSON file.")
    parser.add_argument("--no-gemini", action="store_true", help="Skip Gemini API calls even if key is set.")
    args = parser.parse_args()

    settings = get_settings()
    store = IntelligenceStore(settings.sqlite_db_path, settings.data_dir)

    try:
        if args.import_file:
            payload = json.loads(args.import_file.read_text(encoding="utf-8"))
            summary, _, aggregates = run_full_pipeline(
                settings,
                store,
                mode="import",
                imported_payload=payload,
                use_gemini=False if args.no_gemini else None,
            )
        else:
            summary, _, aggregates = run_full_pipeline(
                settings,
                store,
                mode="live",
                use_gemini=False if args.no_gemini else None,
            )
    except CollectionError as exc:
        print(f"Collection blocked or missing credentials: {exc}", file=sys.stderr)
        return 1

    print(f"Execution {summary.execution_id} finished with status '{summary.status}'.")
    print(f"PDF: {summary.pdf_report_path}")
    print(f"JSON: {summary.json_export_path}")
    print(f"CSV: {summary.csv_export_path}")
    if aggregates.best_ad:
        print(f"Winner: {aggregates.best_ad.winner_ad_id} ({aggregates.best_ad.total_creative_score}/100)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
