# Amyai — Automated Hindi Indie-Pop / Lo-Fi R&B YouTube Agent

Daily Python automation that generates original dreamy Hindi-Urdu indie-pop / lo-fi R&B tracks with **Gemini + Lyria**, renders a `1920×1080` video with **ffmpeg**, uploads to YouTube (with AI synthetic media disclosure), and runs automatically every day via **GitHub Actions**.

---

## Project Structure

```text
.
├── .github/workflows/
│   └── publish_track.yml        # Daily cron (12:30 UTC / 18:00 IST) + manual trigger
├── assets/
│   └── cover_base.png           # Default 16:9 cover artwork (Amyai)
├── config/
│   └── channel.json             # Channel name, models, BPM range, genre pool, privacy, hashtags
├── data/
│   └── keywords.json            # 24 poetic Hindi-Urdu keywords (3–4 unused picked per track)
├── prompts/
│   ├── lyrics_system.txt        # Gemini songwriting & vibe instructions
│   ├── music_prompt.txt         # Lyria sonic direction template
│   └── description_template.txt # YouTube description layout (timestamps, lyrics, CTA, hashtags)
├── queue/
│   ├── history.json             # Auto-updated log of uploaded tracks & keywords
│   ├── next_track.json          # Optional one-shot overrides (auto-archived & cleared on upload)
│   └── archive/                 # Archived next_track.json overrides after upload
├── scripts/
│   ├── yt_auth.py               # One-time OAuth helper to print YouTube refresh tokens
│   └── agent.py                 # Main daily pipeline
├── client_secret.json           # Local OAuth file (git-ignored — never commit)
├── .env                         # Local secrets (git-ignored — never commit)
├── build/                       # Generated .json / .wav / .mp4 files (git-ignored)
└── requirements.txt
```

---

## 1. Prerequisites

- **Python 3.12+** (local dev tested on Python 3.14; GitHub Actions uses 3.12)
- **ffmpeg** (`ffprobe` included)
  - macOS: `brew install ffmpeg`
  - Ubuntu/Debian: `sudo apt-get install -y ffmpeg` *(installed automatically in GitHub Actions)*
- **Google AI Studio / Gemini API key** (`GEMINI_API_KEY`)
  - **Paid Tier / Cloud Billing is required** for Lyria audio generation (`lyria-4` has no free tier; ~\$0.10 per track).
- **Google Cloud OAuth Desktop credentials** (`client_secret.json`) with **YouTube Data API v3** enabled.

---

## 2. Local Setup

Run these commands from inside this project folder:

```bash
# 1. Create and activate a virtual environment
python3 -m venv .venv
source .venv/bin/activate

# 2. Install dependencies
pip install -r requirements.txt

# 3. Run one-time YouTube OAuth sign-in
python scripts/yt_auth.py
```

`yt_auth.py` opens your browser for consent (`youtube.upload` and `youtube.readonly`) and prints:
- `YT_CLIENT_ID`
- `YT_CLIENT_SECRET`
- `YT_REFRESH_TOKEN`

Create a local `.env` file (ignored by git) with those values plus your Gemini key:

```env
GEMINI_API_KEY=your_gemini_api_key
YT_CLIENT_ID=your_client_id
YT_CLIENT_SECRET=your_client_secret
YT_REFRESH_TOKEN=your_refresh_token
```

---

## 3. Running Locally

### Test Gemini planning only (free — no Lyria, no ffmpeg, no upload)
```bash
python scripts/agent.py --skip-audio
```
Saves and prints `build/<track_id>.json`.

### Full dry run (Gemini + Lyria + ffmpeg, no YouTube upload)
```bash
python scripts/agent.py --dry-run
```
Saves:
- `build/<track_id>.json` (metadata + final duration-aware description)
- `build/<track_id>.wav` (generated audio)
- `build/<track_id>.mp4` (`1920×1080` H.264 stillimage + `320k` AAC)

Preview the video:
```bash
open build/<track_id>.mp4
```

### Upload to YouTube (and update `queue/history.json`)
```bash
# Fresh full run + upload
python scripts/agent.py

# Or upload an existing build WITHOUT re-calling Gemini, Lyria, or ffmpeg
python scripts/agent.py --track-id <track_id>
```

> Passing `--track-id <id>` automatically reuses any existing `build/<id>.json`, `build/<id>.wav`, and `build/<id>.mp4` so retries never re-bill Lyria or overwrite matching metadata.

### Temporary privacy override from terminal
```bash
YT_PRIVACY_STATUS=unlisted python scripts/agent.py
```

---

## 4. Customizing Without Touching Python Code

| What you want to change | File to edit |
| --- | --- |
| Channel name, models (`text_model`, `lyria_model`), `bpm_range`, `genre_pool`, `cover_image`, `privacy_status` (`public`/`unlisted`/`private`), AI disclosure flag, hashtags | `config/channel.json` |
| Lyric tone, language mix, Mitraz/Arooh vibe, songwriting rules | `prompts/lyrics_system.txt` |
| Lyria sound direction, instruments, vocal style, mood | `prompts/music_prompt.txt` |
| YouTube description layout, credits, CTA, emojis | `prompts/description_template.txt` |
| Rotating Hindi-Urdu poetic keyword bank | `data/keywords.json` |
| Cover image artwork | `assets/cover_base.png` (or update `cover_image` in `config/channel.json`) |
| Daily schedule (currently `30 12 * * *` = 18:00 IST) | `.github/workflows/publish_track.yml` |

