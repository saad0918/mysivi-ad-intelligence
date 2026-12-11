"""SQLite and filesystem persistence for runs, normalized ads, analysed records, and insights."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from .models import AdRecordEnvelope, AggregateInsights, AnalysedAdRecord, ExecutionSummary, utc_now_iso


class IntelligenceStore:
    """Lightweight SQLite + JSON file persistence layer."""

    def __init__(self, db_path: Path, data_dir: Path) -> None:
        self.db_path = db_path
        self.data_dir = data_dir
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    execution_id TEXT PRIMARY KEY,
                    mode TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    completed_at TEXT,
                    status TEXT NOT NULL,
                    ads_collected INTEGER DEFAULT 0,
                    ads_deduplicated INTEGER DEFAULT 0,
                    ads_analysed INTEGER DEFAULT 0,
                    error_count INTEGER DEFAULT 0,
                    summary_json TEXT NOT NULL,
                    aggregates_json TEXT
                );

                CREATE TABLE IF NOT EXISTS analysed_ads (
                    execution_id TEXT NOT NULL,
                    ad_id TEXT NOT NULL,
                    rank INTEGER DEFAULT 0,
                    total_creative_score REAL DEFAULT 0.0,
                    creative_format TEXT,
                    funnel_stage TEXT,
                    language TEXT,
                    cta TEXT,
                    hook_type TEXT,
                    is_synthetic INTEGER DEFAULT 0,
                    record_json TEXT NOT NULL,
                    PRIMARY KEY (execution_id, ad_id)
                );
                """
            )

    def save_raw_and_normalized(
        self,
        execution_id: str,
        raw_items: list[dict[str, Any]],
        normalized_items: list[dict[str, Any]],
        *,
        mode: str = "demo",
        envelopes: list[AdRecordEnvelope] | None = None,
    ) -> tuple[Path, Path]:
        raw_path = self.data_dir / "raw" / f"raw_{execution_id}.json"
        norm_path = self.data_dir / "normalized" / f"normalized_{execution_id}.json"
        raw_path.parent.mkdir(parents=True, exist_ok=True)
        norm_path.parent.mkdir(parents=True, exist_ok=True)
        raw_path.write_text(json.dumps(raw_items, indent=2, ensure_ascii=False), encoding="utf-8")
        norm_path.write_text(json.dumps(normalized_items, indent=2, ensure_ascii=False), encoding="utf-8")

        latest_meta_path = self.data_dir / "normalized" / "latest_collection.json"
        latest_payload = {
            "execution_id": execution_id,
            "mode": mode,
            "collected_at": utc_now_iso(),
            "raw_file_path": str(raw_path),
            "normalized_file_path": str(norm_path),
            "envelopes": [e.model_dump() for e in envelopes] if envelopes is not None else [],
        }
        latest_meta_path.write_text(
            json.dumps(latest_payload, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        return raw_path, norm_path

    def get_latest_collection(self) -> dict[str, Any] | None:
        latest_meta_path = self.data_dir / "normalized" / "latest_collection.json"
        if not latest_meta_path.exists():
            return None
        return json.loads(latest_meta_path.read_text(encoding="utf-8"))

    def save_run_result(
        self,
        summary: ExecutionSummary,
        records: list[AnalysedAdRecord],
        aggregates: AggregateInsights | None,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO runs (
                    execution_id, mode, started_at, completed_at, status,
                    ads_collected, ads_deduplicated, ads_analysed, error_count,
                    summary_json, aggregates_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    summary.execution_id,
                    summary.mode,
                    summary.started_at,
                    summary.completed_at,
                    summary.status,
                    summary.ads_collected,
                    summary.ads_deduplicated,
                    summary.ads_analysed,
                    summary.error_count,
                    summary.model_dump_json(),
                    aggregates.model_dump_json() if aggregates else None,
                ),
            )
            conn.execute("DELETE FROM analysed_ads WHERE execution_id = ?", (summary.execution_id,))
            for r in records:
                conn.execute(
                    """
                    INSERT INTO analysed_ads (
                        execution_id, ad_id, rank, total_creative_score,
                        creative_format, funnel_stage, language, cta, hook_type,
                        is_synthetic, record_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        summary.execution_id,
                        r.ad.ad_id,
                        r.rank,
                        r.total_creative_score,
                        r.analysis.creative_format,
                        r.analysis.funnel_stage,
                        r.analysis.language,
                        r.analysis.cta,
                        r.analysis.hook_type,
                        1 if r.is_synthetic else 0,
                        r.model_dump_json(),
                    ),
                )

    def get_latest_run(self) -> tuple[ExecutionSummary | None, list[AnalysedAdRecord], AggregateInsights | None]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM runs ORDER BY started_at DESC LIMIT 1"
            ).fetchone()
            if not row:
                return None, [], None
            summary = ExecutionSummary.model_validate_json(row["summary_json"])
            aggregates = (
                AggregateInsights.model_validate_json(row["aggregates_json"])
                if row["aggregates_json"]
                else None
            )
            ad_rows = conn.execute(
                "SELECT record_json FROM analysed_ads WHERE execution_id = ? ORDER BY rank ASC",
                (summary.execution_id,),
            ).fetchall()
            records = [AnalysedAdRecord.model_validate_json(ar["record_json"]) for ar in ad_rows]
            return summary, records, aggregates

    def list_runs(self, limit: int = 20) -> list[ExecutionSummary]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT summary_json FROM runs ORDER BY started_at DESC LIMIT ?", (limit,)
            ).fetchall()
            return [ExecutionSummary.model_validate_json(r["summary_json"]) for r in rows]
