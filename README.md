# Amyai — Automated Hindi Indie-Pop / Lo-Fi R&B Music Agent

Daily Python automation that generates original Hindi-Urdu indie-pop / lo-fi R&B tracks with **Gemini + Lyria**, creates per-track **Nano Banana 3** cover artwork, renders crisp `1920×1080` YouTube videos with an **audio-reactive `aura` visualizer**, builds matching `9:16` **Instagram & Facebook Reels** with custom zero-cost thumbnails, and publishes automatically via **GitHub Actions**.

---

## Project Structure

```text
.
├── .github/workflows/
│   ├── publish_track.yml        # Daily cron (12:30 UTC / 18:00 IST), inbox push, & manual trigger
│   └── test_ig.yml              # Manual Instagram-only smoke test (10s sample Reel)
├── assets/
│   ├── amyai_logo.png           # Circular channel logo (centered in aura / corner on still covers)
│   └── cover_base.mp4           # Fallback looping video cover if cover generation is disabled
├── config/
│   └── channel.json             # Models, BPM, scenes, visualizer, privacy, hashtags, toggles
├── data/
│   └── keywords.json            # 24 poetic Hindi-Urdu keywords (3–4 unused picked per track)
├── inbox/
│   └── README.md                # Mobile upload instructions (push audio to auto-publish)
├── prompts/
│   ├── lyrics_system.txt        # Gemini songwriting & phonetic pronunciation instructions
│   ├── music_prompt.txt         # Lyria sonic direction template
│   ├── description_template.txt # YouTube description layout (timestamps, lyrics, CTA, hashtags)
│   ├── cover_prompt.txt         # Locked wide-angle cinematic cover prompt template
│   └── templates/               # Artist-free Lyria style templates (indie-pop, Punjabi trap-pop)
├── queue/
│   ├── history.json             # Auto-updated log of uploaded tracks, video_ids, keywords & scenes
│   ├── next_track.json          # Optional one-shot overrides (auto-archived & cleared on upload)
│   └── archive/                 # Archived next_track.json overrides after upload
├── scripts/
│   ├── yt_auth.py               # One-time OAuth helper to print YouTube refresh tokens
│   ├── agent.py                 # Main daily pipeline (plan, audio, cover, video, YouTube upload)
│   ├── render_aura_viz.py       # 2x-supersampled audio-reactive visualizer (aura/radial/silk/abstract)
│   ├── make_thumbnail.py        # Zero-cost Pillow thumbnails & Reel overlay ('PRESENTS BY AMYAI')
│   ├── make_reel.py             # 9:16 uncropped slow->high Reel builder (matching aura visualizer)
│   ├── ig_publish.py            # Instagram Graph API publisher (AI label + first comment)
│   └── fb_publish.py            # Facebook Page Reels publisher (3-step upload + first comment)
├── client_secret.json           # Local OAuth file (git-ignored)
├── .env                         # Local secrets (git-ignored)
├── build/                       # Generated .json / .wav / .jpg / .mp4 files (git-ignored)
├── TESTING.md                   # Local testing guide (8-10s Reels, genre tests, new repo setup)
├── requirements.txt
```

---

## Quick Links
- **[TESTING.md](TESTING.md)** — Local testing (free concept check, 20s music/pronunciation tests, 8–10s Reel snap, dry-runs, Meta token check) + step-by-step checklist to clone this repo for a new channel (e.g., **Café Jazz / Ambient**).
- **[inbox/README.md](inbox/README.md)** — Mobile MP3 upload instructions.

---

## 1. Prerequisites

- **Python 3.12+** (local dev on 3.14; GitHub Actions uses 3.12)
- **ffmpeg** (`ffprobe` included) + **Pillow** & **numpy** (in `requirements.txt`)
  - macOS: `brew install ffmpeg`
  - Ubuntu/Debian: `sudo apt-get install -y ffmpeg fonts-liberation` *(installed automatically in GitHub Actions)*
- **Google AI Studio / Gemini API key** (`GEMINI_API_KEY`) with **Paid Tier billing** (required for `lyria-4` ~\$0.10/song and `gemini-nano-banana-3` 2K cover ~\$0.05/song).
- **Google Cloud OAuth Desktop credentials** (`client_secret.json`) with **YouTube Data API v3** enabled.
- **Meta Business System User Token** (recommended so it never expires on logout) with:
  - `pages_show_list`
  - `pages_read_engagement`
  - `pages_manage_posts` *(required for Facebook Page Reels)*
  - `instagram_basic`
  - `instagram_content_publish`

---

## 2. Local Setup

```bash
cd amyai-agent
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python scripts/yt_auth.py
```

Create a local `.env` file (git-ignored):

```env
GEMINI_API_KEY=your_gemini_api_key
YT_CLIENT_ID=your_client_id
YT_CLIENT_SECRET=your_client_secret
YT_REFRESH_TOKEN=your_refresh_token

# Instagram Reels publishing (optional locally)
IG_USER_ID=your_ig_business_account_id
IG_ACCESS_TOKEN=your_system_user_token

# Facebook Page Reels publishing (reuses IG_ACCESS_TOKEN if FB_ACCESS_TOKEN is unset)
FB_PAGE_ID=your_facebook_page_id
```

---

## 3. Running & Testing Locally

