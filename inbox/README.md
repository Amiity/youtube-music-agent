# Mobile Upload Inbox

Drop an audio file (`.mp3`, `.wav`, `.m4a`, `.flac`, `.ogg`, `.aac`) here from the **GitHub mobile app** or browser to trigger YouTube publishing automatically (under GitHub's 25 MB upload limit).

## Option 1 — Audio + custom description (fastest, skips both Lyria & Gemini)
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

## Option 2 — Audio only (skips Lyria, lets Gemini write description & tags)
Just upload `inbox/my-song.mp3` — the pipeline automatically converts it to WAV, derives the song title from the filename, writes SEO description/tags/hashtags, renders `1920×1080` with `assets/cover_base.MP4`, builds a 9:16 Reel artifact, and uploads to YouTube.

## After upload
Processed audio and sidecar files are deleted from `inbox/` automatically (logged in `queue/history.json`), so your repo stays small and nothing uploads twice.
