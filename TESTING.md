# Local Testing & New Channel Setup Guide

Use this guide to **test music taste, lyrics, visuals, thumbnails, and 8–10s Reels locally** before pushing to GitHub — or to **clone this repo for a brand-new channel** (e.g., Café Jazz, Ambient, Lo-Fi).

> Always run commands from inside `/Users/amy/Documents/YTmusic/amyai-agent` using `.venv/bin/python`.

---

## 1. Local Quick Tests (Fast & Safe)

### A. Test Song Concept / Lyrics Only (\$0 — no audio, no video, no upload)
```bash
.venv/bin/python scripts/agent.py --skip-audio --style indie_pop
```
Saves and prints `build/<track_id>.json` so you can verify `track_title` (1–2 words), `youtube_title` (SEO hook), `lyrics`, `lyria_lyrics` (`devanagari` / `romanized`), `music_prompt`, `hashtags`, and `description_hook`.

### A2. Generate Audio WAV Only with a Configured Style (~\$0.10 — skips cover/video/upload)
```bash
.venv/bin/python scripts/agent.py --audio-only --style indie_pop --track-id test-indie-pop
open build/test-indie-pop.wav

.venv/bin/python scripts/agent.py --audio-only --style romantic_ballad --track-id test-ballad
open build/test-ballad.wav
```

### B. Test Music Taste / Pronunciation (~\$0.10 per clip, skips cover/video/upload)
Test **any** genre (Hindi indie-pop, Devanagari vs Romanized, Café Jazz, Ambient) directly with `generate_audio_track()`:

```bash
# Example 1: Hindi Devanagari hook test
.venv/bin/python -c '
import pathlib, sys
from dotenv import load_dotenv
load_dotenv()
sys.path.insert(0, "scripts")
import agent

agent.generate_audio_track(
    track_id="test-devanagari",
    music_prompt=(
        "92 BPM modern Hindi indie-pop, A minor. Simple steady acoustic guitar, soft kick and bass only. "
        "Dry centered forward South Asian male tenor lead vocal, crisp consonant articulation, "
        "open vowels, minimal reverb, no melisma, no Western accent. Start vocals at 0:02. Target duration: 20 seconds."
    ),
    lyrics="[Chorus]\nरात भर तेरी याद आती है,\nदिल मेरा बस तुझे चाहता है",
    lyria_model="lyria-4",
    output_path=pathlib.Path("build/test_devanagari.wav"),
)
' && open build/test_devanagari.wav

# Example 2: Instrumental Café Jazz / Ambient test
.venv/bin/python -c '
import pathlib, sys
from dotenv import load_dotenv
load_dotenv()
sys.path.insert(0, "scripts")
import agent

agent.generate_audio_track(
    track_id="test-cafe-jazz",
    music_prompt=(
        "78 BPM warm acoustic café jazz, instrumental only, no vocals. Soft brushed snare, "
        "walking upright bass, warm Rhodes electric piano chords, mellow saxophone melody, "
        "cozy rainy coffee shop ambience. Target duration: 20 seconds."
    ),
    lyrics="[Instrumental]",
    lyria_model="lyria-4",
    output_path=pathlib.Path("build/test_cafe_jazz.wav"),
)
' && open build/test_cafe_jazz.wav
```

### C. Quick Visualizer Preview (\$0 — ~1s still frame or ~10s video)
```bash
# Single PNG frame (~1s)
.venv/bin/python scripts/render_aura_viz.py \
  --wav build/<track_id>.wav \
  --bg build/<track_id>_cover.jpg \
  --out build/viz_preview.png \
  --style aura --palette neon --still

# 5-second video clip (~10-20s)
.venv/bin/python scripts/render_aura_viz.py \
  --wav build/<track_id>.wav \
  --bg build/<track_id>_cover.jpg \
  --out build/viz_5s.mp4 \
  --style aura --palette neon --max-sec 5
open build/viz_5s.mp4
```
Available `--style` values: `aura`, `radial_bars`, `silk_rings`, `abstract_aura`.  
Available `--palette` values: `neon`, `gold`.

### D. Quick 8–10s Instagram / Facebook / Shorts Reel Snap (\$0)
```bash
# Fast 10-second Reel preview (reuses YouTube MP4 if present)
.venv/bin/python scripts/make_reel.py --track-id <track_id> --clip-sec 10
open build/<track_id>_reel.mp4 build/<track_id>_ig_cover.jpg
```
*(Omit `--clip-sec 10` for the full 38-second Reel.)*

### E. Thumbnails Only (\$0 — <1s)
```bash
.venv/bin/python scripts/make_thumbnail.py --track-id <track_id>
open build/<track_id>_thumbnail.jpg build/<track_id>_ig_cover.jpg
```