```bash
# 1. Offline plan preview (free — skips YouTube, Lyria, ffmpeg)
.venv/bin/python scripts/agent.py --skip-audio

# 2. Full local dry run (no upload)
.venv/bin/python scripts/agent.py --dry-run

# 3. Generate YouTube (1280x720) & Instagram (1080x1920) thumbnails only
.venv/bin/python scripts/make_thumbnail.py --track-id <track_id>

# 4. Generate a quick 5s Reel sample (omit --clip-sec for full 38s)
.venv/bin/python scripts/make_reel.py --track-id <track_id> --clip-sec 5

# 5. Dry-run Instagram & Facebook publishers (posts nothing live)
.venv/bin/python scripts/ig_publish.py --track-id <track_id> --dry-run
.venv/bin/python scripts/fb_publish.py --track-id <track_id> --dry-run

# 6. Upload an existing build WITHOUT re-billing Gemini/Lyria
.venv/bin/python scripts/agent.py --track-id <track_id>
```

---

## 4. Customizing Without Touching Code

| What you want to change | File to edit |
| --- | --- |
| Channel name, models (`text_model`, `lyria_model`, `image_model`), `bpm_range`, `genre_pool`, `privacy_status`, `visualizer_style` (`aura`, `radial_bars`, `silk_rings`, `abstract_aura`), `visualizer_palette` (`neon`, `gold`), 23 `cover_scenes`, `fetch_comments`, hashtags | `config/channel.json` |
| Lyric tone, phonetic/Devanagari mode, songwriting rules | `prompts/lyrics_system.txt` |
| Lyria sonic direction template | `prompts/music_prompt.txt` |
| Cover image wide-angle prompt template | `prompts/cover_prompt.txt` |
| YouTube description layout, credits, CTA | `prompts/description_template.txt` |
| Rotating poetic keyword bank | `data/keywords.json` |
| Daily schedule (`30 12 * * *` = 18:00 IST) | `.github/workflows/publish_track.yml` |

---

## 5. GitHub Actions Setup

### Repository Secrets (`Settings → Secrets and variables → Actions → Secrets`)
- `GEMINI_API_KEY`
- `YT_CLIENT_ID`
- `YT_CLIENT_SECRET`
- `YT_REFRESH_TOKEN`
- `IG_USER_ID` *(Instagram Business Account ID)*
- `IG_ACCESS_TOKEN` *(Meta System User token — never expires)*
- `FB_PAGE_ID` *(Facebook Page ID)*
- `FB_ACCESS_TOKEN` *(optional — falls back to `IG_ACCESS_TOKEN`)*

### Workflow Permissions
Ensure `Settings → Actions → General → Workflow permissions` is set to **Read and write permissions** so the bot can commit `queue/history.json`, `queue/next_track.json`, `queue/archive/`, and cleared `inbox/` files (`[skip ci]`).

### Triggers
- **Daily cron:** `12:30 UTC` (**18:00 IST**)
- **Inbox push:** pushing an audio file to `inbox/` (see `inbox/README.md`)
- **Manual run:** **Actions → Publish Daily Amyai Track → Run workflow** (`track_id`, `dry_run`)
- **IG smoke test:** **Actions → test_ig → Run workflow**

---

## 6. How the Pipeline & Failure Handling Work

1. **`agent.py` (YouTube):** Plans track (`gemini-3.5-flash-lite`), generates audio (`lyria-4`) or converts `inbox/` audio, generates 2K cover (`gemini-nano-banana-3`), renders `1920×1080` video with `aura/neon` visualizer, creates titled `1280×720` thumbnail (`PRESENTS BY AMYAI`), uploads to YouTube (`unlisted`, `containsSyntheticMedia: true`), appends to `queue/history.json`, clears `inbox/`, and archives/resets `queue/next_track.json`.
2. **`make_reel.py` (9:16 Reel):** Auto-picks the best **38s** slow → high buildup/drop, renders an uncropped `1080×1920` Reel MP4 with the matching `aura/neon` visualizer, `PRESENTS BY AMYAI` / title above, `OUT NOW • FULL SONG ON YOUTUBE` below, matching `*_ig_cover.jpg`, and a clean caption (4 hashtags).
3. **Artifacts:** Saves `*_reel.mp4`, `*_reel_caption.txt`, `*_ig_cover.jpg`, and `*_thumbnail.jpg` for **14 days**.
4. **`ig_publish.py` (`continue-on-error: true`):** Hosts the Reel + cover on a temporary public GitHub Release (auto-deleted in `finally:`), publishes with `is_ai_generated=true`, and posts the first comment: *"Skip or repeat? Be honest 👇 | Full song waiting in bio 🎧"*.
5. **`fb_publish.py` (`continue-on-error: true`):** Uploads MP4 bytes directly to the Facebook Page via `/{page_id}/video_reels`, reads `video_id` from `queue/history.json`, and posts the first comment: *"Full song out now on YouTube 🎧👉 https://youtu.be/{video_id}"*.
6. **Commit state:** Runs whenever **YouTube succeeded** — even if Instagram or Facebook failed — so processed songs are never re-uploaded to YouTube.
7. **Failure alert:** If Instagram or Facebook failed, the final step marks the run **red** with a clear warning telling you which platform to check.

---

## 7. Troubleshooting

- **`code: 190, error_subcode: 467` (User logged out):** Replace `IG_ACCESS_TOKEN` with a **System User** token (`Never` expiration) from `business.facebook.com/settings`.
- **`code: 100, error_subcode: 33` on Instagram:** `IG_USER_ID` must be the Instagram **Business Account ID** (`1784...`), not the Facebook Page ID.
- **`uploadLimitExceeded` on YouTube:** Wait for YouTube's rolling 24-hour upload limit to reset; `inbox/` audio is preserved safely until YouTube succeeds.
- **`429 Too Many Requests` on `lyria-4`:** Confirm Paid Tier billing is enabled on your `GEMINI_API_KEY` project.
- **Resetting queue history:** Back up `queue/history.json` locally first, then set `queue/history.json` to `[]` and `queue/next_track.json` to `{}`.
