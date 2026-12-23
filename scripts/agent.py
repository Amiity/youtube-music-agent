"""Daily automation agent for Amyai (modern Hindi indie-pop / R&B).

All editable creative controls live outside Python code:
- config/channel.json                (models, bpm_range, genre_pool, cover_image, privacy_status)
- prompts/lyrics_system.txt          (system instruction for Gemini lyric/concept generation)
- prompts/music_prompt.txt           (Lyria sonic direction template)
- prompts/description_template.txt   (YouTube description template)
- data/keywords.json                 (poetic Hindi-Urdu keyword rotation bank)
- queue/next_track.json              (optional one-shot overrides, archived & cleared on upload)
- queue/history.json                 (uploaded track log for title/theme/keyword deduplication)

Pipeline:
1. Load external config, prompts, keyword bank, history, and optional next_track overrides.
2. Fetch recent viewer comments via commentThreads.list on the latest 3 uploads.
3. Call gemini-3.5-flash-lite (standard generate_content with structured JSON and bounded
   exponential backoff on 429) to generate the track brief, lyrics, music prompt, and metadata.
4. Generate audio via isolated generate_audio_track() -> build/<id>.wav
   (skipped automatically if the WAV file already exists so retries don't re-bill).
5. Detect actual WAV duration and rebuild the YouTube description with scaled timestamps
   (omitted if under min_duration_for_timestamps_sec).
6. Render build/<id>.mp4 with ffmpeg (1920x1080 canvas, H.264 stillimage + 320k AAC audio).
7. Upload via videos.insert (category 10 Music) with AI disclosure (containsSyntheticMedia).
8. Append to queue/history.json, and if queue/next_track.json was used, archive and clear it.
"""

from __future__ import annotations

import argparse
import base64
import json
import logging
import os
import random
import re
import subprocess
import sys
import time
import wave
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from google import genai
from google.auth.transport.requests import Request
from google.genai import types
from google.genai.errors import APIError
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload
from pydantic import BaseModel, Field

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

# Resolve all project paths relative to repo root so scripts work locally and in GitHub Actions.
ROOT_DIR = Path(__file__).resolve().parent.parent
CHANNEL_CONFIG_PATH = ROOT_DIR / "config" / "channel.json"
LYRICS_SYSTEM_PROMPT_PATH = ROOT_DIR / "prompts" / "lyrics_system.txt"
MUSIC_PROMPT_PATH = ROOT_DIR / "prompts" / "music_prompt.txt"
DESCRIPTION_TEMPLATE_PATH = ROOT_DIR / "prompts" / "description_template.txt"
COVER_PROMPT_PATH = ROOT_DIR / "prompts" / "cover_prompt.txt"
KEYWORDS_PATH = ROOT_DIR / "data" / "keywords.json"
HISTORY_PATH = ROOT_DIR / "queue" / "history.json"
NEXT_TRACK_PATH = ROOT_DIR / "queue" / "next_track.json"
NEXT_TRACK_ARCHIVE_DIR = ROOT_DIR / "queue" / "archive"
INBOX_DIR = ROOT_DIR / "inbox"
BUILD_DIR = ROOT_DIR / "build"

INBOX_AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a", ".flac", ".ogg", ".aac"}

YOUTUBE_SCOPES = [
    "https://www.googleapis.com/auth/youtube",
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
]

ALLOWED_PRIVACY_STATUSES = {"public", "unlisted", "private"}
MAX_GEMINI_RETRIES = 4
GEMINI_BACKOFF_BASE_SECONDS = 2.0
GEMINI_BACKOFF_MAX_SECONDS = 30.0
MAX_UPLOAD_RETRIES = 5
RETRIABLE_STATUS_CODES = {500, 502, 503, 504}

logger = logging.getLogger("Amyai-agent")


class ChannelConfig(BaseModel):
    """Editable channel configuration loaded from config/channel.json."""

    channel_name: str = "Amyai"
    text_model: str = "gemini-3.5-flash-lite"
    lyria_model: str = "lyria-4"
    bpm_range: tuple[int, int] = (88, 102)
    genre_pool: list[str] = Field(
        default_factory=lambda: ["Hindi Indie-Pop / Modern Lo-Fi R&B"]
    )
    cover_image: str = "assets/cover_base.mp4"
    logo_image: str = ""
    logo_size_px: int = 140
    logo_margin_px: int = 40
    generate_cover_per_track: bool = False
    image_model: str = "gemini-nano-banana-3"
    image_size: str = "2K"
    enable_visualizer: bool = True
    visualizer_style: str = "radial_bars"
    visualizer_palette: str = "neon"
    upload_generated_thumbnail: bool = True
    cover_scenes: dict[str, list[str]] | list[str] = Field(
        default_factory=lambda: [
            "A wide view of a rainy apartment overlooking a distant midnight city skyline with warm glowing windows."
        ]
    )
    canvas_width: int = 1920
    canvas_height: int = 1080
    canvas_bg_hex: str = "#F6F2E9"
    privacy_status: str = "public"
    contains_synthetic_media: bool = True
    category_id: str = "10"
    default_language: str = "hi"
    lyria_lyric_mode: str = "romanized"
    music_style: str = "random"
    music_styles: dict[str, str] = Field(default_factory=dict)
    vocal_diction_tag: str = (
        "Clear Hindi vocal diction, authentic South Asian pronunciation, dry centered lead vocal, "
        "crisp consonant articulation, open vowels, minimal reverb, no melisma, no Western accent."
    )
    fetch_comments: bool = False
    min_duration_for_timestamps_sec: float = 45.0
    keywords_per_track_range: tuple[int, int] = (3, 4)
    keyword_history_window: int = 3
    required_hashtags: list[str] = Field(
        default_factory=lambda: ["#Amyai", "#HindiIndiePop", "#LofiLoveSong"]
    )
    fallback_hashtags: list[str] = Field(
        default_factory=lambda: [
            "#HindiLoFi",
            "#HindiLoveSongs",
            "#IndiePopIndia",
            "#ModernRNB",
            "#LateNightVibes",
            "#DesiIndie",
        ]
    )
    youtube_title_hooks: list[str] = Field(default_factory=list)


class TrackPlan(BaseModel):
    """Structured creative brief and YouTube metadata generated by Gemini."""

    track_title: str = Field(
        description="Short poetic song title only: STRICTLY 1 or 2 words (never 3+ words; e.g., 'Khamoshi', 'Adhoora Khat', 'Alfaz'), without channel name or genre suffix."
    )
    theme: str = Field(
        description="Short thematic summary (4-8 words) used for history deduplication."
    )
    genre: str = Field(
        description="Concise genre label aligned with the requested track genre."
    )
    tempo_bpm: int = Field(
        description="Track tempo in BPM strictly inside the requested BPM range."
    )
    mood: str = Field(
        description="Concise mood description (3-6 words), e.g., 'Dreamy, nostalgic, warm late-night romance'."
    )
    song_brief: str = Field(
        description=(
            "Adaptive creative brief covering mood, tempo (BPM), key, instrumentation, "
            "vocal texture, and how recent listener feedback shaped this track."
        )
    )
    keywords: list[str] = Field(
        default_factory=list,
        description="The selected poetic Hindi-Urdu keywords woven into the lyrics.",
    )
    lyrics: str = Field(
        description=(
            "Original, simple, conversational, emotional Hindi-Urdu indie-pop lyrics "
            "with section tags like [Verse 1], [Chorus], [Verse 2], [Bridge], [Outro]. "
            "Include a catchy 2-line chorus hook in clean, readable Hinglish for fans."
        )
    )
    lyria_lyrics: str = Field(
        default="",
        description=(
            "Pronunciation-locked version of the exact same lyrics formatted for Lyria AI vocals: "
            "either phonetic respelling with hyphens and explicit long vowels (e.g., 'kha-mo-shi', "
            "'Cheh-raa tay-raa kho-yaa raat mein') OR Devanagari script with English section tags, "
            "depending on the requested lyria_lyric_mode. No apostrophes inside words; commas for "
            "breath pauses instead of mid-line periods; 6-9 syllables/line for 88-95 BPM or 8-12 for 95-105 BPM."
        ),
    )
    featured_lyrics: list[str] = Field(
        description="Exactly 4 poetic, memorable lines taken directly from the song lyrics."
    )
    music_prompt: str = Field(
        description=(
            "Detailed Lyria music generation prompt following the provided sonic template, "
            "including tempo, key, instrumentation, vocal style, structure, and target "
            "duration (~2.5-3.5 minutes). Do not reference real copyrighted artists."
        )
    )
    youtube_title: str = Field(
        description=(
            "Evocative YouTube title under 95 characters aligned with the channel's dreamy "
            "Hindi indie-pop / lo-fi R&B niche."
        )
    )
    description_hook: str = Field(
        description=(
            "Fresh 2-3 sentence opening hook starting with: "
            "'Listen to \"{track_title}\" by {channel_name} — a smooth, dreamy romantic Hindi "
            "indie-pop & modern R&B song' followed by evocative imagery unique to this track, "
            "plus a sentence mentioning fans of Mitraz, Anuv Jain, and modern Hindi lo-fi love songs."
        )
    )
    hashtags: list[str] = Field(
        description=(
            "8 to 10 relevant hashtags (with '#' prefix) tailored to this track, always "
            "including the required channel hashtags and #{TrackTitleNoSpaces}."
        )
    )
    tags: list[str] = Field(
        description="10 to 15 relevant YouTube tags (each concise, no '#' prefix)."
    )
    seo_description: str = Field(
        default="",
        description="Final formatted YouTube description (populated deterministically in code).",
    )


def _render_template(template: str, values: dict[str, Any]) -> str:
    """Substitute known {key} placeholders without failing on unrelated braces."""

    def replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key in values:
            return str(values[key])
        return match.group(0)

    return re.sub(r"\{([a-zA-Z0-9_]+)\}", replace, template)


