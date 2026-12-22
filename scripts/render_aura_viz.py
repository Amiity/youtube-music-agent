"""Ultra-crisp 2x-supersampled audio-reactive visualizers around the AMYAI circle logo.

Draws the center visualizer at 2x resolution and downsamples with LANCZOS for
true vector-level anti-aliasing (razor-sharp dots, rings, and rounded bars with
clean, controlled neon glow), then pipes RGB frames straight into ffmpeg.

Styles (--style):
- "aura"          : 2x-supersampled concentric dotted 3D rings (white-hot dot cores)
- "radial_bars"   : 2x-supersampled 96 rounded pill equalizer bars + crisp halo ring
- "silk_rings"    : 2x-supersampled Apple-Music-style smooth glowing contour ribbons
- "abstract_aura" : Layered translucent fluid aurora petals + crisp sparkling edge dots
"""

from __future__ import annotations

import argparse
import logging
import math
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_LOGO_PATH = ROOT_DIR / "assets" / "amyai_logo.png"

logger = logging.getLogger("amyai-viz")

PALETTES: dict[str, list[tuple[float, tuple[int, int, int]]]] = {
    "neon": [
        (0.00, (0, 238, 255)),    # pure vivid electric cyan
        (0.26, (56, 108, 255)),   # rich electric sapphire
        (0.52, (196, 48, 255)),   # saturated neon violet-magenta
        (0.76, (255, 88, 56)),    # punchy coral-orange
        (1.00, (0, 238, 255)),
    ],
    "gold": [
        (0.00, (112, 186, 255)),  # crisp moonlight blue
        (0.28, (74, 118, 212)),   # deep twilight blue
        (0.54, (255, 162, 48)),   # vivid warm amber
        (0.78, (255, 220, 110)),  # rich liquid gold
        (1.00, (112, 186, 255)),
    ],
}


def _sample_gradient(t: np.ndarray, palette: str) -> np.ndarray:
    stops = PALETTES.get(palette, PALETTES["neon"])
    xs = np.array([s[0] for s in stops], dtype=np.float32)
    cs = np.array([s[1] for s in stops], dtype=np.float32)
    tw = np.mod(t, 1.0)
    rgb = np.empty((tw.shape[0], 3), dtype=np.float32)
    for ch in range(3):
        rgb[:, ch] = np.interp(tw, xs, cs[:, ch])
    return rgb


def _decode_audio_mono(wav_path: Path, sample_rate: int = 22050, max_sec: float | None = None) -> np.ndarray:
    cmd = ["ffmpeg", "-v", "error", "-i", str(wav_path)]
    if max_sec is not None:
        cmd += ["-t", f"{max_sec:.3f}"]
    cmd += ["-ac", "1", "-ar", str(sample_rate), "-f", "f32le", "-"]
    res = subprocess.run(cmd, capture_output=True, check=False)
    if res.returncode != 0 or not res.stdout:
        raise RuntimeError(f"ffmpeg failed decoding audio {wav_path}: {res.stderr.decode('utf-8', 'ignore')}")
    return np.frombuffer(res.stdout, dtype=np.float32)