### Switching between `public` and `unlisted` (for review)
Edit `privacy_status` in `config/channel.json`:
- `"public"` — publishes immediately (default)
- `"unlisted"` — lets you review in YouTube Studio before making it public
- `"private"` — visible only to you

### One-shot override for the next track (`queue/next_track.json`)
Add any subset of fields to `queue/next_track.json`:

```json
{
  "track_title": "Aakhri Train",
  "mood": "Bittersweet midnight nostalgia",
  "tempo_bpm": 90,
  "privacy_status": "unlisted",
  "extra_instructions": "Set the story on a quiet rainy railway platform at 2 AM."
}
```

Supported keys: `track_id`, `track_title`, `theme`, `mood`, `genre`, `tempo_bpm`, `keywords`, `lyrics`, `featured_lyrics`, `music_prompt`, `youtube_title`, `description_hook`, `hashtags`, `tags`, `cover_image`, `privacy_status`, `contains_synthetic_media`, `extra_instructions`.

After a **successful upload**, the agent archives the used overrides to `queue/archive/` and resets `queue/next_track.json` to `{}` so daily scheduled runs stay automatic. (`--dry-run`, `--skip-audio`, and failed runs leave `next_track.json` untouched.)

---

## 5. GitHub Actions Setup

1. **Push this project to a GitHub repository.**
   `.gitignore` already excludes `client_secret.json`, `.env`, `token.json`, and `build/`.
2. **Add repository secrets** (`Settings → Secrets and variables → Actions → Secrets`):
   - `GEMINI_API_KEY`
   - `YT_CLIENT_ID`
   - `YT_CLIENT_SECRET`
   - `YT_REFRESH_TOKEN`
3. *(Optional)* Add a repository variable (`Settings → Secrets and variables → Actions → Variables`):
   - `LYRIA_MODEL` (defaults to `lyria_model` in `config/channel.json`, currently `lyria-4`)
4. **Verify workflow permissions**: Ensure `Settings → Actions → General → Workflow permissions` allows **Read and write permissions** (the workflow commits updated `queue/history.json`, `queue/next_track.json`, and `queue/archive/`).
5. **Run a test manually**: Go to **Actions → Publish Daily Kishvaz Track → Run workflow**.
   - Optional inputs: `track_id` (to resume a cached track) and `dry_run` (`true` to skip uploading).
   - Scheduled runs fire automatically every day at **12:30 UTC (18:00 IST)**.
   - If a run fails after generating audio, `build/*.wav` and `build/*.json` are saved as workflow artifacts for 7 days.

---

## 6. How the Pipeline Works

1. Loads external configs, prompts, keyword bank, `queue/history.json`, and optional `queue/next_track.json`.
2. Fetches recent viewer comments via `commentThreads.list` on the latest 3 uploads (skips gracefully on empty history or HTTP 403).
3. Picks **3–4 unused poetic keywords** (excluding words used in the last 3 history entries).
4. Calls `gemini-3.5-flash-lite` via standard `generate_content` with structured JSON output and bounded exponential backoff on HTTP `429`.
5. Calls `generate_audio_track()` (`lyria-4`, skipped if `build/<id>.wav` already exists).
6. Measures actual WAV duration (`ffprobe`, with stdlib `wave` fallback) and formats the YouTube description with proportionally scaled timestamps (automatically omitted if audio is under 45 seconds).
7. Pads/scales `cover_base.png` onto a `1920×1080` `#F6F2E9` canvas with `ffmpeg` (`libx264 -tune stillimage`, `yuv420p`, `320k` AAC `48 kHz`, `+faststart`).
8. Uploads to YouTube (Category `10` Music) with `containsSyntheticMedia: true` (AI disclosure) and appends the record to `queue/history.json`.

---

## 7. Troubleshooting

- **`429 Too Many Requests` on `lyria-4`**: Confirm `GEMINI_API_KEY` belongs to a Google Cloud / AI Studio project with **Paid Tier billing enabled** (`https://aistudio.google.com/rate-limit`). Lyria models have no free tier.
- **`404 NOT_FOUND` on text model**: Update `text_model` in `config/channel.json` to an active model available on your key (default: `gemini-3.5-flash-lite`).
- **`HTTP 403` when reading comments**: `commentThreads.list` officially lists `https://www.googleapis.com/auth/youtube.force-ssl` as its scope in some cases. The agent safely skips comments instead of failing; if you want comments enabled and hit 403, add `youtube.force-ssl` to `SCOPES` in `scripts/yt_auth.py` and regenerate `YT_REFRESH_TOKEN`.
- **Videos locked to `private` after API upload**: Unverified Google Cloud OAuth projects can have API uploads restricted by YouTube until the project completes API verification/audit.
- **Want to reset a test upload**: Delete the video in YouTube Studio and remove its entry from `queue/history.json`.
