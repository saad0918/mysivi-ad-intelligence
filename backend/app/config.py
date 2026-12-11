"""Application configuration loaded strictly from environment variables."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from pydantic import BaseModel, Field

PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env", override=False)

DEFAULT_TARGET_URL = (
    "https://www.facebook.com/ads/library/"
    "?active_status=active&ad_type=all&country=IN&is_targeted_country=false"
    "&media_type=all&q=%22MySivi%22&search_type=keyword_exact_phrase"
    "&sort_data[direction]=desc&sort_data[mode]=total_impressions"
)


def _resolve_path(raw: str, default_rel: str) -> Path:
    path = Path(raw) if raw else Path(default_rel)
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return path


class Settings(BaseModel):
    """Runtime settings for collection, Gemini analysis, scoring, and storage."""

    data_mode: Literal["demo", "live", "import"] = Field(
        default_factory=lambda: os.getenv("DATA_MODE", "demo").lower()  # type: ignore[arg-type]
    )
    target_ad_library_url: str = Field(
        default_factory=lambda: os.getenv("TARGET_AD_LIBRARY_URL", DEFAULT_TARGET_URL)
    )
    max_ads: int = Field(default_factory=lambda: int(os.getenv("MAX_ADS", "20")))

    # Apify
    apify_api_token: str = Field(default_factory=lambda: os.getenv("APIFY_API_TOKEN", ""))
    apify_actor_id: str = Field(
        default_factory=lambda: os.getenv("APIFY_ACTOR_ID", "apify/facebook-ads-scraper")
    )
    apify_poll_interval_seconds: float = Field(
        default_factory=lambda: float(os.getenv("APIFY_POLL_INTERVAL_SECONDS", "5"))
    )
    apify_max_wait_seconds: float = Field(
        default_factory=lambda: float(os.getenv("APIFY_MAX_WAIT_SECONDS", "180"))
    )

    # Gemini
    gemini_api_key: str = Field(default_factory=lambda: os.getenv("GEMINI_API_KEY", ""))
    gemini_model: str = Field(
        default_factory=lambda: os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
    )
    gemini_max_retries: int = Field(
        default_factory=lambda: int(os.getenv("GEMINI_MAX_RETRIES", "3"))
    )
    gemini_rate_limit_delay_seconds: float = Field(
        default_factory=lambda: float(os.getenv("GEMINI_RATE_LIMIT_DELAY_SECONDS", "2.0"))
    )

    # Media / Video
    enable_video_download: bool = Field(
        default_factory=lambda: os.getenv("ENABLE_VIDEO_DOWNLOAD", "false").lower() == "true"
    )
    max_video_size_mb: int = Field(
        default_factory=lambda: int(os.getenv("MAX_VIDEO_SIZE_MB", "20"))
    )
    video_frame_count: int = Field(
        default_factory=lambda: int(os.getenv("VIDEO_FRAME_COUNT", "4"))
    )

    # Paths & Server
    backend_host: str = Field(default_factory=lambda: os.getenv("BACKEND_HOST", "0.0.0.0"))
    backend_port: int = Field(default_factory=lambda: int(os.getenv("BACKEND_PORT", "8000")))
    data_dir: Path = Field(
        default_factory=lambda: _resolve_path(os.getenv("DATA_DIR", ""), "data")
    )
    reports_dir: Path = Field(
        default_factory=lambda: _resolve_path(os.getenv("REPORTS_DIR", ""), "reports")
    )
    exports_dir: Path = Field(
        default_factory=lambda: _resolve_path(os.getenv("EXPORTS_DIR", ""), "exports")
    )
    sqlite_db_path: Path = Field(
        default_factory=lambda: _resolve_path(
            os.getenv("SQLITE_DB_PATH", ""), "data/intelligence.db"
        )
    )

    @property
    def has_apify_credentials(self) -> bool:
        return bool(self.apify_api_token.strip())

    @property
    def has_gemini_credentials(self) -> bool:
        return bool(self.gemini_api_key.strip())

    def ensure_directories(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        (self.data_dir / "raw").mkdir(parents=True, exist_ok=True)
        (self.data_dir / "normalized").mkdir(parents=True, exist_ok=True)
        self.reports_dir.mkdir(parents=True, exist_ok=True)
        self.exports_dir.mkdir(parents=True, exist_ok=True)
        self.sqlite_db_path.parent.mkdir(parents=True, exist_ok=True)


def get_settings() -> Settings:
    settings = Settings()
    settings.ensure_directories()
    return settings
