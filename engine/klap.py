"""Klap: an optional cloud clip maker (https://docs.klap.app).

Klap takes a video link (YouTube, Vimeo, a direct file URL...), picks the strongest moments,
reframes them to 9:16 around the active speaker and burns in captions. We ask it for N shorts,
export each one to MP4 and download them into the library, where they go through the same QC,
review and posting as clips made on this Mac.

Billing is per use (klap.app/api, checked December 2026): about $0.44 per input video,
$0.32 per short generated and $0.48 per export. There is no upload endpoint in the API, so
only links can be clipped; local files are always clipped on this Mac.

The API key lives in the Keychain under "app:klap" ({"api_key": ...}). WS_KLAP_BASE overrides
the API address (tests point it at a stand-in server).
"""
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = os.environ.get("WS_KLAP_BASE", "https://api.klap.app/v2").rstrip("/")
PRICE = {"video": 0.44, "short": 0.32, "export": 0.48}
TASK_POLL, EXPORT_POLL = 20, 10  # seconds; Klap's examples poll every 30s and 15s
TASK_TIMEOUT, EXPORT_TIMEOUT = 90 * 60, 30 * 60


class KlapError(RuntimeError):
    pass


def cost(shorts):
    """Rough cost in dollars for one video clipped into `shorts` exported clips."""
    return round(PRICE["video"] + shorts * (PRICE["short"] + PRICE["export"]), 2)


def api_key():
    import publish
    v = publish.secret_get("app:klap")
    return (v or {}).get("api_key") if isinstance(v, dict) else None


def _call(key, method, path, body=None):
    req = urllib.request.Request(BASE + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                                          "Accept": "application/json", "User-Agent": "WatermelonSeeds"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read() or b"{}")
            msg = detail.get("message") or detail.get("error") or detail.get("error_code") or json.dumps(detail)[:200]
        except ValueError:
            msg = e.reason
        if e.code == 401:
            raise KlapError("Klap didn't accept the API key. Check it in Settings.") from None
        if e.code == 402:
            raise KlapError("Your Klap account is out of credits. Add credits at klap.app.") from None
        raise KlapError(f"Klap said {e.code}: {msg}") from None
    except urllib.error.URLError as e:
        raise KlapError(f"Couldn't reach Klap: {e.reason}") from None


def start(key, url, name, count, lo, hi):
    """Start a video-to-shorts task. Returns the task object."""
    lo, hi = max(1, int(lo)), min(180, max(int(lo) + 1, int(hi)))
    return _call(key, "POST", "/tasks/video-to-shorts", {
        "source_video_url": url, "name": (name or "Watermelon Seeds")[:100],
        "target_clip_count": count, "max_clip_count": count,
        "min_duration": lo, "max_duration": hi, "target_duration": min(120, round((lo + hi) / 2)),
        "editing_options": {"captions": True, "reframe": True, "emojis": False, "intro_title": False,
                            "remove_silences": False},
        "dimensions": {"width": 1080, "height": 1920},
    })


def wait_task(key, task_id, progress=None):
    t0 = time.time()
    while True:
        t = _call(key, "GET", f"/tasks/{task_id}")
        if t.get("status") == "ready":
            return t
        if t.get("status") == "error":
            raise KlapError(f"Klap couldn't clip this video ({t.get('error_code') or 'no reason given'}).")
        if time.time() - t0 > TASK_TIMEOUT:
            raise KlapError("Klap is taking too long (over 90 minutes). Check the task at klap.app.")
        if progress:
            progress(time.time() - t0)
        time.sleep(TASK_POLL)


def shorts(key, folder_id):
    """The generated shorts, best first."""
    items = _call(key, "GET", f"/projects/{folder_id}") or []
    return sorted(items, key=lambda p: -(p.get("virality_score") or 0))


def export(key, folder_id, project_id):
    """Export one short to MP4 and wait for it. Returns the export object (src_url set)."""
    e = _call(key, "POST", f"/projects/{folder_id}/{project_id}/exports", {})
    t0 = time.time()
    while e.get("status") != "ready":
        if e.get("status") == "error":
            raise KlapError("Klap couldn't export a clip.")
        if time.time() - t0 > EXPORT_TIMEOUT:
            raise KlapError("A Klap export is taking too long.")
        time.sleep(EXPORT_POLL)
        e = _call(key, "GET", f"/projects/{folder_id}/{project_id}/exports/{e['id']}")
    if not str(e.get("src_url") or "").startswith(("https://", "http://127.0.0.1", "http://localhost")):
        raise KlapError("Klap's export had no download link.")
    return e


def download(url, dest):
    dest = Path(dest)
    tmp = dest.with_suffix(".part")
    req = urllib.request.Request(url, headers={"User-Agent": "WatermelonSeeds"})
    with urllib.request.urlopen(req, timeout=120) as r, open(tmp, "wb") as f:
        while chunk := r.read(1 << 20):
            f.write(chunk)
    os.replace(tmp, dest)
    return dest
