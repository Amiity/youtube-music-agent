# Mobile Upload Inbox

Drop one or multiple audio files (`.mp3`, `.wav`, `.m4a`, `.flac`, `.ogg`, `.aac`) here from the **GitHub mobile app** or browser (under GitHub's 25 MB upload limit).

## What happens automatically
1. **`Prepare Inbox Songs (Per-Song Matrix)`** runs **one isolated job per song** (`max-parallel: 1`, `fail-fast: false`):
   - Converts MP3 → WAV (**skips Lyria — \$0 music cost**).
   - Generates a 2K cover image (`gemini-nano-banana-3`), renders `1920×1080` `aura` video, builds a titled `1280×720` YouTube thumbnail (`PRESENTS BY AMYAI`).
   - Uploads to **YouTube as `unlisted`** (with AI disclosure & rotating SEO title hook).
   - Renders the matching uncropped `9:16` Reel MP4 (reusing the YouTube MP4 — no re-render), IG cover, and clean caption.
   - Uploads its **own isolated artifact** named **`amyai-<track_id>`**.
   - Adds the track to `queue/pending.json`, deletes the processed MP3 from `inbox/`, and emails you the review link.
   - Spawns its **own independent `Release: <track_id>` pipeline** waiting for your approval.
2. **Approve whichever song you want, whenever you want** — e.g., approve `song2` today before 5:30 PM IST (YouTube `5:58 PM`, IG/FB/Short `7:57 PM Mon–Fri` or `8:27 PM Sat–Sun IST`), and leave `song1` & `song3` waiting until tomorrow.

## Optional sidecar metadata
Upload a matching `.txt` or `.json` file next to your MP3 (same filename):
- `inbox/my-song.mp3`
- `inbox/my-song.txt`

Example `inbox/my-song.txt`:
```text
Title: O Piya | Amyai | Late Night Drive Song | Official Audio
Privacy: unlisted
Tags: Amyai, O Piya, Indie Pop, Romantic Song

Your full YouTube description goes here...
Everything after the blank line is posted verbatim!
```

## Failure safety
- **If a song fails before YouTube upload:** its MP3 stays untouched in `inbox/` for retry, while other songs in the same batch still finish cleanly.
- **If you want to skip/remove a staged song:** run **`Cleanup Staged / Stuck Track`** with its exact `track_id` (`remove_from_history: true`) and/or `artifact_name` (`amyai-<track_id>`).
