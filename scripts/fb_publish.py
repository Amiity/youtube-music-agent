"""Publish a generated 9:16 Reel MP4 to a Facebook Page via the Graph API.

Uses Meta's 3-step resumable Reels upload (zero extra pip dependencies,
uploads raw MP4 bytes directly — no public GitHub Release URL needed):
1. Exchange the User/System User token for a Page Access Token (if needed).
2. POST /{FB_PAGE_ID}/video_reels?upload_phase=start -> video_id, upload_url
3. POST {upload_url} with Authorization: OAuth {page_token} and MP4 bytes
4. POST /{FB_PAGE_ID}/video_reels?upload_phase=finish&video_state=PUBLISHED

Required environment variables:
    FB_PAGE_ID       Numeric Facebook Page ID (e.g. 1437110249495491)
    FB_ACCESS_TOKEN  Token with pages_manage_posts (falls back to IG_ACCESS_TOKEN)

Optional environment variables:
    FB_GRAPH_API_VERSION  Default: v27.0
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import random
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

ROOT_DIR = Path(__file__).resolve().parent.parent
BUILD_DIR = ROOT_DIR / "build"
CONFIG_PATH = ROOT_DIR / "config" / "channel.json"
HISTORY_PATH = ROOT_DIR / "queue" / "history.json"
DEFAULT_GRAPH_VERSION = "v27.0"

logger = logging.getLogger("amyai-fb")


def _http_json(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    data: bytes | None = None,
    timeout: int = 120,
) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace").strip()
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace").strip()
        try:
            parsed = json.loads(body) if body else {}
        except json.JSONDecodeError:
            parsed = {"raw_error": body[:1000]}
        raise RuntimeError(f"{method} {url} failed with HTTP {exc.code}: {parsed}") from exc


def find_latest_reel_track_id(build_dir: Path = BUILD_DIR) -> str:
    reels = sorted(
        build_dir.glob("*_reel.mp4"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not reels:
        raise FileNotFoundError(f"No *_reel.mp4 files found in {build_dir}")
    return reels[0].name.removesuffix("_reel.mp4")


def clean_caption(raw_caption: str) -> str:
    cleaned = re.sub(r"\n*\[Auto-selected clip:[^\]]*\]\s*$", "", raw_caption.strip())
    return cleaned.strip()[:2200]


def _apply_platform_hashtags(caption: str, config_key: str, max_tags: int = 5) -> str:
    if not CONFIG_PATH.exists():
        return caption
    try:
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        raw = [str(h).strip() for h in (cfg.get(config_key) or []) if str(h).strip()]
    except Exception:
        return caption
    if not raw:
        return caption
    tags: list[str] = []
    seen: set[str] = set()
    for item in raw:
        tag = item if item.startswith("#") else f"#{item}"
        if len(tag) > 1 and tag.lower() not in seen:
            seen.add(tag.lower())
            tags.append(tag)
        if len(tags) >= max_tags:
            break
    if not tags:
        return caption
    lines = caption.rstrip().splitlines()
    if lines and all(w.startswith("#") for w in lines[-1].split()):
        lines[-1] = " ".join(tags)
    else:
        lines.extend(["", " ".join(tags)])
    return "\n".join(lines).strip()[:2200]


def load_caption(caption_path: Path) -> str:
    if not caption_path.exists():
        return ""
    return _apply_platform_hashtags(clean_caption(caption_path.read_text(encoding="utf-8")), "facebook_hashtags", max_tags=5)


def resolve_page_access_token(page_id: str, token: str, api_version: str = DEFAULT_GRAPH_VERSION) -> str:
    """Exchange a User/System User token for a Page Access Token if available."""
    query = urllib.parse.urlencode({"fields": "access_token", "access_token": token})
    url = f"https://graph.facebook.com/{api_version}/{page_id}?{query}"
    try:
        _, resp = _http_json("GET", url, timeout=30)
        page_token = str(resp.get("access_token") or "").strip()
        if page_token:
            logger.info("Resolved Page Access Token for Facebook Page %s.", page_id)
            return page_token
    except Exception as exc:
        logger.warning("Could not exchange token for Page token (trying original token): %s", exc)
    return token


def load_youtube_video_id(track_id: str, history_path: Path = HISTORY_PATH) -> str:
    """Look up the uploaded YouTube video_id for track_id from queue/history.json."""
    if not track_id or not history_path.exists():
        return ""
    try:
        entries = json.loads(history_path.read_text(encoding="utf-8"))
        for entry in reversed(entries):
            if str(entry.get("id") or "").strip() == track_id:
                return str(entry.get("video_id") or "").strip()
    except Exception as exc:
        logger.warning("Could not read %s for YouTube video_id: %s", history_path, exc)
    return ""


def publish_reel_to_facebook(
    page_id: str,
    access_token: str,
    mp4_path: Path,
    caption: str,
    api_version: str = DEFAULT_GRAPH_VERSION,
    youtube_video_id: str = "",
) -> dict[str, Any]:
    """Upload and publish a 9:16 Reel MP4 to a Facebook Page."""
    if not mp4_path.exists():
        raise FileNotFoundError(f"Reel MP4 not found: {mp4_path}")

    page_token = resolve_page_access_token(page_id, access_token, api_version)
    base = f"https://graph.facebook.com/{api_version}"

    # 1. Start upload session
    start_data = urllib.parse.urlencode(
        {"upload_phase": "start", "access_token": page_token}
    ).encode("utf-8")
    logger.info("Starting Facebook Page Reel upload on %s/%s/video_reels...", base, page_id)
    _, started = _http_json(
        "POST",
        f"{base}/{page_id}/video_reels",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data=start_data,
    )
    video_id = str(started.get("video_id") or "").strip()
    upload_url = str(started.get("upload_url") or "").strip()
    if not video_id or not upload_url:
        raise RuntimeError(f"Facebook video_reels start did not return video_id/upload_url: {started}")

    # 2. Upload raw MP4 bytes directly to rupload.facebook.com
    mp4_bytes = mp4_path.read_bytes()
    logger.info("Uploading %s (%d bytes) to Facebook video_id=%s...", mp4_path.name, len(mp4_bytes), video_id)
    _http_json(
        "POST",
        upload_url,
        headers={
            "Authorization": f"OAuth {page_token}",
            "offset": "0",
            "file_size": str(len(mp4_bytes)),
            "Content-Type": "application/octet-stream",
        },
        data=mp4_bytes,
        timeout=240,
    )

    # 3. Finish & publish
    finish_data = urllib.parse.urlencode(
        {
            "upload_phase": "finish",
            "video_state": "PUBLISHED",
            "video_id": video_id,
            "description": caption,
            "access_token": page_token,
        }
    ).encode("utf-8")
    _, finished = _http_json(
        "POST",
        f"{base}/{page_id}/video_reels",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data=finish_data,
    )
    logger.info("Published Facebook Page Reel! video_id=%s | response=%s", video_id, finished)

    if youtube_video_id:
        pool: list[str] = []
        if CONFIG_PATH.exists():
            try:
                cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
                pool = [str(c).strip() for c in (cfg.get("facebook_first_comments") or []) if str(c).strip()]
            except Exception:
                pool = []
        template = random.choice(pool) if pool else "Full song out now on YouTube 🎧👉 https://youtu.be/{video_id}"
        comment_msg = template.replace("{video_id}", youtube_video_id)
        try:
            comment_data = urllib.parse.urlencode(
                {"message": comment_msg, "access_token": page_token}
            ).encode("utf-8")
            _, comment_resp = _http_json(
                "POST",
                f"{base}/{video_id}/comments",
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                data=comment_data,
            )
            logger.info("Posted first Facebook comment (id=%s).", comment_resp.get("id"))
        except Exception as exc:
            logger.warning("Could not post first Facebook comment (Reel is already live): %s", exc)
    else:
        logger.info("No YouTube video_id found for this track; skipping Facebook first comment.")

    return {"video_id": video_id, "result": finished}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Publish generated Reel MP4 to a Facebook Page.")
    parser.add_argument(
        "--track-id",
        default="",
        help="Track ID in build/ (defaults to the most recent *_reel.mp4).",
    )
    parser.add_argument(
        "--video-id",
        default="",
        help="Optional YouTube video ID for the first comment (defaults to lookup in queue/history.json).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print resolved Reel path and cleaned caption without posting.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Fail instead of skipping if FB_PAGE_ID or token is unset.",
    )
    return parser.parse_args()


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    args = parse_args()

    fb_page_id = os.getenv("FB_PAGE_ID", "").strip()
    fb_token = os.getenv("FB_ACCESS_TOKEN", "").strip() or os.getenv("IG_ACCESS_TOKEN", "").strip()
    api_version = os.getenv("FB_GRAPH_API_VERSION", DEFAULT_GRAPH_VERSION).strip() or DEFAULT_GRAPH_VERSION

    if not fb_page_id or not fb_token:
        msg = "FB_PAGE_ID or FB_ACCESS_TOKEN/IG_ACCESS_TOKEN not set; skipping Facebook Page Reel publish."
        if args.strict:
            raise RuntimeError(msg)
        logger.info(msg)
        return 0

    track_id = args.track_id.strip() or find_latest_reel_track_id()
    reel_path = BUILD_DIR / f"{track_id}_reel.mp4"
    caption_path = BUILD_DIR / f"{track_id}_reel_caption.txt"
    if not reel_path.exists():
        raise FileNotFoundError(f"Reel MP4 not found: {reel_path}")

    caption = load_caption(caption_path)
    yt_video_id = args.video_id.strip() or load_youtube_video_id(track_id)
    if args.dry_run:
        logger.info("Dry-run: would publish %s to Facebook Page %s (API %s).", reel_path, fb_page_id, api_version)
        if yt_video_id:
            logger.info("Dry-run first comment: Full song out now on YouTube 🎧👉 https://youtu.be/%s", yt_video_id)
        print("\n--- Cleaned Facebook Caption ---\n" + caption)
        return 0

    publish_reel_to_facebook(fb_page_id, fb_token, reel_path, caption, api_version, youtube_video_id=yt_video_id)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        logger.exception("Facebook Page publish failed: %s", exc)
        sys.exit(1)