def _load_json_file(path: Path) -> Any:
    if not path.exists():
        raise FileNotFoundError(f"Required configuration file not found: {path}")
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        raise ValueError(f"Configuration file is empty: {path}")
    return json.loads(raw)


def load_channel_config(path: Path = CHANNEL_CONFIG_PATH) -> ChannelConfig:
    data = _load_json_file(path)
    config = ChannelConfig.model_validate(data)
    if config.bpm_range[0] > config.bpm_range[1]:
        raise ValueError(f"Invalid bpm_range in {path}: {config.bpm_range}")
    if not config.genre_pool:
        raise ValueError(f"genre_pool must not be empty in {path}")
    if config.keywords_per_track_range[0] < 1 or (
        config.keywords_per_track_range[0] > config.keywords_per_track_range[1]
    ):
        raise ValueError(
            f"Invalid keywords_per_track_range in {path}: {config.keywords_per_track_range}"
        )
    return config


def load_prompt_file(path: Path) -> str:
    if not path.exists():
        raise FileNotFoundError(f"Required prompt file not found: {path}")
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        raise ValueError(f"Prompt file is empty: {path}")
    return text


def load_keywords(path: Path = KEYWORDS_PATH) -> list[str]:
    data = _load_json_file(path)
    if not isinstance(data, list) or not data:
        raise ValueError(f"Expected a non-empty JSON list of keywords in {path}")
    cleaned = [str(w).strip() for w in data if str(w).strip()]
    if not cleaned:
        raise ValueError(f"No valid keyword strings found in {path}")
    return cleaned


def load_next_track_override(path: Path = NEXT_TRACK_PATH) -> dict[str, Any]:
    """Load optional one-shot overrides from queue/next_track.json."""
    if not path.exists():
        return {}
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        return {}
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f"Expected a JSON object in {path}, got {type(data).__name__}")
    # Drop keys with None / empty-string values while preserving False or 0.
    overrides = {
        k: v
        for k, v in data.items()
        if v is not None and not (isinstance(v, str) and not v.strip()) and v != []
    }
    return overrides


