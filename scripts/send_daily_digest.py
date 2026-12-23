"""Send a clean, mobile-friendly HTML digest email of all tracks waiting for approval.

Reads queue/pending.json and lists every track that still has pending YouTube or
Reels/Shorts publishing, with clickable YouTube links and clear status badges.

Required env vars (or .env):
    SMTP_USER        Sender email (e.g. Gmail address)
    SMTP_PASS        SMTP password / Gmail App Password
    REVIEW_EMAIL_TO  Recipient email (defaults to SMTP_USER)
"""

from __future__ import annotations

import html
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
PENDING_PATH = ROOT_DIR / "queue" / "pending.json"
logger = logging.getLogger("amyai-digest")


def _badge(label: str, published: bool, approved: bool) -> str:
    if published:
        bg, fg, txt = "#dcfce7", "#166534", f"{label}: Live"
    elif approved:
        bg, fg, txt = "#dbeafe", "#1e40af", f"{label}: Approved"
    else:
        bg, fg, txt = "#fef3c7", "#92400e", f"{label}: Waiting"
    return (
        f'<span style="display:inline-block;padding:3px 9px;margin:2px 4px 2px 0;'
        f'border-radius:999px;font-size:12px;font-weight:600;background:{bg};color:{fg};">'
        f"{html.escape(txt)}</span>"
    )


def build_digest_html(pending: dict, actions_url: str) -> tuple[str, str]:
    waiting_items = []
    for tid, e in pending.items():
        all_done = (
            bool(e.get("youtube_published"))
            and bool(e.get("ig_published"))
            and bool(e.get("fb_published"))
            and bool(e.get("short_published"))
        )
        if not all_done:
            waiting_items.append((tid, e))

    count = len(waiting_items)
    subject = (
        f"[Amyai] {count} song(s) waiting for your approval"
        if count
        else "[Amyai] All caught up — no pending tracks"
    )

    if not waiting_items:
        plain = f"All caught up! No songs are currently waiting for approval.\n\nActions: {actions_url}\n"
        body_html = (
            '<div style="font-family:-apple-system,Segoe UI,Roboto,Arial,sans-serif;max-width:600px;margin:0 auto;padding:24px;color:#111827;">'
            '<h2 style="margin:0 0 8px;">🎵 Amyai Daily Approval Digest</h2>'
            '<p style="color:#4b5563;font-size:15px;">All caught up! No songs are currently waiting for approval.</p>'
            f'<p style="margin-top:20px;"><a href="{html.escape(actions_url)}" style="display:inline-block;background:#111827;color:#ffffff;text-decoration:none;padding:10px 18px;border-radius:8px;font-weight:600;">Open GitHub Actions</a></p>'
            "</div>"
        )
        return subject, body_html

    cards = []
    for tid, e in waiting_items:
        title = html.escape(str(e.get("title") or tid))
        vid = str(e.get("video_id") or "").strip()
        art = html.escape(str(e.get("artifact_name") or f"amyai-{tid}"))
        yt_link = f"https://youtu.be/{vid}" if vid else ""
        badges = "".join(
            [
                _badge("YouTube", bool(e.get("youtube_published")), bool(e.get("youtube_approved"))),
                _badge("IG", bool(e.get("ig_published")), bool(e.get("reels_approved"))),
                _badge("FB", bool(e.get("fb_published")), bool(e.get("reels_approved"))),
                _badge("Short", bool(e.get("short_published")), bool(e.get("reels_approved"))),
            ]
        )
        yt_btn = (
            f'<a href="{html.escape(yt_link)}" style="color:#2563eb;text-decoration:none;font-weight:600;">▶ Preview on YouTube (unlisted)</a>'
            if yt_link
            else ""
        )
        cards.append(
            f'<div style="border:1px solid #e5e7eb;border-radius:12px;padding:16px;margin-bottom:14px;background:#ffffff;">'
            f'<div style="font-size:16px;font-weight:700;color:#111827;margin-bottom:4px;">{title}</div>'
            f'<div style="font-size:12px;color:#6b7280;margin-bottom:10px;">Track ID: <code>{html.escape(tid)}</code> &nbsp;•&nbsp; Artifact: <code>{art}</code></div>'
            f'<div style="margin-bottom:10px;">{badges}</div>'
            f'<div style="font-size:13px;">{yt_btn}</div>'
            f"</div>"
        )

    body_html = (
        '<div style="font-family:-apple-system,Segoe UI,Roboto,Arial,sans-serif;max-width:620px;margin:0 auto;padding:24px;background:#f9fafb;color:#111827;">'
        '<h2 style="margin:0 0 6px;">🎵 Amyai Daily Approval Digest</h2>'
        f'<p style="margin:0 0 18px;color:#4b5563;font-size:14px;"><strong>{count}</strong> song(s) waiting for your approval. '
        "Approve before <strong>5:30 PM IST</strong> to release today (YouTube 5:58 PM • Reels/Short 7:57 PM / 8:27 PM IST).</p>"
        + "".join(cards)
        + f'<div style="margin-top:20px;text-align:center;">'
        f'<a href="{html.escape(actions_url)}" style="display:inline-block;background:#111827;color:#ffffff;text-decoration:none;padding:12px 22px;border-radius:10px;font-weight:600;font-size:14px;">Review &amp; Approve in GitHub Actions</a>'
        "</div>"
        '<p style="margin-top:16px;font-size:12px;color:#9ca3af;text-align:center;">'
        "Sent automatically by Amyai Music Agent"
        "</p></div>"
    )
    return subject, body_html


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    smtp_user = os.getenv("SMTP_USER", "").strip()
    smtp_pass = os.getenv("SMTP_PASS", "").strip()
    to_email = os.getenv("REVIEW_EMAIL_TO", "").strip() or smtp_user
    smtp_host = os.getenv("SMTP_HOST", "smtp.gmail.com").strip() or "smtp.gmail.com"
    smtp_port = int(os.getenv("SMTP_PORT", "465").strip() or "465")

    if not smtp_user or not smtp_pass or not to_email:
        logger.info("SMTP_USER / SMTP_PASS / REVIEW_EMAIL_TO not set; skipping daily digest email.")
        return 0

    pending = json.loads(PENDING_PATH.read_text(encoding="utf-8")) if PENDING_PATH.exists() else {}
    if not isinstance(pending, dict):
        pending = {}

    repo = os.getenv("GITHUB_REPOSITORY", "Amiity/youtube-music-agent").strip()
    actions_url = f"https://github.com/{repo}/actions"
    subject, body_html = build_digest_html(pending, actions_url)

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = smtp_user
    msg["To"] = to_email
    msg.set_content(f"{subject}\n\nOpen GitHub Actions to approve: {actions_url}\n")
    msg.add_alternative(body_html, subtype="html")

    with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=30) as server:
        server.login(smtp_user, smtp_pass)
        server.send_message(msg)
    logger.info("Sent daily approval digest email to %s: %s", to_email, subject)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        logger.warning("Daily digest email failed (non-fatal): %s", exc)
        sys.exit(0)
