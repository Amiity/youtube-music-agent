"""Send a review email notification via SMTP (e.g., Gmail App Password) using Python stdlib.

Required environment variables:
    SMTP_USER        Sender email (e.g. yourname@gmail.com)
    SMTP_PASS        SMTP password / Gmail App Password
    REVIEW_EMAIL_TO  Recipient email address (defaults to SMTP_USER)

Optional environment variables:
    SMTP_HOST        Default: smtp.gmail.com
    SMTP_PORT        Default: 465 (SSL)
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import smtplib
import sys
from email.message import EmailMessage
from pathlib import Path

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

ROOT_DIR = Path(__file__).resolve().parent.parent
HISTORY_PATH = ROOT_DIR / "queue" / "history.json"
LINKS_JSON_PATH = ROOT_DIR / "build" / "gcs_review_links.json"
logger = logging.getLogger("amyai-notify")


def _load_signed_urls() -> dict[str, str]:
    if not LINKS_JSON_PATH.exists():
        return {}
    try:
        data = json.loads(LINKS_JSON_PATH.read_text(encoding="utf-8"))
        return data.get("signed_urls") or {}
    except Exception:
        return {}


def _load_latest_entry() -> dict:
    if not HISTORY_PATH.exists():
        return {}
    try:
        entries = json.loads(HISTORY_PATH.read_text(encoding="utf-8"))
        return entries[-1] if entries else {}
    except Exception:
        return {}


def send_review_email(
    subject: str,
    body_text: str,
    *,
    smtp_user: str,
    smtp_pass: str,
    to_email: str,
    smtp_host: str = "smtp.gmail.com",
    smtp_port: int = 465,
) -> None:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = smtp_user
    msg["To"] = to_email
    msg.set_content(body_text)

    with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=30) as server:
        server.login(smtp_user, smtp_pass)
        server.send_message(msg)
    logger.info("Sent review email to %s.", to_email)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Send track review notification email.")
    p.add_argument("--run-url", default="", help="GitHub Actions run URL.")
    p.add_argument("--title", default="", help="Track title override.")
    p.add_argument("--video-url", default="", help="Unlisted YouTube URL override.")
    return p.parse_args()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    args = parse_args()

    smtp_user = os.getenv("SMTP_USER", "").strip()
    smtp_pass = os.getenv("SMTP_PASS", "").strip()
    to_email = os.getenv("REVIEW_EMAIL_TO", "").strip() or smtp_user
    smtp_host = os.getenv("SMTP_HOST", "smtp.gmail.com").strip() or "smtp.gmail.com"
    smtp_port = int(os.getenv("SMTP_PORT", "465").strip() or "465")

    if not smtp_user or not smtp_pass or not to_email:
        logger.info("SMTP_USER / SMTP_PASS / REVIEW_EMAIL_TO not set; skipping review email.")
        return 0

    entry = _load_latest_entry()
    title = args.title.strip() or str(entry.get("title") or entry.get("id") or "New Amyai Track")
    video_url = args.video_url.strip() or str(entry.get("url") or "(check YouTube Studio)")
    run_url = args.run_url.strip() or "(check GitHub Actions)"

    artifact_url = f"{run_url}#artifacts" if run_url.startswith("http") else run_url
    urls = _load_signed_urls()
    preview_lines = [f"- Full Song (YouTube Unlisted): {video_url}"]
    if urls.get("reel_mp4"):
        preview_lines.append(f"- Watch Reel MP4 (mobile direct): {urls['reel_mp4']}")
    if urls.get("ig_cover_jpg"):
        preview_lines.append(f"- Instagram Reel Cover: {urls['ig_cover_jpg']}")
    if urls.get("yt_thumbnail_jpg"):
        preview_lines.append(f"- YouTube Thumbnail: {urls['yt_thumbnail_jpg']}")
    preview_lines.append(f"- Download Artifacts (Reel / Cover / Thumbnail): {artifact_url}")
    preview_lines.append(f"- Workflow Run: {run_url}")

    subject = f"[Amyai Review] {title}"
    body = (
        f"Your new Amyai track is staged and ready for review!\n\n"
        f"Title: {title}\n\n"
        f"One-tap review links (valid 24h):\n"
        + "\n".join(preview_lines)
        + "\n\n"
        f"Scheduled release (requires your GitHub Environment approval):\n"
        f"- YouTube Public: 5:40 PM IST (Mon–Sun)\n"
        f"- Weekday Reels (IG + FB): 7:40 PM IST (Mon–Fri)\n"
        f"- Weekend Reels (IG + FB): 8:10 PM IST (Sat–Sun)\n\n"
        f"If you do not approve, nothing will be posted.\n"
    )
    send_review_email(
        subject,
        body,
        smtp_user=smtp_user,
        smtp_pass=smtp_pass,
        to_email=to_email,
        smtp_host=smtp_host,
        smtp_port=smtp_port,
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        logger.warning("Review email failed (non-fatal): %s", exc)
        sys.exit(0)
