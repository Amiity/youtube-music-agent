"""Publish a generated 9:16 Reel MP4 to Instagram via the Instagram Graph API.

Flow (zero extra pip dependencies — uses Python stdlib urllib):
1. Locate build/<track_id>_reel.mp4 and build/<track_id>_reel_caption.txt
   (strips the internal '[Auto-selected clip: ...]' debug line).
2. Obtain a public HTTPS URL for the Reel MP4 (Instagram Graph API requires a URL):
   - Uses REEL_PUBLIC_URL if provided.
   - Otherwise, in GitHub Actions (public repos), uploads the MP4 as a temporary
     GitHub Release asset and always deletes the release + tag in a finally block.
3. Creates a REELS container via POST https://graph.facebook.com/{version}/{IG_USER_ID}/media.
4. Polls container status until FINISHED.
5. Publishes via POST /{IG_USER_ID}/media_publish and prints the Reel permalink.

Required environment variables:
    IG_USER_ID       Numeric Instagram Professional (Creator/Business) account ID
    IG_ACCESS_TOKEN  Long-lived / System User access token (EAA...)

Optional environment variables:
    IG_GRAPH_API_VERSION  Default: v27.0
    IG_AI_GENERATED       Override AI info label ("true"/"false"); defaults to config/channel.json contains_synthetic_media (true)
    REEL_PUBLIC_URL       Direct public HTTPS URL to the Reel MP4 (skips GitHub Release upload)
    GITHUB_TOKEN          Used to create/delete a temporary GitHub Release asset
    GITHUB_REPOSITORY     owner/repo (set automatically in GitHub Actions)
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import time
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

DEFAULT_GRAPH_VERSION = "v27.0"
POLL_INTERVAL_SECONDS = 5
MAX_POLL_ATTEMPTS = 36  # 36 * 5s = 3 minutes

logger = logging.getLogger("amyai-ig")


def _http_json(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    data: bytes | None = None,
    timeout: int = 60,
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
    """Strip internal diagnostic footer added by make_reel.py and enforce IG's 2200-char limit."""
    cleaned = re.sub(r"\n*\[Auto-selected clip:[^\]]*\]\s*$", "", raw_caption.strip())
    return cleaned.strip()[:2200]


def load_caption(caption_path: Path) -> str:
    if not caption_path.exists():
        return ""
    return clean_caption(caption_path.read_text(encoding="utf-8"))


