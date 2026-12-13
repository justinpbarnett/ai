---
name: ingest
description: Ingest any URL (X post/thread/article, YouTube, blog, arXiv, GitHub repo) into workshop, verify search indexing, commit locally, and return grounded Summary, Analysis, and Personalized Advice (or capture-only via --raw / "just ingest").
argument-hint: "<url> [--raw]"
---

# Ingest

Capture any URL into `/Users/justin.barnett/dev/workshop`, index it in `workshop.db`, commit locally, and deliver grounded analysis. Delegate shell execution to a `worker` (`Model="flash"`) so Chief stays responsive.

## 1. Ingest & Follow Primary Artifact

Run from `/Users/justin.barnett/dev/workshop` (`--no-llm` optional for capture-only):

```bash
cd data/ingest && uv run scripts/ingest.py "<url>" --verbose
```

- If an X post is a short pointer (`<150` words) or embeds/quotes a primary video, blog post, or GitHub repo central to the claim, ingest that referenced artifact too.
- When an X post embeds an MP4 video with speech, transcribe it locally (`yt-dlp`/`ffmpeg` 16kHz mono WAV -> `whisper-cli -m ~/.cache/whisper-cpp/ggml-large-v3-turbo-q5_0.bin -f <wav> -l en -otxt -np`, or `faster-whisper`) and include the transcript.

## 2. Index & Commit Locally

```bash
cd /Users/justin.barnett/dev/workshop/data/search && uv run scripts/search_sync.py --force --no-embed
cd /Users/justin.barnett/dev/workshop/data/search && uv run scripts/search_query.py fts "<title-or-key-term>"
```

Verify the FTS5 hit in `data/search/workshop.db`, then stage only the ingested/KB files in `/Users/justin.barnett/dev/workshop` and `git commit` locally. Never auto-push.

## 3. Output Mode

- **Default (`/ingest <url>`):** Read the saved primary text (plus any followed artifact or transcript) and reply with clickable `file://` links and three sections:
  - **Summary:** Grounded facts, benchmarks, and numbers directly from the primary source.
  - **Analysis:** Real signal vs. hype, limitations, and caveats.
  - **Personalized Advice:** Concrete actions mapped to Justin's active projects, hardware, and goals in `workshop` (`context/strategy.md`, `context/ventures.md`), explicitly naming what to skip.
- **Capture-only (`/ingest --raw <url>` or `"just ingest"`):** Return only clickable `file://` link(s), word count(s), and FTS5 index confirmation.

## Guardrails

- Never summarize a thin pointer tweet without fetching the referenced post, repo, or video.
- Never drop thread replies or quoted X Articles.
- Keep shell ingest and indexing inside a `worker` (`Model="flash"`), never blocking Chief.
