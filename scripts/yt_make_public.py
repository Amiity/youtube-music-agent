"""Flip an unlisted YouTube video to public (used by the scheduled release workflow)."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from agent import build_youtube_client

ROOT_DIR = Path(__file__).resolve().parent.parent
HISTORY_PATH = ROOT_DIR / "queue" / "history.json"
logger = logging.getLogger("amyai-yt-public")


def _load_latest_video_id() -> str:
    if not HISTORY_PATH.exists():
        return ""
    entries = json.loads(HISTORY_PATH.read_text(encoding="utf-8"))
    for entry in reversed(entries):
        vid = str(entry.get("video_id") or "").strip()
        if vid:
            return vid
    return ""


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Publish an unlisted YouTube video as public.")
    p.add_argument("--video-id", default="", help="YouTube video ID (defaults to latest in queue/history.json).")
    p.add_argument("--dry-run", action="store_true", help="Print target video ID without updating.")
    return p.parse_args()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    args = parse_args()

    video_id = args.video_id.strip() or _load_latest_video_id()
    if not video_id:
        raise RuntimeError("No YouTube video_id found to publish.")

    if args.dry_run:
        logger.info("Dry-run: would set YouTube video %s to public.", video_id)
        return 0

    youtube = build_youtube_client()
    current = youtube.videos().list(part="status", id=video_id).execute()
    items = current.get("items") or []
    if not items:
        raise RuntimeError(f"YouTube video not found: {video_id}")
    status = items[0].get("status") or {}
    if status.get("privacyStatus") == "public":
        logger.info("Video %s is already public; nothing to do.", video_id)
        return 0

    status["privacyStatus"] = "public"
    youtube.videos().update(part="status", body={"id": video_id, "status": status}).execute()
    logger.info("Successfully flipped YouTube video %s to PUBLIC!", video_id)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        logger.exception("Failed to set YouTube video public: %s", exc)
        sys.exit(1)
