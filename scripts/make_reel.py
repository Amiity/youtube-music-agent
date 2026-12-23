"""Generate a 9:16 vertical Instagram Reel / YouTube Short from a built track.

Automatically scans build/<id>.wav to find the strongest 30-45 second
"slow -> high" emotional buildup and chorus drop (using RMS energy analysis),
cuts cleanly with fade-in/out, renders a crisp 1080x1920 Reel using the
configured cover asset (blurred vertical ambient backdrop + crisp centerpiece
+ subtle live audio waveform), and writes a ready-to-post caption file.

Usage:
    .venv/bin/python scripts/make_reel.py
    .venv/bin/python scripts/make_reel.py --track-id 20261227-adhoora-khat
    .venv/bin/python scripts/make_reel.py --track-id 20261227-adhoora-khat --clip-sec 38
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import random
import re
import struct
import subprocess
import sys
import wave
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
BUILD_DIR = ROOT_DIR / "build"
CONFIG_PATH = ROOT_DIR / "config" / "channel.json"

VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}
GIF_EXTENSIONS = {".gif"}

REEL_WIDTH = 1080
REEL_HEIGHT = 1920
REEL_FPS = 30

logger = logging.getLogger("amyai-reel")


def load_channel_config(path: Path = CONFIG_PATH) -> dict[str, Any]:
    if not path.exists():
        return {"channel_name": "Amyai", "cover_image": "assets/cover_base.MP4"}
    return json.loads(path.read_text(encoding="utf-8"))


def resolve_cover_path(config: dict[str, Any], track_id: str = "") -> Path:
    # Prefer the track's own generated cover image if present so YT + Reel match visually.
    if track_id:
        for ext in (".jpg", ".jpeg", ".png"):
            candidate = BUILD_DIR / f"{track_id}_cover{ext}"
            if candidate.exists() and candidate.stat().st_size > 0:
                return candidate
    raw = str(config.get("cover_image") or "assets/cover_base.MP4").strip()
    p = Path(raw).expanduser()
    return p if p.is_absolute() else (ROOT_DIR / p)


def resolve_logo_path(config: dict[str, Any]) -> Path | None:
    raw = str(config.get("logo_image") or "").strip()
    if not raw:
        return None
    p = Path(raw).expanduser()
    resolved = p if p.is_absolute() else (ROOT_DIR / p)
    return resolved if resolved.exists() else None


def find_latest_track_id(build_dir: Path = BUILD_DIR) -> str:
    wavs = sorted(
        build_dir.glob("*.wav"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not wavs:
        raise FileNotFoundError(f"No .wav files found in {build_dir}")
    return wavs[0].stem


def _decode_rms_via_ffmpeg(wav_path: Path, window_sec: float = 1.0) -> list[float]:
    """Decode any audio format to 16-bit mono PCM via ffmpeg and compute RMS per window."""
    sample_rate = 16000
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-i",
        str(wav_path),
        "-ac",
        "1",
        "-ar",
        str(sample_rate),
        "-f",
        "s16le",
        "-",
    ]
    res = subprocess.run(cmd, capture_output=True, check=False)
    if res.returncode != 0 or not res.stdout:
        raise RuntimeError(f"ffmpeg failed decoding {wav_path}: {res.stderr.decode('utf-8', 'ignore')}")
    return _rms_from_pcm_s16le(res.stdout, sample_rate, window_sec)


def _rms_from_pcm_s16le(raw_pcm: bytes, sample_rate: int, window_sec: float) -> list[float]:
    win_samples = max(1, int(sample_rate * window_sec))
    win_bytes = win_samples * 2
    values: list[float] = []
    for offset in range(0, len(raw_pcm) - win_bytes + 1, win_bytes):
        chunk = raw_pcm[offset : offset + win_bytes]
        samples = struct.unpack(f"<{win_samples}h", chunk)
        mean_sq = sum(s * s for s in samples) / win_samples
        values.append(math.sqrt(mean_sq) / 32768.0)
    return values


def analyze_wav_rms(wav_path: Path, window_sec: float = 1.0) -> list[float]:
    """Return per-window RMS loudness (0.0..1.0) across the track."""
    try:
        with wave.open(str(wav_path), "rb") as wf:
            if wf.getsampwidth() == 2 and wf.getcomptype() == "NONE":
                sample_rate = wf.getframerate()
                channels = wf.getnchannels()
                win_frames = max(1, int(sample_rate * window_sec))
                values: list[float] = []
                while True:
                    frames = wf.readframes(win_frames)
                    if len(frames) < win_frames * channels * 2:
                        break
                    total_samples = win_frames * channels
                    samples = struct.unpack(f"<{total_samples}h", frames)
                    mean_sq = sum(s * s for s in samples) / total_samples
                    values.append(math.sqrt(mean_sq) / 32768.0)
                if values:
                    return values
    except (wave.Error, OSError):
        pass
    return _decode_rms_via_ffmpeg(wav_path, window_sec=window_sec)


def _percentile(vals: list[float], pct: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(round((pct / 100.0) * (len(s) - 1)))))
    return s[idx]


def find_best_buildup_segment(
    rms: list[float],
    clip_sec: int = 38,
    skip_start_sec: int = 8,
    skip_end_sec: int = 8,
) -> dict[str, Any]:
    """Find the strongest 'slow -> high' buildup + chorus drop window.

    Scores each candidate clip window by combining:
    - Energy rise from the first 40% (calm buildup / pre-chorus) to the last 60% (chorus drop).
    - Overall peak/climax energy in the last 60% so we land on the real emotional peak.
    """
    total_sec = len(rms)
    if total_sec <= clip_sec:
        return {
            "start_sec": 0,
            "duration_sec": total_sec,
            "total_sec": total_sec,
            "buildup_rms": round(sum(rms) / max(1, len(rms)), 4),
            "peak_rms": round(max(rms) if rms else 0.0, 4),
            "rise_ratio": 1.0,
            "score": 0.0,
        }

    max_rms = max(rms) or 1.0
    norm = [v / max_rms for v in rms]

    start_min = min(skip_start_sec, max(0, total_sec - clip_sec))
    start_max = max(start_min, total_sec - skip_end_sec - clip_sec)
    split = max(1, int(round(clip_sec * 0.40)))

    best: dict[str, Any] | None = None
    for start in range(start_min, start_max + 1):
        window = norm[start : start + clip_sec]
        first = window[:split]
        second = window[split:]

        first_avg = sum(first) / len(first)
        second_avg = sum(second) / len(second)
        second_p90 = _percentile(second, 90)
        rise = max(0.0, second_avg - first_avg)

        # Favor noticeable slow->high transitions that actually climax into the chorus.
        # Slightly penalize dead silence at the very beginning.
        silence_penalty = 0.25 if first_avg < 0.08 else 0.0
        score = (rise * 1.8) + (second_avg * 0.9) + (second_p90 * 0.5) - silence_penalty

        if best is None or score > best["score"]:
            raw_first = sum(rms[start : start + split]) / len(first)
            raw_second = sum(rms[start + split : start + clip_sec]) / len(second)
            best = {
                "start_sec": start,
                "duration_sec": clip_sec,
                "total_sec": total_sec,
                "buildup_rms": round(raw_first, 4),
                "peak_rms": round(raw_second, 4),
                "rise_ratio": round(raw_second / max(raw_first, 1e-6), 2),
                "score": round(score, 4),
            }

    assert best is not None
    return best


def _fmt_mmss(sec: int) -> str:
    m, s = divmod(max(0, int(sec)), 60)
    return f"{m}:{s:02d}"


def build_reel_caption(
    plan: dict[str, Any] | None,
    channel_name: str,
    segment: dict[str, Any],
    config: dict[str, Any] | None = None,
) -> str:
    """Build a clean, copy-paste-ready Instagram Reel / YouTube Short caption."""
    cfg = config or {}
    title = (plan or {}).get("track_title") or "New Track"
    featured = (plan or {}).get("featured_lyrics") or []
    hook_lines = [str(line).strip() for line in featured[:2] if str(line).strip()]
    # Prefer explicit reel_hashtags from config/channel.json, otherwise track plan hashtags.
    explicit_reel_tags = [str(h).strip() for h in (cfg.get("reel_hashtags") or []) if str(h).strip()]
    hashtags_raw = explicit_reel_tags or ((plan or {}).get("hashtags") or [])
    tags: list[str] = []
    seen_tags: set[str] = set()
    for raw in hashtags_raw:
        cleaned = str(raw).strip()
        if not cleaned:
            continue
        tag = cleaned if cleaned.startswith("#") else f"#{cleaned}"
        if len(tag) <= 1 or tag.lower() in seen_tags:
            continue
        seen_tags.add(tag.lower())
        tags.append(tag)
        if len(tags) >= 4:
            break

    # Guarantee 3-4 hashtags using configured required/fallback lists from config/channel.json.
    if len(tags) < 3:
        channel_tag = f"#{re.sub(r'[^A-Za-z0-9_]+', '', channel_name)}" if channel_name else ""
        cfg_fallbacks = [
            (str(h).strip() if str(h).strip().startswith("#") else f"#{str(h).strip()}")
            for h in [*(cfg.get("required_hashtags") or []), *(cfg.get("fallback_hashtags") or [])]
            if str(h).strip()
        ]
        for fallback in [channel_tag, *cfg_fallbacks]:
            if len(fallback) <= 1 or fallback.lower() in seen_tags:
                continue
            seen_tags.add(fallback.lower())
            tags.append(fallback)
            if len(tags) >= 4:
                break

    parts = []
    if hook_lines:
        parts.append("\n".join(hook_lines) + " ✨")
    parts.append(f'"{title}" — {channel_name}')
    parts.append("Full song on YouTube (link in bio) 🎧\nDrop your favorite line below 💬")
    parts.append(" ".join(tags))
    return "\n\n".join(parts) + "\n"


def render_reel_mp4(
    wav_path: Path,
    cover_path: Path,
    start_sec: int,
    clip_sec: int,
    output_mp4: Path,
    show_waveform: bool = True,
    logo_path: Path | None = None,
    logo_size: int = 130,
    logo_margin: int = 36,
    overlay_png: Path | None = None,
) -> Path:
    """Render a 1080x1920 vertical Reel with blurred backdrop, uncropped centerpiece, title overlay & waveform."""
    if not cover_path.exists():
        raise FileNotFoundError(f"Cover asset not found: {cover_path}")
    if not wav_path.exists():
        raise FileNotFoundError(f"WAV file not found: {wav_path}")

    output_mp4.parent.mkdir(parents=True, exist_ok=True)
    tmp_mp4 = output_mp4.with_suffix(".tmp.mp4")
    ext = cover_path.suffix.lower()

    if ext in VIDEO_EXTENSIONS:
        cover_input_args = ["-stream_loop", "-1", "-i", str(cover_path)]
    elif ext in GIF_EXTENSIONS:
        cover_input_args = ["-ignore_loop", "0", "-i", str(cover_path)]
    else:
        cover_input_args = ["-loop", "1", "-framerate", str(REEL_FPS), "-i", str(cover_path)]

    use_overlay = overlay_png is not None and overlay_png.exists()
    extra_input_args: list[str] = []
    if use_overlay:
        # Overlay PNG already includes the optional bottom-right logo.
        extra_input_args = ["-i", str(overlay_png)]
        active_logo = None
    else:
        # Skip overlaying logo on looping video covers that already have baked-in branding.
        active_logo = (
            logo_path
            if (logo_path and logo_path.exists() and ext not in VIDEO_EXTENSIONS)
            else None
        )
        if active_logo:
            extra_input_args = ["-i", str(active_logo)]

    fade_out_start = max(0.5, clip_sec - 1.5)
    audio_chain = (
        f"[1:a]atrim=start={start_sec}:duration={clip_sec},asetpts=PTS-STARTPTS,"
        f"afade=t=in:st=0:d=0.8,afade=t=out:st={fade_out_start:.2f}:d=1.5,"
        f"aresample=48000"
    )

    if use_overlay:
        final_suffix = (
            f"[pre_ov];[2:v]format=rgba[ov];"
            f"[pre_ov][ov]overlay=0:0:format=auto,"
            f"fps={REEL_FPS},format=yuv420p[vout]"
        )
    elif active_logo:
        final_suffix = (
            f"[pre_logo];[2:v]scale={logo_size}:{logo_size}:flags=lanczos,format=rgba[logo];"
            f"[pre_logo][logo]overlay=W-w-{logo_margin}:H-h-{logo_margin}:format=auto,"
            f"fps={REEL_FPS},format=yuv420p[vout]"
        )
    else:
        final_suffix = f",fps={REEL_FPS},format=yuv420p[vout]"

    if show_waveform:
        filter_complex = (
            # Blurred full-bleed ambient backdrop + UNCROPPED centerpiece.
            f"[0:v]split=2[vbg][vfg];"
            f"[vbg]scale={REEL_WIDTH}:{REEL_HEIGHT}:force_original_aspect_ratio=increase,"
            f"crop={REEL_WIDTH}:{REEL_HEIGHT},boxblur=30:6,eq=brightness=-0.06:saturation=1.24,setsar=1[bg];"
            f"[vfg]scale={REEL_WIDTH}:900:force_original_aspect_ratio=decrease,setsar=1[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2[base];"
            # Split trimmed audio for final output + reactive cream waveform bar below centerpiece.
            f"{audio_chain},asplit=2[aout][awave];"
            f"[awave]showwaves=s=820x120:mode=cline:rate={REEL_FPS}:colors=#F6F2E9:scale=sqrt[wave];"
            f"[base][wave]overlay=(W-w)/2:H/2+355{final_suffix}"
        )
    else:
        filter_complex = (
            f"[0:v]split=2[vbg][vfg];"
            f"[vbg]scale={REEL_WIDTH}:{REEL_HEIGHT}:force_original_aspect_ratio=increase,"
            f"crop={REEL_WIDTH}:{REEL_HEIGHT},boxblur=30:6,eq=brightness=-0.06:saturation=1.24,setsar=1[bg];"
            f"[vfg]scale={REEL_WIDTH}:900:force_original_aspect_ratio=decrease,setsar=1[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2{final_suffix};"
            f"{audio_chain}[aout]"
        )

    cmd = [
        "ffmpeg",
        "-y",
        *cover_input_args,
        "-i",
        str(wav_path),
        *extra_input_args,
        "-filter_complex",
        filter_complex,
        "-map",
        "[vout]",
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
        "-t",
        f"{clip_sec:.3f}",
        "-movflags",
        "+faststart",
        str(tmp_mp4),
    ]

    logger.info(
        "Rendering %ds vertical Reel (%s -> %s) to %s...",
        clip_sec,
        _fmt_mmss(start_sec),
        _fmt_mmss(start_sec + clip_sec),
        output_mp4,
    )
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        if tmp_mp4.exists():
            tmp_mp4.unlink(missing_ok=True)
        raise RuntimeError(f"ffmpeg failed ({res.returncode}):\n{res.stderr[-2000:]}")

    tmp_mp4.replace(output_mp4)
    logger.info("Saved Reel to %s (%d bytes).", output_mp4, output_mp4.stat().st_size)
    return output_mp4


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Create a 9:16 slow->high Instagram Reel / Short.")
    parser.add_argument(
        "--track-id",
        default="",
        help="Track ID in build/ (defaults to the most recent .wav file).",
    )
    parser.add_argument(
        "--clip-sec",
        type=int,
        default=None,
        help="Target Reel duration in seconds (default: random 35-42s so every Reel feels natural).",
    )
    parser.add_argument(
        "--start-sec",
        type=int,
        default=None,
        help="Optional manual start second (skips auto buildup detection).",
    )
    parser.add_argument(
        "--no-waveform",
        action="store_true",
        help="Disable the subtle live audio waveform overlay.",
    )
    return parser.parse_args()


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    args = parse_args()

    config = load_channel_config()
    channel_name = str(config.get("channel_name") or "Amyai").strip()

    track_id = args.track_id.strip() or find_latest_track_id()
    cover_path = resolve_cover_path(config, track_id=track_id)
    logo_path = resolve_logo_path(config)
    wav_path = BUILD_DIR / f"{track_id}.wav"
    plan_path = BUILD_DIR / f"{track_id}.json"
    reel_path = BUILD_DIR / f"{track_id}_reel.mp4"
    caption_path = BUILD_DIR / f"{track_id}_reel_caption.txt"

    if not wav_path.exists():
        raise FileNotFoundError(f"WAV file not found: {wav_path}")

    plan: dict[str, Any] | None = None
    if plan_path.exists():
        plan = json.loads(plan_path.read_text(encoding="utf-8"))

    rms = analyze_wav_rms(wav_path, window_sec=1.0)
    target_clip_sec = args.clip_sec if args.clip_sec is not None else random.randint(35, 42)
    logger.info(
        "Selected Reel duration: %ds (%s).",
        target_clip_sec,
        "manual" if args.clip_sec is not None else "random 35-42s",
    )
    if args.start_sec is not None:
        clip_sec = min(target_clip_sec, max(1, len(rms) - args.start_sec))
        segment = {
            "start_sec": args.start_sec,
            "duration_sec": clip_sec,
            "total_sec": len(rms),
            "buildup_rms": 0.0,
            "peak_rms": 0.0,
            "rise_ratio": 1.0,
            "score": 0.0,
        }
        logger.info("Using manual clip start at %s (%ds).", _fmt_mmss(args.start_sec), clip_sec)
    else:
        segment = find_best_buildup_segment(rms, clip_sec=target_clip_sec)
        logger.info(
            "Detected best slow->high segment: %s–%s (of %s) | buildup_rms=%.4f -> peak_rms=%.4f (rise=%.2fx)",
            _fmt_mmss(segment["start_sec"]),
            _fmt_mmss(segment["start_sec"] + segment["duration_sec"]),
            _fmt_mmss(segment["total_sec"]),
            segment["buildup_rms"],
            segment["peak_rms"],
            segment["rise_ratio"],
        )

    title = str((plan or {}).get("track_title") or track_id).strip()
    overlay_png: Path | None = None
    temp_viz_audio: Path | None = None
    temp_viz_mp4: Path | None = None
    reel_source = cover_path
    reel_audio_start = segment["start_sec"]
    use_aura_viz = False

    viz_style = str(config.get("visualizer_style") or "aura").strip().lower()
    viz_palette = str(config.get("visualizer_palette") or "neon").strip().lower()
    enable_viz = bool(config.get("enable_visualizer", True))
    aura_styles = {"aura", "radial_bars", "silk_rings", "abstract_aura", "random"}

    yt_mp4_path = BUILD_DIR / f"{track_id}.mp4"
    try:
        if (
            enable_viz
            and viz_style in aura_styles
            and yt_mp4_path.exists()
            and cover_path.suffix.lower() not in VIDEO_EXTENSIONS
            and cover_path.suffix.lower() not in GIF_EXTENSIONS
        ):
            # Fast path: trim the exact segment directly from the already-rendered YouTube MP4 (~2s)!
            fade_out_start = max(0.5, segment["duration_sec"] - 1.5)
            temp_viz_audio = BUILD_DIR / f"{track_id}_reel_audio.wav"
            temp_viz_mp4 = BUILD_DIR / f"{track_id}_reel_viz.mp4"
            trim_audio_cmd = [
                "ffmpeg",
                "-y",
                "-i",
                str(wav_path),
                "-af",
                (
                    f"atrim=start={segment['start_sec']}:duration={segment['duration_sec']},"
                    f"asetpts=PTS-STARTPTS,"
                    f"afade=t=in:st=0:d=0.8,afade=t=out:st={fade_out_start:.2f}:d=1.5,"
                    f"aresample=48000"
                ),
                str(temp_viz_audio),
            ]
            trim_video_cmd = [
                "ffmpeg",
                "-y",
                "-ss",
                f"{segment['start_sec']:.3f}",
                "-t",
                f"{segment['duration_sec']:.3f}",
                "-i",
                str(yt_mp4_path),
                "-an",
                "-c:v",
                "copy",
                str(temp_viz_mp4),
            ]
            logger.info(
                "Reusing YouTube MP4 %s for Reel (trimming %s -> %s, skipping re-render)...",
                yt_mp4_path.name,
                _fmt_mmss(segment["start_sec"]),
                _fmt_mmss(segment["start_sec"] + segment["duration_sec"]),
            )
            ra = subprocess.run(trim_audio_cmd, capture_output=True, text=True, check=False)
            rv = subprocess.run(trim_video_cmd, capture_output=True, text=True, check=False)
            if ra.returncode == 0 and rv.returncode == 0 and temp_viz_mp4.exists() and temp_viz_audio.exists():
                reel_source = temp_viz_mp4
                reel_audio_start = 0
                use_aura_viz = True
            else:
                logger.warning("Could not trim YouTube MP4 for Reel; falling back to fresh render.")

        if (
            not use_aura_viz
            and enable_viz
            and viz_style in aura_styles
            and cover_path.suffix.lower() not in VIDEO_EXTENSIONS
            and cover_path.suffix.lower() not in GIF_EXTENSIONS
        ):
            from render_aura_viz import render_visualizer_video

            if viz_style == "random":
                viz_style = "aura"

            fade_out_start = max(0.5, segment["duration_sec"] - 1.5)
            temp_viz_audio = BUILD_DIR / f"{track_id}_reel_audio.wav"
            trim_cmd = [
                "ffmpeg",
                "-y",
                "-i",
                str(wav_path),
                "-af",
                (
                    f"atrim=start={segment['start_sec']}:duration={segment['duration_sec']},"
                    f"asetpts=PTS-STARTPTS,"
                    f"afade=t=in:st=0:d=0.8,afade=t=out:st={fade_out_start:.2f}:d=1.5,"
                    f"aresample=48000"
                ),
                str(temp_viz_audio),
            ]
            trim_res = subprocess.run(trim_cmd, capture_output=True, text=True, check=False)
            if trim_res.returncode == 0 and temp_viz_audio.exists():
                temp_viz_mp4 = BUILD_DIR / f"{track_id}_reel_viz.mp4"
                logger.info(
                    "Rendering matching YouTube visualizer (%s/%s) for %ds Reel...",
                    viz_style,
                    viz_palette,
                    segment["duration_sec"],
                )
                render_visualizer_video(
                    wav_path=temp_viz_audio,
                    bg_image_path=cover_path,
                    output_mp4=temp_viz_mp4,
                    logo_path=logo_path if (logo_path and logo_path.exists()) else None,
                    style=viz_style,
                    palette=viz_palette,
                    width=1920,
                    height=1080,
                    fps=REEL_FPS,
                    max_sec=float(segment["duration_sec"]),
                    is_vertical=False,
                )
                reel_source = temp_viz_mp4
                reel_audio_start = 0
                use_aura_viz = True
            else:
                logger.warning("Could not trim audio for Reel visualizer: %s", trim_res.stderr[-500:])
    except Exception as exc:
        logger.warning("Could not render aura visualizer for Reel (falling back to waveform): %s", exc)

    try:
        from make_thumbnail import render_instagram_cover, render_reel_overlay_png

        overlay_candidate = BUILD_DIR / f"{track_id}_reel_overlay.png"
        # Skip corner logo when source is a video (or aura visualizer which already centers the logo).
        overlay_logo = (
            logo_path
            if (logo_path and not use_aura_viz and cover_path.suffix.lower() not in VIDEO_EXTENSIONS)
            else None
        )
        lyric_lines = [str(x).strip() for x in ((plan or {}).get("featured_lyrics") or []) if str(x).strip()][:2]
        total_sec = max(1, int(segment.get("total_sec") or 180))
        start_sec_val = int(segment.get("start_sec") or 0)
        prog_ratio = min(0.90, max(0.10, start_sec_val / float(total_sec)))

        render_reel_overlay_png(
            title=title,
            channel_name=channel_name,
            output_path=overlay_candidate,
            subtitle="Official Audio",
            logo_path=overlay_logo,
            lyric_lines=lyric_lines,
            progress_ratio=prog_ratio,
            time_left=_fmt_mmss(start_sec_val),
            time_right=_fmt_mmss(total_sec),
        )
        overlay_png = overlay_candidate

        render_instagram_cover(
            cover_path=cover_path,
            title=title,
            channel_name=channel_name,
            output_path=BUILD_DIR / f"{track_id}_ig_cover.jpg",
            subtitle="Official Audio",
            logo_path=logo_path,
            lyric_lines=lyric_lines,
            progress_ratio=prog_ratio,
            time_left=_fmt_mmss(start_sec_val),
            time_right=_fmt_mmss(total_sec),
        )
    except Exception as exc:
        logger.warning("Could not render Reel title overlay / cover (continuing): %s", exc)

    try:
        render_reel_mp4(
            wav_path=temp_viz_audio if (use_aura_viz and temp_viz_audio) else wav_path,
            cover_path=reel_source,
            start_sec=reel_audio_start,
            clip_sec=segment["duration_sec"],
            output_mp4=reel_path,
            show_waveform=(not args.no_waveform) and (not use_aura_viz),
            logo_path=logo_path if not use_aura_viz else None,
            overlay_png=overlay_png,
        )
    finally:
        if overlay_png is not None:
            overlay_png.unlink(missing_ok=True)
        if temp_viz_audio is not None:
            temp_viz_audio.unlink(missing_ok=True)
        if temp_viz_mp4 is not None:
            temp_viz_mp4.unlink(missing_ok=True)

    caption = build_reel_caption(plan, channel_name=channel_name, segment=segment, config=config)
    caption_path.write_text(caption, encoding="utf-8")
    logger.info("Saved Reel caption to %s.", caption_path)
    print("\n--- Reel Caption ---\n" + caption)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        logger.exception("Reel generation failed: %s", exc)
        sys.exit(1)
