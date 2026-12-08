# Watermelon Seeds

Local Mac app that turns long videos into captioned 9:16 clips, with one workspace per client.
The input is a YouTube link: paste it, the app shows the video's title and channel, and the engine downloads it (up to 1080p) when the job starts. A video file still works as a fallback ("Use a video file instead").

- `app/` – Tauri shell (Rust) and interface (`app/ui`: HTML, CSS, JS)
- `engine/ws.py` – Python engine: transcription (MLX Whisper), moment finding (Grok or offline scorer), FFmpeg rendering, SQLite
- `engine/publish.py` – posting to YouTube Shorts, TikTok and Instagram Reels (setup: POSTING_SETUP.md)
- `engine/metrics.py` – performance tracking: stats snapshots, 1h/24h/7d views, what-works breakdowns
- `engine/strategy.py` – the Strategist: learns a playbook (moment types, clip length, posting times, hook style) from a workspace's results; you approve it in Performance, then it guides Grok's picks and captions, clip length and suggested posting times, keeping one clip per video for exploration
- `engine/captions.py` – caption styles (Bold, Karaoke, Pop, Clean) and the on-screen hook, drawn as PNGs and played over the clip as one FFmpeg image sequence
- `engine/experiments.py` – A/B tests for hook and caption styles: balanced assignment across new clips, platform-relative scoring per clip, checks at 8/16/24/32/40 clips per style with a permutation test
- `engine/qc.py` – QC on every rendered clip: clean cuts, speech and dead air, loudness, black and frozen frames, framing, sharpness, length, strong language and Grok's content flags. Failed clips need "Approve anyway" before they can be posted; `ws.py qc --client CODE --missing` checks older clips
- `engine/scheduler.py` – background running: installs a launchd agent that runs `ws.py tick` every 5 minutes (post what's due, refresh stats, check tests and playbooks, notify), with file locks so the app and the agent never overlap
- `engine/youtube.py` – YouTube links: reads a link's details and downloads the video with yt-dlp (needs Deno: `brew install deno`). Downloads are kept in `Clients/<CODE>/sources/<video id>/source.mp4` and reused. YouTube's terms only allow downloading where YouTube offers it, so use links to your own videos or clients' (private videos need the file). When links stop working, update the reader: `engine/.venv/bin/pip install -U "yt-dlp[default]"`
- `engine/track.py` – speaker tracking: Apple Vision face and lip detection, picks who is talking, cuts the 9:16 crop between speakers
- `blueprint.html` – architecture and roadmap

## Data
- Database: `~/Library/Application Support/WatermelonSeeds/ws.db`
- Clips: `~/Movies/Watermelon Seeds/Clients/<CODE>/clips/YYYY/MM/DD/` (change in Settings)
- Grok API key, posting app credentials and account tokens: macOS Keychain, service `WatermelonSeeds`

## Rebuild and install
    cd app && npx tauri build --bundles app
    cp -R "src-tauri/target/release/bundle/macos/Watermelon Seeds.app" /Applications/

## Run the engine directly
    engine/.venv/bin/python engine/ws.py process --client KED --url "https://youtu.be/VIDEO_ID" --niche MOTIVATION
    engine/.venv/bin/python engine/ws.py process --client KED --file video.mp4 --channel "Show Name" --niche MOTIVATION
    engine/.venv/bin/python engine/ws.py yt-info --url "https://youtu.be/VIDEO_ID"

The app uses the engine and its `.venv` from this project folder, so keep the folder where it is.