class TempGitHubRelease:
    """Context manager that hosts a file temporarily on a public GitHub Release."""

    def __init__(self, repo: str, token: str, mp4_path: Path, tag: str) -> None:
        self.repo = repo
        self.token = token
        self.mp4_path = mp4_path
        self.tag = tag
        self.release_id: int | None = None
        self.public_url: str | None = None
        self._headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "amyai-ig-publisher",
        }

    def __enter__(self) -> str:
        # Verify repo is public — Instagram Graph API cannot download from private repos.
        _, repo_info = _http_json(
            "GET",
            f"https://api.github.com/repos/{self.repo}",
            headers=self._headers,
        )
        if repo_info.get("private"):
            raise RuntimeError(
                f"Repository '{self.repo}' is private, so Instagram cannot fetch a GitHub Release URL. "
                "Either make the repo public or provide REEL_PUBLIC_URL (e.g. Cloudflare R2 / Supabase Storage)."
            )

        payload = json.dumps(
            {
                "tag_name": self.tag,
                "name": f"Temp IG Reel ({self.tag})",
                "body": "Temporary asset created for Instagram Reels publishing; auto-deleted after posting.",
                "draft": False,
                "prerelease": True,
            }
        ).encode("utf-8")

        _, release = _http_json(
            "POST",
            f"https://api.github.com/repos/{self.repo}/releases",
            headers={**self._headers, "Content-Type": "application/json"},
            data=payload,
        )
        self.release_id = release["id"]
        upload_url_base = release["upload_url"].split("{", 1)[0]
        asset_name = urllib.parse.quote(self.mp4_path.name)
        upload_url = f"{upload_url_base}?name={asset_name}"

        mp4_bytes = self.mp4_path.read_bytes()
        logger.info(
            "Uploading temporary Reel asset %s (%d bytes) to GitHub Release %s...",
            self.mp4_path.name,
            len(mp4_bytes),
            self.tag,
        )
        _, asset = _http_json(
            "POST",
            upload_url,
            headers={**self._headers, "Content-Type": "video/mp4"},
            data=mp4_bytes,
            timeout=180,
        )
        self.public_url = asset["browser_download_url"]
        logger.info("Temporary Reel URL ready: %s", self.public_url)
        return self.public_url

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self.release_id is not None:
            try:
                _http_json(
                    "DELETE",
                    f"https://api.github.com/repos/{self.repo}/releases/{self.release_id}",
                    headers=self._headers,
                )
                logger.info("Deleted temporary GitHub Release ID %s.", self.release_id)
            except Exception as cleanup_exc:
                logger.warning("Failed to delete temporary release %s: %s", self.release_id, cleanup_exc)
        try:
            _http_json(
                "DELETE",
                f"https://api.github.com/repos/{self.repo}/git/refs/tags/{urllib.parse.quote(self.tag, safe='')}",
                headers=self._headers,
            )
            logger.info("Deleted temporary git tag %s.", self.tag)
        except Exception as cleanup_exc:
            logger.warning("Failed to delete temporary tag %s: %s", self.tag, cleanup_exc)


def load_is_ai_generated(config_path: Path = CONFIG_PATH) -> bool:
    """Resolve whether to set Instagram's is_ai_generated ('AI info') label."""
    env_val = os.getenv("IG_AI_GENERATED", "").strip().lower()
    if env_val in {"true", "1", "yes", "on"}:
        return True
    if env_val in {"false", "0", "no", "off"}:
        return False
    if config_path.exists():
        try:
            cfg = json.loads(config_path.read_text(encoding="utf-8"))
            if "contains_synthetic_media" in cfg:
                return bool(cfg["contains_synthetic_media"])
        except Exception as exc:
            logger.warning("Could not read %s for contains_synthetic_media: %s", config_path, exc)
    return True


