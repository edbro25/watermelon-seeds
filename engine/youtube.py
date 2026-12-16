"""YouTube links as the input: read a video's details and download it with yt-dlp.

yt-dlp needs a JavaScript runtime to read YouTube pages (Deno, from Homebrew). YouTube changes
often; when downloads start failing, updating yt-dlp usually fixes it:
    engine/.venv/bin/pip install -U "yt-dlp[default]"

YouTube's terms only allow downloading where YouTube offers a download option, so use links to
videos you own or are authorised to use (your own channel, or a client's).
"""
import re
import shutil
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be", "www.youtu.be",
         "youtube-nocookie.com", "www.youtube-nocookie.com"}
ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
# Up to 4K: a vertical slice of a wide frame is only ~56% of its height, so a 4K source keeps
# 9:16 clips sharp where 1080p would be blown up almost 2x. Highest resolution wins; at equal
# resolution H.264 is preferred (quicker to decode), then VP9/AV1, which ffmpeg also reads.
MAX_HEIGHT = 2160
FORMAT = (f"bv*[height<={MAX_HEIGHT}]+ba[ext=m4a]/bv*[height<={MAX_HEIGHT}]+ba/b[height<={MAX_HEIGHT}]/b")
FORMAT_SORT = [f"res:{MAX_HEIGHT}", "vcodec:h264", "acodec:aac"]


class LinkError(RuntimeError):
    pass


def video_id(url):
    """The 11-character video ID from any common YouTube link, or LinkError."""
    url = (url or "").strip()
    if ID.match(url):
        return url
    if not re.match(r"^https?://", url):
        url = "https://" + url
    u = urlparse(url)
    host = (u.hostname or "").lower()
    if host not in HOSTS:
        raise LinkError("That isn't a YouTube link.")
    parts = [p for p in u.path.split("/") if p]
    vid = None
    if host.endswith("youtu.be"):
        vid = parts[0] if parts else None
    elif parts[:1] == ["watch"] or not parts:
        vid = (parse_qs(u.query).get("v") or [None])[0]
    elif parts[0] in ("shorts", "live", "embed", "v", "e") and len(parts) > 1:
        vid = parts[1]
    if not vid and "list" in parse_qs(u.query):
        raise LinkError("That's a playlist link. Paste a link to one video.")
    if not vid or not ID.match(vid):
        raise LinkError("Couldn't find a video in that link. Copy it from the Share button on YouTube.")
    return vid


def canonical(vid):
    return f"https://www.youtube.com/watch?v={vid}"


def _opts(**extra):
    o = {"quiet": True, "no_warnings": True, "noplaylist": True, "noprogress": True}
    ff = shutil.which("ffmpeg", path="/opt/homebrew/bin:/usr/local/bin:/usr/bin")
    if ff:
        o["ffmpeg_location"] = ff
    o.update(extra)
    return o


def _friendly(e):
    msg = str(e)
    low = msg.lower()
    if "private video" in low:
        return "This video is private. Make it unlisted, or download it from YouTube Studio and use the file."
    if "sign in to confirm your age" in low or "age-restricted" in low:
        return "YouTube needs a signed-in account for this age-restricted video. Download it from YouTube Studio and use the file."
    if "members-only" in low or "join this channel" in low:
        return "This is a members-only video. Download it from YouTube Studio and use the file."
    if "not available" in low or "unavailable" in low or "removed" in low:
        return "YouTube says this video isn't available."
    if "sign in to confirm you" in low and "bot" in low:
        return "YouTube is asking for a sign-in to prove this isn't a bot. Try again later, or download the video and use the file."
    if "javascript" in low or "js runtime" in low or "ejs" in low:
        return "The YouTube reader needs Deno. Install it with: brew install deno"
    return "Couldn't read this video from YouTube: " + re.sub(r"^ERROR:\s*(\[[^\]]+\]\s*)?", "", msg)[:240] + \
        " If links stopped working, update the reader: engine/.venv/bin/pip install -U \"yt-dlp[default]\""


def info(url):
    import yt_dlp

    vid = video_id(url)
    try:
        with yt_dlp.YoutubeDL(_opts(skip_download=True)) as y:
            i = y.extract_info(canonical(vid), download=False)
    except yt_dlp.utils.DownloadError as e:
        raise LinkError(_friendly(e))
    live = i.get("live_status")
    if live in ("is_live", "is_upcoming", "post_live"):
        raise LinkError("This is a live stream that hasn't finished processing. Try again once YouTube has the full video.")
    return {"id": i["id"], "url": canonical(i["id"]), "title": i.get("title"), "channel": i.get("channel") or i.get("uploader"),
            "channel_id": i.get("channel_id"), "duration": i.get("duration"), "upload_date": i.get("upload_date"),
            "license": i.get("license"), "thumbnail": i.get("thumbnail"), "availability": i.get("availability")}


def download(url, dest_dir, progress=None):
    """Download the video (up to 1080p) into dest_dir/source.mp4, reusing an earlier download."""
    import yt_dlp

    vid = video_id(url)
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    out = dest / "source.mp4"
    if out.exists() and out.stat().st_size > 0:
        return out

    def hook(d):
        if progress and d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            done = d.get("downloaded_bytes") or 0
            progress(done / total if total else None, total)

    o = _opts(format=FORMAT, format_sort=FORMAT_SORT, merge_output_format="mp4", outtmpl=str(dest / "source.part.%(ext)s"),
              progress_hooks=[hook], retries=5, fragment_retries=5, concurrent_fragment_downloads=4)
    try:
        with yt_dlp.YoutubeDL(o) as y:
            y.download([canonical(vid)])
    except yt_dlp.utils.DownloadError as e:
        raise LinkError(_friendly(e))
    got = sorted(dest.glob("source.part.*"), key=lambda p: p.stat().st_size, reverse=True)
    got = [p for p in got if p.suffix in (".mp4", ".mkv", ".webm", ".mov")]
    if not got:
        raise LinkError("The download finished but no video file was saved.")
    got[0].rename(out)
    for p in dest.glob("source.part.*"):
        p.unlink(missing_ok=True)
    return out