def archive_and_clear_next_track(
    override_data: dict[str, Any],
    track_id: str,
    next_track_path: Path = NEXT_TRACK_PATH,
    archive_dir: Path = NEXT_TRACK_ARCHIVE_DIR,
) -> Path | None:
    """Archive consumed queue/next_track.json overrides and clear it to {}."""
    if not override_data:
        return None
    archive_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    archive_path = archive_dir / f"next_track_{track_id}_{stamp}.json"
    archive_record = {
        "track_id": track_id,
        "consumed_at": datetime.now(timezone.utc).isoformat(),
        "overrides": override_data,
    }
    archive_path.write_text(
        json.dumps(archive_record, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    tmp_path = next_track_path.with_suffix(".tmp")
    tmp_path.write_text("{}\n", encoding="utf-8")
    tmp_path.replace(next_track_path)
    logger.info(
        "Archived one-shot overrides to %s and cleared %s.",
        archive_path,
        next_track_path,
    )
    return archive_path


def resolve_repo_path(relative_or_abs: str) -> Path:
    path = Path(relative_or_abs).expanduser()
    return path if path.is_absolute() else (ROOT_DIR / path)


def resolve_privacy_status(
    config: ChannelConfig,
    overrides: dict[str, Any],
) -> str:
    raw = str(
        os.getenv("YT_PRIVACY_STATUS", "").strip()
        or overrides.get("privacy_status")
        or config.privacy_status
    ).strip().lower()
    if raw not in ALLOWED_PRIVACY_STATUSES:
        logger.warning(
            "Invalid privacy_status '%s'; defaulting to '%s'.",
            raw,
            config.privacy_status,
        )
        return config.privacy_status
    return raw


def resolve_cover_path(config: ChannelConfig, overrides: dict[str, Any]) -> Path:
    cover_value = str(overrides.get("cover_image") or config.cover_image).strip()
    return resolve_repo_path(cover_value)


def resolve_logo_path(config: ChannelConfig, overrides: dict[str, Any] | None = None) -> Path | None:
    raw = str((overrides or {}).get("logo_image") if overrides and "logo_image" in overrides else config.logo_image).strip()
    if not raw:
        return None
    path = resolve_repo_path(raw)
    if not path.exists():
        logger.warning("Configured logo_image not found at %s; skipping logo overlay.", path)
        return None
    return path


def resolve_lyria_model(config: ChannelConfig) -> str:
    return os.getenv("LYRIA_MODEL", "").strip() or config.lyria_model


def resolve_text_model(config: ChannelConfig) -> str:
    return os.getenv("GEMINI_TEXT_MODEL", "").strip() or config.text_model


def _track_title_hashtag(track_title: str) -> str:
    """Convert a track title into a clean PascalCase hashtag without spaces."""
    words = re.findall(r"[A-Za-z0-9]+", track_title)
    compact = "".join(w[:1].upper() + w[1:] for w in words) if words else "AmyaiTrack"
    return f"#{compact}"


def _format_timestamp(seconds: float) -> str:
    total = max(0, int(seconds))
    mins, secs = divmod(total, 60)
    return f"{mins}:{secs:02d}"


def get_audio_duration_seconds(audio_path: Path) -> float | None:
    """Determine actual audio duration in seconds via ffprobe, with stdlib wave fallback."""
    try:
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(audio_path),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 0 and result.stdout.strip():
            return float(result.stdout.strip())
    except (FileNotFoundError, ValueError, OSError):
        pass

    try:
        with wave.open(str(audio_path), "rb") as wf:
            frames = wf.getnframes()
            rate = wf.getframerate()
            if rate > 0:
                return frames / float(rate)
    except (wave.Error, OSError):
        pass

    return None


def _build_scaled_timestamps(duration_sec: float) -> list[str]:
    """Scale section timestamps proportionally to actual audio duration."""
    max_start = max(1, int(duration_sec) - 1)
    sections = [
        (0.00, "Intro"),
        (0.12, "Verse 1"),
        (0.30, "Chorus"),
        (0.50, "Verse 2"),
        (0.68, "Bridge"),
        (0.82, "Final Chorus & Outro"),
    ]
    lines: list[str] = []
    last_sec = -1
    for ratio, label in sections:
        sec = min(max_start, int(round(duration_sec * ratio)))
        if sec <= last_sec:
            sec = min(max_start, last_sec + 1)
        if sec > max_start or (ratio > 0 and sec == last_sec):
            continue
        lines.append(f"{_format_timestamp(sec)} {label}")
        last_sec = sec
    return lines


def _build_featured_lyrics(plan: TrackPlan) -> list[str]:
    """Return exactly 4 clean lyric lines, falling back to full lyrics if needed."""
    lines = [line.strip() for line in plan.featured_lyrics if line.strip()]
    if len(lines) < 4:
        for raw in plan.lyrics.splitlines():
            cleaned = raw.strip()
            if not cleaned or (cleaned.startswith("[") and cleaned.endswith("]")):
                continue
            if cleaned not in lines:
                lines.append(cleaned)
            if len(lines) >= 4:
                break
    return lines[:4]


def _build_hashtags(plan: TrackPlan, config: ChannelConfig) -> list[str]:
    """Return 8-10 unique hashtags always starting with required channel hashtags + title tag."""
    title_tag = _track_title_hashtag(plan.track_title)
    required = [*config.required_hashtags, title_tag]
    chosen: list[str] = []
    seen: set[str] = set()

    def add_tag(raw: str) -> None:
        cleaned = re.sub(r"[^A-Za-z0-9_]", "", raw.strip().lstrip("#"))
        if not cleaned:
            return
        tag = f"#{cleaned}"
        key = tag.lower()
        if key in seen:
            return
        seen.add(key)
        chosen.append(tag)

    for tag in required:
        add_tag(tag)
    for tag in plan.hashtags:
        if len(chosen) >= 10:
            break
        add_tag(tag)
    for tag in config.fallback_hashtags:
        if len(chosen) >= 8:
            break
        add_tag(tag)

    return chosen[:10]


def format_youtube_description(
    plan: TrackPlan,
    config: ChannelConfig,
    description_template: str,
    audio_duration_sec: float | None = None,
) -> str:
    """Format the YouTube description using prompts/description_template.txt."""
    track_title = plan.track_title.strip()
    channel_name = config.channel_name.strip()
    hook = plan.description_hook.strip()
    expected_prefix = (
        f'Listen to "{track_title}" by {channel_name} — a smooth, dreamy romantic '
        f"Hindi indie-pop & modern R&B song"
    )
    if not hook.startswith(expected_prefix):
        if hook:
            hook = f"{expected_prefix}. {hook}"
        else:
            hook = f"{expected_prefix} crafted for quiet late-night listening."

    missing_refs = (
        "mitraz" not in hook.lower()
        or "anuv jain" not in hook.lower()
        or "modern hindi lo-fi love songs" not in hook.lower()
    )
    if missing_refs:
        hook = (
            f"{hook} Perfect for fans of Mitraz, Anuv Jain, and modern Hindi lo-fi love songs."
        )

    timestamps_block = ""
    if (
        audio_duration_sec is not None
        and audio_duration_sec >= config.min_duration_for_timestamps_sec
    ):
        ts_lines = _build_scaled_timestamps(audio_duration_sec)
        if ts_lines:
            timestamps_block = "⏱️ Timestamps:\n" + "\n".join(ts_lines)

    lyric_lines = _build_featured_lyrics(plan)
    featured_lyrics_block = "\n".join(lyric_lines)
    hashtags_line = " ".join(_build_hashtags(plan, config))

    rendered = _render_template(
        description_template,
        {
            "description_hook": hook,
            "track_title": track_title,
            "channel_name": channel_name,
            "genre": plan.genre.strip(),
            "tempo_bpm": plan.tempo_bpm,
            "mood": plan.mood.strip(),
            "timestamps_block": timestamps_block,
            "featured_lyrics_block": featured_lyrics_block,
            "hashtags": hashtags_line,
        },
    )

    # Collapse 3+ consecutive newlines caused by an omitted {timestamps_block}.
    rendered = re.sub(r"\n{3,}", "\n\n", rendered).strip()
    return rendered[:5000]


def _title_from_stem(stem: str) -> str:
    cleaned = re.sub(r"[_\-]+", " ", stem).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned.title() if cleaned else "Untitled Track"


def find_next_inbox_audio(inbox_dir: Path = INBOX_DIR) -> Path | None:
    """Return the oldest supported audio file waiting in inbox/, or None."""
    if not inbox_dir.exists():
        return None
    candidates = [
        p
        for p in inbox_dir.iterdir()
        if p.is_file() and p.suffix.lower() in INBOX_AUDIO_EXTENSIONS and p.stat().st_size > 0
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda p: (p.stat().st_mtime, p.name.lower()))
    return candidates[0]


def parse_inbox_text_sidecar(txt_path: Path) -> dict[str, Any]:
    """Parse an optional mobile-friendly <song>.txt sidecar file.

    Optional header lines before the first blank line:
        Title: My Song — Amyai (Official Audio)
        Privacy: unlisted
        Tags: Amyai, Hindi indie pop, love song
        Theme: Rainy night longing
        Mood: Tender and nostalgic
        Genre: Hindi Indie-Pop
        BPM: 92

    Everything after the blank line (or the full file if no headers) is used verbatim
    as the YouTube description.
    """
    raw = txt_path.read_text(encoding="utf-8").replace("\r\n", "\n").strip()
    if not raw:
        return {}

    header_map = {
        "title": "youtube_title",
        "track_title": "track_title",
        "privacy": "privacy_status",
        "privacy_status": "privacy_status",
        "tags": "tags",
        "theme": "theme",
        "mood": "mood",
        "genre": "genre",
        "bpm": "tempo_bpm",
        "tempo_bpm": "tempo_bpm",
    }

    parsed: dict[str, Any] = {}
    lines = raw.split("\n")
    idx = 0
    saw_header = False
    while idx < len(lines):
        line = lines[idx].strip()
        if not line:
            if saw_header:
                idx += 1
            break
        if ":" not in line:
            break
        key_part, val_part = line.split(":", 1)
        mapped = header_map.get(key_part.strip().lower())
        if not mapped:
            break
        val = val_part.strip()
        saw_header = True
        if mapped == "tags":
            parsed["tags"] = [t.strip() for t in val.split(",") if t.strip()]
        elif mapped == "tempo_bpm":
            try:
                parsed["tempo_bpm"] = int(re.sub(r"[^\d]", "", val))
            except ValueError:
                pass
        elif val:
            parsed[mapped] = val
        idx += 1

    body = "\n".join(lines[idx:]).strip() if saw_header else raw
    if body:
        parsed["description"] = body
    if parsed.get("youtube_title") and not parsed.get("track_title"):
        base_title = re.split(r"\s*[—|–]\s*", parsed["youtube_title"])[0].strip()
        parsed["track_title"] = base_title or parsed["youtube_title"]
    return parsed


def load_inbox_sidecar(audio_path: Path) -> tuple[dict[str, Any], list[Path]]:
    """Load matching <stem>.json or <stem>.txt sidecar overrides next to an inbox audio file."""
    overrides: dict[str, Any] = {}
    sidecars: list[Path] = []

    json_sidecar = audio_path.with_suffix(".json")
    txt_sidecar = audio_path.with_suffix(".txt")

    if json_sidecar.exists() and json_sidecar.stat().st_size > 0:
        data = json.loads(json_sidecar.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"Expected a JSON object in {json_sidecar}")
        overrides.update(
            {
                k: v
                for k, v in data.items()
                if v is not None and not (isinstance(v, str) and not v.strip()) and v != []
            }
        )
        sidecars.append(json_sidecar)
    elif txt_sidecar.exists() and txt_sidecar.stat().st_size > 0:
        overrides.update(parse_inbox_text_sidecar(txt_sidecar))
        sidecars.append(txt_sidecar)

    return overrides, sidecars


def convert_audio_to_wav(source_path: Path, output_wav_path: Path) -> Path:
    """Convert any inbox audio file (.mp3/.m4a/.wav/etc.) into 48 kHz stereo PCM WAV."""
    output_wav_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_wav = output_wav_path.with_suffix(".tmp.wav")
    size = source_path.stat().st_size
    head = source_path.read_bytes()[:64]
    if head.startswith(b"version https://git-lfs.github.com"):
        raise RuntimeError(
            f"Inbox file '{source_path.name}' is a Git LFS pointer ({size} bytes), not raw audio. "
            "Upload the actual MP3 directly (under 25 MB) without Git LFS."
        )
    if head.lstrip().lower().startswith((b"<!doctype", b"<html")):
        raise RuntimeError(
            f"Inbox file '{source_path.name}' looks like an HTML web page ({size} bytes), not an MP3."
        )
    cmd = [
        "ffmpeg",
        "-y",
        "-analyzeduration",
        "10M",
        "-probesize",
        "10M",
        "-i",
        str(source_path),
        "-vn",
        "-ar",
        "48000",
        "-ac",
        "2",
        "-c:a",
        "pcm_s16le",
        str(tmp_wav),
    ]
    logger.info("Converting inbox audio %s (%d bytes) -> %s...", source_path.name, size, output_wav_path)
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        if tmp_wav.exists():
            tmp_wav.unlink(missing_ok=True)
        head_hex = head[:24].hex(" ")
        raise RuntimeError(
            f"ffmpeg failed converting {source_path} ({size} bytes, head={head_hex}):\n"
            f"{result.stderr[-2000:]}"
        )
    tmp_wav.replace(output_wav_path)
    logger.info("Converted audio saved to %s (%d bytes).", output_wav_path, output_wav_path.stat().st_size)
    return output_wav_path


def cleanup_inbox_files(paths: list[Path]) -> None:
    """Remove processed audio and sidecar files from inbox/ after a successful upload."""
    for path in paths:
        if path.exists():
            path.unlink()
            logger.info("Removed processed inbox file: %s", path)


def build_direct_plan_from_overrides(
    overrides: dict[str, Any],
    fallback_stem: str,
    config: ChannelConfig,
) -> TrackPlan:
    """Construct a TrackPlan directly without calling Gemini when custom metadata is supplied."""
    bpm_mid = (config.bpm_range[0] + config.bpm_range[1]) // 2
    base_title = str(overrides.get("track_title") or "").strip() or _title_from_stem(fallback_stem)
    title_hook = random.choice(config.youtube_title_hooks) if config.youtube_title_hooks else ""
    default_yt_title = (
        f"{base_title} | {config.channel_name} | {title_hook} | Official Audio"
        if title_hook
        else f"{base_title} | {config.channel_name} | Official Audio"
    )
    youtube_title = (str(overrides.get("youtube_title") or "").strip() or default_yt_title)[:95]
    description = str(overrides.get("description") or "").strip()
    tags = [str(t).strip() for t in (overrides.get("tags") or []) if str(t).strip()]
    if not tags:
        tags = [config.channel_name, base_title, "Hindi indie pop", "romantic Hindi song"]
    hashtags = [str(h).strip() for h in (overrides.get("hashtags") or []) if str(h).strip()]
    if not hashtags:
        hashtags = [*config.required_hashtags, _track_title_hashtag(base_title)]

    return TrackPlan(
        track_title=base_title,
        theme=str(overrides.get("theme") or f"Custom upload: {base_title}").strip(),
        genre=str(overrides.get("genre") or config.genre_pool[0]).strip(),
        tempo_bpm=int(overrides.get("tempo_bpm") or bpm_mid),
        mood=str(overrides.get("mood") or "Original release").strip(),
        song_brief=str(overrides.get("song_brief") or f"Uploaded via inbox: {base_title}").strip(),
        keywords=[str(k).strip() for k in (overrides.get("keywords") or []) if str(k).strip()],
        lyrics=str(overrides.get("lyrics") or "").strip(),
        featured_lyrics=[
            str(line).strip()
            for line in (overrides.get("featured_lyrics") or [])
            if str(line).strip()
        ],
        music_prompt=str(overrides.get("music_prompt") or "Custom audio uploaded via inbox.").strip(),
        youtube_title=youtube_title,
        description_hook=str(overrides.get("description_hook") or "").strip(),
        hashtags=hashtags,
        tags=tags,
        seo_description=description,
    )


def require_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def build_youtube_client():
    """Build an authenticated YouTube Data API v3 client from OAuth env secrets."""
    credentials = Credentials(
        token=None,
        refresh_token=require_env("YT_REFRESH_TOKEN"),
        token_uri="https://oauth2.googleapis.com/token",
        client_id=require_env("YT_CLIENT_ID"),
        client_secret=require_env("YT_CLIENT_SECRET"),
        scopes=YOUTUBE_SCOPES,
    )
    credentials.refresh(Request())
    return build("youtube", "v3", credentials=credentials, cache_discovery=False)


def load_history(path: Path = HISTORY_PATH) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        return []
    data = json.loads(raw)
    if not isinstance(data, list):
        raise ValueError(f"Expected a JSON list in {path}, got {type(data).__name__}")
    return data


def save_history(history: list[dict[str, Any]], path: Path = HISTORY_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(".tmp")
    tmp_path.write_text(
        json.dumps(history, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    tmp_path.replace(path)


def fetch_recent_comments(
    youtube: Any,
    history: list[dict[str, Any]],
    max_videos: int = 3,
    max_comments_per_video: int = 15,
) -> list[dict[str, str]]:
    """Fetch top recent viewer comments across the latest uploaded videos."""
    recent_uploads = [item for item in history if item.get("video_id")][-max_videos:]
    if not recent_uploads:
        logger.info("No previous uploads found in history; skipping comment fetch.")
        return []

    collected: list[dict[str, str]] = []
    for item in reversed(recent_uploads):
        video_id = item["video_id"]
        title = item.get("title", video_id)
        try:
            response = (
                youtube.commentThreads()
                .list(
                    part="snippet",
                    videoId=video_id,
                    maxResults=max_comments_per_video,
                    order="time",
                    textFormat="plainText",
                )
                .execute()
            )
        except HttpError as exc:
            status = getattr(exc.resp, "status", None)
            if status == 403:
                logger.warning(
                    "Skipping comments for %s (%s): HTTP 403 (%s). "
                    "If this is a scope error, add youtube.force-ssl in scripts/yt_auth.py "
                    "and regenerate YT_REFRESH_TOKEN; comments may also be disabled on the video.",
                    video_id,
                    title,
                    exc.reason,
                )
            elif status == 404:
                logger.warning("Video %s (%s) not found when fetching comments.", video_id, title)
            else:
                logger.warning(
                    "Failed to fetch comments for %s (%s): %s", video_id, title, exc
                )
            continue

        for thread in response.get("items", []):
            snippet = thread.get("snippet", {}).get("topLevelComment", {}).get("snippet", {})
            text = (snippet.get("textDisplay") or "").strip()
            if not text:
                continue
            collected.append(
                {
                    "video_title": title,
                    "author": snippet.get("authorDisplayName", "listener"),
                    "text": text[:300],
                }
            )

    logger.info(
        "Fetched %d viewer comment(s) across %d upload(s).",
        len(collected),
        len(recent_uploads),
    )
    return collected


def select_poetic_keywords(
    keywords_bank: list[str],
    history: list[dict[str, Any]],
    count_range: tuple[int, int] = (3, 4),
    history_window: int = 3,
    count: int | None = None,
) -> list[str]:
    """Randomly pick fresh keywords, skipping words used in the last N history entries."""
    recent_used: set[str] = set()
    window = history[-history_window:] if history_window > 0 else []
    for entry in window:
        raw_keywords = entry.get("keywords") or []
        if isinstance(raw_keywords, list):
            for word in raw_keywords:
                if isinstance(word, str) and word.strip():
                    recent_used.add(word.strip().lower())

    available = [w for w in keywords_bank if w.lower() not in recent_used]
    low, high = count_range
    target = count if count is not None else random.randint(low, high)
    if len(available) < target:
        available = list(keywords_bank)
    return random.sample(available, k=min(target, len(available)))


def sanitize_lyria_lyrics(lyrics: str, mode: str = "romanized") -> str:
    """Clean lyrics for clearer Lyria vocal pronunciation while preserving [Section] tags.

    In 'devanagari' mode, Latin apostrophe/period regexes are bypassed so native script
    and danda punctuation are never altered. In 'romanized' mode, intra-word syllable
    hyphens (e.g. 'kha-mo-shi') are joined so the singer phrases words smoothly.
    """
    is_devanagari = mode.strip().lower() == "devanagari"
    cleaned_lines: list[str] = []
    for raw_line in lyrics.splitlines():
        line = raw_line.strip()
        if not line:
            cleaned_lines.append("")
            continue
        if line.startswith("[") and line.endswith("]"):
            cleaned_lines.append(line)
            continue
        if is_devanagari:
            cleaned_lines.append(re.sub(r"\s{2,}", " ", line).strip())
            continue
        line = re.sub(r"(?<=\w)['’`](?=\w)", "", line)
        if mode.strip().lower() == "romanized":
            line = re.sub(r"(?<=[A-Za-z])-(?=[A-Za-z])", "", line)
        trailing_dots = ""
        if line.endswith("..."):
            trailing_dots = "..."
            line = line[:-3]
        elif line.endswith("."):
            line = line[:-1]
        line = re.sub(r"\.\s+", ", ", line)
        line = re.sub(r"\s*,\s*,+", ", ", line)
        line = re.sub(r"\s{2,}", " ", line).strip()
        cleaned_lines.append(f"{line}{trailing_dots}")
    return "\n".join(cleaned_lines).strip()


def ensure_vocal_diction_tag(music_prompt: str, diction_tag: str) -> str:
    """Append explicit Hindi/South Asian vocal diction cues if not already present."""
    prompt = music_prompt.strip()
    tag = diction_tag.strip()
    if not tag:
        return prompt
    if "no western accent" in prompt.lower() or "clear hindi vocal diction" in prompt.lower():
        return prompt
    if not prompt:
        return tag
    return f"{prompt.rstrip('. ')}. {tag}"


def ensure_music_prompt_style(plan: TrackPlan, config: ChannelConfig) -> str:
    """Ensure auto-generated Lyria prompts specify BPM and vocal diction cues."""
    prompt = plan.music_prompt.strip()
    bpm_min, bpm_max = config.bpm_range
    if not prompt:
        prompt = f"{bpm_min}–{bpm_max} BPM modern Hindi indie-pop and contemporary pop-R&B."
    elif not re.search(r"\b\d{2,3}\s*bpm\b", prompt, flags=re.IGNORECASE):
        prompt = f"{prompt.rstrip('. ')}. Tempo: {bpm_min}–{bpm_max} BPM."
    return ensure_vocal_diction_tag(prompt, config.vocal_diction_tag)


def _apply_plan_overrides(plan: TrackPlan, overrides: dict[str, Any]) -> TrackPlan:
    """Apply explicit one-shot field overrides from queue/next_track.json deterministically."""
    if overrides.get("track_title"):
        plan.track_title = str(overrides["track_title"]).strip()
    if overrides.get("theme"):
        plan.theme = str(overrides["theme"]).strip()
    if overrides.get("genre"):
        plan.genre = str(overrides["genre"]).strip()
    if overrides.get("tempo_bpm") is not None:
        plan.tempo_bpm = int(overrides["tempo_bpm"])
    if overrides.get("mood"):
        plan.mood = str(overrides["mood"]).strip()
    if overrides.get("lyrics"):
        plan.lyrics = str(overrides["lyrics"]).strip()
    if overrides.get("lyria_lyrics"):
        plan.lyria_lyrics = str(overrides["lyria_lyrics"]).strip()
    if overrides.get("featured_lyrics"):
        plan.featured_lyrics = [str(line).strip() for line in overrides["featured_lyrics"] if str(line).strip()]
    if overrides.get("music_prompt"):
        plan.music_prompt = str(overrides["music_prompt"]).strip()
    if overrides.get("youtube_title"):
        plan.youtube_title = str(overrides["youtube_title"]).strip()
    if overrides.get("description_hook"):
        plan.description_hook = str(overrides["description_hook"]).strip()
    if overrides.get("hashtags"):
        plan.hashtags = [str(h).strip() for h in overrides["hashtags"] if str(h).strip()]
    if overrides.get("tags"):
        plan.tags = [str(t).strip() for t in overrides["tags"] if str(t).strip()]
    return plan


def generate_track_plan(
    history: list[dict[str, Any]],
    comments: list[dict[str, str]],
    config: ChannelConfig,
    lyrics_system_template: str,
    music_prompt_template: str,
    description_template: str,
    keywords_bank: list[str],
    overrides: dict[str, Any] | None = None,
) -> TrackPlan:
    """Call the configured Gemini text model via standard generate_content with 429 backoff."""
    api_key = require_env("GEMINI_API_KEY")
    text_model = resolve_text_model(config)
    overrides = overrides or {}
    bpm_min, bpm_max = config.bpm_range

    selected_genre = str(overrides.get("genre") or random.choice(config.genre_pool)).strip()
    if overrides.get("keywords") and isinstance(overrides["keywords"], list):
        chosen_keywords = [str(w).strip() for w in overrides["keywords"] if str(w).strip()]
    else:
        chosen_keywords = select_poetic_keywords(
            keywords_bank=keywords_bank,
            history=history,
            count_range=config.keywords_per_track_range,
            history_window=config.keyword_history_window,
        )

    logger.info(
        "Selected genre='%s' | bpm_range=%s | keywords=%s",
        selected_genre,
        f"{bpm_min}-{bpm_max}",
        ", ".join(chosen_keywords),
    )

    lyria_lyric_mode = str(
        overrides.get("lyria_lyric_mode") or config.lyria_lyric_mode or "romanized"
    ).strip().lower()
    if lyria_lyric_mode not in {"romanized", "devanagari", "phonetic"}:
        lyria_lyric_mode = "romanized"

    system_instruction = _render_template(
        lyrics_system_template,
        {
            "channel_name": config.channel_name,
            "bpm_min": bpm_min,
            "bpm_max": bpm_max,
            "genre": selected_genre,
            "lyria_lyric_mode": lyria_lyric_mode,
        },
    )

    music_direction = _render_template(
        music_prompt_template,
        {
            "channel_name": config.channel_name,
            "bpm_min": bpm_min,
            "bpm_max": bpm_max,
            "genre": selected_genre,
        },
    )

    recent_entries = history[-10:]
    if recent_entries:
        history_block = "\n".join(
            f"- Title: {entry.get('title', 'N/A')} | Theme: {entry.get('theme', 'N/A')} | "
            f"Keywords: {', '.join(entry.get('keywords') or []) or 'N/A'}"
            for entry in recent_entries
        )
    else:
        history_block = "- (None yet — this is the debut automated release.)"

    if comments:
        comments_block = "\n".join(
            f"- On \"{c['video_title']}\" ({c['author']}): {c['text']}"
            for c in comments
        )
    else:
        comments_block = (
            f"- (No viewer comments available yet — follow the core {config.channel_name} aesthetic.)"
        )

    override_lines: list[str] = []
    for key in ("track_title", "theme", "mood", "genre", "tempo_bpm", "extra_instructions"):
        if overrides.get(key) is not None:
            override_lines.append(f"- {key}: {overrides[key]}")
    override_block = ""
    if override_lines:
        override_block = (
            "\n\nONE-SHOT OVERRIDES FOR THIS RELEASE (follow strictly):\n"
            + "\n".join(override_lines)
        )

    required_tags_str = ", ".join(config.required_hashtags)
    title_hook = random.choice(config.youtube_title_hooks) if config.youtube_title_hooks else ""
    title_rule = (
        f"- youtube_title: use exact format '{{track_title}} | {config.channel_name} | {title_hook} | Official Audio' (under 95 chars).\n"
        if title_hook
        else f"- youtube_title: use exact format '{{track_title}} | {config.channel_name} | Official Audio' (under 95 chars).\n"
    )
    prompt = (
        f"Plan today's new single for {config.channel_name}.\n\n"
        f"TARGET GENRE: {selected_genre}\n"
        f"TARGET BPM RANGE: {bpm_min}–{bpm_max} BPM\n"
        f"FRESH POETIC KEYWORDS TO WEAVE NATURALLY INTO THE LYRICS: {', '.join(chosen_keywords)}\n"
        f"{override_block}\n\n"
        "RECENT UPLOADS (avoid repeating titles, metaphors, hooks, or themes):\n"
        f"{history_block}\n\n"
        "RECENT VIEWER COMMENTS (adapt mood/instrumentation/story subtly when relevant):\n"
        f"{comments_block}\n\n"
        "Generate complete structured metadata:\n"
        "- track_title: short, poetic song title ONLY — STRICTLY 1 or 2 words (never 3 or more words; e.g., 'Khamoshi', 'Adhoora Khat').\n"
        f"{title_rule}"
        "- keywords: return the exact selected keywords above.\n"
        f"- genre: '{selected_genre}' (unless overridden above).\n"
        f"- tempo_bpm: integer strictly within {bpm_min}–{bpm_max} (unless overridden above).\n"
        "- mood: crisp mood description (3-6 words).\n"
        "- lyrics: clean, readable Hinglish lyrics incorporating all selected keywords naturally, "
        "with a catchy 2-line hook in [Chorus] (6-9 syllables/line for 88-95 BPM, 8-12 for 95-105 BPM).\n"
        f"- lyria_lyrics: exact same song formatted for Lyria AI vocals in '{lyria_lyric_mode}' mode "
        "(romanized: clean natural Hinglish with NO hyphens inside words, e.g. 'Raat bhar teri yaad aati hai'; "
        "devanagari: pure Devanagari script with English [Verse]/[Chorus] tags; "
        "no English filler words inside sung lines, no apostrophes inside words, commas for mid-line pauses).\n"
        "- featured_lyrics: exactly 4 poetic lines lifted directly from lyrics.\n"
        f"- description_hook: fresh 2-3 sentence opening hook starting with: "
        f"\"Listen to \\\"{{track_title}}\\\" by {config.channel_name} — a smooth, modern romantic "
        "Hindi indie-pop & R&B song\" followed by track-specific atmosphere.\n"
        f"- hashtags: 5-6 relevant hashtags always including {required_tags_str}, and "
        "#{TrackTitleNoSpaces}.\n"
        f"- music_prompt: follow this direction closely — {music_direction}"
    )

    # Disable SDK-internal retry loop so our bounded 429 exponential backoff controls retries.
    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(
            retry_options=types.HttpRetryOptions(attempts=1),
        ),
    )

    gen_config = types.GenerateContentConfig(
        system_instruction=system_instruction,
        response_mime_type="application/json",
        response_schema=TrackPlan,
    )

    logger.info("Generating track plan with model '%s' (generate_content)...", text_model)
    response = None
    for attempt in range(MAX_GEMINI_RETRIES + 1):
        try:
            response = client.models.generate_content(
                model=text_model,
                contents=prompt,
                config=gen_config,
            )
            break
        except APIError as exc:
            is_rate_limit = getattr(exc, "code", None) == 429 or "RESOURCE_EXHAUSTED" in str(exc)
            if not is_rate_limit or attempt >= MAX_GEMINI_RETRIES:
                raise
            delay = min(
                GEMINI_BACKOFF_MAX_SECONDS,
                GEMINI_BACKOFF_BASE_SECONDS * (2 ** attempt) + random.uniform(0, 1),
            )
            logger.warning(
                "Rate limited (429) by '%s'; retrying in %.1fs (%d/%d)...",
                text_model,
                delay,
                attempt + 1,
                MAX_GEMINI_RETRIES,
            )
            time.sleep(delay)

    if response is None:
        raise RuntimeError(f"Model '{text_model}' failed without returning a response.")

    if response.parsed is not None and isinstance(response.parsed, TrackPlan):
        plan = response.parsed
    elif response.text:
        plan = TrackPlan.model_validate_json(response.text)
    else:
        raise RuntimeError(f"Model '{text_model}' returned an empty response.")

    plan.keywords = chosen_keywords
    plan = _apply_plan_overrides(plan, overrides)
    if overrides.get("lyria_lyrics"):
        plan.lyria_lyrics = sanitize_lyria_lyrics(plan.lyria_lyrics)
    elif plan.lyria_lyrics:
        plan.lyria_lyrics = sanitize_lyria_lyrics(plan.lyria_lyrics)
    else:
        plan.lyria_lyrics = sanitize_lyria_lyrics(plan.lyrics)

    if not overrides.get("music_prompt"):
        plan.music_prompt = ensure_music_prompt_style(plan, config)
    plan.seo_description = format_youtube_description(
        plan,
        config=config,
        description_template=description_template,
        audio_duration_sec=None,
    )
    return plan


def generate_audio_track(
    track_id: str,
    music_prompt: str,
    lyrics: str,
    lyria_model: str,
    output_path: Path | None = None,
) -> Path:
    """Generate a WAV track using Gemini/Lyria and save it to build/<id>.wav.

    If build/<id>.wav already exists and is non-empty, generation is skipped so
    retries never re-bill the audio model.
    """
    wav_path = output_path or (BUILD_DIR / f"{track_id}.wav")
    wav_path.parent.mkdir(parents=True, exist_ok=True)

    if wav_path.exists() and wav_path.stat().st_size > 0:
        logger.info(
            "Audio file already exists at %s (%d bytes); skipping Lyria call.",
            wav_path,
            wav_path.stat().st_size,
        )
        return wav_path

    api_key = require_env("GEMINI_API_KEY")
    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(api_version="v1beta", timeout=300_000),
    )

    full_prompt = (
        f"{music_prompt.strip()}\n\n"
        "Original Hindi/Hinglish lyrics to perform:\n"
        f"{lyrics.strip()}"
    )

    logger.info("Generating audio track %s with model '%s'...", track_id, lyria_model)
    interaction = client.interactions.create(
        model=lyria_model,
        input=full_prompt,
        response_format={"type": "audio", "mime_type": "audio/wav"},
    )

    generated_audio = getattr(interaction, "output_audio", None)
    if not generated_audio or not getattr(generated_audio, "data", None):
        raise RuntimeError(
            f"Lyria model '{lyria_model}' did not return audio data for track {track_id}."
        )

    raw_data = generated_audio.data
    audio_bytes = base64.b64decode(raw_data) if isinstance(raw_data, str) else bytes(raw_data)
    if not audio_bytes:
        raise RuntimeError(f"Decoded audio payload was empty for track {track_id}.")

    tmp_path = wav_path.with_suffix(".tmp.wav")
    tmp_path.write_bytes(audio_bytes)
    tmp_path.replace(wav_path)
    logger.info("Saved generated audio to %s (%d bytes).", wav_path, len(audio_bytes))
    return wav_path


VIDEO_COVER_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}
GIF_COVER_EXTENSIONS = {".gif"}
VALID_VISUALIZER_STYLES = {"waves", "spectrum", "both"}
MODERN_VISUALIZER_STYLES = {"aura", "radial_bars", "silk_rings", "abstract_aura"}
MODERN_VISUALIZER_PALETTES = {"neon", "gold"}
MAX_THUMBNAIL_BYTES = 1_950_000  # Stay safely under YouTube's 2 MB limit.


def select_cover_scene(
    config: ChannelConfig,
    history: list[dict[str, Any]],
    overrides: dict[str, Any],
    avoid_recent: int = 5,
) -> str:
    """Pick a random approved cover scene (flat list or categorized dict), avoiding recent repeats."""
    if overrides.get("cover_scene"):
        return str(overrides["cover_scene"]).strip()

    all_scenes: list[tuple[str, str]] = []
    if isinstance(config.cover_scenes, dict):
        for category, items in config.cover_scenes.items():
            for item in items:
                s = str(item).strip()
                if s:
                    all_scenes.append((category, s))
    else:
        for item in config.cover_scenes:
            s = str(item).strip()
            if s:
                all_scenes.append(("Default", s))

    if not all_scenes:
        return "A wide view of a rainy apartment overlooking a distant midnight city skyline with warm glowing windows."

    recent_used = {
        str(entry["cover_scene"]).strip()
        for entry in history[-avoid_recent:]
        if entry.get("cover_scene")
    }
    available = [pair for pair in all_scenes if pair[1] not in recent_used] or all_scenes
    category, scene = random.choice(available)
    logger.info("Picked cover scene from category '%s' (%d total approved scenes).", category, len(all_scenes))
    return scene


def generate_cover_image(
    track_id: str,
    plan: TrackPlan,
    config: ChannelConfig,
    cover_prompt_template: str,
    scene: str,
    output_path: Path | None = None,
) -> Path:
    """Generate a unique 16:9 cover image via Nano Banana (skipped if cached)."""
    cover_path = output_path or (BUILD_DIR / f"{track_id}_cover.jpg")
    cover_path.parent.mkdir(parents=True, exist_ok=True)

    if cover_path.exists() and cover_path.stat().st_size > 0:
        logger.info(
            "Cover image already exists at %s (%d bytes); skipping image generation.",
            cover_path,
            cover_path.stat().st_size,
        )
        return cover_path

    api_key = require_env("GEMINI_API_KEY")
    image_model = os.getenv("IMAGE_MODEL", "").strip() or config.image_model
    image_size = os.getenv("IMAGE_SIZE", "").strip() or config.image_size

    prompt = _render_template(
        cover_prompt_template,
        {
            "scene": scene.strip(),
            "SCENE": scene.strip(),
            "channel_name": config.channel_name,
            "track_title": plan.track_title,
            "mood": plan.mood,
            "genre": plan.genre,
            "theme": plan.theme,
        },
    )

    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(api_version="v1beta", timeout=180_000),
    )

    logger.info(
        "Generating 16:9 cover image for '%s' with model '%s' (size=%s)...",
        track_id,
        image_model,
        image_size,
    )
    interaction = client.interactions.create(
        model=image_model,
        input=prompt,
        response_format={
            "type": "image",
            "mime_type": "image/jpeg",
            "aspect_ratio": "16:9",
            "image_size": image_size,
        },
    )

    generated_image = getattr(interaction, "output_image", None)
    if not generated_image or not getattr(generated_image, "data", None):
        raise RuntimeError(
            f"Image model '{image_model}' did not return image data for track {track_id}."
        )

    raw_data = generated_image.data
    img_bytes = base64.b64decode(raw_data) if isinstance(raw_data, str) else bytes(raw_data)
    if not img_bytes:
        raise RuntimeError(f"Decoded image payload was empty for track {track_id}.")

    tmp_path = cover_path.with_suffix(".tmp.jpg")
    tmp_path.write_bytes(img_bytes)
    tmp_path.replace(cover_path)
    logger.info("Saved generated cover image to %s (%d bytes).", cover_path, len(img_bytes))
    return cover_path


def _prepare_thumbnail_file(image_path: Path) -> Path:
    """Ensure thumbnail is a JPEG under YouTube's 2 MB limit (1280x720)."""
    if image_path.suffix.lower() in {".jpg", ".jpeg"} and image_path.stat().st_size <= MAX_THUMBNAIL_BYTES:
        return image_path
    thumb_path = image_path.with_name(f"{image_path.stem}_thumb.jpg")
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(image_path),
        "-vf",
        "scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2:color=black",
        "-q:v",
        "3",
        str(thumb_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"ffmpeg failed preparing thumbnail: {res.stderr[-1000:]}")
    return thumb_path


def upload_thumbnail(youtube: Any, video_id: str, image_path: Path) -> None:
    """Upload a custom YouTube thumbnail (best-effort; never fails the main video upload)."""
    try:
        ready_path = _prepare_thumbnail_file(image_path)
        media = MediaFileUpload(str(ready_path), mimetype="image/jpeg", resumable=False)
        youtube.thumbnails().set(videoId=video_id, media_body=media).execute()
        logger.info("Uploaded custom thumbnail for video %s from %s.", video_id, ready_path)
    except Exception as exc:
        logger.warning("Skipping custom thumbnail upload for %s: %s", video_id, exc)


def _build_visualizer_filter(
    style: str,
    w: int,
    h: int,
    bg_hex: str,
    fps: int = 30,
    logo_size: int = 0,
    logo_margin: int = 40,
) -> str:
    """Build an ffmpeg filter_complex combining a still cover, live synthesizer, and optional logo."""
    viz_w = min(1220, int(w * 0.64)) if logo_size > 0 else min(1320, int(w * 0.68))
    wave_color = bg_hex.replace("#", "0x")
    style = style if style in VALID_VISUALIZER_STYLES else "waves"

    base_video = (
        f"[0:v]scale={w}:{h}:force_original_aspect_ratio=decrease,"
        f"setsar=1,format=rgba[fg];"
        f"color=c={wave_color}:s={w}x{h}:r={fps}[bg];"
        f"[bg][fg]overlay=(W-w)/2:(H-h)/2:format=auto:shortest=1[base];"
    )

    if logo_size > 0:
        logo_chain = (
            f";[2:v]scale={logo_size}:{logo_size}:flags=lanczos,format=rgba[logo];"
            f"[pre_logo][logo]overlay=W-w-{logo_margin}:H-h-{logo_margin}:format=auto,"
            f"fps={fps},format=yuv420p[v]"
        )
        out_label = "[pre_logo]"
    else:
        logo_chain = ""
        out_label = f",fps={fps},format=yuv420p[v]"

    if style == "spectrum":
        return (
            f"{base_video}"
            f"[1:a]aresample=48000,asplit=2[aout][aviz];"
            f"[aviz]showfreqs=s={viz_w}x170:mode=bar:ascale=cbrt:fscale=log:"
            f"colors={wave_color}|0xC7A6FF:win_size=2048[spec];"
            f"[base][spec]overlay=(W-w)/2:H-210:format=auto{out_label}{logo_chain}"
        )
    if style == "both":
        return (
            f"{base_video}"
            f"[1:a]aresample=48000,asplit=3[aout][aspec][awave];"
            f"[aspec]showfreqs=s={viz_w}x170:mode=bar:ascale=cbrt:fscale=log:"
            f"colors=0xC7A6FF@0.6|{wave_color}@0.7:win_size=2048[spec];"
            f"[awave]showwaves=s={viz_w}x130:mode=cline:rate={fps}:colors={wave_color}:scale=sqrt[wave];"
            f"[base][spec]overlay=(W-w)/2:H-210:format=auto[tmp];"
            f"[tmp][wave]overlay=(W-w)/2:H-190:format=auto{out_label}{logo_chain}"
        )
    # Default: crisp glowing center-line waveform (no hard box edge).
    return (
        f"{base_video}"
        f"[1:a]aresample=48000,asplit=2[aout][awave];"
        f"[awave]showwaves=s={viz_w}x150:mode=cline:rate={fps}:colors={wave_color}:scale=sqrt[wave];"
        f"[base][wave]overlay=(W-w)/2:H-200:format=auto{out_label}{logo_chain}"
    )


def render_video(
    wav_path: Path,
    output_mp4_path: Path,
    cover_path: Path,
    config: ChannelConfig,
    logo_path: Path | None = None,
) -> Path:
    """Render cover image, animated GIF, or looping video onto a 1920x1080 canvas with WAV audio."""
    if not cover_path.exists():
        raise FileNotFoundError(f"Cover asset not found: {cover_path}")
    if not wav_path.exists():
        raise FileNotFoundError(f"Audio WAV not found: {wav_path}")

    output_mp4_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_mp4_path = output_mp4_path.with_suffix(".tmp.mp4")

    ext = cover_path.suffix.lower()
    ffmpeg_bg_color = config.canvas_bg_hex.replace("#", "0x")
    w, h = config.canvas_width, config.canvas_height
    audio_duration_sec = get_audio_duration_seconds(wav_path)
    duration_args = ["-t", f"{audio_duration_sec:.3f}"] if audio_duration_sec else []

    active_logo = logo_path if (logo_path and logo_path.exists()) else None
    logo_input = ["-i", str(active_logo)] if active_logo else []
    logo_sz = max(24, int(config.logo_size_px)) if active_logo else 0
    logo_margin = max(0, int(config.logo_margin_px))

    if ext in VIDEO_COVER_EXTENSIONS:
        # Looping video covers (like assets/cover_base.mp4) already carry baked-in branding;
        # avoid stamping a duplicate logo on top of them.
        vf = (
            f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
            f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color={ffmpeg_bg_color},"
            f"setsar=1,format=yuv420p"
        )
        cmd = [
            "ffmpeg",
            "-y",
            "-stream_loop",
            "-1",
            "-i",
            str(cover_path),
            "-i",
            str(wav_path),
            "-vf",
            vf,
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "21",
            "-pix_fmt",
            "yuv420p",
            "-color_range",
            "tv",
            "-c:a",
            "aac",
            "-b:a",
            "320k",
            "-ar",
            "48000",
            *duration_args,
            "-shortest",
            "-movflags",
            "+faststart",
            str(tmp_mp4_path),
        ]
        mode = "looping video"
    elif ext in GIF_COVER_EXTENSIONS:
        if active_logo:
            filter_complex = (
                f"[0:v]scale={w}:{h}:force_original_aspect_ratio=decrease,"
                f"setsar=1,format=rgba[fg];"
                f"color=c={ffmpeg_bg_color}:s={w}x{h}:r=24[bg];"
                f"[bg][fg]overlay=(W-w)/2:(H-h)/2:format=auto:shortest=1[base];"
                f"[2:v]scale={logo_sz}:{logo_sz}:flags=lanczos,format=rgba[logo];"
                f"[base][logo]overlay=W-w-{logo_margin}:H-h-{logo_margin}:format=auto,format=yuv420p[v]"
            )
        else:
            filter_complex = (
                f"[0:v]scale={w}:{h}:force_original_aspect_ratio=decrease,"
                f"setsar=1,format=rgba[fg];"
                f"color=c={ffmpeg_bg_color}:s={w}x{h}:r=24[bg];"
                f"[bg][fg]overlay=(W-w)/2:(H-h)/2:format=auto:shortest=1,format=yuv420p[v]"
            )
        cmd = [
            "ffmpeg",
            "-y",
            "-ignore_loop",
            "0",
            "-i",
            str(cover_path),
            "-i",
            str(wav_path),
            *logo_input,
            "-filter_complex",
            filter_complex,
            "-map",
            "[v]",
            "-map",
            "1:a:0",
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "21",
            "-pix_fmt",
            "yuv420p",
            "-color_range",
            "tv",
            "-c:a",
            "aac",
            "-b:a",
            "320k",
            "-ar",
            "48000",
            *duration_args,
            "-shortest",
            "-movflags",
            "+faststart",
            str(tmp_mp4_path),
        ]
        mode = "animated GIF" + (" + logo" if active_logo else "")
    else:
        viz_override = os.getenv("ENABLE_VISUALIZER", "").strip().lower()
        use_visualizer = (
            viz_override in {"1", "true", "yes"}
            if viz_override in {"1", "true", "yes", "0", "false", "no"}
            else config.enable_visualizer
        )
        if use_visualizer:
            fps = 30
            viz_style = (
                os.getenv("VISUALIZER_STYLE", "").strip().lower()
                or config.visualizer_style.strip().lower()
            )
            viz_palette = (
                os.getenv("VISUALIZER_PALETTE", "").strip().lower()
                or config.visualizer_palette.strip().lower()
            )
            if viz_style == "random":
                viz_style = random.choice(sorted(MODERN_VISUALIZER_STYLES))
            if viz_palette == "random":
                viz_palette = random.choice(sorted(MODERN_VISUALIZER_PALETTES))
            if viz_palette not in MODERN_VISUALIZER_PALETTES:
                viz_palette = "neon"

            if viz_style in MODERN_VISUALIZER_STYLES:
                try:
                    import render_aura_viz

                    logger.info(
                        "Rendering 2x-supersampled modern visualizer (style='%s', palette='%s', cover=%s)...",
                        viz_style,
                        viz_palette,
                        cover_path,
                    )
                    return render_aura_viz.render_visualizer_video(
                        wav_path=wav_path,
                        bg_image_path=cover_path,
                        output_mp4=output_mp4_path,
                        logo_path=active_logo,
                        style=viz_style,
                        palette=viz_palette,
                        width=w,
                        height=h,
                        fps=fps,
                    )
                except ImportError as exc:
                    logger.warning(
                        "Modern visualizer dependencies missing (%s); falling back to ffmpeg 'waves'.",
                        exc,
                    )
                    viz_style = "waves"

            filter_complex = _build_visualizer_filter(
                style=viz_style,
                w=w,
                h=h,
                bg_hex=config.canvas_bg_hex,
                fps=fps,
                logo_size=logo_sz,
                logo_margin=logo_margin,
            )
            cmd = [
                "ffmpeg",
                "-y",
                "-loop",
                "1",
                "-framerate",
                str(fps),
                "-i",
                str(cover_path),
                "-i",
                str(wav_path),
                *logo_input,
                "-filter_complex",
                filter_complex,
                "-map",
                "[v]",
                "-map",
                "[aout]",
                "-c:v",
                "libx264",
                "-preset",
                "fast",
                "-crf",
                "21",
                "-pix_fmt",
                "yuv420p",
                "-color_range",
                "tv",
                "-c:a",
                "aac",
                "-b:a",
                "320k",
                "-ar",
                "48000",
                *duration_args,
                "-shortest",
                "-movflags",
                "+faststart",
                str(tmp_mp4_path),
            ]
            mode = (
                f"still image + {viz_style if viz_style in VALID_VISUALIZER_STYLES else 'waves'} synthesizer"
                + (" + logo" if active_logo else "")
            )
        else:
            if active_logo:
                filter_complex = (
                    f"[0:v]scale={w}:{h}:force_original_aspect_ratio=decrease,"
                    f"setsar=1,format=rgba[fg];"
                    f"color=c={ffmpeg_bg_color}:s={w}x{h}:r=2[bg];"
                    f"[bg][fg]overlay=(W-w)/2:(H-h)/2:format=auto:shortest=1[base];"
                    f"[2:v]scale={logo_sz}:{logo_sz}:flags=lanczos,format=rgba[logo];"
                    f"[base][logo]overlay=W-w-{logo_margin}:H-h-{logo_margin}:format=auto,format=yuv420p[v]"
                )
            else:
                filter_complex = (
                    f"[0:v]scale={w}:{h}:force_original_aspect_ratio=decrease,"
                    f"setsar=1,format=rgba[fg];"
                    f"color=c={ffmpeg_bg_color}:s={w}x{h}:r=2[bg];"
                    f"[bg][fg]overlay=(W-w)/2:(H-h)/2:format=auto:shortest=1,format=yuv420p[v]"
                )
            cmd = [
                "ffmpeg",
                "-y",
                "-loop",
                "1",
                "-framerate",
                "2",
                "-i",
                str(cover_path),
                "-i",
                str(wav_path),
                *logo_input,
                "-filter_complex",
                filter_complex,
                "-map",
                "[v]",
                "-map",
                "1:a:0",
                "-c:v",
                "libx264",
                "-tune",
                "stillimage",
                "-preset",
                "medium",
                "-crf",
                "20",
                "-r",
                "2",
                "-c:a",
                "aac",
                "-b:a",
                "320k",
                "-ar",
                "48000",
                "-shortest",
                "-movflags",
                "+faststart",
                str(tmp_mp4_path),
            ]
            mode = "still image" + (" + logo" if active_logo else "")

    logger.info("Rendering video to %s with ffmpeg (%s: %s)...", output_mp4_path, mode, cover_path)
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        if tmp_mp4_path.exists():
            tmp_mp4_path.unlink(missing_ok=True)
        raise RuntimeError(
            f"ffmpeg failed with exit code {result.returncode}:\n{result.stderr[-2000:]}"
        )

    tmp_mp4_path.replace(output_mp4_path)
    logger.info(
        "Rendered video %s (%d bytes).", output_mp4_path, output_mp4_path.stat().st_size
    )
    return output_mp4_path


def _sanitize_tags(tags: list[str]) -> list[str]:
    """Ensure YouTube tags stay within the 500-char aggregate API limit."""
    cleaned: list[str] = []
    seen: set[str] = set()
    total_chars = 0
    for tag in tags:
        t = re.sub(r"^#+", "", tag.strip())
        if not t or t.lower() in seen:
            continue
        projected = total_chars + len(t) + (1 if cleaned else 0)
        if projected > 480:
            break
        seen.add(t.lower())
        cleaned.append(t)
        total_chars = projected
    return cleaned


def upload_video(
    youtube: Any,
    mp4_path: Path,
    plan: TrackPlan,
    config: ChannelConfig,
    privacy_status: str,
    contains_synthetic_media: bool,
) -> dict[str, Any]:
    """Upload the rendered MP4 to YouTube with retries and AI disclosure."""
    title = plan.youtube_title.strip()[:100]
    body = {
        "snippet": {
            "title": title,
            "description": plan.seo_description.strip()[:5000],
            "tags": _sanitize_tags(plan.tags),
            "categoryId": str(config.category_id),
            "defaultLanguage": config.default_language,
        },
        "status": {
            "privacyStatus": privacy_status,
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": contains_synthetic_media,
        },
    }

    media = MediaFileUpload(
        str(mp4_path),
        mimetype="video/mp4",
        chunksize=10 * 1024 * 1024,
        resumable=True,
    )

    request = youtube.videos().insert(
        part="snippet,status",
        body=body,
        media_body=media,
    )

    response = None
    attempt = 0
    logger.info(
        "Uploading %s as %s (containsSyntheticMedia=%s, '%s')...",
        mp4_path,
        privacy_status,
        contains_synthetic_media,
        title,
    )
    while response is None:
        try:
            status, response = request.next_chunk()
            if status:
                logger.info("Upload progress: %.1f%%", status.progress() * 100)
        except HttpError as exc:
            if exc.resp.status in RETRIABLE_STATUS_CODES and attempt < MAX_UPLOAD_RETRIES:
                attempt += 1
                wait = min(60.0, (2 ** attempt) + random.uniform(0, 1))
                logger.warning(
                    "Transient HTTP %s during upload; retrying in %.1fs (%d/%d)...",
                    exc.resp.status,
                    wait,
                    attempt,
                    MAX_UPLOAD_RETRIES,
                )
                time.sleep(wait)
                continue
            raise
        except OSError as exc:
            if attempt < MAX_UPLOAD_RETRIES:
                attempt += 1
                wait = min(60.0, (2 ** attempt) + random.uniform(0, 1))
                logger.warning(
                    "Network error during upload (%s); retrying in %.1fs (%d/%d)...",
                    exc,
                    wait,
                    attempt,
                    MAX_UPLOAD_RETRIES,
                )
                time.sleep(wait)
                continue
            raise

    video_id = response.get("id")
    logger.info("Upload complete! Video ID: %s (https://youtu.be/%s)", video_id, video_id)
    return response


def slugify_track_id(title: str) -> str:
    now = datetime.now(timezone.utc).strftime("%Y%m%d")
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:32] or "track"
    return f"{now}-{slug}"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Amyai daily YouTube music agent.")
    parser.add_argument(
        "--track-id",
        default="",
        help="Optional explicit build/<id> identifier (reuses cached JSON/WAV/MP4 when present).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Generate plan, audio, and video locally without uploading or updating history.json.",
    )
    parser.add_argument(
        "--style",
        default="",
        help="Optional music style key from config/channel.json music_styles (e.g. indie_pop, romantic_ballad, random).",
    )
    parser.add_argument(
        "--skip-audio",
        action="store_true",
        help="Stop after generating the Gemini song plan JSON (no Lyria call, no ffmpeg, no upload).",
    )
    parser.add_argument(
        "--audio-only",
        action="store_true",
        help="Generate song plan JSON and Lyria WAV audio only (skips cover image, video render, and upload).",
    )
    return parser.parse_args()


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    args = parse_args()

    config = load_channel_config(CHANNEL_CONFIG_PATH)
    lyrics_system_template = load_prompt_file(LYRICS_SYSTEM_PROMPT_PATH)
    description_template = load_prompt_file(DESCRIPTION_TEMPLATE_PATH)
    keywords_bank = load_keywords(KEYWORDS_PATH)

    # Resolve configurable music style template (CLI --style > config.music_style).
    requested_style = args.style.strip() or str(config.music_style or "").strip()
    selected_style_name = "default"
    selected_music_path = MUSIC_PROMPT_PATH
    if config.music_styles and requested_style:
        if requested_style.lower() == "random":
            selected_style_name = random.choice(list(config.music_styles.keys()))
            selected_music_path = ROOT_DIR / config.music_styles[selected_style_name]
        elif requested_style in config.music_styles:
            selected_style_name = requested_style
            selected_music_path = ROOT_DIR / config.music_styles[requested_style]
        elif (ROOT_DIR / requested_style).exists():
            selected_style_name = Path(requested_style).stem
            selected_music_path = ROOT_DIR / requested_style
    music_prompt_template = load_prompt_file(selected_music_path)
    logger.info("Using music style '%s' (%s).", selected_style_name, selected_music_path.name)
    cli_track_id = args.track_id.strip() or os.getenv("TRACK_ID", "").strip()

    inbox_audio_path: Path | None = None
    inbox_sidecars: list[Path] = []
    inbox_overrides: dict[str, Any] = {}
    if not cli_track_id:
        inbox_audio_path = find_next_inbox_audio(INBOX_DIR)
        if inbox_audio_path:
            inbox_overrides, inbox_sidecars = load_inbox_sidecar(inbox_audio_path)
            logger.info(
                "Detected inbox audio file: %s (sidecars: %s).",
                inbox_audio_path,
                ", ".join(p.name for p in inbox_sidecars) or "none",
            )

    overrides: dict[str, Any] = {**inbox_overrides} if inbox_audio_path else {}

    verbatim_description = str(overrides.get("description") or "").strip()

    if overrides:
        logger.info(
            "Active inbox sidecar overrides (keys: %s).",
            ", ".join(sorted(overrides.keys())),
        )

    history = load_history(HISTORY_PATH)
    logger.info("Loaded %d historical track(s) from %s.", len(history), HISTORY_PATH)

    youtube = None
    if not args.skip_audio and not args.audio_only and (not args.dry_run or config.fetch_comments):
        youtube = build_youtube_client()

    inbox_track_id = ""
    if inbox_audio_path:
        inbox_track_id = str(overrides.get("track_id") or "").strip() or slugify_track_id(inbox_audio_path.stem)

    explicit_track_id = cli_track_id or inbox_track_id
    BUILD_DIR.mkdir(parents=True, exist_ok=True)

    reusing_plan = False
    if explicit_track_id and not inbox_audio_path:
        cached_plan_path = BUILD_DIR / f"{explicit_track_id}.json"
        if cached_plan_path.exists() and cached_plan_path.stat().st_size > 0:
            plan = TrackPlan.model_validate_json(cached_plan_path.read_text(encoding="utf-8"))
            if override_track_id and override_track_id == explicit_track_id:
                plan = _apply_plan_overrides(plan, overrides)
            track_id = explicit_track_id
            plan_path = cached_plan_path
            reusing_plan = True
            logger.info(
                "Reusing existing track plan from %s (title='%s').",
                plan_path,
                plan.youtube_title,
            )

    if not reusing_plan:
        if inbox_audio_path and verbatim_description:
            track_id = explicit_track_id or slugify_track_id(inbox_audio_path.stem)
            plan = build_direct_plan_from_overrides(overrides, inbox_audio_path.stem, config)
            logger.info(
                "Built direct plan from inbox sidecar for track_id='%s' | title='%s' (skipped Gemini).",
                track_id,
                plan.youtube_title,
            )
        else:
            if inbox_audio_path and not overrides.get("track_title"):
                overrides["track_title"] = _title_from_stem(inbox_audio_path.stem)
            if youtube and config.fetch_comments:
                comments = fetch_recent_comments(youtube, history, max_videos=3)
            else:
                comments = []
                if youtube:
                    logger.info("Comment fetching disabled (fetch_comments=false in config/channel.json).")
            plan = generate_track_plan(
                history=history,
                comments=comments,
                config=config,
                lyrics_system_template=lyrics_system_template,
                music_prompt_template=music_prompt_template,
                description_template=description_template,
                keywords_bank=keywords_bank,
                overrides=overrides,
            )
            track_id = explicit_track_id or slugify_track_id(plan.youtube_title)
            logger.info("Generated plan for track_id='%s' | title='%s'", track_id, plan.youtube_title)
        if verbatim_description:
            plan.seo_description = verbatim_description[:5000]
        plan_path = BUILD_DIR / f"{track_id}.json"
        plan_path.write_text(plan.model_dump_json(indent=2) + "\n", encoding="utf-8")
        logger.info("Saved track plan metadata to %s.", plan_path)

    if args.skip_audio:
        print(plan.model_dump_json(indent=2))
        return 0

    target_wav_path = BUILD_DIR / f"{track_id}.wav"
    if inbox_audio_path:
        wav_path = convert_audio_to_wav(inbox_audio_path, target_wav_path)
    else:
        lyria_model = resolve_lyria_model(config)
        lyria_prompt = ensure_vocal_diction_tag(plan.music_prompt, config.vocal_diction_tag)
        active_lyric_mode = str(
            overrides.get("lyria_lyric_mode") or config.lyria_lyric_mode or "romanized"
        ).strip().lower()
        lyria_lyrics_input = sanitize_lyria_lyrics(plan.lyria_lyrics or plan.lyrics, mode=active_lyric_mode)
        wav_path = generate_audio_track(
            track_id=track_id,
            music_prompt=lyria_prompt,
            lyrics=lyria_lyrics_input,
            lyria_model=lyria_model,
            output_path=target_wav_path,
        )

    if args.audio_only:
        logger.info("Audio-only complete! Saved WAV to %s (skipped cover image, video render, and upload).", wav_path)
        return 0

    audio_duration_sec = get_audio_duration_seconds(wav_path)
    if audio_duration_sec is not None:
        logger.info(
            "Detected audio duration: %.2fs (%s).",
            audio_duration_sec,
            _format_timestamp(audio_duration_sec),
        )
        if audio_duration_sec < config.min_duration_for_timestamps_sec:
            logger.info(
                "Audio duration %.2fs is under %.0fs; omitting timestamps from description.",
                audio_duration_sec,
                config.min_duration_for_timestamps_sec,
            )
    else:
        logger.warning(
            "Could not detect duration of %s; omitting timestamps from description.", wav_path
        )

    if verbatim_description:
        plan.seo_description = verbatim_description[:5000]
        logger.info("Keeping verbatim custom description from sidecar/override.")
    else:
        plan.seo_description = format_youtube_description(
            plan,
            config=config,
            description_template=description_template,
            audio_duration_sec=audio_duration_sec,
        )
    plan_path.write_text(plan.model_dump_json(indent=2) + "\n", encoding="utf-8")
    logger.info("Updated %s with final description.", plan_path)

    cover_path = resolve_cover_path(config, overrides)
    generated_cover_path: Path | None = None
    selected_cover_scene = ""

    env_gen_cover = os.getenv("GENERATE_COVER_PER_TRACK", "").strip().lower()
    if env_gen_cover in {"1", "true", "yes", "0", "false", "no"}:
        want_generated_cover = env_gen_cover in {"1", "true", "yes"}
    elif "generate_cover_per_track" in overrides:
        want_generated_cover = bool(overrides["generate_cover_per_track"])
    else:
        want_generated_cover = config.generate_cover_per_track

    if want_generated_cover and not overrides.get("cover_image"):
        try:
            cover_prompt_template = load_prompt_file(COVER_PROMPT_PATH)
            selected_cover_scene = select_cover_scene(config, history, overrides)
            logger.info("Selected cover scene: %s", selected_cover_scene)
            generated_cover_path = generate_cover_image(
                track_id=track_id,
                plan=plan,
                config=config,
                cover_prompt_template=cover_prompt_template,
                scene=selected_cover_scene,
                output_path=BUILD_DIR / f"{track_id}_cover.jpg",
            )
            cover_path = generated_cover_path
        except Exception as exc:
            logger.warning(
                "Per-track cover generation failed (%s); falling back to %s.",
                exc,
                cover_path,
            )

    logo_path = resolve_logo_path(config, overrides)
    mp4_path = BUILD_DIR / f"{track_id}.mp4"
    if explicit_track_id and mp4_path.exists() and mp4_path.stat().st_size > 0:
        logger.info(
            "Reusing existing rendered video at %s (%d bytes); skipping ffmpeg.",
            mp4_path,
            mp4_path.stat().st_size,
        )
    else:
        mp4_path = render_video(
            wav_path=wav_path,
            output_mp4_path=mp4_path,
            cover_path=cover_path,
            config=config,
            logo_path=logo_path,
        )

    if args.dry_run:
        logger.info("Dry-run enabled; skipping upload and history update. Output: %s", mp4_path)
        return 0

    privacy_status = resolve_privacy_status(config, overrides)
    contains_synthetic_media = bool(
        overrides["contains_synthetic_media"]
        if "contains_synthetic_media" in overrides
        else config.contains_synthetic_media
    )

    upload_response = upload_video(
        youtube=youtube,
        mp4_path=mp4_path,
        plan=plan,
        config=config,
        privacy_status=privacy_status,
        contains_synthetic_media=contains_synthetic_media,
    )
    video_id = upload_response["id"]

    if config.upload_generated_thumbnail:
        thumb_source = (
            generated_cover_path
            if (generated_cover_path and generated_cover_path.exists())
            else cover_path
        )
        thumb_target = thumb_source
        if thumb_source and thumb_source.exists():
            try:
                from make_thumbnail import render_youtube_thumbnail

                thumb_target = render_youtube_thumbnail(
                    cover_path=thumb_source,
                    title=plan.track_title.strip() or track_id,
                    channel_name=config.channel_name,
                    output_path=BUILD_DIR / f"{track_id}_thumbnail.jpg",
                    subtitle="Official Audio",
                    logo_path=logo_path if (logo_path and logo_path.exists()) else None,
                )
            except Exception as exc:
                logger.warning("Could not render titled thumbnail; falling back to raw cover: %s", exc)
            upload_thumbnail(youtube, video_id, thumb_target)

    entry = {
        "id": track_id,
        "video_id": video_id,
        "url": f"https://youtu.be/{video_id}",
        "title": plan.youtube_title.strip(),
        "theme": plan.theme.strip(),
        "keywords": plan.keywords,
        "song_brief": plan.song_brief.strip(),
        "music_prompt": plan.music_prompt.strip(),
        "tags": _sanitize_tags(plan.tags),
        "privacy_status": privacy_status,
        "contains_synthetic_media": contains_synthetic_media,
        "cover_scene": selected_cover_scene,
        "source": "inbox" if inbox_audio_path else "generated",
        "uploaded_at": datetime.now(timezone.utc).isoformat(),
    }
    history.append(entry)
    save_history(history, HISTORY_PATH)
    logger.info("Appended track %s to %s.", video_id, HISTORY_PATH)

    if inbox_audio_path:
        cleanup_inbox_files([inbox_audio_path, *inbox_sidecars])

    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        logger.exception("Agent run failed: %s", exc)
        sys.exit(1)
