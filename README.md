# Amyai — Automated Music Production & Multi-Platform Release Pipeline

Automates **YouTube (`1920×1080` + Shorts)**, **Instagram Reels**, and **Facebook Page Reels** from either your own uploaded MP3s (`inbox/`) or optional on-demand AI tracks (**Gemini + Lyria**), with **per-song isolated pipelines**, **manual approval gates**, **exact IST release timers**, and a **daily 4:00 PM IST HTML digest email**.

---

## Project Structure

```text
.
├── .github/workflows/
│   ├── publish_track.yml        # Scan inbox/ & run isolated per-song matrix prepare jobs
│   ├── release_song.yml         # Per-song approval + 5:58 PM / 7:57 / 8:27 PM IST release
│   ├── publish_scheduled.yml    # Manual immediate publish by track/artifact & platform
│   ├── daily_digest.yml         # 4:00 PM IST HTML approval digest email
│   ├── cleanup_staged.yml       # Delete exact artifact or remove stuck track_id from queues
│   ├── approve_release.yml      # Legacy manual approval helper (superseded by release_song.yml)
│   └── test_ig.yml              # Manual Instagram smoke test (10s Reel)
├── assets/
│   ├── amyai_logo.png           # Circular channel logo (centered in aura / corner on still covers)
│   └── cover_base.mp4           # Fallback looping video cover if cover generation is disabled
├── config/
│   └── channel.json             # Models, BPM, styles, scenes, visualizer, per-platform hashtags, SEO title hooks
├── data/
│   └── keywords.json            # 40 poetic Hindi-Urdu keywords (3–4 unused picked per AI track)
├── inbox/
│   └── README.md                # Upload 1, 2, or 3+ MP3s to trigger isolated prepare pipelines
├── prompts/
│   ├── lyrics_system.txt        # Gemini songwriting & Devanagari/Romanized lyric rules
│   ├── music_prompt.txt         # Fallback Lyria prompt (used only if music_styles is empty)
│   ├── styles/                  # Active configurable music styles (indie_pop, romantic_ballad)
│   ├── description_template.txt # YouTube description layout (timestamps, lyrics, CTA, hashtags)
│   └── cover_prompt.txt         # Locked wide-angle cinematic cover prompt template
├── queue/
│   ├── pending.json             # Multi-song queue with per-platform flags (yt/ig/fb/short)
│   ├── approval.json            # Backwards-compatible mirror of the latest staged track
│   └── history.json             # Uploaded track log (prevents repeating titles/keywords/scenes)
├── scripts/
│   ├── yt_auth.py               # One-time OAuth helper (includes youtube scope for public flip)
│   ├── agent.py                 # Plan, audio/inbox conversion, cover, aura video, YT unlisted upload
│   ├── render_aura_viz.py       # 2x-supersampled LANCZOS audio-reactive visualizer
│   ├── make_thumbnail.py        # Zero-cost Pillow thumbnails & Reel overlay ('PRESENTS BY AMYAI')
│   ├── make_reel.py             # 9:16 uncropped Reel builder (reuses YouTube MP4 — no re-render)
│   ├── ig_publish.py            # Instagram Graph API publisher (AI label + first comment)
│   ├── fb_publish.py            # Facebook Page Reels publisher (3-step upload + first comment)
│   ├── yt_publish_short.py      # YouTube Shorts uploader (reuses 9:16 Reel MP4)
│   ├── yt_make_public.py        # Flips unlisted YouTube video to public at 5:58 PM IST
│   ├── approval_state.py        # Multi-song queue manager (pending.json + approval.json)
│   ├── notify_email.py          # Single-track review email (with #artifacts link)
│   ├── send_daily_digest.py     # 4:00 PM IST HTML approval digest email
│   └── gcs_stage.py             # Optional GCS staging (skipped automatically if unset)
├── TESTING.md                   # Local testing guide (audio-only, 8–10s Reels, new genre/repo setup)
├── client_secret.json           # Local OAuth file (git-ignored)
├── .env                         # Local secrets (git-ignored)
├── build/                       # Generated artifacts (git-ignored)
└── requirements.txt
```

---

## Connected Pipeline Flow & Job Counts

```text
Upload song1.mp3, song2.mp3, song3.mp3 → inbox/   (or manual generate_with_ai=true)
                    │
                    ▼
[publish_track.yml]  "Prepare Inbox Songs (Per-Song Matrix)"
  • Job 1: Scan Inbox Queue (outputs matrix list)
  • Job 2: Prepare: <song> (max-parallel: 1, fail-fast: false)
      - Converts MP3 → WAV (skips Lyria — $0 music cost!)
      - Generates 2K cover, 2x LANCZOS aura video, YT thumbnail, uploads YT UNLISTED
      - Builds uncropped 9:16 Reel (reuses YT MP4) + IG cover + caption
      - Uploads its OWN isolated artifact: amyai-<track_id>
      - Records track in queue/pending.json, clears MP3 from inbox/, sends review email
      - Spawns its OWN independent Release pipeline:
                    │
        ┌───────────┼───────────┐
        ▼           ▼           ▼
   Release:     Release:    Release:
    song1        song2       song3
  [release_song.yml] — 3 jobs per song:
    Job 1: Awaiting Approval (environment: release-approval — 0 runner time)
    Job 2: Publish YouTube   (waits until 5:58 PM IST → unlisted → PUBLIC)
    Job 3: Publish Reels     (waits until 7:57 PM Mon–Fri / 8:27 PM Sat–Sun IST
                              → downloads exact amyai-<track_id> artifact
                              → posts IG, FB & YouTube Short with per-platform flags)
```