### F. Dry-Run All Publishers (Posts NOTHING Live)
```bash
.venv/bin/python scripts/ig_publish.py --track-id <track_id> --dry-run
.venv/bin/python scripts/fb_publish.py --track-id <track_id> --dry-run
.venv/bin/python scripts/yt_publish_short.py --track-id <track_id> --dry-run
.venv/bin/python scripts/yt_make_public.py --dry-run
.venv/bin/python scripts/notify_email.py
```

### G. Read-Only Meta (IG + FB) Token & Permission Check (\$0, posts nothing)
```bash
.venv/bin/python -c '
import os, urllib.request, urllib.error
from dotenv import load_dotenv
load_dotenv()
ig_id = os.getenv("IG_USER_ID", "").strip()
fb_id = os.getenv("FB_PAGE_ID", "").strip()
tok = os.getenv("FB_ACCESS_TOKEN", "").strip() or os.getenv("IG_ACCESS_TOKEN", "").strip()
for label, url in [
    ("permissions", f"https://graph.facebook.com/v27.0/me/permissions?access_token={tok}"),
    ("instagram", f"https://graph.facebook.com/v27.0/{ig_id}?fields=id,username&access_token={tok}"),
    ("facebook_page", f"https://graph.facebook.com/v27.0/{fb_id}?fields=id,name&access_token={tok}"),
]:
    try:
        with urllib.request.urlopen(url, timeout=15) as r:
            print(f"[OK] {label}:", r.read().decode())
    except urllib.error.HTTPError as e:
        print(f"[ERR {e.code}] {label}:", e.read().decode())
'
```
Required permissions: `pages_show_list`, `pages_read_engagement`, `pages_manage_posts`, `instagram_basic`, `instagram_content_publish`.

---

## 2. Setting Up a New Repo for a Different Music Taste (e.g., Café Jazz)

Copy this repository into a new GitHub repo and customize **only** these files — no Python changes required:

### A. Creative & Brand Files to Update
| File | What to change for Café Jazz / new channel |
| --- | --- |
| `config/channel.json` | `channel_name`, `bpm_range` (e.g. `[70, 88]`), `genre_pool`, `music_style` / `music_styles`, `cover_scenes`, `visualizer_palette` (`"gold"` looks great for Jazz!), `default_language` (`"en"`), `youtube_title_hooks`, `youtube_hashtags`, `instagram_hashtags`, `facebook_hashtags`, `shorts_hashtags`, `required_hashtags`, `fallback_hashtags` |
| `prompts/styles/*.txt` | One file per music style (add new styles and register in `config/channel.json` `music_styles`) |
| `prompts/lyrics_system.txt` | Songwriting rules (for instrumental channels, instruct *"instrumental only, no vocals"*) |
| `prompts/cover_prompt.txt` | Visual aesthetic for Nano Banana 3 covers (e.g., warm sunlit café, vinyl, coffee cup) |
| `prompts/description_template.txt` | YouTube description layout, credits, CTA |
| `data/keywords.json` | Rotating themes/moods (e.g., `espresso`, `rainy window`, `vinyl`, `bossa nova`, `morning brew`) |
| `assets/amyai_logo.png` | Replace with your new channel's circular RGBA PNG logo (update `logo_image` in `config/channel.json`) |
| `queue/history.json` | Start fresh with `[]` |
| `queue/pending.json` | Start fresh with `{}` |
| `queue/approval.json` | Start fresh with `{}` |

### B. GitHub Secrets & Environment in the New Repo
1. **Repository Secrets** (`Settings → Secrets and variables → Actions → Secrets`):
   - `GEMINI_API_KEY`
   - `YT_CLIENT_ID`, `YT_CLIENT_SECRET`, `YT_REFRESH_TOKEN` *(generated via `.venv/bin/python scripts/yt_auth.py` signed into the NEW YouTube channel — must include `https://www.googleapis.com/auth/youtube` scope)*
   - `IG_USER_ID`, `IG_ACCESS_TOKEN` *(Meta System User token with `Never` expiration)*
   - `FB_PAGE_ID` *(new Facebook Page ID)*
   - `SMTP_USER`, `SMTP_PASS`, `REVIEW_EMAIL_TO` *(optional review email)*
2. **Workflow Permissions:** `Settings → Actions → General → Read and write permissions`.
3. **Approval Environment:** `Settings → Environments → New environment → release-approval` → add yourself as **Required reviewer**.

---

## 3. Custom Metadata for an Uploaded MP3 (Optional Sidecar)
Drop a matching `.txt` or `.json` file next to your MP3 in `inbox/` (same base filename):
```text
inbox/midnight-espresso.mp3
inbox/midnight-espresso.txt
```
See `inbox/README.md` for the exact format.