def publish_reel_to_instagram(
    ig_user_id: str,
    access_token: str,
    video_url: str,
    caption: str,
    api_version: str = DEFAULT_GRAPH_VERSION,
    is_ai_generated: bool = True,
) -> dict[str, Any]:
    """Create, poll, and publish an Instagram Reel via graph.facebook.com."""
    base = f"https://graph.facebook.com/{api_version}"

    create_params = urllib.parse.urlencode(
        {
            "media_type": "REELS",
            "video_url": video_url,
            "caption": caption,
            "share_to_feed": "true",
            "is_ai_generated": "true" if is_ai_generated else "false",
            "access_token": access_token,
        }
    ).encode("utf-8")

    logger.info(
        "Creating Instagram Reel container on %s/%s/media (is_ai_generated=%s)...",
        base,
        ig_user_id,
        str(is_ai_generated).lower(),
    )
    _, created = _http_json(
        "POST",
        f"{base}/{ig_user_id}/media",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data=create_params,
    )
    creation_id = created.get("id")
    if not creation_id:
        raise RuntimeError(f"Instagram did not return a creation ID: {created}")
    logger.info("Created container ID: %s. Polling processing status...", creation_id)

    for attempt in range(1, MAX_POLL_ATTEMPTS + 1):
        status_query = urllib.parse.urlencode(
            {"fields": "status_code,status", "access_token": access_token}
        )
        _, status_resp = _http_json("GET", f"{base}/{creation_id}?{status_query}")
        code = str(status_resp.get("status_code") or "").upper()
        logger.info("Container status (%d/%d): %s", attempt, MAX_POLL_ATTEMPTS, code or status_resp)
        if code == "FINISHED":
            break
        if code in {"ERROR", "EXPIRED"}:
            raise RuntimeError(f"Instagram Reel container failed ({code}): {status_resp}")
        time.sleep(POLL_INTERVAL_SECONDS)
    else:
        raise RuntimeError(f"Timed out waiting for Instagram container {creation_id} to finish.")

    publish_params = urllib.parse.urlencode(
        {"creation_id": creation_id, "access_token": access_token}
    ).encode("utf-8")
    _, published = _http_json(
        "POST",
        f"{base}/{ig_user_id}/media_publish",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data=publish_params,
    )
    media_id = published.get("id")
    if not media_id:
        raise RuntimeError(f"Instagram media_publish did not return an ID: {published}")

    permalink = ""
    try:
        link_query = urllib.parse.urlencode({"fields": "permalink", "access_token": access_token})
        _, info = _http_json("GET", f"{base}/{media_id}?{link_query}")
        permalink = info.get("permalink", "")
    except Exception:
        pass

    logger.info("Published Instagram Reel! Media ID: %s %s", media_id, f"({permalink})" if permalink else "")
    return {"id": media_id, "permalink": permalink}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Publish generated Reel MP4 to Instagram.")
    parser.add_argument(
        "--track-id",
        default="",
        help="Track ID in build/ (defaults to the most recent *_reel.mp4).",
    )
    parser.add_argument(
        "--video-url",
        default="",
        help="Optional pre-hosted public HTTPS URL for the Reel MP4.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print resolved Reel path and cleaned caption without posting.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Fail instead of skipping if IG_USER_ID or IG_ACCESS_TOKEN is unset.",
    )
    return parser.parse_args()


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    args = parse_args()

    ig_user_id = os.getenv("IG_USER_ID", "").strip()
    ig_access_token = os.getenv("IG_ACCESS_TOKEN", "").strip()
    api_version = os.getenv("IG_GRAPH_API_VERSION", DEFAULT_GRAPH_VERSION).strip() or DEFAULT_GRAPH_VERSION

    if not ig_user_id or not ig_access_token:
        msg = "IG_USER_ID or IG_ACCESS_TOKEN not set; skipping Instagram Reel publish."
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
    is_ai_generated = load_is_ai_generated()
    if args.dry_run:
        logger.info(
            "Dry-run: would publish %s (API %s, is_ai_generated=%s).",
            reel_path,
            api_version,
            str(is_ai_generated).lower(),
        )
        print("\n--- Cleaned Instagram Caption ---\n" + caption)
        return 0

    external_url = args.video_url.strip() or os.getenv("REEL_PUBLIC_URL", "").strip()
    if external_url:
        publish_reel_to_instagram(
            ig_user_id,
            ig_access_token,
            external_url,
            caption,
            api_version,
            is_ai_generated=is_ai_generated,
        )
        return 0

    github_token = os.getenv("GITHUB_TOKEN", "").strip()
    github_repo = os.getenv("GITHUB_REPOSITORY", "").strip()
    if not github_token or not github_repo:
        raise RuntimeError(
            "No public video URL available. Set REEL_PUBLIC_URL, or run in GitHub Actions "
            "with GITHUB_TOKEN and GITHUB_REPOSITORY (on a public repo)."
        )

    run_id = os.getenv("GITHUB_RUN_ID", str(int(time.time())))
    temp_tag = f"ig-tmp-{track_id[:24]}-{run_id}"
    with TempGitHubRelease(github_repo, github_token, reel_path, temp_tag) as public_url:
        publish_reel_to_instagram(
            ig_user_id,
            ig_access_token,
            public_url,
            caption,
            api_version,
            is_ai_generated=is_ai_generated,
        )

    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        logger.exception("Instagram publish failed: %s", exc)
        sys.exit(1)
