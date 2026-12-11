"""Data collection, Apify Meta Ad Library integration, normalization, deduplication, and JSON import."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

import httpx

from .config import Settings
from .models import AdRecordEnvelope, NormalizedAd, utc_now_iso


class CollectionError(RuntimeError):
    """Raised when live collection or import fails cleanly with actionable guidance."""


def _normalize_actor_id(actor_id: str) -> str:
    """Convert user-friendly `owner/name` actor slug to Apify REST API `owner~name` format."""
    cleaned = actor_id.strip()
    if "/" in cleaned and "~" not in cleaned:
        return cleaned.replace("/", "~", 1)
    return cleaned


def _extract_nested(data: dict[str, Any], *paths: tuple[str, ...]) -> Any:
    """Try multiple nested key paths and return the first non-empty value."""
    for path in paths:
        cur: Any = data
        found = True
        for key in path:
            if isinstance(cur, dict) and key in cur:
                cur = cur[key]
            else:
                found = False
                break
        if found and cur not in (None, "", [], {}):
            return cur
    return None


def _coerce_str(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, dict):
        if "text" in value:
            return str(value["text"] or "").strip()
        return json.dumps(value, ensure_ascii=False)
    return str(value).strip()


def _coerce_platforms(raw_platforms: Any) -> list[str]:
    if not raw_platforms:
        return []
    if isinstance(raw_platforms, list):
        return [str(p).strip().lower() for p in raw_platforms if str(p).strip()]
    if isinstance(raw_platforms, str):
        return [p.strip().lower() for p in raw_platforms.split(",") if p.strip()]
    return []


def _infer_media_and_format(raw: dict[str, Any]) -> tuple[str, str, str | None, str | None]:
    """Extract media_type, format, video_url, image_url strictly from observed fields."""
    snapshot = raw.get("snapshot") if isinstance(raw.get("snapshot"), dict) else {}

    video_url = _extract_nested(
        raw,
        ("video_url",),
        ("snapshot", "videos",),
    )
    if isinstance(video_url, list) and video_url:
        first_vid = video_url[0]
        video_url = (
            first_vid.get("video_hd_url")
            or first_vid.get("video_sd_url")
            or first_vid.get("url")
            if isinstance(first_vid, dict)
            else str(first_vid)
        )
    elif isinstance(video_url, list):
        video_url = None

    image_url = _extract_nested(raw, ("image_url",), ("snapshot", "images"))
    if isinstance(image_url, list) and image_url:
        first_img = image_url[0]
        image_url = (
            first_img.get("original_image_url")
            or first_img.get("resized_image_url")
            or first_img.get("url")
            if isinstance(first_img, dict)
            else str(first_img)
        )
    elif isinstance(image_url, list):
        image_url = None

    cards = snapshot.get("cards") if isinstance(snapshot.get("cards"), list) else raw.get("cards")
    raw_format = _coerce_str(raw.get("format") or snapshot.get("display_format")).lower()
    raw_media_type = _coerce_str(raw.get("media_type")).lower()

    if raw_format == "carousel" or (isinstance(cards, list) and len(cards) > 1):
        fmt = "carousel"
        mtype = raw_media_type or "carousel"
    elif video_url or raw_format in ("video", "dco") or raw_media_type == "video":
        fmt = raw_format or "video"
        mtype = "video"
    elif image_url or raw_format in ("image", "static", "photo") or raw_media_type == "image":
        fmt = raw_format or "image"
        mtype = "image"
    else:
        fmt = raw_format or "unknown"
        mtype = raw_media_type or "unknown"

    return fmt, mtype, (str(video_url) if video_url else None), (str(image_url) if image_url else None)


def validate_missing_fields(ad: NormalizedAd) -> list[str]:
    """Return list of important normalized fields that are missing or empty."""
    checks = {
        "ad_id": bool(ad.ad_id.strip()),
        "page_name": bool(ad.page_name.strip()),
        "primary_text": bool(ad.primary_text.strip()),
        "headline": bool(ad.headline.strip()),
        "cta": bool(ad.cta.strip()),
        "creative_url": bool(ad.creative_url.strip()),
        "start_date": bool(ad.start_date.strip()),
        "media_type": ad.media_type not in ("", "unknown"),
    }
    return [field for field, present in checks.items() if not present]


def normalize_raw_ad(
    raw: dict[str, Any],
    *,
    collected_at: str | None = None,
    default_source: str = "apify_live",
) -> AdRecordEnvelope:
    """Normalize a raw scraper or demo JSON object into the exact NormalizedAd schema."""
    timestamp = collected_at or _coerce_str(raw.get("collected_at")) or utc_now_iso()
    snapshot = raw.get("snapshot") if isinstance(raw.get("snapshot"), dict) else {}

    raw_id = _coerce_str(
        raw.get("ad_id")
        or raw.get("ad_archive_id")
        or raw.get("adArchiveID")
        or raw.get("adArchiveId")
        or raw.get("id")
    )

    page_name = _coerce_str(raw.get("page_name") or raw.get("pageName") or snapshot.get("page_name"))
    page_id = _coerce_str(raw.get("page_id") or raw.get("pageID") or snapshot.get("page_id"))

    primary_text = _coerce_str(
        raw.get("primary_text")
        or raw.get("body")
        or _extract_nested(raw, ("snapshot", "body", "text"), ("snapshot", "body"))
    )
    headline = _coerce_str(
        raw.get("headline")
        or raw.get("title")
        or _extract_nested(raw, ("snapshot", "title"), ("snapshot", "link_title"))
    )
    description = _coerce_str(
        raw.get("description")
        or _extract_nested(raw, ("snapshot", "link_description"), ("snapshot", "caption"))
    )
    cta = _coerce_str(
        raw.get("cta")
        or raw.get("cta_text")
        or _extract_nested(raw, ("snapshot", "cta_text"), ("snapshot", "cta_type"))
    )

    # Handle carousel cards fallback if top-level text/headline are empty
    cards = snapshot.get("cards") if isinstance(snapshot.get("cards"), list) else raw.get("cards")
    if isinstance(cards, list) and cards and isinstance(cards[0], dict):
        if not headline:
            headline = _coerce_str(cards[0].get("title"))
        if not description:
            description = _coerce_str(cards[0].get("body"))
        if not cta:
            cta = _coerce_str(cards[0].get("cta_text"))

    ad_library_url = _coerce_str(
        raw.get("ad_library_url") or raw.get("adLibraryUrl") or raw.get("url")
    )
    if not ad_library_url and raw_id:
        ad_library_url = f"https://www.facebook.com/ads/library/?id={raw_id}"

    fmt, media_type, video_url, image_url = _infer_media_and_format(raw)
    creative_url = _coerce_str(
        raw.get("creative_url") or raw.get("link_url") or snapshot.get("link_url") or video_url or image_url
    )

    if not raw_id:
        fingerprint = f"{page_name}|{primary_text}|{headline}|{creative_url}".encode("utf-8")
        raw_id = f"HASH_{hashlib.sha256(fingerprint).hexdigest()[:12]}"

    start_date = _coerce_str(
        raw.get("start_date") or raw.get("startDate") or raw.get("startDateString")
    )
    end_date_raw = raw.get("end_date") or raw.get("endDate")
    end_date = _coerce_str(end_date_raw) or None

    is_active_raw = raw.get("is_active") if "is_active" in raw else raw.get("isActive")
    is_active = bool(is_active_raw) if is_active_raw is not None else True

    platforms = _coerce_platforms(
        raw.get("platforms") or raw.get("publisher_platform") or raw.get("publisherPlatform")
    )

    # Never invent impressions or spend; keep null if missing
    impressions_range = raw.get("impressions_range") or raw.get("impressionsWithIndex") or raw.get("impressions")
    if impressions_range in ("", {}, []):
        impressions_range = None

    spend_range = raw.get("spend_range") or raw.get("spend")
    if spend_range in ("", {}, []):
        spend_range = None

    ad = NormalizedAd(
        ad_id=raw_id,
        page_name=page_name,
        page_id=page_id,
        ad_library_url=ad_library_url,
        creative_url=creative_url,
        format=fmt,
        primary_text=primary_text,
        headline=headline,
        description=description,
        cta=cta,
        start_date=start_date,
        end_date=end_date,
        is_active=is_active,
        platforms=platforms,
        impressions_range=impressions_range,
        spend_range=spend_range,
        media_type=media_type,
        video_url=video_url,
        image_url=image_url,
        collected_at=timestamp,
    )

    is_synthetic = bool(raw.get("is_synthetic", False))
    source_label = "demo_synthetic" if is_synthetic else default_source

    # Demo storyboard / OCR metadata if present in synthetic fixture
    ocr_text = _coerce_str(raw.get("demo_ocr_text")) or None
    storyboard = raw.get("demo_video_storyboard")
    transcript_text = None
    media_status = "metadata_only"
    if isinstance(storyboard, dict) and storyboard:
        transcript_text = json.dumps(storyboard, ensure_ascii=False)
        media_status = "demo_storyboard_fixture"
    elif ocr_text:
        media_status = "demo_ocr_fixture"

    return AdRecordEnvelope(
        ad=ad,
        is_synthetic=is_synthetic,
        source_label=source_label,  # type: ignore[arg-type]
        missing_fields=validate_missing_fields(ad),
        ocr_text=ocr_text,
        transcript_text=transcript_text,
        media_status=media_status,
    )


def deduplicate_ads(envelopes: list[AdRecordEnvelope]) -> tuple[list[AdRecordEnvelope], int]:
    """Deduplicate ads by ad_id and normalized text fingerprint. Returns (unique, dup_count)."""
    seen_ids: set[str] = set()
    seen_fingerprints: set[str] = set()
    unique: list[AdRecordEnvelope] = []
    duplicates = 0

    for env in envelopes:
        ad = env.ad
        fp_src = f"{ad.page_name.lower()}|{ad.primary_text.strip().lower()}|{ad.headline.strip().lower()}"
        fp = hashlib.sha256(fp_src.encode("utf-8")).hexdigest()

        if ad.ad_id in seen_ids or (ad.primary_text.strip() and fp in seen_fingerprints):
            duplicates += 1
            continue

        seen_ids.add(ad.ad_id)
        if ad.primary_text.strip():
            seen_fingerprints.add(fp)
        unique.append(env)

    return unique, duplicates


def load_demo_ads(demo_file: Path, max_ads: int = 20) -> tuple[list[dict[str, Any]], list[AdRecordEnvelope], int]:
    """Load synthetic demo ads from disk, normalize, and deduplicate."""
    if not demo_file.exists():
        raise CollectionError(f"Demo dataset not found at {demo_file}")
    payload = json.loads(demo_file.read_text(encoding="utf-8"))
    raw_items = payload.get("ads", []) if isinstance(payload, dict) else payload
    if not isinstance(raw_items, list):
        raise CollectionError("Demo dataset must contain a list of ads under 'ads'.")

    collected_at = utc_now_iso()
    raw_subset = raw_items[:max_ads]
    envelopes = [
        normalize_raw_ad(item, collected_at=collected_at, default_source="demo_synthetic")
        for item in raw_subset
        if isinstance(item, dict)
    ]
    for env in envelopes:
        env.is_synthetic = True
        env.source_label = "demo_synthetic"

    unique, dup_count = deduplicate_ads(envelopes)
    return raw_subset, unique, dup_count


def import_manual_ads(
    raw_payload: Any,
    max_ads: int = 30,
) -> tuple[list[dict[str, Any]], list[AdRecordEnvelope], int]:
    """Import manually exported Meta Ad Library / Apify JSON data."""
    if isinstance(raw_payload, dict):
        raw_items = raw_payload.get("ads") or raw_payload.get("items") or raw_payload.get("data")
    elif isinstance(raw_payload, list):
        raw_items = raw_payload
    else:
        raw_items = None

    if not isinstance(raw_items, list) or not raw_items:
        raise CollectionError(
            "Imported JSON must be a non-empty array of ads or an object containing an 'ads'/'items' list."
        )

    collected_at = utc_now_iso()
    raw_subset = [item for item in raw_items[:max_ads] if isinstance(item, dict)]
    envelopes = [
        normalize_raw_ad(item, collected_at=collected_at, default_source="manual_import")
        for item in raw_subset
    ]
    unique, dup_count = deduplicate_ads(envelopes)
    return raw_subset, unique, dup_count


class ApifyAdCollector:
    """Official Apify REST API v2 client for Meta Ad Library scraping."""

    BASE_URL = "https://api.apify.com/v2"

    def __init__(self, settings: Settings, http_client: httpx.Client | None = None) -> None:
        self.settings = settings
        self.client = http_client or httpx.Client(timeout=30.0)

    def collect(self) -> tuple[list[dict[str, Any]], list[AdRecordEnvelope], int, dict[str, Any]]:
        if not self.settings.has_apify_credentials:
            raise CollectionError(
                "APIFY_API_TOKEN is not configured. Provide APIFY_API_TOKEN in .env for Live Mode, "
                "use Manual JSON Import, or run in Demo Mode."
            )

        actor_slug = _normalize_actor_id(self.settings.apify_actor_id)
        headers = {"Authorization": f"Bearer {self.settings.apify_api_token}"}

        # Standard input payload compatible with popular Apify Meta Ad Library actors
        actor_input = {
            "urls": [{"url": self.settings.target_ad_library_url}],
            "count": self.settings.max_ads,
            "maxItems": self.settings.max_ads,
            "scrapeAdDetails": True,
        }

        try:
            start_resp = self.client.post(
                f"{self.BASE_URL}/acts/{actor_slug}/runs",
                headers=headers,
                json=actor_input,
            )
            if start_resp.status_code in (401, 403):
                raise CollectionError(
                    f"Apify authentication/permission failed (HTTP {start_resp.status_code}). "
                    "Verify APIFY_API_TOKEN and actor permissions, or use Manual JSON Import."
                )
            if start_resp.status_code == 402:
                raise CollectionError(
                    "Apify returned HTTP 402 (Payment/Quota limit reached). "
                    "Use Manual JSON Import or Demo Mode instead."
                )
            start_resp.raise_for_status()
            run_data = start_resp.json().get("data", {})
            run_id = run_data.get("id")
            if not run_id:
                raise CollectionError("Apify did not return a run ID.")

            # Poll run status
            deadline = time.monotonic() + self.settings.apify_max_wait_seconds
            status = run_data.get("status", "RUNNING")
            dataset_id = run_data.get("defaultDatasetId")

            while status in ("READY", "RUNNING"):
                if time.monotonic() >= deadline:
                    raise CollectionError(
                        f"Apify actor run {run_id} timed out after {self.settings.apify_max_wait_seconds}s."
                    )
                time.sleep(self.settings.apify_poll_interval_seconds)
                poll_resp = self.client.get(
                    f"{self.BASE_URL}/actor-runs/{run_id}",
                    headers=headers,
                )
                poll_resp.raise_for_status()
                run_data = poll_resp.json().get("data", {})
                status = run_data.get("status", "UNKNOWN")
                dataset_id = run_data.get("defaultDatasetId") or dataset_id

            if status != "SUCCEEDED":
                raise CollectionError(
                    f"Apify actor run {run_id} ended with status '{status}'. "
                    "Meta Ad Library scraping may be restricted or actor failed; try Manual JSON Import."
                )

            if not dataset_id:
                raise CollectionError(f"Apify run {run_id} succeeded but no defaultDatasetId was returned.")

            items_resp = self.client.get(
                f"{self.BASE_URL}/datasets/{dataset_id}/items",
                headers=headers,
                params={"clean": "true", "limit": self.settings.max_ads},
            )
            items_resp.raise_for_status()
            raw_items = items_resp.json()
            if not isinstance(raw_items, list):
                raise CollectionError("Unexpected Apify dataset response format (expected list).")

        except httpx.HTTPError as exc:
            raise CollectionError(
                f"Apify network/HTTP error: {exc}. If Meta Ad Library scraping is blocked, "
                "export ad data manually and use Manual JSON Import."
            ) from exc

        collected_at = utc_now_iso()
        envelopes = [
            normalize_raw_ad(item, collected_at=collected_at, default_source="apify_live")
            for item in raw_items[: self.settings.max_ads]
            if isinstance(item, dict)
        ]
        unique, dup_count = deduplicate_ads(envelopes)
        meta = {
            "actor_id": self.settings.apify_actor_id,
            "run_id": run_id,
            "dataset_id": dataset_id,
            "raw_count": len(raw_items),
        }
        return raw_items[: self.settings.max_ads], unique, dup_count, meta