def _compute_audio_features(
    samples: np.ndarray,
    sample_rate: int,
    fps: int,
    num_bands: int = 64,
) -> tuple[np.ndarray, np.ndarray]:
    duration_sec = len(samples) / float(sample_rate)
    num_frames = max(1, int(round(duration_sec * fps)))
    hop = sample_rate / float(fps)
    win_size = 2048
    window = np.hanning(win_size).astype(np.float32)
    freqs = np.fft.rfftfreq(win_size, 1.0 / sample_rate)

    edges = np.geomspace(42.0, 8500.0, num_bands + 1)
    masks = [(freqs >= edges[i]) & (freqs < edges[i + 1]) for i in range(num_bands)]
    bass_mask = (freqs >= 38.0) & (freqs <= 150.0)

    raw_b = np.zeros((num_frames, num_bands), dtype=np.float32)
    raw_bass = np.zeros(num_frames, dtype=np.float32)
    padded = np.pad(samples, (win_size // 2, win_size // 2))

    for i in range(num_frames):
        c = int(round(i * hop))
        seg = padded[c : c + win_size]
        if len(seg) < win_size:
            seg = np.pad(seg, (0, win_size - len(seg)))
        mag = np.abs(np.fft.rfft(seg * window))
        for b, m in enumerate(masks):
            if np.any(m):
                raw_b[i, b] = float(np.mean(mag[m]))
        if np.any(bass_mask):
            raw_bass[i] = float(np.mean(mag[bass_mask]))

    b_scale = float(np.percentile(raw_b, 97)) + 1e-6
    bands = np.clip(np.log1p(raw_b / (b_scale * 0.28)) / np.log1p(3.6), 0.0, 1.25)
    bass_scale = float(np.percentile(raw_bass, 96)) + 1e-6
    bass = np.clip(raw_bass / bass_scale, 0.0, 1.3)

    sm_b = np.zeros_like(bands)
    sm_bass = np.zeros_like(bass)
    for i in range(num_frames):
        if i == 0:
            sm_b[i] = bands[i]
            sm_bass[i] = bass[i]
        else:
            alpha = np.where(bands[i] > sm_b[i - 1], 0.48, 0.16)
            sm_b[i] = sm_b[i - 1] + alpha * (bands[i] - sm_b[i - 1])
            ab = 0.52 if bass[i] > sm_bass[i - 1] else 0.15
            sm_bass[i] = sm_bass[i - 1] + ab * (bass[i] - sm_bass[i - 1])

    kernel = np.array([0.15, 0.22, 0.26, 0.22, 0.15], dtype=np.float32)
    for i in range(num_frames):
        sm_b[i] = np.convolve(np.pad(sm_b[i], 2, mode="edge"), kernel, mode="valid")
    return sm_b, sm_bass


def _prepare_background_cover(bg_path: Path, width: int, height: int, darken: float = 0.68) -> np.ndarray:
    img = Image.open(bg_path).convert("RGB")
    iw, ih = img.size
    scale = max(width / iw, height / ih)
    nw, nh = int(round(iw * scale)), int(round(ih * scale))
    img = img.resize((nw, nh), Image.Resampling.LANCZOS)
    left = (nw - width) // 2
    top = (nh - height) // 2
    img = img.crop((left, top, left + width, top + height))
    return np.asarray(img, dtype=np.float32) * darken


def _radial_vignette(width: int, height: int, strength: float = 0.50) -> np.ndarray:
    yy, xx = np.mgrid[0:height, 0:width].astype(np.float32)
    cx, cy = width * 0.5, height * 0.5
    d = np.sqrt(((xx - cx) / (width * 0.35)) ** 2 + ((yy - cy) / (height * 0.48)) ** 2)
    return (1.0 - strength * np.exp(-(d ** 2) * 1.45))[:, :, None].astype(np.float32)


def _crisp_composite(core_hi: Image.Image, target_size: int, glow_r: float = 3.2, glow_amt: float = 0.62) -> Image.Image:
    """Downsample 2x canvas with LANCZOS and add a tight, controlled neon rim glow."""
    core_1x = core_hi.resize((target_size, target_size), Image.Resampling.LANCZOS)
    glow = core_1x.filter(ImageFilter.GaussianBlur(radius=glow_r))
    c_f = np.asarray(core_1x, dtype=np.float32)
    g_f = np.asarray(glow, dtype=np.float32)
    return Image.fromarray(np.clip(c_f * 1.18 + g_f * glow_amt, 0, 255).astype(np.uint8), mode="RGB")


def _draw_aura_2x(
    ss_w: int,
    ss_h: int,
    t_sec: float,
    b_now: float,
    spec: np.ndarray,
    palette: str,
    logo_diam_1x: int,
    num_rings: int = 16,
    dots_per_ring: int = 136,
    ss_scale: int = 1,
) -> tuple[Image.Image, Image.Image]:
    """Vibrant non-circular 3D dotted aura returning (core_rgba, glow_rgb)."""
    core_rgba = Image.new("RGBA", (ss_w, ss_h), (0, 0, 0, 0))
    cdraw = ImageDraw.Draw(core_rgba)
    cx, cy = ss_w * 0.5, ss_h * 0.5

    inner_r = (logo_diam_1x * ss_scale) * 0.58
    outer_r = ss_h * 0.31  # leaves generous breathing room inside full 1920x1080 frame!
    radii = np.linspace(inner_r, outer_r, num_rings, dtype=np.float32)
    depth_t = np.linspace(0.0, 1.0, num_rings, dtype=np.float32)
    angles = np.linspace(0.0, 2.0 * math.pi, dots_per_ring, endpoint=False, dtype=np.float32)

    ang_sym = np.abs(np.cos(angles * 0.5))
    b_idx = np.clip((ang_sym * 40).astype(np.int32), 0, len(spec) - 1)
    ang_energy = spec[b_idx]

    color_t = (angles / (2.0 * math.pi)) + (t_sec * 0.04)
    bass_pulse = 1.0 + b_now * 0.05

    # Wide sweeping organic non-circular silhouette (never hits edges!)
    tilt_x = 1.38 + 0.05 * math.sin(t_sec * 0.48)
    tilt_y = 0.78 + 0.05 * math.cos(t_sec * 0.39)
    global_tilt = -0.15 + 0.08 * math.sin(t_sec * 0.32)
    cos_gt, sin_gt = math.cos(global_tilt), math.sin(global_tilt)

    pad = 24.0 * ss_scale  # hard margin so NO dot is ever clipped!
    for r_idx in range(num_rings):
        dt = float(depth_t[r_idx])
        phase = dt * 1.95
        rot = t_sec * 0.16 + dt * 0.36

        harm = (
            0.46 * np.sin(2.0 * angles + t_sec * 0.90 - phase * 1.6)
            + 0.36 * np.cos(3.0 * angles - t_sec * 1.15 + phase * 2.1)
            + 0.26 * np.sin(4.0 * angles + t_sec * 0.75 - phase * 1.3)
            + 0.18 * np.cos(5.0 * angles - t_sec * 1.30 + phase * 2.4)
        )
        wave_amp = (0.28 + 0.72 * dt) * (ss_h * 0.052)
        ripple = (ang_energy * (0.60 + 0.35 * b_now)) * wave_amp
        warp = harm * (ss_h * (0.036 + 0.018 * b_now)) * (0.35 + 0.65 * dt)

        fold_y = np.sin(2.0 * angles + phase * 2.5 + t_sec * 1.05) * (ss_h * 0.040 * dt)
        fold_x = np.cos(3.0 * angles - phase * 2.0 + t_sec * 0.80) * (ss_h * 0.024 * dt)

        r_vals = radii[r_idx] * bass_pulse + ripple + warp
        theta = angles + rot
        lx = np.cos(theta) * r_vals * tilt_x + fold_x
        ly = np.sin(theta) * r_vals * tilt_y + fold_y

        xs = cx + (lx * cos_gt - ly * sin_gt)
        ys = cy + (lx * sin_gt + ly * cos_gt)

        rc = _sample_gradient(color_t + r_idx * 0.020, palette)
        alpha_base = 0.65 + 0.35 * (dt ** 0.9)
        dot_rad = (1.5 + 2.4 * dt) * ss_scale

        for k in range(dots_per_ring):
            e = float(ang_energy[k])
            x, y = float(xs[k]), float(ys[k])
            if x < pad or x > ss_w - pad or y < pad or y > ss_h - pad:
                continue
            cr = max(0, min(255, int(rc[k, 0])))
            cg = max(0, min(255, int(rc[k, 1])))
            cb = max(0, min(255, int(rc[k, 2])))
            a = min(255, int(255 * min(1.0, alpha_base * (0.78 + 0.35 * e))))
            dr = dot_rad * (0.90 + 0.24 * e)
            cdraw.ellipse((x - dr, y - dr, x + dr, y + dr), fill=(cr, cg, cb, a))

    if ss_scale > 1:
        w1, h1 = ss_w // ss_scale, ss_h // ss_scale
        core_1x = core_rgba.resize((w1, h1), Image.Resampling.LANCZOS)
    else:
        w1, h1 = ss_w, ss_h
        core_1x = core_rgba
    rgb_only = Image.new("RGB", (w1, h1), (0, 0, 0))
    rgb_only.paste(core_1x, (0, 0), core_1x)
    glow_1x = rgb_only.filter(ImageFilter.GaussianBlur(radius=2.0)).point(lambda v: int(v * 0.42))
    return core_1x, glow_1x


def _draw_radial_bars_2x(
    ss_size: int,
    t_sec: float,
    b_now: float,
    spec: np.ndarray,
    palette: str,
    logo_diam_1x: int,
    num_bars: int = 96,
) -> Image.Image:
    """2x-supersampled razor-sharp rounded pill bars + luminous thin halo ring."""
    layer = Image.new("RGB", (ss_size, ss_size), (0, 0, 0))
    draw = ImageDraw.Draw(layer)
    cx = cy = ss_size * 0.5

    base_r = (logo_diam_1x * 2) * 0.535 * (1.0 + b_now * 0.04)
    max_len = ss_size * 0.215

    # Crisp double-ring halo hugging the logo
    ring_col = (242, 236, 255) if palette == "neon" else (255, 238, 196)
    draw.ellipse((cx - base_r + 3, cy - base_r + 3, cx + base_r - 3, cy + base_r - 3), outline=ring_col, width=5)

    angles = np.linspace(0.0, 2.0 * math.pi, num_bars, endpoint=False, dtype=np.float32)
    half = num_bars // 2
    idx_half = np.linspace(0, 46, half).astype(np.int32)
    bar_energy = np.concatenate([spec[idx_half], spec[idx_half[::-1]]])
    cols = _sample_gradient((angles / (2.0 * math.pi)) + t_sec * 0.045, palette)

    bar_w = max(8, int(round(ss_size * 0.0056)))
    cap = bar_w * 0.5
    core_w = max(3, bar_w // 3)
    core_cap = core_w * 0.5
    for k in range(num_bars):
        e = float(bar_energy[k])
        length = 20.0 + (e ** 1.12) * max_len * (0.82 + 0.32 * b_now)
        ang = float(angles[k]) - math.pi * 0.5
        ca, sa = math.cos(ang), math.sin(ang)
        x1, y1 = cx + ca * (base_r + 12), cy + sa * (base_r + 12)
        x2, y2 = cx + ca * (base_r + 12 + length), cy + sa * (base_r + 12 + length)
        col = (int(cols[k, 0]), int(cols[k, 1]), int(cols[k, 2]))
        draw.line((x1, y1, x2, y2), fill=col, width=bar_w)
        draw.ellipse((x1 - cap, y1 - cap, x1 + cap, y1 + cap), fill=col)
        draw.ellipse((x2 - cap, y2 - cap, x2 + cap, y2 + cap), fill=col)
        # Subtle bright highlight stripe inside each bar for crispness
        hi = (min(255, col[0] + 70), min(255, col[1] + 70), min(255, col[2] + 70))
        draw.line((x1, y1, x2, y2), fill=hi, width=core_w)
        draw.ellipse((x2 - core_cap, y2 - core_cap, x2 + core_cap, y2 + core_cap), fill=hi)

    return _crisp_composite(layer, ss_size // 2, glow_r=3.2, glow_amt=0.52)


def _draw_silk_rings_2x(
    ss_size: int,
    t_sec: float,
    b_now: float,
    spec: np.ndarray,
    palette: str,
    logo_diam_1x: int,
) -> Image.Image:
    """2x-supersampled razor-sharp concentric glowing contour ribbons."""
    layer = Image.new("RGB", (ss_size, ss_size), (0, 0, 0))
    draw = ImageDraw.Draw(layer)
    cx = cy = ss_size * 0.5

    pts_n = 300
    angles = np.linspace(0.0, 2.0 * math.pi, pts_n + 1, dtype=np.float32)
    ang_sym = np.abs(np.cos(angles * 0.5))
    b_idx = np.clip((ang_sym * 36).astype(np.int32), 0, len(spec) - 1)
    energy = spec[b_idx]

    ribbons = [
        (0.00, 1.00, 1.00, 9, 0.00),
        (0.032, 0.92, 1.15, 7, 0.19),
        (0.064, 0.84, 0.88, 6, 0.37),
        (0.096, 0.76, 1.28, 5, 0.55),
        (0.128, 0.68, 0.75, 4, 0.72),
    ]
    base_r = (logo_diam_1x * 2) * 0.56 * (1.0 + b_now * 0.045)

    for offset, amp_s, freq_m, lw, hue_shift in ribbons:
        r0 = base_r + offset * ss_size * 0.90
        harm = (
            0.44 * np.sin(3.0 * angles + t_sec * 1.4 * freq_m + hue_shift * 6.0)
            + 0.32 * np.cos(4.0 * angles - t_sec * 1.1 * freq_m + hue_shift * 4.0)
            + 0.24 * np.sin(2.0 * angles + t_sec * 0.8)
        )
        r = r0 + (energy * (ss_size * 0.09) * (0.7 + 0.45 * b_now) + harm * ss_size * 0.025) * amp_s
        xs = cx + np.cos(angles) * r
        ys = cy + np.sin(angles) * r
        cols = _sample_gradient(angles / (2.0 * math.pi) + t_sec * 0.045 + hue_shift, palette)

        step = 2
        for k in range(0, pts_n, step):
            col = (int(cols[k, 0]), int(cols[k, 1]), int(cols[k, 2]))
            draw.line((float(xs[k]), float(ys[k]), float(xs[k + step]), float(ys[k + step])), fill=col, width=lw)
            hi = (min(255, col[0] + 95), min(255, col[1] + 95), min(255, col[2] + 95))
            draw.line((float(xs[k]), float(ys[k]), float(xs[k + step]), float(ys[k + step])), fill=hi, width=max(2, lw // 3))

    return _crisp_composite(layer, ss_size // 2, glow_r=3.6, glow_amt=0.62)


def _draw_abstract_aura_2x(
    ss_size: int,
    t_sec: float,
    b_now: float,
    spec: np.ndarray,
    palette: str,
    logo_diam_1x: int,
) -> Image.Image:
    """Abstract fluid aurora petals with crisp luminous outlines + micro-spark dots."""
    base_rgba = Image.new("RGBA", (ss_size, ss_size), (0, 0, 0, 0))
    edge_layer = Image.new("RGB", (ss_size, ss_size), (0, 0, 0))
    edge_draw = ImageDraw.Draw(edge_layer)
    cx = cy = ss_size * 0.5

    pts_n = 220
    angles = np.linspace(0.0, 2.0 * math.pi, pts_n, endpoint=False, dtype=np.float32)
    ang_sym = np.abs(np.cos(angles * 0.5))
    b_idx = np.clip((ang_sym * 32).astype(np.int32), 0, len(spec) - 1)
    energy = spec[b_idx]

    # 4 overlapping translucent fluid aurora petals drifting in opposing directions
    petals = [
        (0.00, 1.00, 1.00, 0.34, 3, 5, 0.14),
        (0.26, 0.94, -0.82, 0.28, 4, 3, 0.11),
        (0.52, 0.88, 1.18, 0.24, 5, 2, 0.10),
        (0.76, 0.82, -1.05, 0.20, 2, 4, 0.09),
    ]
    base_r = (logo_diam_1x * 2) * 0.62 * (1.0 + b_now * 0.055)

    for hue_off, rad_s, speed, fill_alpha, lobes_a, lobes_b, warp_amp in petals:
        petal_img = Image.new("RGBA", (ss_size, ss_size), (0, 0, 0, 0))
        pd = ImageDraw.Draw(petal_img)

        phase = t_sec * speed * 0.95 + hue_off * 6.28318
        wave = (
            0.55 * np.sin(lobes_a * angles + phase)
            + 0.30 * np.cos(lobes_b * angles - phase * 0.72)
            + 0.15 * np.sin((lobes_a + lobes_b) * angles + phase * 0.45)
        )
        r = base_r * rad_s + (wave * warp_amp + energy * 0.14 * (0.75 + 0.45 * b_now)) * ss_size
        xs = cx + np.cos(angles) * r
        ys = cy + np.sin(angles) * r
        poly = [(float(xs[i]), float(ys[i])) for i in range(pts_n)]

        mean_col = _sample_gradient(np.array([hue_off + t_sec * 0.05]), palette)[0]
        mc = (int(mean_col[0]), int(mean_col[1]), int(mean_col[2]), int(255 * fill_alpha))
        pd.polygon(poly, fill=mc)
        # Soft feather inside each translucent petal
        base_rgba = Image.alpha_composite(base_rgba, petal_img)

        # Razor-sharp shimmering rim stroke + floating micro-dots along the outer edge
        cols = _sample_gradient((angles / (2.0 * math.pi)) + hue_off + t_sec * 0.05, palette)
        step = 2
        for k in range(0, pts_n, step):
            nxt = (k + step) % pts_n
            col = (min(255, int(cols[k, 0] * 1.15)), min(255, int(cols[k, 1] * 1.15)), min(255, int(cols[k, 2] * 1.15)))
            edge_draw.line((float(xs[k]), float(ys[k]), float(xs[nxt]), float(ys[nxt])), fill=col, width=4)
        # Crisp floating star-dots around the first two outer petals
        if hue_off < 0.3:
            for k in range(0, pts_n, 7):
                col = (min(255, int(cols[k, 0]) + 55), min(255, int(cols[k, 1]) + 55), min(255, int(cols[k, 2]) + 55))
                dr = 3.2 + 3.2 * float(energy[k])
                edge_draw.ellipse((float(xs[k]) - dr, float(ys[k]) - dr, float(xs[k]) + dr, float(ys[k]) + dr), fill=col)

    # Combine feathered translucent aura fill + crisp glowing edge lines
    fill_rgb = Image.new("RGB", (ss_size, ss_size), (0, 0, 0))
    fill_rgb.paste(base_rgba, (0, 0), base_rgba)
    fill_soft = fill_rgb.filter(ImageFilter.GaussianBlur(radius=18.0))

    fill_1x = fill_soft.resize((ss_size // 2, ss_size // 2), Image.Resampling.LANCZOS)
    edge_1x = _crisp_composite(edge_layer, ss_size // 2, glow_r=3.4, glow_amt=0.68)

    comb = np.asarray(fill_1x, dtype=np.float32) * 0.92 + np.asarray(edge_1x, dtype=np.float32)
    return Image.fromarray(np.clip(comb, 0, 255).astype(np.uint8), mode="RGB")


def render_visualizer_video(
    wav_path: Path,
    bg_image_path: Path,
    output_mp4: Path,
    *,
    logo_path: Path | None = DEFAULT_LOGO_PATH,
    style: str = "radial_bars",
    palette: str = "neon",
    width: int = 1920,
    height: int = 1080,
    fps: int = 30,
    max_sec: float | None = None,
    is_vertical: bool = False,
) -> Path:
    output_mp4.parent.mkdir(parents=True, exist_ok=True)
    tmp_mp4 = output_mp4.with_suffix(".tmp.mp4")

    samples = _decode_audio_mono(wav_path, sample_rate=22050, max_sec=max_sec)
    bands, bass = _compute_audio_features(samples, sample_rate=22050, fps=fps, num_bands=64)
    num_frames = bands.shape[0]
    duration_sec = num_frames / float(fps)

    bg_arr = _prepare_background_cover(bg_image_path, width, height, darken=0.62)
    bg_arr *= _radial_vignette(width, height, strength=0.58)
    bg_u8 = np.clip(bg_arr, 0, 255).astype(np.uint8)

    box_size = min(width, height)  # 1080 on 1920x1080
    ss_size = box_size * 2         # 2160x2160 2x supersampled!
    bx0 = (width - box_size) // 2
    by0 = (height - box_size) // 2
    bg_roi_f = bg_u8[by0 : by0 + box_size, bx0 : bx0 + box_size].astype(np.float32)

    # For wide organic aura, draw on a full-frame 2x canvas so NOTHING ever clips at edges!
    aura_w, aura_h = (width, height) if not is_vertical else (width, height)
    bg_full_f = bg_u8.astype(np.float32)

    logo_diam = int(round(box_size * 0.27))
    logo_img = (
        Image.open(logo_path).convert("RGBA").resize((logo_diam, logo_diam), Image.Resampling.LANCZOS)
        if (logo_path and logo_path.exists())
        else None
    )

    ffmpeg_cmd = [
        "ffmpeg",
        "-y",
        "-f",
        "rawvideo",
        "-vcodec",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{width}x{height}",
        "-r",
        str(fps),
        "-i",
        "-",
        "-i",
        str(wav_path),
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "20",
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
        f"{duration_sec:.3f}",
        "-movflags",
        "+faststart",
        str(tmp_mp4),
    ]

    logger.info(
        "Rendering %d 2x-supersampled frames (style='%s', palette='%s', %.2fs) -> %s...",
        num_frames,
        style,
        palette,
        duration_sec,
        output_mp4,
    )
    proc = subprocess.Popen(ffmpeg_cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdin is not None

    import os

    ss_scale = 1 if os.getenv("AURA_SUPERSAMPLE", "2").strip() == "1" else 2
    bg_full_img = Image.fromarray(bg_u8, mode="RGB")
    logo_cache: dict[int, Image.Image] = {}
    if logo_img is not None:
        logo_cache[logo_diam] = logo_img

    try:
        frame_buf = bg_u8.copy()
        for f_idx in range(num_frames):
            if f_idx > 0 and f_idx % 300 == 0:
                logger.info("Rendered %d/%d visualizer frames (%.0f%%)...", f_idx, num_frames, (f_idx / num_frames) * 100.0)
            t_sec = f_idx / float(fps)
            b_now = float(bass[f_idx])
            spec = bands[f_idx]

            if style == "aura":
                # Native 1x by default (~4x faster on CI CPUs); set AURA_SUPERSAMPLE=2 for 2x.
                ss_aw = aura_w * ss_scale
                ss_ah = aura_h * ss_scale
                core_rgba, glow_rgb = _draw_aura_2x(
                    ss_aw, ss_ah, t_sec, b_now, spec, palette, logo_diam, ss_scale=ss_scale
                )
                full_img = ImageChops.add(bg_full_img, glow_rgb)
                full_img.paste(core_rgba, (0, 0), core_rgba)
                if logo_img is not None:
                    pulse_px = int(round(logo_diam * (1.0 + min(b_now, 1.0) * 0.042)))
                    l_draw = logo_cache.get(pulse_px)
                    if l_draw is None:
                        l_draw = logo_img.resize((pulse_px, pulse_px), Image.Resampling.LANCZOS)
                        logo_cache[pulse_px] = l_draw
                    full_img.paste(l_draw, ((width - pulse_px) // 2, (height - pulse_px) // 2), l_draw)
                proc.stdin.write(full_img.tobytes())
                continue
            elif style == "silk_rings":
                viz_img = _draw_silk_rings_2x(ss_size, t_sec, b_now, spec, palette, logo_diam)
            elif style == "abstract_aura":
                viz_img = _draw_abstract_aura_2x(ss_size, t_sec, b_now, spec, palette, logo_diam)
            else:
                viz_img = _draw_radial_bars_2x(ss_size, t_sec, b_now, spec, palette, logo_diam)

            viz_f = np.asarray(viz_img, dtype=np.float32)
            # Clean screen blend inside center box
            comp_roi = bg_roi_f + viz_f * (1.0 - bg_roi_f / 280.0)
            roi_img = Image.fromarray(np.clip(comp_roi, 0, 255).astype(np.uint8), mode="RGB")

            if logo_img is not None:
                pulse_px = int(round(logo_diam * (1.0 + min(b_now, 1.0) * 0.042)))
                l_draw = (
                    logo_img.resize((pulse_px, pulse_px), Image.Resampling.LANCZOS)
                    if pulse_px != logo_diam
                    else logo_img
                )
                lx = (box_size - pulse_px) // 2
                ly = (box_size - pulse_px) // 2
                roi_img.paste(l_draw, (lx, ly), l_draw)

            frame_buf[by0 : by0 + box_size, bx0 : bx0 + box_size] = np.asarray(roi_img, dtype=np.uint8)
            proc.stdin.write(frame_buf.tobytes())

        proc.stdin.close()
        err = proc.stderr.read() if proc.stderr else b""
        ret = proc.wait()
        if ret != 0:
            if tmp_mp4.exists():
                tmp_mp4.unlink(missing_ok=True)
            raise RuntimeError(f"ffmpeg failed ({ret}):\n{err.decode('utf-8', 'ignore')[-2000:]}")
    except Exception:
        try:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
        except Exception:
            pass
        proc.kill()
        proc.wait()
        if tmp_mp4.exists():
            tmp_mp4.unlink(missing_ok=True)
        raise

    tmp_mp4.replace(output_mp4)
    logger.info("Saved 2x-supersampled visualizer to %s (%d bytes).", output_mp4, output_mp4.stat().st_size)
    return output_mp4


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Render 2x-supersampled audio-reactive visualizer.")
    p.add_argument("--wav", type=Path, required=True)
    p.add_argument("--bg", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--logo", type=Path, default=DEFAULT_LOGO_PATH)
    p.add_argument("--style", choices=["aura", "radial_bars", "silk_rings", "abstract_aura"], default="radial_bars")
    p.add_argument("--palette", choices=["neon", "gold"], default="neon")
    parser_still = p.add_argument("--still", action="store_true", help="Render a single PNG/JPG frame in ~1 second.")
    p.add_argument("--start-sec", type=float, default=0.0, help="Start offset in seconds into the WAV.")
    p.add_argument("--max-sec", type=float, default=None)
    p.add_argument("--vertical", action="store_true")
    return p.parse_args()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    args = parse_args()
    w, h = (1080, 1920) if args.vertical else (1920, 1080)
    if args.still:
        # Ultra-fast ~1s single-frame snapshot for instant visual tuning!
        samples = _decode_audio_mono(args.wav, sample_rate=22050, max_sec=args.start_sec + 1.5)
        offset = int(round(args.start_sec * 22050))
        seg = samples[offset:] if offset < len(samples) else samples
        bands, bass = _compute_audio_features(seg, sample_rate=22050, fps=30, num_bands=64)
        idx = min(len(bands) - 1, 15)
        bg_arr = _prepare_background_cover(args.bg, w, h, darken=0.62) * _radial_vignette(w, h, strength=0.58)
        bg_u8 = np.clip(bg_arr, 0, 255).astype(np.uint8)
        box_size = min(w, h)
        logo_diam = int(round(box_size * 0.27))
        logo_img = (
            Image.open(args.logo).convert("RGBA").resize((logo_diam, logo_diam), Image.Resampling.LANCZOS)
            if (args.logo and args.logo.exists())
            else None
        )
        if args.style == "aura":
            core_rgba, glow_rgb = _draw_aura_2x(w * 2, h * 2, args.start_sec + 0.5, float(bass[idx]), bands[idx], args.palette, logo_diam)
            comp = np.clip(bg_u8.astype(np.float32) + np.asarray(glow_rgb, dtype=np.float32) * 0.42, 0, 255).astype(np.uint8)
            full_img = Image.fromarray(comp, mode="RGB")
            full_img.paste(core_rgba, (0, 0), core_rgba)
        else:
            ss_size = box_size * 2
            bx0, by0 = (w - box_size) // 2, (h - box_size) // 2
            roi_f = bg_u8[by0 : by0 + box_size, bx0 : bx0 + box_size].astype(np.float32)
            if args.style == "silk_rings":
                viz_img = _draw_silk_rings_2x(ss_size, args.start_sec + 0.5, float(bass[idx]), bands[idx], args.palette, logo_diam)
            elif args.style == "abstract_aura":
                viz_img = _draw_abstract_aura_2x(ss_size, args.start_sec + 0.5, float(bass[idx]), bands[idx], args.palette, logo_diam)
            else:
                viz_img = _draw_radial_bars_2x(ss_size, args.start_sec + 0.5, float(bass[idx]), bands[idx], args.palette, logo_diam)
            comp_roi = roi_f + np.asarray(viz_img, dtype=np.float32) * (1.0 - roi_f / 280.0)
            full_img = Image.fromarray(bg_u8, mode="RGB")
            full_img.paste(Image.fromarray(np.clip(comp_roi, 0, 255).astype(np.uint8), mode="RGB"), (bx0, by0))
        if logo_img is not None:
            full_img.paste(logo_img, ((w - logo_diam) // 2, (h - logo_diam) // 2), logo_img)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        full_img.save(args.out)
        logger.info("Saved instant preview frame to %s", args.out)
        return 0
    render_visualizer_video(
        wav_path=args.wav,
        bg_image_path=args.bg,
        output_mp4=args.out,
        logo_path=args.logo,
        style=args.style,
        palette=args.palette,
        width=w,
        height=h,
        max_sec=args.max_sec,
        is_vertical=args.vertical,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
