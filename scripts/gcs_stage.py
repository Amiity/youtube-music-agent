"""Upload and download staged Amyai Reel bundles in Google Cloud Storage (GCS).

Enables:
- One-tap mobile preview links (24h V4 signed HTTPS URLs) inside review emails
- Direct Instagram Reel video_url / cover_url without temporary GitHub Releases
- Safe fallback (exits 0 cleanly) when GCS_BUCKET_NAME / GCP_SA_KEY are not configured.

Environment variables:
    GCS_BUCKET_NAME                Name of your GCS bucket (e.g. amyai-staging)
    GCP_SA_KEY                     Service Account JSON string (or use GOOGLE_APPLICATION_CREDENTIALS)
    GOOGLE_APPLICATION_CREDENTIALS Path to a local Service Account JSON file
"""

from __future__ import annotations

import argparse
import datetime
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

ROOT_DIR = Path(__file__).resolve().parent.parent
BUILD_DIR = ROOT_DIR / "build"
LINKS_JSON_PATH = BUILD_DIR / "gcs_review_links.json"
LATEST_POINTER_BLOB = "pending/latest.json"

logger = logging.getLogger("amyai-gcs")


def _build_storage_client() -> Any:
    from google.cloud import storage
    from google.oauth2 import service_account

    sa_raw = os.getenv("GCP_SA_KEY", "").strip()
    if sa_raw:
        info = json.loads(sa_raw)
        creds = service_account.Credentials.from_service_account_info(info)
        return storage.Client(project=info.get("project_id"), credentials=creds)
    return storage.Client()


def _content_type(path: Path) -> str:
    ext = path.suffix.lower()
    if ext == ".mp4":
        return "video/mp4"
    if ext in {".jpg", ".jpeg"}:
        return "image/jpeg"
    if ext == ".png":
        return "image/png"
    return "text/plain; charset=utf-8"


def _find_latest_reel_track_id() -> str:
    reels = sorted(BUILD_DIR.glob("*_reel.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not reels:
        raise FileNotFoundError(f"No *_reel.mp4 files found in {BUILD_DIR}")
    return reels[0].name.removesuffix("_reel.mp4")


def _signed_get_url(blob: Any, hours: int = 24) -> str:
    return blob.generate_signed_url(
        version="v4",
        expiration=datetime.timedelta(hours=hours),
        method="GET",
    )


def upload_bundle(bucket_name: str, track_id: str, sign_hours: int = 24) -> dict[str, Any]:
    client = _build_storage_client()
    bucket = client.bucket(bucket_name)

    candidates = {
        "reel_mp4": BUILD_DIR / f"{track_id}_reel.mp4",
        "ig_cover_jpg": BUILD_DIR / f"{track_id}_ig_cover.jpg",
        "yt_thumbnail_jpg": BUILD_DIR / f"{track_id}_thumbnail.jpg",
        "reel_caption_txt": BUILD_DIR / f"{track_id}_reel_caption.txt",
    }

    uploaded_blobs: dict[str, str] = {}
    signed_urls: dict[str, str] = {}
    for key, local_path in candidates.items():
        if not local_path.exists():
            continue
        blob_name = f"pending/{track_id}/{local_path.name}"
        blob = bucket.blob(blob_name)
        ctype = _content_type(local_path)
        blob.cache_control = "private, max-age=3600"
        blob.upload_from_filename(str(local_path), content_type=ctype)
        uploaded_blobs[key] = blob_name
        signed_urls[key] = _signed_get_url(blob, hours=sign_hours)
        logger.info("Uploaded %s -> gs://%s/%s", local_path.name, bucket_name, blob_name)

    if "reel_mp4" not in uploaded_blobs:
        raise FileNotFoundError(f"Required Reel MP4 not found for track '{track_id}'.")

    manifest = {
        "track_id": track_id,
        "bucket": bucket_name,
        "blobs": uploaded_blobs,
        "signed_urls": signed_urls,
        "updated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }

    pointer_blob = bucket.blob(LATEST_POINTER_BLOB)
    pointer_blob.upload_from_string(
        json.dumps(manifest, indent=2),
        content_type="application/json",
    )

    LINKS_JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
    LINKS_JSON_PATH.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    logger.info("Updated gs://%s/%s and wrote %s.", bucket_name, LATEST_POINTER_BLOB, LINKS_JSON_PATH)
    return manifest


def download_latest_bundle(bucket_name: str, sign_hours: int = 2) -> dict[str, Any]:
    client = _build_storage_client()
    bucket = client.bucket(bucket_name)

    pointer_blob = bucket.blob(LATEST_POINTER_BLOB)
    if not pointer_blob.exists():
        logger.warning("No %s found in gs://%s.", LATEST_POINTER_BLOB, bucket_name)
        return {}

    manifest = json.loads(pointer_blob.download_as_text(encoding="utf-8"))
    blobs: dict[str, str] = manifest.get("blobs") or {}
    fresh_urls: dict[str, str] = {}

    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    for key, blob_name in blobs.items():
        blob = bucket.blob(blob_name)
        if not blob.exists():
            logger.warning("Blob missing in GCS: gs://%s/%s", bucket_name, blob_name)
            continue
        local_name = Path(blob_name).name
        local_path = BUILD_DIR / local_name
        blob.download_to_filename(str(local_path))
        fresh_urls[key] = _signed_get_url(blob, hours=sign_hours)
        logger.info("Downloaded gs://%s/%s -> %s", bucket_name, blob_name, local_path)

    manifest["signed_urls"] = fresh_urls
    LINKS_JSON_PATH.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Stage/download Amyai Reel bundles in GCS.")
    p.add_argument("--mode", choices=["upload", "download"], required=True)
    p.add_argument("--track-id", default="", help="Track ID for upload mode (defaults to latest).")
    p.add_argument("--sign-hours", type=int, default=24, help="Signed URL expiry in hours (upload mode).")
    return p.parse_args()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    args = parse_args()

    bucket_name = os.getenv("GCS_BUCKET_NAME", "").strip()
    has_creds = bool(os.getenv("GCP_SA_KEY", "").strip() or os.getenv("GOOGLE_APPLICATION_CREDENTIALS", "").strip())
    if not bucket_name or not has_creds:
        logger.info("GCS_BUCKET_NAME or GCP credentials not set; skipping GCS %s.", args.mode)
        return 0

    if args.mode == "upload":
        track_id = args.track_id.strip() or _find_latest_reel_track_id()
        upload_bundle(bucket_name, track_id, sign_hours=args.sign_hours)
    else:
        download_latest_bundle(bucket_name, sign_hours=2)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        logger.exception("GCS staging failed: %s", exc)
        sys.exit(1)
