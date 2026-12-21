"""Generate catchy, zero-cost YouTube (1280x720) and Instagram Reel (1080x1920) thumbnails.

Overlays crisp cinematic typography ("PRESENTS BY AMYAI" + bold song title + subtle accent
line + optional logo) onto the track's cover image using Pillow — zero extra API cost.
Works identically for auto-generated tracks and inbox/ uploaded tracks.

Usage:
    .venv/bin/python scripts/make_thumbnail.py
    .venv/bin/python scripts/make_thumbnail.py --track-id 20261227-adhoora-khat
"""

from __future__ import annotations

import argparse
import json
import logging
import subprocess
import sys
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

ROOT_DIR = Path(__file__).resolve().parent.parent
BUILD_DIR = ROOT_DIR / "build"
CONFIG_PATH = ROOT_DIR / "config" / "channel.json"

VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}

YT_SIZE = (1280, 720)
IG_SIZE = (1080, 1920)

# Preferred editorial title fonts (macOS & Linux / GitHub Actions).
TITLE_FONT_CANDIDATES = [
    "/System/Library/Fonts/Supplemental/Georgia Bold.ttf",
    "/System/Library/Fonts/Supplemental/Didot.ttc",
    "/System/Library/Fonts/Supplemental/Baskerville.ttc",
    "/System/Library/Fonts/Supplemental/Futura.ttc",
    "/System/Library/Fonts/Supplemental/Arial Black.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSerifBold.ttf",
    "/usr/share/fonts/truetype/lato/Lato-Black.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]

UI_FONT_CANDIDATES = [
    "/System/Library/Fonts/Supplemental/Futura.ttc",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/usr/share/fonts/truetype/lato/Lato-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
]

GOLD = (242, 201, 125)
CREAM = (250, 247, 240)
MUTED_CREAM = (225, 220, 210)

logger = logging.getLogger("amyai-thumb")


def _load_font(candidates: list[str], size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in candidates:
        p = Path(path)
        if p.exists():
            try:
                return ImageFont.truetype(str(p), size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _extract_video_frame(video_path: Path, out_path: Path, at_sec: float = 1.0) -> Path:
    cmd = [
        "ffmpeg",
        "-y",
        "-ss",
        f"{at_sec:.2f}",
        "-i",
        str(video_path),
        "-frames:v",
        "1",
        "-q:v",
        "2",
        str(out_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0 or not out_path.exists():
        raise RuntimeError(f"ffmpeg failed extracting frame from {video_path}: {res.stderr[-800:]}")
    return out_path


def _load_cover_rgb(cover_path: Path) -> Image.Image:
    if not cover_path.exists():
        raise FileNotFoundError(f"Cover asset not found: {cover_path}")
    if cover_path.suffix.lower() in VIDEO_EXTENSIONS:
        tmp_frame = BUILD_DIR / f"_tmp_frame_{cover_path.stem}.jpg"
        tmp_frame.parent.mkdir(parents=True, exist_ok=True)
        try:
            _extract_video_frame(cover_path, tmp_frame)
            with Image.open(tmp_frame) as im:
                return im.convert("RGB")
        finally:
            tmp_frame.unlink(missing_ok=True)
    with Image.open(cover_path) as im:
        return im.convert("RGB")


def _cover_fit(img: Image.Image, target_w: int, target_h: int) -> Image.Image:
    """Resize and center-crop image to fill (target_w, target_h) with LANCZOS."""
    src_w, src_h = img.size
    scale = max(target_w / max(src_w, 1), target_h / max(src_h, 1))
    new_w = max(target_w, int(round(src_w * scale)))
    new_h = max(target_h, int(round(src_h * scale)))
    resized = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
    left = (new_w - target_w) // 2
    top = (new_h - target_h) // 2
    return resized.crop((left, top, left + target_w, top + target_h))


def _measure_tracked_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    tracking: int = 0,
) -> tuple[int, int]:
    if not text:
        return 0, 0
    total_w = 0
    max_h = 0
    for idx, ch in enumerate(text):
        bbox = draw.textbbox((0, 0), ch, font=font)
        cw = bbox[2] - bbox[0]
        ch_h = bbox[3] - bbox[1]
        total_w += cw + (tracking if idx < len(text) - 1 else 0)
        max_h = max(max_h, ch_h)
    return total_w, max_h


def _draw_tracked_text(
    draw: ImageDraw.ImageDraw,
    center_x: float,
    y: float,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    fill: tuple[int, int, int, int],
    tracking: int = 0,
) -> None:
    total_w, _ = _measure_tracked_text(draw, text, font, tracking=tracking)
    x = center_x - total_w / 2.0
    for ch in text:
        bbox = draw.textbbox((0, 0), ch, font=font)
        draw.text((x - bbox[0], y), ch, font=font, fill=fill)
        x += (bbox[2] - bbox[0]) + tracking


def _wrap_title(
    draw: ImageDraw.ImageDraw,
    title: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width: int,
    max_lines: int = 2,
) -> list[str]:
    words = title.split()
    if not words:
        return ["Untitled"]
    lines: list[str] = []
    cur = words[0]
    for word in words[1:]:
        candidate = f"{cur} {word}"
        bbox = draw.textbbox((0, 0), candidate, font=font)
        if (bbox[2] - bbox[0]) <= max_width:
            cur = candidate
        else:
            lines.append(cur)
            cur = word
    lines.append(cur)
    if len(lines) > max_lines:
        return lines[:max_lines - 1] + [" ".join(lines[max_lines - 1 :])]
    return lines


def _fit_title_layout(
    draw: ImageDraw.ImageDraw,
    title: str,
    max_width: int,
    start_size: int,
    min_size: int,
    max_lines: int = 2,
) -> tuple[ImageFont.FreeTypeFont | ImageFont.ImageFont, list[str], int]:
    """Shrink title font until it fits comfortably within max_width and max_lines."""
    clean_title = " ".join(title.strip().split()) or "New Track"
    for size in range(start_size, min_size - 1, -4):
        font = _load_font(TITLE_FONT_CANDIDATES, size)
        lines = _wrap_title(draw, clean_title, font, max_width=max_width, max_lines=max_lines)
        widest = max((draw.textbbox((0, 0), ln, font=font)[2] - draw.textbbox((0, 0), ln, font=font)[0]) for ln in lines)
        if widest <= max_width and len(lines) <= max_lines:
            return font, lines, size
    font = _load_font(TITLE_FONT_CANDIDATES, min_size)
    return font, _wrap_title(draw, clean_title, font, max_width=max_width, max_lines=max_lines), min_size


def _apply_cinematic_scrim(base_rgba: Image.Image, center_y_ratio: float = 0.56, strength: float = 0.62) -> Image.Image:
    """Apply a smooth dark vignette + subtle band behind typography for high contrast."""
    w, h = base_rgba.size
    strip = Image.new("RGBA", (1, h), (0, 0, 0, 0))
    px = strip.load()
    cy = h * center_y_ratio
    for y in range(h):
        # Soft dark band around title area + gentle bottom/top fade.
        dist_band = abs(y - cy) / (h * 0.34)
        band_alpha = max(0.0, 1.0 - dist_band * dist_band) * strength
        bottom_alpha = max(0.0, (y / h - 0.58) / 0.42) * 0.50
        top_alpha = max(0.0, (0.20 - y / h) / 0.20) * 0.28
        a = int(min(215, max(band_alpha, bottom_alpha, top_alpha) * 255))
        if a > 0:
            px[0, y] = (8, 10, 18, a)
    overlay = strip.resize((w, h), Image.Resampling.NEAREST)
    return Image.alpha_composite(base_rgba, overlay)


def _paste_logo(canvas: Image.Image, logo_path: Path | None, size: int, margin: int) -> None:
    if not logo_path or not logo_path.exists():
        return
    try:
        with Image.open(logo_path) as im:
            logo = im.convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)
        # Soft shadow beneath logo
        alpha = logo.split()[-1]
        shadow = Image.new("RGBA", (size + 16, size + 16), (0, 0, 0, 0))
        shadow_mask = Image.new("L", (size + 16, size + 16), 0)
        shadow_mask.paste(alpha, (8, 8))
        shadow_mask = shadow_mask.filter(ImageFilter.GaussianBlur(radius=6))
        shadow_fill = Image.new("RGBA", (size + 16, size + 16), (0, 0, 0, 150))
        shadow = Image.composite(shadow_fill, shadow, shadow_mask)
        x = canvas.width - size - margin
        y = canvas.height - size - margin
        canvas.alpha_composite(shadow, (x - 8, y - 5))
        canvas.alpha_composite(logo, (x, y))
    except Exception as exc:
        logger.warning("Could not overlay logo %s on thumbnail: %s", logo_path, exc)


def _draw_title_block(
    canvas: Image.Image,
    title: str,
    channel_name: str,
    subtitle: str,
    *,
    center_y: float,
    max_width: int,
    title_start_size: int,
    title_min_size: int,
    kicker_size: int,
    subtitle_size: int,
) -> None:
    w, h = canvas.size
    cx = w / 2.0
    txt_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    shadow_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    tdraw = ImageDraw.Draw(txt_layer)
    sdraw = ImageDraw.Draw(shadow_layer)

    kicker_text = f"PRESENTS BY {channel_name.upper()}" if channel_name else "PRESENTS BY AMYAI"
    kicker_font = _load_font(UI_FONT_CANDIDATES, kicker_size)
    kicker_tracking = max(3, kicker_size // 4)

    title_font, lines, used_size = _fit_title_layout(
        tdraw,
        title,
        max_width=max_width,
        start_size=title_start_size,
        min_size=title_min_size,
        max_lines=2,
    )
    line_gap = int(used_size * 0.14)
    line_heights: list[int] = []
    line_tops: list[int] = []
    for ln in lines:
        bb = tdraw.textbbox((0, 0), ln, font=title_font)
        line_heights.append(bb[3] - bb[1])
        line_tops.append(bb[1])
    title_block_h = sum(line_heights) + line_gap * max(0, len(lines) - 1)

    _, kicker_h = _measure_tracked_text(tdraw, kicker_text, kicker_font, tracking=kicker_tracking)
    sub_text = subtitle.strip().upper()
    sub_font = _load_font(UI_FONT_CANDIDATES, subtitle_size)
    sub_tracking = max(2, subtitle_size // 4)
    _, sub_h = _measure_tracked_text(tdraw, sub_text, sub_font, tracking=sub_tracking)

    gap_kicker = int(kicker_size * 1.1)
    gap_rule = int(subtitle_size * 1.15)
    rule_h = 3
    gap_sub = int(subtitle_size * 0.95)

    total_h = kicker_h + gap_kicker + title_block_h + gap_rule + rule_h + (gap_sub + sub_h if sub_text else 0)
    y = center_y - total_h / 2.0

    # 1. Kicker: "PRESENTS BY AMYAI"
    _draw_tracked_text(sdraw, cx, y + 3, kicker_text, kicker_font, (0, 0, 0, 210), tracking=kicker_tracking)
    _draw_tracked_text(tdraw, cx, y, kicker_text, kicker_font, (*GOLD, 255), tracking=kicker_tracking)
    y += kicker_h + gap_kicker

    # 2. Main catchy song title (centered, bold, crisp shadow)
    for ln, lh, lt in zip(lines, line_heights, line_tops):
        bb = tdraw.textbbox((0, 0), ln, font=title_font)
        lw = bb[2] - bb[0]
        tx = cx - lw / 2.0 - bb[0]
        ty = y - lt
        sdraw.text((tx, ty + 6), ln, font=title_font, fill=(0, 0, 0, 230))
        tdraw.text((tx, ty), ln, font=title_font, fill=(*CREAM, 255))
        y += lh + line_gap
    y -= line_gap

    # 3. Thin warm gold divider bar
    y += gap_rule
    rule_w = min(220, int(max_width * 0.22))
    rx0, rx1 = cx - rule_w / 2.0, cx + rule_w / 2.0
    sdraw.rounded_rectangle([rx0, y + 2, rx1, y + rule_h + 2], radius=2, fill=(0, 0, 0, 170))
    tdraw.rounded_rectangle([rx0, y, rx1, y + rule_h], radius=2, fill=(*GOLD, 235))
    y += rule_h

    # 4. Subtitle ("OFFICIAL AUDIO")
    if sub_text:
        y += gap_sub
        _draw_tracked_text(sdraw, cx, y + 2, sub_text, sub_font, (0, 0, 0, 200), tracking=sub_tracking)
        _draw_tracked_text(tdraw, cx, y, sub_text, sub_font, (*MUTED_CREAM, 240), tracking=sub_tracking)

    shadow_blur = shadow_layer.filter(ImageFilter.GaussianBlur(radius=9))
    canvas.alpha_composite(shadow_blur)
    canvas.alpha_composite(txt_layer)


def _save_jpeg_under_limit(canvas: Image.Image, output_path: Path, max_bytes: int = 1_950_000) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    rgb = canvas.convert("RGB")
    for quality in (92, 88, 82, 75, 68):
        rgb.save(output_path, format="JPEG", quality=quality, optimize=True)
        if output_path.stat().st_size <= max_bytes:
            return output_path
    return output_path


def render_youtube_thumbnail(
    cover_path: Path,
    title: str,
    channel_name: str,
    output_path: Path,
    *,
    subtitle: str = "Official Audio",
    logo_path: Path | None = None,
) -> Path:
    """Render a 1280x720 YouTube thumbnail with catchy title and 'PRESENTS BY AMYAI'."""
    src = _load_cover_rgb(cover_path)
    bg = _cover_fit(src, YT_SIZE[0], YT_SIZE[1])
    bg = ImageEnhance.Contrast(bg).enhance(1.08)
    bg = ImageEnhance.Color(bg).enhance(1.10)
    canvas = _apply_cinematic_scrim(bg.convert("RGBA"), center_y_ratio=0.55, strength=0.60)

    _draw_title_block(
        canvas,
        title=title,
        channel_name=channel_name,
        subtitle=subtitle,
        center_y=YT_SIZE[1] * 0.54,
        max_width=int(YT_SIZE[0] * 0.84),
        title_start_size=118,
        title_min_size=64,
        kicker_size=26,
        subtitle_size=22,
    )
    _paste_logo(canvas, logo_path, size=92, margin=32)
    out = _save_jpeg_under_limit(canvas, output_path)
    logger.info("Saved YouTube thumbnail to %s (%d bytes).", out, out.stat().st_size)
    return out


def _draw_bottom_section(
    canvas: Image.Image,
    *,
    lyric_lines: list[str] | None = None,
    cta_text: str = "OUT NOW  •  FULL SONG ON YOUTUBE",
    start_y: float = 1350.0,
    progress_ratio: float = 0.36,
    time_left: str = "0:38",
    time_right: str = "3:04",
) -> None:
    """Draw a minimal bottom CTA line ('OUT NOW • FULL SONG ON YOUTUBE')."""
    if not cta_text.strip():
        return
    w, h = canvas.size
    cx = w / 2.0
    txt_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    shadow_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    tdraw = ImageDraw.Draw(txt_layer)
    sdraw = ImageDraw.Draw(shadow_layer)

    cta_font = _load_font(UI_FONT_CANDIDATES, 24)
    cta_up = cta_text.strip().upper()
    tracking = 4
    _draw_tracked_text(sdraw, cx, start_y + 2, cta_up, cta_font, (0, 0, 0, 200), tracking=tracking)
    _draw_tracked_text(tdraw, cx, start_y, cta_up, cta_font, (*GOLD, 245), tracking=tracking)

    canvas.alpha_composite(shadow_layer.filter(ImageFilter.GaussianBlur(radius=7)))
    canvas.alpha_composite(txt_layer)


def _draw_panel_edge_fade(canvas: Image.Image, fg_y: int, fg_h: int, fade_px: int = 24) -> None:
    """Add soft drop shadows above/below the uncropped centerpiece for seamless depth."""
    w, h = canvas.size
    strip = Image.new("RGBA", (1, h), (0, 0, 0, 0))
    px = strip.load()
    for y in range(h):
        a = 0
        if fg_y - fade_px <= y < fg_y:
            t = 1.0 - (fg_y - y) / fade_px
            a = int(115 * t * t)
        elif fg_y + fg_h <= y < fg_y + fg_h + fade_px:
            t = 1.0 - (y - (fg_y + fg_h)) / fade_px
            a = int(115 * t * t)
        if a > 0:
            px[0, y] = (0, 0, 0, a)
    canvas.alpha_composite(strip.resize((w, h), Image.Resampling.NEAREST))


def render_reel_overlay_png(
    title: str,
    channel_name: str,
    output_path: Path,
    *,
    subtitle: str = "Official Audio",
    logo_path: Path | None = None,
    center_y: float = 430.0,
    lyric_lines: list[str] | None = None,
    progress_ratio: float = 0.36,
    time_left: str = "0:38",
    time_right: str = "3:04",
) -> Path:
    """Render a transparent 1080x1920 PNG overlay with title block, lower lyric/player card & optional logo."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    canvas = Image.new("RGBA", IG_SIZE, (0, 0, 0, 0))
    _draw_title_block(
        canvas,
        title=title,
        channel_name=channel_name,
        subtitle=subtitle,
        center_y=center_y,
        max_width=int(IG_SIZE[0] * 0.86),
        title_start_size=96,
        title_min_size=56,
        kicker_size=24,
        subtitle_size=20,
    )
    _draw_bottom_section(
        canvas,
        lyric_lines=lyric_lines,
        start_y=1335.0,
        progress_ratio=progress_ratio,
        time_left=time_left,
        time_right=time_right,
    )
    _paste_logo(canvas, logo_path, size=104, margin=40)
    canvas.save(output_path, format="PNG")
    logger.info("Saved Reel title overlay PNG to %s (%d bytes).", output_path, output_path.stat().st_size)
    return output_path


def render_instagram_cover(
    cover_path: Path,
    title: str,
    channel_name: str,
    output_path: Path,
    *,
    subtitle: str = "Official Audio",
    logo_path: Path | None = None,
    lyric_lines: list[str] | None = None,
    progress_ratio: float = 0.36,
    time_left: str = "0:38",
    time_right: str = "3:04",
) -> Path:
    """Render a 1080x1920 vertical Instagram Reel cover with luminous blurred bands & lower lyric card."""
    src = _load_cover_rgb(cover_path)

    # Luminous blurred full-bleed ambient backdrop (rich & visible, never crushed black).
    backdrop = _cover_fit(src, IG_SIZE[0], IG_SIZE[1]).filter(ImageFilter.GaussianBlur(radius=30))
    backdrop = ImageEnhance.Brightness(backdrop).enhance(0.76)
    backdrop = ImageEnhance.Color(backdrop).enhance(1.26)
    canvas = backdrop.convert("RGBA")

    # Gentle frosted-glass tint across top & bottom bands for readability without blacking out the colors.
    tint = Image.new("RGBA", IG_SIZE, (12, 16, 26, 72))
    canvas = Image.alpha_composite(canvas, tint)

    # Uncropped 16:9 / source-aspect centerpiece placed in the middle.
    scale = min(IG_SIZE[0] / max(src.width, 1), 900 / max(src.height, 1))
    fg_w = max(2, int(round(src.width * scale)))
    fg_h = max(2, int(round(src.height * scale)))
    fg = src.resize((fg_w, fg_h), Image.Resampling.LANCZOS).convert("RGBA")
    fg_x = (IG_SIZE[0] - fg_w) // 2
    fg_y = (IG_SIZE[1] - fg_h) // 2
    _draw_panel_edge_fade(canvas, fg_y, fg_h, fade_px=26)
    canvas.alpha_composite(fg, (fg_x, fg_y))

    _draw_title_block(
        canvas,
        title=title,
        channel_name=channel_name,
        subtitle=subtitle,
        center_y=min(430.0, max(220.0, fg_y - 205.0)),
        max_width=int(IG_SIZE[0] * 0.86),
        title_start_size=96,
        title_min_size=56,
        kicker_size=24,
        subtitle_size=20,
    )
    _draw_bottom_section(
        canvas,
        lyric_lines=lyric_lines,
        start_y=max(1335.0, fg_y + fg_h + 72.0),
        progress_ratio=progress_ratio,
        time_left=time_left,
        time_right=time_right,
    )
    _paste_logo(canvas, logo_path, size=104, margin=40)
    out = _save_jpeg_under_limit(canvas, output_path)
    logger.info("Saved Instagram Reel cover to %s (%d bytes).", out, out.stat().st_size)
    return out


def _resolve_cover(track_id: str, config: dict[str, Any]) -> Path:
    for ext in (".jpg", ".jpeg", ".png"):
        gen = BUILD_DIR / f"{track_id}_cover{ext}"
        if gen.exists():
            return gen
    return ROOT_DIR / str(config.get("cover_image") or "assets/cover_base.mp4")


def _find_latest_track_id() -> str:
    plans = sorted(BUILD_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not plans:
        raise FileNotFoundError(f"No track plan JSON files found in {BUILD_DIR}")
    return plans[0].stem


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Generate YouTube & Instagram catchy thumbnails.")
    parser.add_argument("--track-id", default="", help="Track ID in build/ (defaults to latest).")
    parser.add_argument("--title", default="", help="Override song title text.")
    parser.add_argument("--subtitle", default="Official Audio", help="Subtitle under the title.")
    return parser.parse_args()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    args = parse_args()

    config = json.loads(CONFIG_PATH.read_text(encoding="utf-8")) if CONFIG_PATH.exists() else {}
    channel_name = str(config.get("channel_name") or "Amyai").strip()
    logo_cfg = str(config.get("logo_image") or "").strip()
    logo_path = (ROOT_DIR / logo_cfg) if logo_cfg else None

    track_id = args.track_id.strip() or _find_latest_track_id()
    plan_path = BUILD_DIR / f"{track_id}.json"
    plan = json.loads(plan_path.read_text(encoding="utf-8")) if plan_path.exists() else {}
    title = args.title.strip() or str(plan.get("track_title") or track_id).strip()
    lyric_lines = [str(x).strip() for x in (plan.get("featured_lyrics") or []) if str(x).strip()][:2]
    cover_path = _resolve_cover(track_id, config)

    render_youtube_thumbnail(
        cover_path=cover_path,
        title=title,
        channel_name=channel_name,
        output_path=BUILD_DIR / f"{track_id}_thumbnail.jpg",
        subtitle=args.subtitle,
        logo_path=logo_path,
    )
    render_instagram_cover(
        cover_path=cover_path,
        title=title,
        channel_name=channel_name,
        output_path=BUILD_DIR / f"{track_id}_ig_cover.jpg",
        subtitle=args.subtitle,
        logo_path=logo_path,
        lyric_lines=lyric_lines,
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        logger.exception("Thumbnail generation failed: %s", exc)
        sys.exit(1)
