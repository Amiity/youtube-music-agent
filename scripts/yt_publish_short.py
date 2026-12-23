"""Upload a generated 9:16 Reel MP4 to YouTube as a Short (reuses the already-rendered Reel).

Runs inside publish_scheduled.yml after approval, right alongside Instagram & Facebook Reels.
Uses zero extra rendering or API cost beyond the YouTube Data API v3 upload quota.
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
from pathlib import Path
from typing import Any

from googleapiclient.http import MediaFileUpload

from agent import build_youtube_client

ROOT_DIR = Path(__file__).resolve().parent.parent
BUILD_DIR = ROOT_DIR / "build"
HISTORY_PATH = ROOT_DIR / "queue" / "history.json"
CONFIG_PATH = ROOT_DIR / "config" / "channel.json"

logger = logging.getLogger("amyai-yt-short")


def _find_latest_reel_track_id() -> str:
    reels = sorted(BUILD_DIR.glob("*_reel.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not reels:
        raise FileNotFoundError(f"No *_reel.mp4 files found in {BUILD_DIR}")
    return reels[0].name.removesuffix("_reel.mp4")


def _load_track_info(track_id: str) -> dict[str, Any]:
    if not HISTORY_PATH.exists():
        return {}
    try:
        entries = json.loads(HISTORY_PATH.read_text(encoding="utf-8"))
        for entry in reversed(entries):
            if str(entry.get("id") or "").strip() == track_id:
                return entry
        return entries[-1] if entries else {}
    except Exception:
        return {}


def _clean_caption(raw: str) -> str:
    return re.sub(r"\n*\[Auto-selected clip:[^\]]*\]\s*$", "", raw.strip()).strip()


def build_short_metadata(track_id: str, info: dict[str, Any], caption_text: str) -> dict[str, Any]:
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8")) if CONFIG_PATH.exists() else {}
    channel_name = str(cfg.get("channel_name") or "Amyai").strip()
    raw_title = str(info.get("title") or "").split("—")[0].split("(")[0].strip()
    if not raw_title:
        m = re.search(r'"([^"]+)"\s*—', caption_text)
        raw_title = m.group(1).strip() if m else track_id
    short_title = f"{raw_title} — {channel_name} #Shorts"[:100]

    yt_video_id = str(info.get("video_id") or "").strip()
    link_line = f"Full song: https://youtu.be/{yt_video_id}\n\n" if yt_video_id else ""
    base_caption = _clean_caption(caption_text)
    shorts_cfg_tags = [
        (str(h).strip() if str(h).strip().startswith("#") else f"#{str(h).strip()}")
        for h in (cfg.get("shorts_hashtags") or [])
        if str(h).strip()
    ]
    if shorts_cfg_tags:
        cap_lines = base_caption.rstrip().splitlines()
        if cap_lines and all(w.startswith("#") for w in cap_lines[-1].split()):
            cap_lines[-1] = " ".join(shorts_cfg_tags[:5])
        else:
            cap_lines.extend(["", " ".join(shorts_cfg_tags[:5])])
        base_caption = "\n".join(cap_lines).strip()
    if "#shorts" not in base_caption.lower():
        base_caption = f"{base_caption}\n\n#Shorts".strip()
    description = f"{link_line}{base_caption}".strip()[:5000]

    cfg_tags = [
        str(h).strip().lstrip("#")
        for h in (shorts_cfg_tags or [*(cfg.get("required_hashtags") or []), *(cfg.get("fallback_hashtags") or [])])
        if str(h).strip()
    ]
    short_tags: list[str] = []
    seen_t: set[str] = set()
    for t in ["Shorts", channel_name, raw_title, *cfg_tags]:
        if t and t.lower() not in seen_t:
            seen_t.add(t.lower())
            short_tags.append(t)
        if len(short_tags) >= 10:
            break

    return {
        "snippet": {
            "title": short_title,
            "description": description,
            "tags": short_tags,
            "categoryId": str(cfg.get("category_id") or "10"),
            "defaultLanguage": str(cfg.get("default_language") or "hi"),
        },
        "status": {
            "privacyStatus": "public",
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": bool(cfg.get("contains_synthetic_media", True)),
        },
    }


def upload_short(mp4_path: Path, body: dict[str, Any]) -> dict[str, Any]:
    youtube = build_youtube_client()
    media = MediaFileUpload(str(mp4_path), mimetype="video/mp4", chunksize=8 * 1024 * 1024, resumable=True)
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
    response = None
    while response is None:
        _, response = request.next_chunk()
    short_id = response.get("id", "")
    logger.info("Published YouTube Short! https://youtube.com/shorts/%s", short_id)
    return response


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Upload 9:16 Reel MP4 to YouTube Shorts.")
    p.add_argument("--track-id", default="", help="Track ID in build/ (defaults to latest *_reel.mp4).")
    p.add_argument("--dry-run", action="store_true", help="Print resolved metadata without uploading.")
    return p.parse_args()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    args = parse_args()

    track_id = args.track_id.strip() or _find_latest_reel_track_id()
    reel_path = BUILD_DIR / f"{track_id}_reel.mp4"
    caption_path = BUILD_DIR / f"{track_id}_reel_caption.txt"
    if not reel_path.exists():
        raise FileNotFoundError(f"Reel MP4 not found: {reel_path}")

    caption = caption_path.read_text(encoding="utf-8") if caption_path.exists() else ""
    info = _load_track_info(track_id)
    body = build_short_metadata(track_id, info, caption)

    if args.dry_run:
        logger.info("Dry-run: would upload %s as YouTube Short.", reel_path)
        print(json.dumps(body, indent=2, ensure_ascii=False))
        return 0

    upload_short(reel_path, body)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        logger.exception("YouTube Short upload failed: %s", exc)
        sys.exit(1)