### Active Workflows

| Workflow File | Jobs | Trigger | Purpose |
| --- | --- | --- | --- |
| `publish_track.yml` | **1 scan + 1/song** | Push to `inbox/**` or manual (`generate_with_ai`, `track_id`, `dry_run`) | Prepares each song in isolation with its own `amyai-<track_id>` artifact |
| `release_song.yml` | **3 jobs/song** | Auto-spawned per song | `1. Awaiting Approval` → `2. Publish YouTube (5:58 PM IST)` → `3. Publish Reels & Short (7:57 / 8:27 PM IST)` |
| `publish_scheduled.yml` | **1 job** | Manual only | Immediate publish by `track` / artifact name + `target` (`all`, `youtube`, `reels`, `shorts`, `facebook`, `instagram`) |
| `daily_digest.yml` | **1 job** | 4:00 PM IST (`cron-job.org` or GitHub cron) | Visual HTML email listing every song waiting for approval with status badges |
| `cleanup_staged.yml` | **1 job** | Manual only | Delete exact `artifact_name` or remove exact `track_id` from `history.json` + `pending.json` |
| `test_ig.yml` | **1 job** | Manual only | Quick 10s Instagram Reel smoke test |

---

## Configuration (`config/channel.json`)

- **Music styles:** `"music_style": "random"` (or `"indie_pop"`, `"romantic_ballad"`) mapped in `"music_styles"`.
- **Lyric mode:** `"lyria_lyric_mode": "devanagari"` (or `"romanized"`).
- **SEO YouTube titles:** `"youtube_title_hooks"` rotates high-search phrases (`{track_title} | {channel_name} | {hook} | Official Audio`). Track titles stay strictly **1–2 words** for clean thumbnails.
- **Per-platform hashtags:**
  - `youtube_hashtags` — reference list for full YouTube songs
  - `required_hashtags` & `fallback_hashtags` — enforced/filler tags on full YouTube songs
  - `instagram_hashtags` — applied by `ig_publish.py` (max 4)
  - `facebook_hashtags` — applied by `fb_publish.py` (max 5)
  - `shorts_hashtags` — applied by `yt_publish_short.py` (max 5 + Short tags)

---

## GitHub Actions Setup

### Repository Secrets (`Settings → Secrets and variables → Actions → Secrets`)
- `GEMINI_API_KEY` *(Paid Tier required for `lyria-4` & `gemini-nano-banana-3`)*
- `YT_CLIENT_ID`, `YT_CLIENT_SECRET`, `YT_REFRESH_TOKEN` *(must include `https://www.googleapis.com/auth/youtube` scope)*
- `IG_USER_ID` *(Instagram Business Account ID `1784...`)*
- `IG_ACCESS_TOKEN` *(Meta System User token with `Never` expiration + `pages_manage_posts`)*
- `FB_PAGE_ID` *(Facebook Page ID)*
- `SMTP_USER`, `SMTP_PASS`, `REVIEW_EMAIL_TO` *(Gmail App Password for review & 4 PM digest emails)*

### Required Settings
1. **Workflow permissions:** `Settings → Actions → General → Read and write permissions`.
2. **Approval environment:** `Settings → Environments → New environment → release-approval` → add yourself as **Required reviewer**.
3. **Daily 4:00 PM IST digest (`cron-job.org`):** `POST https://api.github.com/repos/Amiity/youtube-music-agent/actions/workflows/daily_digest.yml/dispatches` with `{"ref":"main"}` at `16:00 Asia/Kolkata`.

---

## Failure Safety & Recovery

- **Before YouTube upload fails:** MP3 remains untouched in `inbox/` — fix and re-run `Prepare Inbox Songs`.
- **In a multi-song batch:** `fail-fast: false` ensures if `song2` fails, `song1` and `song3` still complete with their own artifacts and release pipelines.
- **One platform fails (e.g., Short OK, IG/FB failed):** `queue/pending.json` tracks `youtube_published`, `ig_published`, `fb_published`, `short_published` independently — run **`Publish Track Manually (Immediate)`** for only the failed platform (**zero duplicates**).
- **Delete/skip a single track:** use **`Cleanup Staged / Stuck Track`** with `artifact_name` (exact artifact) or `track_id` + `remove_from_history: true` (removes from both `history.json` & `pending.json` without affecting other songs).

---

## Quick Links
- **[TESTING.md](TESTING.md)** — Local testing (`--audio-only`, 8–10s Reels, thumbnails, dry-runs, Meta token check) & new-channel setup checklist.
- **[inbox/README.md](inbox/README.md)** — Uploading 1 or multiple MP3s via mobile/web.
