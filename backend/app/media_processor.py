"""Media classification, OCR fallback, and safe video/frame extraction helper."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from .config import Settings
from .models import AdRecordEnvelope, VideoInsights


@dataclass
class ProcessedMedia:
    """Result of safe, honest media inspection for a single ad."""

    media_class: str
    ocr_text: str | None = None
    transcript_text: str | None = None
    storyboard: dict[str, Any] | None = None
    image_bytes: bytes | None = None
    image_mime_type: str | None = None
    video_frames: list[bytes] = field(default_factory=list)
    video_bytes: bytes | None = None
    video_mime_type: str | None = None
    analysis_coverage: str = "not_applicable"
    limitations: list[str] = field(default_factory=list)


def classify_media(envelope: AdRecordEnvelope) -> str:
    """Classify creative format into video, carousel, image, or text_only."""
    ad = envelope.ad
    fmt = (ad.format or "").lower()
    mtype = (ad.media_type or "").lower()

    if "carousel" in fmt or "carousel" in mtype:
        return "carousel"
    if "video" in fmt or "video" in mtype or ad.video_url:
        return "video"
    if "image" in fmt or "image" in mtype or "static" in fmt or ad.image_url:
        return "image"
    return "text_only"


def _try_pytesseract_ocr(image_bytes: bytes) -> tuple[str | None, str | None]:
    """Run local Tesseract OCR if both pytesseract and the tesseract binary are available."""
    if shutil.which("tesseract") is None:
        return None, "Tesseract OCR binary is not installed locally; falling back to metadata/Gemini vision."
    try:
        import io
        from PIL import Image
        import pytesseract

        img = Image.open(io.BytesIO(image_bytes))
        text = pytesseract.image_to_string(img).strip()
        return (text or None), None
    except Exception as exc:  # pragma: no cover - defensive runtime fallback
        return None, f"Local OCR failed: {exc}"


def _download_limited_bytes(url: str, max_bytes: int, expected_prefix: str) -> tuple[bytes | None, str | None, str | None]:
    """Download direct media bytes only if content-type matches and size <= max_bytes."""
    if not url or not url.startswith(("http://", "https://")):
        return None, None, "Media URL is missing or not HTTP(S)."
    if "example.invalid" in url:
        return None, None, "Demo placeholder URL; no external media download attempted."

    try:
        with httpx.Client(timeout=15.0, follow_redirects=True) as client:
            with client.stream("GET", url) as resp:
                resp.raise_for_status()
                ctype = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
                if expected_prefix and not ctype.startswith(expected_prefix):
                    return (
                        None,
                        ctype,
                        f"URL returned '{ctype or 'unknown'}' rather than direct {expected_prefix}* media; "
                        "refusing to upload unsupported page URL to Gemini.",
                    )
                content_length = resp.headers.get("content-length")
                if content_length and int(content_length) > max_bytes:
                    return None, ctype, f"Media exceeds {max_bytes // (1024 * 1024)} MB safety limit."

                buf = bytearray()
                for chunk in resp.iter_bytes(chunk_size=65536):
                    buf.extend(chunk)
                    if len(buf) > max_bytes:
                        return None, ctype, f"Media stream exceeded {max_bytes // (1024 * 1024)} MB limit."
                return bytes(buf), ctype, None
    except Exception as exc:
        return None, None, f"Could not retrieve media: {exc}"


def _extract_video_frames_ffmpeg(video_bytes: bytes, frame_count: int) -> tuple[list[bytes], str | None]:
    """Extract evenly spaced JPEG frames using ffmpeg if installed."""
    if shutil.which("ffmpeg") is None:
        return [], "ffmpeg binary not installed locally; frame extraction skipped."

    frames: list[bytes] = []
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        vid_path = tmp / "input.mp4"
        vid_path.write_bytes(video_bytes)
        out_pattern = str(tmp / "frame_%02d.jpg")
        cmd = [
            "ffmpeg",
            "-y",
            "-i",
            str(vid_path),
            "-vf",
            "fps=1/3",
            "-frames:v",
            str(max(1, frame_count)),
            "-q:v",
            "3",
            out_pattern,
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20, check=False)
            if proc.returncode != 0:
                return [], f"ffmpeg exited with code {proc.returncode}"
            for fp in sorted(tmp.glob("frame_*.jpg")):
                frames.append(fp.read_bytes())
            return frames, None
        except Exception as exc:
            return [], f"ffmpeg frame extraction failed: {exc}"


def process_ad_media(envelope: AdRecordEnvelope, settings: Settings) -> ProcessedMedia:
    """Inspect ad media safely without uploading unsupported URLs or fabricating observations."""
    media_class = classify_media(envelope)
    ad = envelope.ad
    result = ProcessedMedia(
        media_class=media_class,
        ocr_text=envelope.ocr_text,
        transcript_text=envelope.transcript_text,
    )

    if envelope.transcript_text:
        try:
            parsed = json.loads(envelope.transcript_text)
            if isinstance(parsed, dict):
                result.storyboard = parsed
        except json.JSONDecodeError:
            pass

    max_bytes = settings.max_video_size_mb * 1024 * 1024

    if media_class == "image":
        if ad.image_url:
            img_bytes, mime, err = _download_limited_bytes(ad.image_url, max_bytes, "image/")
            if err:
                result.limitations.append(err)
            if img_bytes:
                result.image_bytes = img_bytes
                result.image_mime_type = mime or "image/jpeg"
                if not result.ocr_text and (not ad.primary_text.strip() or not ad.headline.strip()):
                    ocr, ocr_err = _try_pytesseract_ocr(img_bytes)
                    if ocr:
                        result.ocr_text = ocr
                    elif ocr_err:
                        result.limitations.append(ocr_err)
        else:
            result.limitations.append("No direct image_url provided in scraped record.")
        result.analysis_coverage = "not_applicable"
        return result

    if media_class == "video":
        if result.storyboard:
            result.analysis_coverage = "partial_frames_or_transcript"
            result.limitations.append(
                "Analyzed synthetic demo storyboard/transcript fixture; no raw MP4 stream watched."
            )
            return result

        if settings.enable_video_download and ad.video_url:
            vid_bytes, v_mime, err = _download_limited_bytes(ad.video_url, max_bytes, "video/")
            if err:
                result.limitations.append(err)
            if vid_bytes:
                frames, f_err = _extract_video_frames_ffmpeg(vid_bytes, settings.video_frame_count)
                if frames:
                    result.video_frames = frames
                    result.analysis_coverage = "partial_frames_or_transcript"
                    result.limitations.append(
                        f"Extracted {len(frames)} representative frames; audio transcript unavailable."
                    )
                else:
                    result.video_bytes = vid_bytes
                    result.video_mime_type = v_mime or "video/mp4"
                    result.analysis_coverage = "full_video"
                    if f_err:
                        result.limitations.append(f_err)
                return result

        if ad.image_url:
            thumb_bytes, t_mime, err = _download_limited_bytes(ad.image_url, max_bytes, "image/")
            if thumb_bytes:
                result.image_bytes = thumb_bytes
                result.image_mime_type = t_mime or "image/jpeg"
                result.analysis_coverage = "partial_frames_or_transcript"
                result.limitations.append("Only video thumbnail/poster image was accessible; video file not watched.")
                return result
            if err:
                result.limitations.append(err)

        result.analysis_coverage = "text_and_metadata_only"
        result.limitations.append(
            "Video file inaccessible or video download disabled; analyzed ad copy and metadata only (did NOT watch video)."
        )
        return result

    result.analysis_coverage = "not_applicable"
    return result


def build_default_video_insights(media: ProcessedMedia) -> VideoInsights:
    """Create baseline VideoInsights object respecting what was actually observed."""
    if media.media_class != "video":
        return VideoInsights(analysis_coverage="not_applicable")

    if media.storyboard:
        return VideoInsights(
            analysis_coverage="partial_frames_or_transcript",
            opening_3s_hook=str(media.storyboard.get("opening_3s_hook", "Not identifiable")),
            visual_hook=str(media.storyboard.get("visual_hook", "Not identifiable")),
            scene_changes_and_storytelling=str(
                media.storyboard.get("scene_changes_and_storytelling", "Not identifiable")
            ),
            product_demonstration=str(media.storyboard.get("product_demonstration", "Not identifiable")),
            spoken_cta=str(media.storyboard.get("spoken_cta", "Not identifiable")),
            on_screen_cta=str(media.storyboard.get("on_screen_cta", "Not identifiable")),
            pacing_and_structure=str(media.storyboard.get("pacing_and_structure", "Not identifiable")),
            subtitles_and_text_overlays=str(
                media.storyboard.get("subtitles_and_text_overlays", "Not identifiable")
            ),
            closing_frame_and_conversion=str(
                media.storyboard.get("closing_frame_and_conversion", "Not identifiable")
            ),
            frames_extracted=0,
            transcript_available=True,
            limitations="; ".join(media.limitations),
        )

    return VideoInsights(
        analysis_coverage=media.analysis_coverage,  # type: ignore[arg-type]
        frames_extracted=len(media.video_frames),
        transcript_available=bool(media.transcript_text),
        limitations="; ".join(media.limitations),
    )
