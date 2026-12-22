"""Manage persistent release approval state in queue/approval.json.

Separates 'Approve anytime' from 'Publish at scheduled target time':
- init           Called by publish_track.yml after YouTube unlisted upload succeeds.
- approve        Called by approve_release.yml (records approval; does NOT publish).
- check          Prints GITHUB_OUTPUT flags (should_publish_yt, should_publish_reels).
- mark-published Marks youtube_published / reels_published true after publish completes.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
APPROVAL_PATH = ROOT_DIR / "queue" / "approval.json"
HISTORY_PATH = ROOT_DIR / "queue" / "history.json"


def _load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _save_state(state: dict[str, Any]) -> None:
    APPROVAL_PATH.parent.mkdir(parents=True, exist_ok=True)
    APPROVAL_PATH.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")


def _write_output(key: str, value: str) -> None:
    gh_out = os.getenv("GITHUB_OUTPUT", "").strip()
    if gh_out:
        with open(gh_out, "a", encoding="utf-8") as fh:
            fh.write(f"{key}={value}\n")
    print(f"{key}={value}")


def cmd_init() -> None:
    history = _load_json(HISTORY_PATH, [])
    latest = history[-1] if history else {}
    state = {
        "track_id": str(latest.get("id") or ""),
        "video_id": str(latest.get("video_id") or ""),
        "title": str(latest.get("title") or ""),
        "youtube_approved": False,
        "youtube_published": False,
        "reels_approved": False,
        "reels_published": False,
        "ig_published": False,
        "fb_published": False,
        "short_published": False,
        "stage_run_id": os.getenv("GITHUB_RUN_ID", "").strip(),
        "artifact_name": os.getenv("ARTIFACT_NAME", "amyai-pending-reel").strip(),
        "staged_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }
    _save_state(state)
    print(f"Initialized approval state for track '{state['track_id']}' (video_id={state['video_id']}).")


def cmd_approve(target: str) -> None:
    state = _load_json(APPROVAL_PATH, {})
    if not state.get("track_id") and not state.get("video_id"):
        raise RuntimeError("No staged track found in queue/approval.json to approve.")
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    if target in {"youtube", "both"}:
        state["youtube_approved"] = True
        state["youtube_approved_at"] = now
    if target in {"reels", "both"}:
        state["reels_approved"] = True
        state["reels_approved_at"] = now
    _save_state(state)
    print(f"Recorded approval for target='{target}' on track '{state.get('track_id')}'.")


def cmd_check(mode: str) -> None:
    state = _load_json(APPROVAL_PATH, {})
    yt_ok = bool(state.get("youtube_approved")) and not bool(state.get("youtube_published"))
    reels_approved = bool(state.get("reels_approved")) and not bool(state.get("reels_published"))
    ig_ok = reels_approved and not bool(state.get("ig_published"))
    fb_ok = reels_approved and not bool(state.get("fb_published"))
    short_ok = reels_approved and not bool(state.get("short_published"))

    should_yt = mode in {"youtube", "all"} and yt_ok
    should_ig = mode in {"reels", "all", "ig"} and ig_ok
    should_fb = mode in {"reels", "all", "fb"} and fb_ok
    should_short = mode in {"reels", "all", "short"} and short_ok
    should_reels = should_ig or should_fb or should_short

    _write_output("should_publish_yt", "true" if should_yt else "false")
    _write_output("should_publish_ig", "true" if should_ig else "false")
    _write_output("should_publish_fb", "true" if should_fb else "false")
    _write_output("should_publish_short", "true" if should_short else "false")
    _write_output("should_publish_reels", "true" if should_reels else "false")
    _write_output("track_id", str(state.get("track_id") or ""))
    _write_output("video_id", str(state.get("video_id") or ""))
    _write_output("stage_run_id", str(state.get("stage_run_id") or ""))
    _write_output("artifact_name", str(state.get("artifact_name") or "amyai-pending-reel"))
    _write_output("title", str(state.get("title") or ""))


def cmd_mark_published(target: str) -> None:
    state = _load_json(APPROVAL_PATH, {})
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    if target in {"youtube", "both"}:
        state["youtube_published"] = True
        state["youtube_published_at"] = now
    if target == "ig":
        state["ig_published"] = True
        state["ig_published_at"] = now
    if target == "fb":
        state["fb_published"] = True
        state["fb_published_at"] = now
    if target == "short":
        state["short_published"] = True
        state["short_published_at"] = now
    if target in {"reels", "both"}:
        state["reels_published"] = True
        state["ig_published"] = True
        state["fb_published"] = True
        state["short_published"] = True
        state["reels_published_at"] = now
    elif state.get("ig_published") and state.get("fb_published") and state.get("short_published"):
        state["reels_published"] = True
        state["reels_published_at"] = now
    _save_state(state)
    print(f"Marked '{target}' published for track '{state.get('track_id')}'.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Manage Amyai release approval state.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")

    p_app = sub.add_parser("approve")
    p_app.add_argument("--target", choices=["youtube", "reels", "both"], default="both")

    p_chk = sub.add_parser("check")
    p_chk.add_argument("--mode", choices=["youtube", "reels", "all", "ig", "fb", "short"], required=True)

    p_mark = sub.add_parser("mark-published")
    p_mark.add_argument("--target", choices=["youtube", "ig", "fb", "short", "reels", "both"], required=True)

    args = parser.parse_args()
    if args.cmd == "init":
        cmd_init()
    elif args.cmd == "approve":
        cmd_approve(args.target)
    elif args.cmd == "check":
        cmd_check(args.mode)
    elif args.cmd == "mark-published":
        cmd_mark_published(args.target)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
