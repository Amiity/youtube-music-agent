"""Manage persistent per-song release approval state.

Supports BOTH:
- Multi-song queue in queue/pending.json (keyed by track_id)
- Backwards-compatible latest-track mirror in queue/approval.json

Commands:
- init            Add/update the latest staged track from queue/history.json
- approve         Record approval for a specific track_id (or latest)
- check           Print GITHUB_OUTPUT flags for a specific track_id (or artifact name)
- mark-published  Mark youtube / ig / fb / short / reels published for a specific track_id
- list            Print all tracks currently in queue/pending.json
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
PENDING_PATH = ROOT_DIR / "queue" / "pending.json"
HISTORY_PATH = ROOT_DIR / "queue" / "history.json"

MODE_ALIASES = {
    "all": "all",
    "youtube": "youtube",
    "reels": "reels",
    "ig": "ig",
    "instagram": "ig",
    "fb": "fb",
    "facebook": "fb",
    "short": "short",
    "shorts": "short",
}


def _load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _normalize_track_id(raw: str) -> str:
    """Accept either raw track_id or artifact name (e.g. 'amyai-20261223-song1')."""
    val = raw.strip()
    if val.startswith("amyai-"):
        val = val[len("amyai-"):]
    return val


def _write_output(key: str, value: str) -> None:
    gh_out = os.getenv("GITHUB_OUTPUT", "").strip()
    if gh_out:
        with open(gh_out, "a", encoding="utf-8") as fh:
            fh.write(f"{key}={value}\n")
    print(f"{key}={value}")


def _resolve_entry(track_id_raw: str) -> tuple[str, dict[str, Any], dict[str, Any]]:
    pending = _load_json(PENDING_PATH, {})
    if not isinstance(pending, dict):
        pending = {}

    requested = _normalize_track_id(track_id_raw)
    if requested:
        if requested in pending:
            return requested, dict(pending[requested]), pending
        # Match by artifact_name or prefix/substring just in case user pasted partial name.
        for tid, entry in pending.items():
            if entry.get("artifact_name") == track_id_raw.strip() or entry.get("artifact_name") == f"amyai-{requested}":
                return tid, dict(entry), pending
        raise RuntimeError(
            f"Track '{track_id_raw}' not found in queue/pending.json. "
            f"Available tracks: {', '.join(pending.keys()) or '(none)'}"
        )

    # Fallback: latest entry in queue/approval.json, else latest in queue/pending.json.
    legacy = _load_json(APPROVAL_PATH, {})
    if isinstance(legacy, dict) and legacy.get("track_id"):
        tid = str(legacy["track_id"])
        return tid, dict(pending.get(tid) or legacy), pending

    if pending:
        latest_tid = list(pending.keys())[-1]
        return latest_tid, dict(pending[latest_tid]), pending

    return "", {}, pending


def cmd_init(track_id_raw: str = "") -> None:
    history = _load_json(HISTORY_PATH, [])
    if not history:
        raise RuntimeError("queue/history.json is empty; cannot initialize approval state.")

    target_tid = _normalize_track_id(track_id_raw)
    latest = history[-1]
    if target_tid:
        for entry in reversed(history):
            if str(entry.get("id") or "").strip() == target_tid:
                latest = entry
                break

    tid = str(latest.get("id") or "")
    art_name = os.getenv("ARTIFACT_NAME", "").strip() or (f"amyai-{tid}" if tid else "amyai-pending-reel")
    state = {
        "track_id": tid,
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
        "artifact_name": art_name,
        "staged_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }

    pending = _load_json(PENDING_PATH, {})
    if not isinstance(pending, dict):
        pending = {}
    pending[tid] = state
    _save_json(PENDING_PATH, pending)
    _save_json(APPROVAL_PATH, state)
    print(f"Initialized pending track '{tid}' (video_id={state['video_id']}, artifact={art_name}).")


def cmd_approve(target: str, track_id_raw: str = "") -> None:
    tid, state, pending = _resolve_entry(track_id_raw)
    if not tid:
        raise RuntimeError("No staged track found in queue/pending.json or queue/approval.json to approve.")
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    if target in {"youtube", "both"}:
        state["youtube_approved"] = True
        state["youtube_approved_at"] = now
    if target in {"reels", "both"}:
        state["reels_approved"] = True
        state["reels_approved_at"] = now
    pending[tid] = state
    _save_json(PENDING_PATH, pending)
    _save_json(APPROVAL_PATH, state)
    print(f"Recorded approval for target='{target}' on track '{tid}'.")


def cmd_check(mode_raw: str, track_id_raw: str = "", force: bool = False) -> None:
    mode = MODE_ALIASES.get(mode_raw.strip().lower(), "all")
    tid, state, _ = _resolve_entry(track_id_raw)

    yt_ok = (force or bool(state.get("youtube_approved"))) and not bool(state.get("youtube_published"))
    reels_ok_gate = force or (bool(state.get("reels_approved")) and not bool(state.get("reels_published")))
    ig_ok = reels_ok_gate and not bool(state.get("ig_published"))
    fb_ok = reels_ok_gate and not bool(state.get("fb_published"))
    short_ok = reels_ok_gate and not bool(state.get("short_published"))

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
    _write_output("track_id", tid)
    _write_output("video_id", str(state.get("video_id") or ""))
    _write_output("stage_run_id", str(state.get("stage_run_id") or ""))
    _write_output("artifact_name", str(state.get("artifact_name") or (f"amyai-{tid}" if tid else "amyai-pending-reel")))
    _write_output("title", str(state.get("title") or ""))


def cmd_mark_published(target_raw: str, track_id_raw: str = "") -> None:
    target = MODE_ALIASES.get(target_raw.strip().lower(), target_raw.strip().lower())
    tid, state, pending = _resolve_entry(track_id_raw)
    if not tid:
        return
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

    pending[tid] = state
    _save_json(PENDING_PATH, pending)
    legacy = _load_json(APPROVAL_PATH, {})
    if isinstance(legacy, dict) and str(legacy.get("track_id") or "") == tid:
        _save_json(APPROVAL_PATH, state)
    print(f"Marked '{target}' published for track '{tid}'.")


def cmd_list() -> None:
    pending = _load_json(PENDING_PATH, {})
    if not isinstance(pending, dict) or not pending:
        print("No pending tracks in queue/pending.json.")
        return
    for tid, e in pending.items():
        print(
            f"- {tid} | artifact={e.get('artifact_name')} | yt_pub={e.get('youtube_published')} "
            f"| ig={e.get('ig_published')} | fb={e.get('fb_published')} | short={e.get('short_published')}"
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="Manage Amyai per-song release approval state.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init")
    p_init.add_argument("--track-id", default="")

    p_app = sub.add_parser("approve")
    p_app.add_argument("--target", choices=["youtube", "reels", "both"], default="both")
    p_app.add_argument("--track-id", default="")

    p_chk = sub.add_parser("check")
    p_chk.add_argument(
        "--mode",
        choices=sorted(MODE_ALIASES.keys()),
        required=True,
    )
    p_chk.add_argument("--track-id", default="")
    p_chk.add_argument("--force", action="store_true", help="Ignore approval flag (for manual immediate publish).")

    p_mark = sub.add_parser("mark-published")
    p_mark.add_argument(
        "--target",
        choices=["youtube", "ig", "instagram", "fb", "facebook", "short", "shorts", "reels", "both"],
        required=True,
    )
    p_mark.add_argument("--track-id", default="")

    sub.add_parser("list")

    args = parser.parse_args()
    if args.cmd == "init":
        cmd_init(args.track_id)
    elif args.cmd == "approve":
        cmd_approve(args.target, args.track_id)
    elif args.cmd == "check":
        cmd_check(args.mode, args.track_id, force=args.force)
    elif args.cmd == "mark-published":
        cmd_mark_published(args.target, args.track_id)
    elif args.cmd == "list":
        cmd_list()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
