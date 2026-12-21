# Mobile Upload Inbox

Drop an audio file (`.mp3`, `.wav`, `.m4a`, `.flac`, `.ogg`, `.aac`) here from the **GitHub mobile app** or browser to automatically publish to **YouTube**, **Instagram Reels**, and **Facebook Page Reels** (keep files under GitHub's 25 MB upload limit).

## Option 1 — Audio + custom description (fastest, skips Lyria & Gemini)
Upload **two files with the same name**:
- `inbox/my-song.mp3`
- `inbox/my-song.txt`

Example `inbox/my-song.txt`:
```text
Title: My Song — Amyai (Official Audio)
Privacy: unlisted
Tags: Amyai, Hindi indie pop, romantic song

Your full YouTube description goes here...
Everything after the blank line is posted verbatim!
```

*(You can also upload `inbox/my-song.json` using the same fields as `queue/next_track.json`, plus optional `"description"`.)*

## Option 2 — Audio only (skips Lyria, lets Gemini write metadata)
Just upload `inbox/my-song.mp3` — the pipeline automatically:
1. Converts it to WAV (verifying it's a real audio file, not an HTML page or LFS pointer).
2. Derives the title from the filename and writes SEO description, tags, and hashtags with Gemini.
3. Generates a 2K cinematic cover image (`gemini-nano-banana-3`), renders `1920×1080` video with the `aura/neon` visualizer, and builds a titled `1280×720` YouTube thumbnail (`PRESENTS BY AMYAI`).
4. Uploads to YouTube (with AI disclosure), builds the matching uncropped `9:16` Reel MP4 (`OUT NOW • FULL SONG ON YOUTUBE`) + cover + 4-hashtag caption, and publishes to Instagram Reels and Facebook Page Reels with first comments.

## After upload & failure safety
- **When YouTube succeeds** (even if Instagram or Facebook fails): processed audio and sidecar files are deleted from `inbox/` and logged in `queue/history.json`, so the song will **never** be double-uploaded to YouTube. Any failed social Reel is still saved as a workflow artifact (`amyai-reel-<run_id>`) for 14 days.
- **When YouTube fails** (e.g., invalid MP3 or YouTube upload limit): your files stay untouched in `inbox/` for retry.
