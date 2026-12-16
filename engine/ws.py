#!/usr/bin/env python3
"""Watermelon Seeds engine.

Command-line backend for the Tauri app. Every command prints JSON to stdout.
Long jobs (`process`) print one JSON event per line so the app can stream progress.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

APP_DIR = Path(os.environ.get("WS_HOME", Path.home() / "Library/Application Support/WatermelonSeeds"))
DB_PATH = APP_DIR / "ws.db"
DEFAULT_LIBRARY = str(Path.home() / "Movies/Watermelon Seeds")
DEFAULTS = {
    "library": DEFAULT_LIBRARY,
    "whisper_model": "mlx-community/whisper-large-v3-turbo",
    "grok_model": "grok-4",
    "grok_base": "https://api.x.ai/v1",
    "clip_count": "6",
    "min_len": "20",
    "max_len": "60",
    "reframe": "speaker",
    "clip_engine": "local",  # "local" (this Mac) or "klap" (Klap's cloud API, links only)
}
NICHES = ["MOTIVATION", "BUSINESS", "FINANCE", "TECH", "SPORTS", "COMEDY", "HEALTH", "POLITICS", "CULTURE", "EDUCATION", "OTHER"]


# ---------- output ----------

def out(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def event(kind, **kw):
    out({"event": kind, "ts": time.time(), **kw})


# ---------- database ----------

def db():
    APP_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE IF NOT EXISTS clients(
          code TEXT PRIMARY KEY, name TEXT NOT NULL, color TEXT DEFAULT '#c8371e',
          caption_color TEXT DEFAULT '#ffffff', highlight_color TEXT DEFAULT '#ffd400',
          authorisation TEXT DEFAULT '', created REAL);
        CREATE TABLE IF NOT EXISTS jobs(
          id INTEGER PRIMARY KEY AUTOINCREMENT, client TEXT, source_path TEXT, channel TEXT,
          niche TEXT, video_id TEXT, status TEXT, stage TEXT, error TEXT, created REAL, finished REAL);
        CREATE TABLE IF NOT EXISTS clips(
          id TEXT PRIMARY KEY, job_id INTEGER, client TEXT, seq INTEGER, start REAL, end REAL,
          title TEXT, hook TEXT, type TEXT, score REAL, reason TEXT, path TEXT, thumb TEXT,
          sidecar TEXT, posts TEXT, status TEXT DEFAULT 'review', created REAL);
        CREATE TABLE IF NOT EXISTS accounts(
          id INTEGER PRIMARY KEY AUTOINCREMENT, client TEXT, platform TEXT, name TEXT,
          external_id TEXT, created REAL, UNIQUE(client, platform, external_id));
        CREATE TABLE IF NOT EXISTS posts(
          id INTEGER PRIMARY KEY AUTOINCREMENT, clip_id TEXT, client TEXT, account_id INTEGER,
          platform TEXT, options TEXT, scheduled_at REAL, status TEXT, remote_id TEXT, url TEXT,
          note TEXT, error TEXT, created REAL, posted_at REAL);
        CREATE TABLE IF NOT EXISTS metrics(
          post_id INTEGER, ts REAL, views INTEGER, likes INTEGER, comments INTEGER, shares INTEGER,
          saves INTEGER, reach INTEGER);
        CREATE INDEX IF NOT EXISTS metrics_post ON metrics(post_id, ts);
        CREATE TABLE IF NOT EXISTS account_metrics(account_id INTEGER, ts REAL, followers INTEGER);
        CREATE TABLE IF NOT EXISTS strategies(
          id INTEGER PRIMARY KEY AUTOINCREMENT, client TEXT, status TEXT, data TEXT, basis TEXT,
          created REAL, decided REAL);
        CREATE TABLE IF NOT EXISTS experiments(
          id INTEGER PRIMARY KEY AUTOINCREMENT, client TEXT, kind TEXT, variants TEXT, status TEXT,
          result TEXT, adopted TEXT, created REAL, ended REAL);
        """
    )
    for table, col, decl in (("jobs", "strategy_id", "INTEGER"),
                             ("clips", "hook_style", "TEXT"), ("clips", "caption_style", "TEXT"),
                             ("clips", "hook_exp", "INTEGER"), ("clips", "caption_exp", "INTEGER"),
                             ("clients", "caption_style", "TEXT DEFAULT 'bold'"), ("clients", "hook_style", "TEXT DEFAULT ''"),
                             ("clients", "hook_overlay", "INTEGER DEFAULT 1"),
                             ("clients", "kids", "INTEGER DEFAULT 0"), ("clients", "layout", "TEXT DEFAULT ''"),
                             ("clips", "qc", "TEXT"), ("clips", "qc_status", "TEXT"), ("clips", "qc_override", "INTEGER DEFAULT 0")):
        if col not in [r[1] for r in con.execute(f"PRAGMA table_info({table})")]:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
    return con


def settings(con):
    s = dict(DEFAULTS)
    for r in con.execute("SELECT key, value FROM settings"):
        s[r["key"]] = r["value"]
    return s


def rows(cur):
    return [dict(r) for r in cur]


# ---------- helpers ----------

def slug_channel(name):
    words = re.findall(r"[A-Za-z0-9]+", name or "Unknown")
    return "".join(w[:1].upper() + w[1:] for w in words)[:40] or "Unknown"


def file_video_id(path):
    st = os.stat(path)
    return hashlib.sha1(f"{Path(path).name}:{st.st_size}".encode()).hexdigest()[:11]


def run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"{Path(cmd[0]).name} failed: {p.stderr.strip()[-800:]}")
    return p.stdout


def find_bin(name):
    for c in (shutil.which(name), f"/opt/homebrew/bin/{name}", f"/usr/local/bin/{name}"):
        if c and os.path.exists(c):
            return c
    raise RuntimeError(f"{name} not found. Install it with: brew install ffmpeg")


def probe(path):
    data = json.loads(run([find_bin("ffprobe"), "-v", "error", "-print_format", "json",
                           "-show_streams", "-show_format", str(path)]))
    v = next((s for s in data["streams"] if s.get("codec_type") == "video"), None)
    if not v:
        raise RuntimeError("No video stream found in that file.")
    w, h = int(v["width"]), int(v["height"])
    rot = 0
    for sd in v.get("side_data_list", []) or []:
        if "rotation" in sd:
            rot = abs(int(sd["rotation"]))
    if rot in (90, 270):
        w, h = h, w
    has_audio = any(s.get("codec_type") == "audio" for s in data["streams"])
    return {"w": w, "h": h, "duration": float(data["format"].get("duration", 0)), "audio": has_audio}


# ---------- transcription ----------

def transcribe(src, workdir, model):
    cache = workdir / "transcript.json"
    if cache.exists():
        return json.loads(cache.read_text())
    wav = workdir / "audio.wav"
    run([find_bin("ffmpeg"), "-y", "-v", "error", "-i", str(src), "-vn", "-ac", "1", "-ar", "16000", str(wav)])
    import mlx_whisper  # imported late: slow to load

    res = mlx_whisper.transcribe(str(wav), path_or_hf_repo=model, word_timestamps=True, verbose=None)
    words = []
    for seg in res.get("segments", []):
        for w in seg.get("words", []) or []:
            t = w["word"].strip()
            if t:
                words.append({"w": t, "s": round(float(w["start"]), 3), "e": round(float(w["end"]), 3)})
    segs = [{"s": round(float(s["start"]), 2), "e": round(float(s["end"]), 2), "text": s["text"].strip()}
            for s in res.get("segments", []) if s.get("text", "").strip()]
    data = {"language": res.get("language"), "segments": segs, "words": words}
    cache.write_text(json.dumps(data))
    wav.unlink(missing_ok=True)
    return data


# ---------- moment finding ----------

def fmt_ts(t):
    return f"{int(t // 60):02d}:{t % 60:05.2f}"


PROMPT = """You are the Clipper for a short-form video studio. From this transcript, choose the {n} strongest
self-contained moments for TikTok, Instagram Reels and YouTube Shorts.

Rules:
- Each clip is {lo} to {hi} seconds and must make sense with no prior context.
- Start on the first word of a sentence that hooks immediately; end on a completed thought.
- Prefer: bold claims, insight, emotion, motivation, memorable lines, a story with a payoff, strong disagreement.
- Never change the speaker's meaning by cutting away a qualifier or the other side of an argument.
- Clips must not overlap.
- Niche: {niche}. Brand: {brand}.
{guidance}
Return only JSON: {{"clips": [{{
 "start": seconds, "end": seconds, "type": one of [insight, motivational, controversial, emotional, quote, story, humour],
 "score": 0..1, "title": "under 60 chars", "hook": "on-screen hook, under 8 words",
 "reason": "one sentence on why it works",
 "flags": [] or any that apply to the clip as cut: hate, sexual, self_harm, violence, dangerous, medical_claim,
          financial_claim, out_of_context, private_info, minor,
 "posts": {{"tiktok": "caption with 3-5 hashtags", "instagram": "caption with 5-8 hashtags",
            "youtube_shorts": "title under 70 chars plus #shorts"}}
}}]}}

Transcript (start time, text):
{transcript}
"""


def llm_moments(tr, s, key, n, niche, brand, guidance=""):
    lines = "\n".join(f"[{seg['s']:.1f}] {seg['text']}" for seg in tr["segments"])
    body = {
        "model": s["grok_model"],
        "messages": [{"role": "user", "content": PROMPT.format(
            n=n, lo=s["min_len"], hi=s["max_len"], niche=niche, brand=brand, guidance=guidance, transcript=lines)}],
        "temperature": 0.4,
        "response_format": {"type": "json_object"},
    }
    req = urllib.request.Request(s["grok_base"].rstrip("/") + "/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            resp = json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Grok API error {e.code}: {e.read().decode(errors='ignore')[:300]}")
    text = resp["choices"][0]["message"]["content"]
    text = re.sub(r"^```(json)?|```$", "", text.strip(), flags=re.M)
    clips = json.loads(text).get("clips", [])
    return [c for c in clips if float(c.get("end", 0)) > float(c.get("start", 0))]


STRONG = set("""never always secret truth mistake money everyone nobody why how stop best worst biggest
hard fail failure success win lose love hate believe change life discipline fear lie wrong right million
billion important problem simple""".split())


def heuristic_moments(tr, n, lo, hi, niche):
    segs = tr["segments"]
    cands = []
    for i in range(len(segs)):
        text, j = "", i
        while j < len(segs) and segs[j]["e"] - segs[i]["s"] <= hi:
            text += " " + segs[j]["text"]
            dur = segs[j]["e"] - segs[i]["s"]
            if dur >= lo and re.search(r"[.!?]$", segs[j]["text"]):
                words = re.findall(r"[a-zA-Z']+", text.lower())
                score = (len(words) / dur) * 0.15 + sum(w in STRONG for w in words) * 0.08
                score += text.count("?") * 0.05 + text.count("!") * 0.05
                if segs[i]["text"][:1].isupper():
                    score += 0.1
                cands.append((score, segs[i]["s"], segs[j]["e"], text.strip()))
            j += 1
    cands.sort(reverse=True)
    chosen = []
    for sc, a, b, text in cands:
        if all(b <= c["start"] or a >= c["end"] for c in chosen):
            first = re.split(r"(?<=[.!?])\s", text)[0]
            title = first[:57] + "..." if len(first) > 60 else first
            tag = "#" + niche.lower()
            chosen.append({"start": a, "end": b, "type": "insight", "score": round(min(sc, 1), 2),
                           "title": title, "hook": " ".join(first.split()[:7]),
                           "reason": "Picked by the offline scorer (no Grok key set).",
                           "posts": {"tiktok": f"{title} {tag} #fyp #clips",
                                     "instagram": f"{title}\n\n{tag} #reels #podcastclips",
                                     "youtube_shorts": f"{title[:60]} #shorts"}})
        if len(chosen) >= n:
            break
    return sorted(chosen, key=lambda c: c["start"])


def snap(clip, words, duration):
    a, b = float(clip["start"]), float(clip["end"])
    inside = [w for w in words if w["s"] >= a - 0.4 and w["e"] <= b + 0.6]
    end_sentence = re.compile(r"[.!?…]['\"”’)]*$")
    # the tolerance can catch words of the next or previous sentence: end on the sentence end
    # nearest the intended end, and start after a sentence end next to the intended start
    ends = [i for i, w in enumerate(inside) if end_sentence.search(w["w"]) and abs(w["e"] - b) <= 0.45]
    if ends:
        inside = inside[:min(ends, key=lambda i: abs(inside[i]["e"] - b)) + 1]
    starts = [i for i, w in enumerate(inside[:-1])
              if end_sentence.search(w["w"]) and abs(w["e"] - a) <= 0.45 and (w["s"] + w["e"]) / 2 < a]
    if starts:
        inside = inside[max(starts) + 1:]
    lo, hi = 0.0, duration
    if inside:
        a, b = inside[0]["s"], inside[-1]["e"]
        prev = [w["e"] for w in words if w["e"] <= a]
        nxt = [w["s"] for w in words if w["s"] >= b]
        lo = min(max(prev), a) if prev else 0.0   # never pad into a neighbouring word
        hi = max(min(nxt), b) if nxt else duration
    return max(0.0, lo, a - 0.12), min(duration, hi, b + 0.25)


# ---------- rendering ----------

def detect_bars(src, a, dur, sw, sh):
    """Find black bars baked into the source (e.g. a 2.39:1 film inside a 16:9 frame).

    Returns (w, h, x, y) of the picture area, or None when there is nothing worth trimming.
    cropdetect with reset=0 keeps the largest box seen across the sampled frames, so a dark
    scene never makes us cut into the picture."""
    try:
        r = subprocess.run([find_bin("ffmpeg"), "-hide_banner", "-ss", f"{a:.3f}", "-t", f"{min(dur, 60):.3f}", "-i", str(src),
                            "-vf", "fps=2,cropdetect=limit=24:round=2:reset=0", "-an", "-f", "null", "-"],
                           capture_output=True, text=True, timeout=120)
        found = re.findall(r"crop=(\d+):(\d+):(\d+):(\d+)", r.stderr)
    except Exception:
        return None
    if not found:
        return None
    w, h, x, y = map(int, found[-1])
    if w < sw * 0.5 or h < sh * 0.4:  # implausible: mostly-black clip, leave it alone
        return None
    if (sw - w) < sw * 0.06 and (sh - h) < sh * 0.06:  # bars too thin to matter
        return None
    return w, h, x, y


def render_clip(src, info, a, b, words, out_path, thumb_path, client, reframe="speaker", caption_style="bold", hook=None):
    import captions
    tmp = Path(tempfile.mkdtemp(prefix="yc_"))
    try:
        dur = b - a
        W, H = 1080, 1920
        sw, sh = info["w"], info["h"]
        if sw / sh > W / H and reframe == "fit":  # keep the whole picture over a blurred copy of itself
            bars = detect_bars(src, a, dur, sw, sh)
            trim = f"crop={bars[0]}:{bars[1]}:{bars[2]}:{bars[3]}," if bars else ""
            pw = bars[0] if bars else sw
            shots, track_info = [], {"mode": "fit", "letterbox": True, "upscale": round(W / pw, 2),
                                     "trimmed_bars": list(bars) if bars else None}
            base = (f"[0:v]{trim}split=2[bg][fg];[bg]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
                    f"boxblur=20:2,eq=brightness=-0.12[bgb];[fg]scale={W}:-2[fgs];"
                    f"[bgb][fgs]overlay=(W-w)/2:(H-h)/2,setsar=1[v0]")
        elif sw / sh > W / H:  # wider than 9:16: crop a vertical slice
            cw = int(sh * W / H) // 2 * 2
            shots, track_info = [{"start": 0.0, "end": dur, "cx": 0.5, "track": None}], {"mode": "centre"}
            if reframe == "speaker":
                try:
                    from track import sample_faces, plan_shots, coverage
                    samples = sample_faces(src, a, dur, find_bin("ffmpeg"))
                    shots, track_info = plan_shots(samples, dur, sw / sh)
                    track_info["face_coverage"], track_info["face_frames"] = coverage(samples, shots, sw / sh)
                except Exception as e:  # tracking is a bonus: never fail the render over it
                    track_info = {"mode": "centre", "error": str(e)[:200]}
            from track import crop_x_expr
            base = f"[0:v]crop={cw}:{sh}:'{crop_x_expr(shots, sw, cw)}':0,scale={W}:{H},setsar=1[v0]"
            track_info["upscale"] = round(W / cw, 2)
        else:  # already tall: fit and pad
            shots, track_info = [], {"mode": "fit", "upscale": round(min(W / sw, H / sh), 2)}
            base = (f"[0:v]scale={W}:{H}:force_original_aspect_ratio=decrease,"
                    f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1[v0]")
        # captions: one image-sequence input that shows each caption frame for its time
        # ("off" skips them, for sources that already carry their own subtitles)
        inputs, filters, last = [], [base], "v0"
        if caption_style != captions.CAPTIONS_OFF:
            frames, y = captions.caption_frames(words, a, b, caption_style, client, str(tmp))
            inputs += ["-f", "concat", "-safe", "0", "-i", captions.concat_list(frames, dur, str(tmp))]
            filters.append(f"[v0][1:v]overlay=x=0:y={y}:eof_action=pass[v1]")
            last = "v1"
        if hook and captions.hook_png(hook, str(tmp / "hook.png"), client.get("color")):
            h0, h1 = captions.hook_window(dur)
            n_in = 1 + (1 if last == "v1" else 0)
            inputs += ["-i", str(tmp / "hook.png")]
            filters.append(f"[{last}][{n_in}:v]overlay=x=0:y={int(H * 0.13)}:enable='between(t,{h0:.2f},{h1:.2f})'[v2]")
            last = "v2"
        graph = ";".join(filters)
        cmd = [find_bin("ffmpeg"), "-y", "-v", "error", "-ss", f"{a:.3f}", "-t", f"{dur:.3f}", "-i", str(src),
               *inputs, "-filter_complex", graph, "-map", f"[{last}]", "-t", f"{dur:.3f}"]
        if info["audio"]:
            cmd += ["-map", "0:a:0", "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-af", "loudnorm=I=-14:TP=-1.5:LRA=11,alimiter=limit=0.79:level=disabled"]
        cmd += ["-c:v", "h264_videotoolbox", "-b:v", "5M", "-maxrate", "6M", "-pix_fmt", "yuv420p", "-r", "30",
                "-movflags", "+faststart", str(out_path)]
        try:
            run(cmd)
        except RuntimeError:  # hardware encoder unavailable: fall back to software
            i = cmd.index("h264_videotoolbox")
            cmd[i - 1:i + 5] = ["-c:v", "libx264", "-crf", "21", "-maxrate", "6M", "-bufsize", "12M"]
            run(cmd)
        run([find_bin("ffmpeg"), "-y", "-v", "error", "-ss", f"{min(1.0, dur / 2):.2f}", "-i", str(out_path),
             "-frames:v", "1", "-vf", "scale=360:-2", str(thumb_path)])
        return {**track_info, "shots": [{k: (round(v, 3) if isinstance(v, float) else v) for k, v in s.items()} for s in shots]}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------- commands ----------

def cmd_init(args):
    con = db()
    s = settings(con)
    Path(s["library"]).mkdir(parents=True, exist_ok=True)
    import experiments
    out({"settings": s, "niches": NICHES, "db": str(DB_PATH), "styles": experiments.catalog()})


def cmd_settings_set(args):
    con = db()
    con.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (args.key, args.value))
    con.commit()
    out({"ok": True})


def cmd_clients(args):
    out(rows(db().execute("SELECT * FROM clients ORDER BY created")))


def kid_flags(flags, client):
    """In a made-for-kids workspace children on screen are expected, so drop that one content flag."""
    if flags is None or not (client or {}).get("kids"):
        return flags
    return [f for f in flags if str(f).lower().strip() != "minor"]


def framing(client, s):
    """The workspace's layout if it sets one, otherwise the app-wide framing setting."""
    return (client or {}).get("layout") or s.get("reframe", "speaker")


def cmd_client_save(args):
    code = re.sub(r"[^A-Z0-9]", "", args.code.upper())[:12]
    if not code:
        raise RuntimeError("Client code needs letters or numbers.")
    con = db()
    con.execute(
        """INSERT INTO clients(code,name,color,caption_color,highlight_color,authorisation,created,
                                  caption_style,hook_style,hook_overlay,kids,layout)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(code) DO UPDATE SET name=excluded.name, color=excluded.color,
           caption_color=excluded.caption_color, highlight_color=excluded.highlight_color,
           authorisation=excluded.authorisation, caption_style=excluded.caption_style,
           hook_style=excluded.hook_style, hook_overlay=excluded.hook_overlay, kids=excluded.kids,
           layout=excluded.layout""",
        (code, args.name, args.color, args.caption_color, args.highlight_color, args.authorisation, time.time(),
         args.caption_style, args.hook_style, 0 if args.hook_overlay == "off" else 1, 1 if args.kids == "on" else 0, args.layout))
    con.commit()
    lib = Path(settings(con)["library"]) / "Clients" / code
    for sub in ("sources", "clips", "published", "rejected", "brand"):
        (lib / sub).mkdir(parents=True, exist_ok=True)
    out({"ok": True, "code": code})


def cmd_jobs(args):
    out(rows(db().execute("SELECT * FROM jobs WHERE client=? ORDER BY id DESC LIMIT 50", (args.client,))))


def cmd_clips(args):
    out(rows(db().execute("SELECT * FROM clips WHERE client=? ORDER BY created DESC, seq", (args.client,))))


def cmd_clip_status(args):
    if args.status not in ("review", "approved", "rejected"):
        raise RuntimeError("bad status")
    con = db()
    row = con.execute("SELECT qc_status, qc_override FROM clips WHERE id=?", (args.id,)).fetchone()
    if args.status == "approved" and row and row["qc_status"] == "failed" and not row["qc_override"]:
        if not args.override:
            raise RuntimeError("This clip failed QC. Use Approve anyway to approve it regardless.")
        con.execute("UPDATE clips SET qc_override=1 WHERE id=?", (args.id,))
    con.execute("UPDATE clips SET status=? WHERE id=?", (args.status, args.id))
    sc = con.execute("SELECT sidecar FROM clips WHERE id=?", (args.id,)).fetchone()
    con.commit()
    if sc and sc["sidecar"] and os.path.exists(sc["sidecar"]):
        d = json.loads(Path(sc["sidecar"]).read_text())
        d["status"] = args.status
        Path(sc["sidecar"]).write_text(json.dumps(d, indent=2))
    out({"ok": True})


def klap_clips(con, job, stage, s, client, yt, n, niche, channel, vid, srcdir, lib, active, key):
    """Make the clips with Klap instead of on this Mac, then QC and file them like any other clip.

    Klap gets the YouTube link, so nothing is downloaded first. Each finished short is exported,
    downloaded and transcribed here (a minute of audio takes seconds), so QC can still check its
    words, speech, loudness, picture and language."""
    import klap
    import qc
    lo, hi = float(s["min_len"]), float(s["max_len"])
    stage("klap", f"Sending the link to Klap (about ${klap.cost(n):.2f} for {n} clips)", 0.02)
    task = klap.start(key, yt["url"], yt.get("title"), n, lo, hi)
    (srcdir / "source.json").write_text(json.dumps({
        "original_path": yt["url"], "video_id": vid, "channel": channel, "niche": niche, "youtube": yt,
        "authorisation": client.get("authorisation", ""), "clip_engine": "klap",
        "klap": {"task_id": task.get("id"), "folder_id": task.get("output_id")},
        "added": dt.datetime.now().isoformat(timespec="seconds")}, indent=2))

    def waiting(secs):
        event("progress", job=job, stage="klap", msg=f"Klap is finding and cutting clips ({int(secs // 60)} min so far)",
              pct=min(0.6, 0.03 + 0.57 * secs / 900))

    task = klap.wait_task(key, task["id"], waiting)
    folder = task["output_id"]
    picks = klap.shorts(key, folder)[:n]
    if not picks:
        raise RuntimeError("Klap didn't find any clips in this video.")
    today = dt.date.today()
    clipdir = lib / "clips" / f"{today:%Y/%m/%d}"
    clipdir.mkdir(parents=True, exist_ok=True)
    base = f"{today:%Y%m%d}_{channel}_{niche}_{vid}"
    seq0 = len(list(clipdir.glob(base + "_*.mp4")))
    tag = "#" + niche.lower()
    for i, p in enumerate(picks):
        seq = seq0 + i + 1
        cid = f"{base}_{seq:02d}"
        mp4, jpg, side = clipdir / f"{cid}.mp4", clipdir / f"{cid}.jpg", clipdir / f"{cid}.json"
        frac = lambda x: 0.6 + 0.38 * (i + x) / len(picks)  # noqa: E731
        stage("export", f"Exporting clip {i + 1} of {len(picks)} from Klap", frac(0))
        exp = klap.export(key, folder, p["id"])
        stage("download", f"Downloading clip {i + 1} of {len(picks)}", frac(0.4))
        klap.download(exp["src_url"], mp4)
        info = probe(mp4)
        dur = info["duration"]
        run([find_bin("ffmpeg"), "-y", "-v", "error", "-ss", f"{min(1.0, dur / 2):.2f}", "-i", str(mp4),
             "-frames:v", "1", "-vf", "scale=360:-2", str(jpg)])
        stage("qc", f"Checking clip {i + 1}", frac(0.6))
        tmp = Path(tempfile.mkdtemp(prefix="klap_"))
        try:
            words = transcribe(mp4, tmp, s["whisper_model"])["words"]
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        text = " ".join(w["w"] for w in words)
        title = (p.get("name") or "").strip() or (text[:57] + "..." if len(text) > 60 else text) or cid
        render = {"mode": "klap", "w": info["w"], "h": info["h"]}
        check = qc.run(find_bin("ffmpeg"), mp4, mp4, 0.0, dur, words, render, "klap", lo, hi, text, None)
        m = {"type": "Klap", "title": title, "hook": " ".join(text.split()[:7]) or None,
             "score": round(float(p["virality_score"]), 2) if p.get("virality_score") is not None else None,
             "reason": p.get("virality_score_explanation") or "Picked by Klap.",
             "posts": {"tiktok": f"{title} {tag} #fyp #clips", "instagram": f"{title}\n\n{tag} #reels #podcastclips",
                       "youtube_shorts": f"{title[:60]} #shorts"}}
        record = {
            "clip_id": cid, "client": client["code"],
            "source": {"video_id": vid, "channel": channel, "path": None, "url": yt["url"],
                       "authorisation": client.get("authorisation", "")},
            "moment": {"start": None, "end": None, **{k: m[k] for k in ("type", "score", "title", "hook", "reason")},
                       "flags": None},
            "qc": check, "transcript": text, "words": words,
            "render": {"path": str(mp4), "aspect": "9:16", "captions": "burned", "caption_style": "klap",
                       "hook_on_screen": False, "reframe": render, "engine": "klap",
                       "klap": {"folder_id": folder, "project_id": p["id"], "export_id": exp.get("id"),
                                "preview": f"https://klap.app/player/{p['id']}"}},
            "posts": m["posts"], "status": "review",
            "features": {"length_s": round(dur, 1), "niche": niche, "strategy_id": active["id"] if active else None,
                         "explore": False, "hook_style": None, "caption_style": "klap",
                         "experiments": {"hook": None, "caption": None}, "clip_engine": "klap"},
            "created": dt.datetime.now().isoformat(timespec="seconds"),
        }
        side.write_text(json.dumps(record, indent=2))
        con.execute("INSERT OR REPLACE INTO clips(id,job_id,client,seq,start,end,title,hook,type,score,reason,path,"
                    "thumb,sidecar,posts,status,created,hook_style,caption_style,hook_exp,caption_exp,qc,qc_status) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'review',?,?,?,?,?,?,?)",
                    (cid, job, client["code"], seq, 0.0, dur, title, m["hook"], "Klap", m["score"], m["reason"],
                     str(mp4), str(jpg), str(side), json.dumps(m["posts"]), time.time(), None, "klap", None, None,
                     json.dumps(check), check["status"]))
        con.commit()
        event("clip", job=job, id=cid)


def cmd_process(args):
    con = db()
    s = settings(con)
    client = con.execute("SELECT * FROM clients WHERE code=?", (args.client,)).fetchone()
    if not client:
        raise RuntimeError(f"Unknown client {args.client}")
    client = dict(client)
    yt, src = None, None
    if args.url:  # a YouTube link: read its details now, download inside the job
        import youtube
        try:
            yt = youtube.info(args.url)
        except Exception as e:
            event("error", job=None, msg=str(e))
            sys.exit(1)
    elif args.file:
        src = Path(args.file).expanduser()
        if not src.exists():
            raise RuntimeError(f"File not found: {src}")
    else:
        raise RuntimeError("Give a YouTube link or a video file.")
    niche = args.niche.upper() if args.niche.upper() in NICHES else "OTHER"
    channel = slug_channel(args.channel or (yt or {}).get("channel") or "")
    vid = re.sub(r"[^A-Za-z0-9_-]", "", args.video_id or "") or (yt["id"] if yt else file_video_id(src))
    n = int(args.count or s["clip_count"])
    import strategy
    active = con.execute("SELECT * FROM strategies WHERE client=? AND status='active'", (client["code"],)).fetchone()
    playbook = json.loads(active["data"]) if active else None
    lo, hi = strategy.length_range(playbook, float(s["min_len"]), float(s["max_len"]))
    import experiments
    tests = {r["kind"]: {**r, "variants": json.loads(r["variants"])} for r in
             rows(con.execute("SELECT * FROM experiments WHERE client=? AND status='running'", (client["code"],)))}
    hook_test, cap_test = tests.get("hook"), tests.get("caption")
    want_hooks = hook_test["variants"] if hook_test else ([client["hook_style"]] if client.get("hook_style") else [])
    s = {**s, "min_len": str(lo), "max_len": str(hi)}
    use_klap = s.get("clip_engine") == "klap" and bool(yt)  # Klap's API takes links only, not files
    klap_key = None
    if use_klap:
        import klap
        klap_key = klap.api_key()
        if not klap_key:
            raise RuntimeError("Klap is chosen in Settings, but no Klap API key is saved there.")
    cur = con.execute("INSERT INTO jobs(client,source_path,channel,niche,video_id,status,stage,created,strategy_id) "
                      "VALUES(?,?,?,?,?,'running','probe',?,?)",
                      (client["code"], yt["url"] if yt else str(src), channel, niche, vid, time.time(), active["id"] if active else None))
    job = cur.lastrowid
    con.commit()

    def stage(name, msg, pct):
        con.execute("UPDATE jobs SET stage=? WHERE id=?", (name, job))
        con.commit()
        event("progress", job=job, stage=name, msg=msg, pct=pct)

    try:
        lib = Path(s["library"]) / "Clients" / client["code"]
        srcdir = lib / "sources" / vid
        srcdir.mkdir(parents=True, exist_ok=True)
        if s.get("clip_engine") == "klap" and not yt:
            event("warning", job=job, msg="Klap can only clip links, so this file is being clipped on this Mac.")
        if use_klap:
            klap_clips(con, job, stage, s, client, yt, n, niche, channel, vid, srcdir, lib, active, klap_key)
            con.execute("UPDATE jobs SET status='done', stage='done', finished=? WHERE id=?", (time.time(), job))
            con.commit()
            event("done", job=job, msg="Clips ready for review", pct=1)
            return
        if yt:
            import youtube
            stage("download", "Downloading from YouTube", 0.01)
            last = [0.0]

            def dl_progress(frac, total):
                if frac is None or time.time() - last[0] < 0.5:
                    return
                last[0] = time.time()
                size = f" of {total / 1e6:.0f} MB" if total else ""
                event("progress", job=job, stage="download", msg=f"Downloading from YouTube: {frac:.0%}{size}",
                      pct=0.01 + 0.03 * frac)

            src = youtube.download(yt["url"], srcdir, dl_progress)
        stage("probe", "Reading video", 0.04 if yt else 0.02)
        info = probe(src)
        (srcdir / "source.json").write_text(json.dumps({
            "original_path": str(src), "video_id": vid, "channel": channel, "niche": niche,
            "youtube": yt,
            "authorisation": client.get("authorisation", ""), "probe": info,
            "added": dt.datetime.now().isoformat(timespec="seconds")}, indent=2))

        stage("transcribe", "Transcribing on this Mac (first run downloads the speech model)", 0.05)
        tr = transcribe(src, srcdir, s["whisper_model"])
        if not tr["words"]:
            raise RuntimeError("No speech found in this video.")

        key = os.environ.get("XAI_API_KEY", "").strip()
        used_llm = False
        stage("moments", "Asking Grok for the strongest moments" if key else "Scoring moments offline", 0.45)
        if key:
            try:
                extra = 3 if strategy.rec(playbook, "types") else 0
                moments = llm_moments(tr, s, key, n + extra, niche, client["name"],
                                      strategy.guidance(playbook) + experiments.hook_prompt(want_hooks))
                moments = strategy.rank(moments, playbook, n)
                used_llm = True
            except Exception as e:  # keep going without the LLM
                event("warning", job=job, msg=f"Grok failed, used offline scorer: {e}")
                moments = heuristic_moments(tr, n, float(s["min_len"]), float(s["max_len"]), niche)
        else:
            moments = heuristic_moments(tr, n, float(s["min_len"]), float(s["max_len"]), niche)
        if not moments:
            raise RuntimeError("No clip-worthy moments found. Try a longer video or shorter minimum length.")

        today = dt.date.today()
        clipdir = lib / "clips" / f"{today:%Y/%m/%d}"
        clipdir.mkdir(parents=True, exist_ok=True)
        base = f"{today:%Y%m%d}_{channel}_{niche}_{vid}"
        seq0 = len(list(clipdir.glob(base + "_*.mp4")))
        k = len(moments[:n])

        def counts(col, exp_id):
            return dict(con.execute(f"SELECT {col}_style, COUNT(*) FROM clips WHERE {col}_exp=? GROUP BY 1", (exp_id,)).fetchall())

        cap_styles = (experiments.assign(counts("caption", cap_test["id"]), cap_test["variants"], k) if cap_test
                      else [client.get("caption_style") or "bold"] * k)
        # hook tests need Grok to write the hook in each style; without it, clips sit outside the test
        hook_styles = (experiments.assign(counts("hook", hook_test["id"]), hook_test["variants"], k) if hook_test and used_llm
                       else [want_hooks[0] if want_hooks and used_llm else None] * k)
        for i, m in enumerate(moments[:n]):
            hs = hook_styles[i]
            alt = (m.get("hooks") or {}).get(hs) if hs else None
            if isinstance(alt, str) and alt.strip():
                m["hook"] = alt.strip()
            else:
                hs = None  # Grok didn't write this style: keep the clip out of the hook test
            hook_exp = hook_test["id"] if hs and hook_test else None
            cap_exp = cap_test["id"] if cap_test else None
            a, b = snap(m, tr["words"], info["duration"])
            seq = seq0 + i + 1
            cid = f"{base}_{seq:02d}"
            mp4, jpg, side = clipdir / f"{cid}.mp4", clipdir / f"{cid}.jpg", clipdir / f"{cid}.json"
            stage("render", f"Rendering clip {i + 1} of {min(n, len(moments))}", 0.5 + 0.48 * i / max(1, len(moments[:n])))
            reframe = render_clip(src, info, a, b, tr["words"], mp4, jpg, client, framing(client, s),
                                  cap_styles[i], m.get("hook") if client.get("hook_overlay", 1) else None)
            text = " ".join(w["w"] for w in tr["words"] if w["s"] >= a and w["e"] <= b + 0.3)
            stage("qc", f"Checking clip {i + 1}", 0.5 + 0.48 * (i + 0.9) / max(1, len(moments[:n])))
            import qc
            check = qc.run(find_bin("ffmpeg"), src, mp4, a, b, tr["words"], reframe, framing(client, s),
                           float(s["min_len"]), float(s["max_len"]), text,
                           kid_flags(m.get("flags"), client) if used_llm else None)
            record = {
                "clip_id": cid, "client": client["code"],
                "source": {"video_id": vid, "channel": channel, "path": str(src), "url": yt["url"] if yt else None,
                           "authorisation": client.get("authorisation", "")},
                "moment": {"start": round(a, 2), "end": round(b, 2), "type": m.get("type"),
                           "score": m.get("score"), "title": m.get("title"), "hook": m.get("hook"),
                           "reason": m.get("reason"), "flags": m.get("flags") if used_llm else None},
                "qc": check,
                "transcript": text,
                "render": {"path": str(mp4), "aspect": "9:16", "captions": "none" if cap_styles[i] == "off" else "burned", "caption_style": cap_styles[i],
                           "hook_on_screen": bool(client.get("hook_overlay", 1) and m.get("hook")), "reframe": reframe},
                "posts": m.get("posts", {}), "status": "review",
                "features": {"length_s": round(b - a, 1), "niche": niche,
                             "strategy_id": active["id"] if active else None, "explore": bool(m.get("explore")),
                             "hook_style": hs, "caption_style": cap_styles[i],
                             "experiments": {"hook": hook_exp, "caption": cap_exp}},
                "created": dt.datetime.now().isoformat(timespec="seconds"),
            }
            side.write_text(json.dumps(record, indent=2))
            con.execute("INSERT OR REPLACE INTO clips(id,job_id,client,seq,start,end,title,hook,type,score,reason,path,"
                        "thumb,sidecar,posts,status,created,hook_style,caption_style,hook_exp,caption_exp,qc,qc_status) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'review',?,?,?,?,?,?,?)",
                        (cid, job, client["code"], seq, a, b, m.get("title"), m.get("hook"), m.get("type"),
                         m.get("score"), m.get("reason"), str(mp4), str(jpg), str(side),
                         json.dumps(m.get("posts", {})), time.time(), hs, cap_styles[i], hook_exp, cap_exp,
                         json.dumps(check), check["status"]))
            con.commit()
            event("clip", job=job, id=cid)
        con.execute("UPDATE jobs SET status='done', stage='done', finished=? WHERE id=?", (time.time(), job))
        con.commit()
        event("done", job=job, msg="Clips ready for review", pct=1)
    except Exception as e:
        con.execute("UPDATE jobs SET status='failed', error=?, finished=? WHERE id=?", (str(e), time.time(), job))
        con.commit()
        event("error", job=job, msg=str(e))
        sys.exit(1)


# ---------- posting ----------

PLATFORMS = {"youtube": "YouTube Shorts", "tiktok": "TikTok", "instagram": "Instagram Reels"}


def stdin_json():
    data = sys.stdin.read() if not sys.stdin.isatty() else ""
    return json.loads(data) if data.strip() else {}


def cmd_apps_get(args):
    import publish
    out({"youtube": bool(publish.secret_get("app:youtube")), "tiktok": bool(publish.secret_get("app:tiktok")),
         "klap": bool(publish.secret_get("app:klap")), "tiktok_redirect": publish.TIKTOK_REDIRECT})


def cmd_apps_set(args):
    import publish
    d = stdin_json()
    need = {"youtube": ("client_id", "client_secret"), "tiktok": ("client_key", "client_secret"),
            "klap": ("api_key",)}[args.platform]
    if d.get("clear"):
        publish.secret_set(f"app:{args.platform}", None)
    else:
        if not all(str(d.get(k, "")).strip() for k in need):
            raise RuntimeError("Both fields are needed." if len(need) > 1 else "Enter the key.")
        publish.secret_set(f"app:{args.platform}", {k: str(d[k]).strip() for k in need})
    out({"ok": True})


def cmd_accounts(args):
    out(rows(db().execute("SELECT * FROM accounts WHERE client=? ORDER BY platform, name", (args.client,))))


def save_account(client, platform, info, token):
    import publish
    con = db()
    con.execute("INSERT INTO accounts(client,platform,name,external_id,created) VALUES(?,?,?,?,?) "
                "ON CONFLICT(client,platform,external_id) DO UPDATE SET name=excluded.name",
                (client, platform, info["name"], info["external_id"], time.time()))
    con.commit()
    aid = con.execute("SELECT id FROM accounts WHERE client=? AND platform=? AND external_id=?",
                      (client, platform, info["external_id"])).fetchone()["id"]
    publish.secret_set(f"acct:{aid}", token)
    return {"ok": True, "id": aid, "name": info["name"], "platform": platform}


def cmd_connect(args):
    import publish
    if not db().execute("SELECT 1 FROM clients WHERE code=?", (args.client,)).fetchone():
        raise RuntimeError("Unknown workspace.")
    if args.platform == "youtube":
        info, token = publish.youtube_connect()
    elif args.platform == "tiktok":
        info, token = publish.tiktok_connect()
    elif args.platform == "instagram":
        d = stdin_json()
        tok = d.get("token", "").strip()
        if not tok:
            raise RuntimeError("Paste a Facebook access token.")
        info, token = publish.instagram_connect(tok, d.get("username", "").strip())
    else:
        raise RuntimeError("Unknown platform.")
    out(save_account(args.client, args.platform, info, token))


def cmd_disconnect(args):
    import publish
    con = db()
    con.execute("DELETE FROM accounts WHERE id=?", (args.id,))
    con.execute("UPDATE posts SET status='cancelled', error='Account disconnected' WHERE account_id=? AND status IN ('queued')", (args.id,))
    con.commit()
    publish.secret_set(f"acct:{args.id}", None)
    out({"ok": True})


def cmd_tiktok_creator(args):
    import publish
    out(publish.tiktok_creator(f"acct:{int(args.account)}"))


def cmd_post_create(args):
    con = db()
    clip = con.execute("SELECT * FROM clips WHERE id=?", (args.clip,)).fetchone()
    if not clip:
        raise RuntimeError("Clip not found.")
    if clip["status"] != "approved":
        raise RuntimeError("Approve the clip before posting it.")
    if clip["qc_status"] == "failed" and not clip["qc_override"]:
        raise RuntimeError("This clip failed QC. Approve it anyway before posting.")
    targets = stdin_json().get("targets", [])
    if not targets:
        raise RuntimeError("Choose at least one account.")
    ids = []
    for t in targets:
        acct = con.execute("SELECT * FROM accounts WHERE id=? AND client=?", (t["account"], clip["client"])).fetchone()
        if not acct:
            raise RuntimeError("That account is not connected to this workspace.")
        if con.execute("SELECT 1 FROM posts WHERE clip_id=? AND account_id=? AND status IN ('queued','posting','posted','scheduled','draft','processing')",
                       (clip["id"], acct["id"])).fetchone():
            raise RuntimeError(f"This clip is already posted or queued on {acct['name']}.")
        when = float(t.get("scheduled_at") or 0) or time.time()
        opts = {k: v for k, v in t.items() if k not in ("account", "scheduled_at")}
        if acct["platform"] == "youtube" and when > time.time() + 60:
            # YouTube schedules natively, so upload now and let YouTube publish it later.
            opts["publish_at"] = dt.datetime.fromtimestamp(when, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            when = time.time()
        cur = con.execute("INSERT INTO posts(clip_id,client,account_id,platform,options,scheduled_at,status,created) "
                          "VALUES(?,?,?,?,?,?,'queued',?)",
                          (clip["id"], clip["client"], acct["id"], acct["platform"], json.dumps(opts), when, time.time()))
        ids.append(cur.lastrowid)
    con.commit()
    out({"ok": True, "posts": ids})


def cmd_posts(args):
    out(rows(db().execute("SELECT p.*, a.name AS account_name, "
                          "(SELECT views FROM metrics m WHERE m.post_id=p.id ORDER BY ts DESC LIMIT 1) AS views "
                          "FROM posts p LEFT JOIN accounts a ON a.id=p.account_id "
                          "WHERE p.client=? ORDER BY p.created", (args.client,))))


def cmd_post_retry(args):
    con = db()
    con.execute("UPDATE posts SET status='queued', error=NULL, scheduled_at=? WHERE id=? AND status IN ('failed','cancelled')",
                (time.time(), args.id))
    con.commit()
    out({"ok": True})


def cmd_post_cancel(args):
    con = db()
    con.execute("UPDATE posts SET status='cancelled' WHERE id=? AND status='queued'", (args.id,))
    con.commit()
    out({"ok": True})


def cmd_run_due(args):
    import publish
    con = db()
    s = settings(con)
    q = "SELECT * FROM posts WHERE status='queued' AND scheduled_at<=?"
    params = [time.time()]
    if args.client:
        q += " AND client=?"
        params.append(args.client)
    for p in rows(con.execute(q + " ORDER BY scheduled_at", params)):
        # claim it, so two runs never post the same thing twice
        if con.execute("UPDATE posts SET status='posting' WHERE id=? AND status='queued'", (p["id"],)).rowcount != 1:
            continue
        con.commit()
        clip = con.execute("SELECT * FROM clips WHERE id=?", (p["clip_id"],)).fetchone()
        acct = con.execute("SELECT * FROM accounts WHERE id=?", (p["account_id"],)).fetchone()
        opts = json.loads(p["options"] or "{}")

        def progress(msg, pid=p["id"]):
            event("post", post=pid, clip=p["clip_id"], status="posting", msg=msg)

        try:
            if not clip or clip["status"] != "approved":
                raise publish.PostError("Clip is no longer approved.")
            if not acct:
                raise publish.PostError("Account was disconnected.")
            key = f"acct:{acct['id']}"
            if p["platform"] == "youtube":
                cl = con.execute("SELECT kids FROM clients WHERE code=?", (p["client"],)).fetchone()
                opts["made_for_kids"] = bool(cl and cl["kids"])
                r = publish.youtube_post(key, clip["path"], opts, progress)
            elif p["platform"] == "tiktok":
                r = publish.tiktok_post(key, clip["path"], opts, progress)
            else:
                r = publish.instagram_post(key, acct["external_id"], clip["path"], opts, progress)
            con.execute("UPDATE posts SET status=?, remote_id=?, url=?, note=?, posted_at=? WHERE id=?",
                        (r["status"], r["remote_id"], r["url"], r["note"], time.time(), p["id"]))
            con.commit()
            rec_dir = Path(s["library"]) / "Clients" / p["client"] / "published" / p["platform"]
            rec_dir.mkdir(parents=True, exist_ok=True)
            (rec_dir / f"{p['clip_id']}_{p['id']}.json").write_text(json.dumps({
                "clip_id": p["clip_id"], "account": acct["name"], "platform": p["platform"], "options": opts,
                **r, "posted_at": dt.datetime.now().isoformat(timespec="seconds")}, indent=2))
            event("post", post=p["id"], clip=p["clip_id"], status=r["status"], msg=f"{PLATFORMS[p['platform']]}: {r['status']}", url=r["url"])
        except Exception as e:
            con.execute("UPDATE posts SET status='failed', error=? WHERE id=?", (str(e)[:800], p["id"]))
            con.commit()
            event("post", post=p["id"], clip=p["clip_id"], status="failed", msg=f"{PLATFORMS.get(p['platform'], p['platform'])}: {e}")
    out({"event": "posts_done"})


# ---------- performance ----------

TRACKED = ("posted", "scheduled")


def live_at(p):
    """When a post went (or goes) public: YouTube scheduled posts publish later than upload."""
    opts = json.loads(p["options"] or "{}")
    if opts.get("publish_at"):
        return dt.datetime.strptime(opts["publish_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc).timestamp()
    return p["posted_at"]


def cmd_collect_metrics(args):
    import scheduler
    with scheduler.Lock(APP_DIR / "metrics.lock") as got:
        if not got:  # the app and the background agent can both ask; only one fetches
            out({"event": "metrics_done", "updated": 0, "errors": [], "skipped": True})
            return
        collect_metrics(args)


def collect_metrics(args):
    import metrics
    con = db()
    now = time.time()
    q = ("SELECT p.*, a.platform AS aplat, a.external_id FROM posts p JOIN accounts a ON a.id=p.account_id "
         "WHERE p.status IN ('posted','scheduled') AND p.remote_id IS NOT NULL")
    params = []
    if args.client:
        q += " AND p.client=?"
        params.append(args.client)
    due = {}
    for p in rows(con.execute(q, params)):
        start = live_at(p)
        if not start or start > now:
            continue
        if p["status"] == "scheduled":  # YouTube has published it by now
            con.execute("UPDATE posts SET status='posted' WHERE id=?", (p["id"],))
            con.commit()
        if p["platform"] == "tiktok" and not str(p["remote_id"]).isdigit():
            continue  # not a public TikTok video id (e.g. still a draft)
        last = con.execute("SELECT MAX(ts) t FROM metrics WHERE post_id=?", (p["id"],)).fetchone()["t"] or 0
        if args.force or now - last >= metrics.interval_for(now - start) * 0.9:
            due.setdefault(p["account_id"], []).append(p)
    updated, errors = 0, []
    for aid, plist in due.items():
        plat = plist[0]["platform"]
        event("metrics", msg=f"Fetching {PLATFORMS[plat]} stats ({len(plist)} posts)")
        try:
            stats = metrics.fetch_stats(plat, f"acct:{aid}", [str(p["remote_id"]) for p in plist])
        except Exception as e:
            errors.append(f"{PLATFORMS[plat]}: {e}")
            continue
        for p in plist:
            m = stats.get(str(p["remote_id"]))
            if m is None:
                continue
            con.execute("INSERT INTO metrics VALUES(?,?,?,?,?,?,?,?)",
                        (p["id"], now, m.get("views"), m.get("likes"), m.get("comments"), m.get("shares"),
                         m.get("saves"), m.get("reach")))
            updated += 1
        con.commit()
    # follower counts, at most every 6 hours per account
    aq = "SELECT * FROM accounts" + (" WHERE client=?" if args.client else "")
    for a in rows(con.execute(aq, [args.client] if args.client else [])):
        last = con.execute("SELECT MAX(ts) t FROM account_metrics WHERE account_id=?", (a["id"],)).fetchone()["t"] or 0
        if not args.force and now - last < 6 * 3600:
            continue
        try:
            f = metrics.fetch_followers(a["platform"], f"acct:{a['id']}", a["external_id"])
            if f is not None:
                con.execute("INSERT INTO account_metrics VALUES(?,?,?)", (a["id"], now, f))
                con.commit()
        except Exception as e:
            errors.append(f"{a['name']} followers: {e}")
    out({"event": "metrics_done", "updated": updated, "errors": errors[:5]})


# ---------- background scheduler ----------

def cmd_tick(args):
    """One background run: post what's due, refresh stats, check tests and playbooks, notify."""
    import scheduler
    with scheduler.Lock(APP_DIR / "tick.lock") as got:
        if not got:
            out({"event": "tick_done", "skipped": "A run is already in progress."})
            return
        tick(args, scheduler)


def tick(args, scheduler):
    con = db()
    s = settings(con)
    notify = s.get("notify", "on") == "on" and not args.quiet
    started = time.time()
    summary = {"sent": 0, "failed": 0, "stats": 0, "tests": 0, "playbooks": 0, "errors": []}
    names = {r["code"]: r["name"] for r in con.execute("SELECT code, name FROM clients")}

    def sub(*a):
        p = subprocess.run([sys.executable, str(Path(__file__).resolve()), *a], capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, timeout=3 * 3600)
        evs = []
        for line in p.stdout.splitlines():
            try:
                evs.append(json.loads(line))
            except ValueError:
                pass
        if p.returncode != 0 and not evs:
            summary["errors"].append(f"{a[0]}: {p.stderr.strip()[-200:]}")
        return evs

    for e in sub("run-due"):
        if e.get("event") != "post" or e.get("status") == "posting":
            continue
        title = (con.execute("SELECT title FROM clips WHERE id=?", (e.get("clip"),)).fetchone() or {"title": None})["title"] or e.get("clip")
        if e.get("status") == "failed":
            summary["failed"] += 1
            if notify:
                scheduler.notify("Watermelon Seeds: post failed", f"{title}. {e.get('msg', '')}")
        else:
            summary["sent"] += 1
            if notify:
                scheduler.notify("Watermelon Seeds: posted", f"{title}. {e.get('msg', '')}")
    m = next((e for e in reversed(sub("collect-metrics")) if e.get("event") == "metrics_done"), {})
    summary["stats"] = m.get("updated", 0)
    summary["errors"] += m.get("errors", [])[:3]
    if summary["stats"]:
        for code in names:
            for c in next((e for e in reversed(sub("experiments-check", "--client", code)) if "concluded" in e), {}).get("concluded", []):
                summary["tests"] += 1
                if notify:
                    scheduler.notify(f"Watermelon Seeds: test result for {names[code]}", c["text"])
            if next((e for e in reversed(sub("strategy-propose", "--client", code)) if "created" in e), {}).get("created"):
                summary["playbooks"] += 1
                if notify:
                    scheduler.notify("Watermelon Seeds", f"New playbook suggestion for {names[code]}. Review it in Performance.")
    summary["took"] = round(time.time() - started, 1)
    con.execute("INSERT OR REPLACE INTO settings VALUES('scheduler_last', ?)", (str(started),))
    con.execute("INSERT OR REPLACE INTO settings VALUES('scheduler_summary', ?)", (json.dumps(summary),))
    con.commit()
    log = APP_DIR / "logs" / "scheduler.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    if log.exists() and log.stat().st_size > 1_000_000:
        log.replace(log.with_suffix(".log.1"))
    with open(log, "a") as f:
        f.write(f"{dt.datetime.fromtimestamp(started).isoformat(timespec='seconds')} {json.dumps(summary)}\n")
    out({"event": "tick_done", **summary})


def scheduler_info(con):
    import scheduler
    s = settings(con)
    st = scheduler.status()
    st["last"] = float(s["scheduler_last"]) if s.get("scheduler_last") else None
    st["summary"] = json.loads(s["scheduler_summary"]) if s.get("scheduler_summary") else None
    st["notify"] = s.get("notify", "on") == "on"
    st["on"] = st["installed"]
    return st


def cmd_scheduler_status(args):
    out(scheduler_info(db()))


def cmd_scheduler_set(args):
    import scheduler
    con = db()
    if args.notify:
        con.execute("INSERT OR REPLACE INTO settings VALUES('notify', ?)", (args.notify,))
        con.commit()
    if args.state == "on":
        scheduler.install(APP_DIR)
    elif args.state == "off":
        scheduler.uninstall()
    out(scheduler_info(con))


def cmd_qc(args):
    """Run (or re-run) QC on existing clips: one clip, or a workspace's clips (--missing: only unchecked)."""
    import qc
    con = db()
    s = settings(con)
    if args.clip:
        clips = rows(con.execute("SELECT * FROM clips WHERE id=?", (args.clip,)))
    elif args.client:
        q = "SELECT * FROM clips WHERE client=?" + (" AND qc_status IS NULL" if args.missing else "")
        clips = rows(con.execute(q, (args.client,)))
    else:
        raise RuntimeError("Give --clip or --client.")
    done, skipped = [], []
    kids_of = {r["code"]: dict(r) for r in db().execute("SELECT code, kids, layout FROM clients")}
    for c in clips:
        try:
            side = json.loads(Path(c["sidecar"]).read_text())
            text = side.get("transcript") or ""
            if side["render"].get("engine") == "klap":  # made by Klap: check the clip file itself
                check = qc.run(find_bin("ffmpeg"), c["path"], c["path"], 0.0, float(c["end"]), side.get("words") or [],
                               side["render"].get("reframe") or {"mode": "klap"}, "klap", float(s["min_len"]),
                               float(s["max_len"]), text, None)
            else:
                src = side["source"]["path"]
                tr = json.loads((Path(c["sidecar"]).parents[4] / "sources" / side["source"]["video_id"] / "transcript.json").read_text())
                a, b = float(c["start"]), float(c["end"])
                check = qc.run(find_bin("ffmpeg"), src, c["path"], a, b, tr["words"], side["render"].get("reframe") or {},
                               framing(kids_of.get(c["client"]), s), float(s["min_len"]), float(s["max_len"]), text,
                               kid_flags(side["moment"].get("flags"), kids_of.get(c["client"])))
        except Exception as e:
            skipped.append({"id": c["id"], "reason": str(e)[:200]})
            continue
        side["qc"] = check
        Path(c["sidecar"]).write_text(json.dumps(side, indent=2))
        con.execute("UPDATE clips SET qc=?, qc_status=? WHERE id=?", (json.dumps(check), check["status"], c["id"]))
        con.commit()
        done.append({"id": c["id"], "status": check["status"]})
    out({"checked": done, "skipped": skipped})


def cmd_clip_rerender(args):
    """Render existing clips again from their source, with the workspace's current caption style.

    Keeps each clip's id, timing and hook, then re-runs QC. Clips already posted are skipped
    unless named with --clip, so a live post never changes under it."""
    import qc
    con = db()
    s = settings(con)
    if args.clip:
        clips = rows(con.execute("SELECT * FROM clips WHERE id=?", (args.clip,)))
    elif args.client:
        clips = rows(con.execute("SELECT * FROM clips WHERE client=? AND id NOT IN "
                                 "(SELECT clip_id FROM posts WHERE status='posted')", (args.client,)))
    else:
        raise RuntimeError("Give --clip or --client.")
    done, skipped = [], []
    for c in clips:
        try:
            client = dict(con.execute("SELECT * FROM clients WHERE code=?", (c["client"],)).fetchone())
            side = json.loads(Path(c["sidecar"]).read_text())
            if side["render"].get("engine") == "klap":
                skipped.append({"id": c["id"], "reason": "Made by Klap, so it can't be re-rendered here."})
                continue
            srcdir = Path(c["sidecar"]).parents[4] / "sources" / side["source"]["video_id"]
            src = side["source"]["path"]
            info = json.loads((srcdir / "source.json").read_text())["probe"]
            tr = json.loads((srcdir / "transcript.json").read_text())
            a, b = float(c["start"]), float(c["end"])
            style = args.caption_style or client.get("caption_style") or "bold"
            hook = c["hook"] if client.get("hook_overlay", 1) else None
            tmp_out = Path(c["path"]).with_suffix(".new.mp4")
            reframe = render_clip(src, info, a, b, tr["words"], tmp_out, Path(c["thumb"]), client,
                                  framing(client, s), style, hook)
            os.replace(tmp_out, c["path"])
            check = qc.run(find_bin("ffmpeg"), src, c["path"], a, b, tr["words"], reframe, framing(client, s),
                           float(s["min_len"]), float(s["max_len"]), side.get("transcript") or "",
                           kid_flags(side["moment"].get("flags"), client))
        except Exception as e:
            skipped.append({"id": c["id"], "reason": str(e)[:200]})
            continue
        side["qc"] = check
        side["render"].update({"captions": "none" if style == "off" else "burned", "caption_style": style,
                               "hook_on_screen": bool(hook), "reframe": reframe})
        Path(c["sidecar"]).write_text(json.dumps(side, indent=2))
        con.execute("UPDATE clips SET caption_style=?, qc=?, qc_status=? WHERE id=?",
                    (style, json.dumps(check), check["status"], c["id"]))
        con.commit()
        done.append({"id": c["id"], "caption_style": style, "qc": check["status"]})
    out({"rendered": done, "skipped": skipped})


def cmd_yt_info(args):
    import youtube
    out(youtube.info(args.url))


def cmd_perf(args):
    out(perf_summary(db(), args.client))


def perf_summary(con, client):
    import metrics
    ps = rows(con.execute(
        "SELECT p.*, a.name AS account_name, c.title, c.type, c.hook, c.end - c.start AS length, j.niche, j.strategy_id, "
        "c.hook_style, c.caption_style, c.hook_exp, c.caption_exp, c.created AS clip_created "
        "FROM posts p LEFT JOIN accounts a ON a.id=p.account_id LEFT JOIN clips c ON c.id=p.clip_id "
        "LEFT JOIN jobs j ON j.id=c.job_id WHERE p.client=? AND p.status IN ('posted','scheduled') "
        "AND p.remote_id IS NOT NULL", (client,)))
    for p in ps:
        p["posted_at"] = live_at(p)
    ps = [p for p in ps if p["posted_at"] and p["posted_at"] <= time.time()]
    snaps = {}
    if ps:
        marks = ",".join("?" * len(ps))
        for m in rows(con.execute(f"SELECT * FROM metrics WHERE post_id IN ({marks}) ORDER BY ts", [p["id"] for p in ps])):
            snaps.setdefault(m["post_id"], []).append(m)
    fol = rows(con.execute("SELECT m.*, a.name, a.platform FROM account_metrics m JOIN accounts a ON a.id=m.account_id "
                           "WHERE a.client=? ORDER BY m.ts", (client,)))
    return metrics.summarise(ps, snaps, fol)


def cmd_post_link(args):
    """Attach the public TikTok video to a post that went through drafts, so it can be tracked."""
    m = re.search(r"/video/(\d+)", args.url) or re.fullmatch(r"\s*(\d{8,})\s*", args.url)
    if not m:
        raise RuntimeError("Paste the TikTok video link (it contains /video/ followed by numbers).")
    url = args.url.strip() if args.url.strip().startswith("https://") else None
    con = db()
    n = con.execute("UPDATE posts SET status='posted', remote_id=?, url=COALESCE(?, url), posted_at=COALESCE(posted_at, ?) "
                    "WHERE id=? AND platform='tiktok' AND status='draft'", (m.group(1), url, time.time(), args.id)).rowcount
    con.commit()
    if n != 1:
        raise RuntimeError("Only TikTok posts waiting in drafts can be linked.")
    out({"ok": True})


# ---------- strategy ----------

def cmd_strategy(args):
    import statistics
    import strategy
    con = db()
    allr = rows(con.execute("SELECT * FROM strategies WHERE client=? ORDER BY id DESC", (args.client,)))
    for r in allr:
        r["data"] = json.loads(r["data"] or "{}")
        r["basis"] = json.loads(r["basis"] or "{}")
    active = next((r for r in allr if r["status"] == "active"), None)
    proposal = next((r for r in allr if r["status"] == "proposed"), None)
    posts = [p for p in perf_summary(con, args.client)["posts"] if p["v24h"] is not None]
    impact = None
    if active:
        with_pb = [p["v24h"] for p in posts if p.get("strategy_id") == active["id"]]
        before = [p["v24h"] for p in posts if not p.get("strategy_id")]
        impact = {"with": len(with_pb), "before": len(before),
                  "median_with": statistics.median(with_pb) if with_pb else None,
                  "median_before": statistics.median(before) if before else None}
    out({"active": active, "proposal": proposal,
         "history": [r for r in allr if r["status"] in ("retired", "dismissed")][:10],
         "impact": impact, "rated": len(posts), "min_rated": strategy.MIN_RATED})


def cmd_strategy_propose(args):
    import strategy
    con = db()
    summ = perf_summary(con, args.client)
    rated = sum(1 for p in summ["posts"] if p["v24h"] is not None)
    last = con.execute("SELECT * FROM strategies WHERE client=? AND status IN ('active','proposed','dismissed') "
                       "ORDER BY id DESC LIMIT 1", (args.client,)).fetchone()
    if last and not args.force:
        basis = json.loads(last["basis"] or "{}")
        if time.time() - last["created"] < 7 * 86400 or rated < basis.get("rated", 0) + 3:
            out({"created": False, "reason": "Suggestions come at most weekly, once 3 more posts have 24-hour numbers."})
            return
    p = strategy.propose(summ)
    if not p:
        out({"created": False, "reason": f"Not enough evidence yet: {rated} posts have 24-hour numbers; "
                                         f"needs {strategy.MIN_RATED}, with at least 3 in a group that stands out."})
        return
    con.execute("UPDATE strategies SET status='dismissed', decided=? WHERE client=? AND status='proposed'",
                (time.time(), args.client))
    cur = con.execute("INSERT INTO strategies(client,status,data,basis,created) VALUES(?,?,?,?,?)",
                      (args.client, "proposed", json.dumps({"recs": p["recs"]}), json.dumps(p["basis"]), time.time()))
    con.commit()
    out({"created": True, "id": cur.lastrowid})


def cmd_strategy_decide(args):
    con = db()
    row = con.execute("SELECT * FROM strategies WHERE id=? AND status='proposed'", (args.id,)).fetchone()
    if not row:
        raise RuntimeError("That suggestion is no longer waiting for a decision.")
    if args.action == "dismiss":
        con.execute("UPDATE strategies SET status='dismissed', decided=? WHERE id=?", (time.time(), args.id))
    else:
        keep = stdin_json().get("keep")
        data = json.loads(row["data"])
        if keep is not None:
            data["recs"] = [r for r in data["recs"] if r["id"] in keep]
        if not data["recs"]:
            raise RuntimeError("Keep at least one recommendation, or dismiss the suggestion.")
        con.execute("UPDATE strategies SET status='retired', decided=? WHERE client=? AND status='active'",
                    (time.time(), row["client"]))
        con.execute("UPDATE strategies SET status='active', data=?, decided=? WHERE id=?",
                    (json.dumps(data), time.time(), args.id))
    con.commit()
    out({"ok": True})


def cmd_strategy_off(args):
    con = db()
    con.execute("UPDATE strategies SET status='retired', decided=? WHERE client=? AND status='active'",
                (time.time(), args.client))
    con.commit()
    out({"ok": True})


def cmd_best_times(args):
    import strategy
    con = db()
    a = con.execute("SELECT data FROM strategies WHERE client=? AND status='active'", (args.client,)).fetchone()
    pb = json.loads(a["data"]) if a else None
    t = strategy.rec(pb, "times") or {}
    out({p: {"at": strategy.best_time(pb, p), "bucket": (t.get("by_platform") or {}).get(p) or t.get("overall")}
         for p in ("youtube", "tiktok", "instagram")})


# ---------- A/B tests ----------

def experiment_state(con, e, posts=None):
    import experiments
    e = {**e, "variants": json.loads(e["variants"]), "result": json.loads(e["result"] or "null")}
    made = dict(con.execute(f"SELECT {e['kind']}_style, COUNT(*) FROM clips WHERE {e['kind']}_exp=? GROUP BY 1",
                            (e["id"],)).fetchall())
    if posts is None:
        posts = perf_summary(con, e["client"])["posts"]
    e["live"] = experiments.analyse(e, posts, made)
    return e


def cmd_experiments(args):
    con = db()
    posts = perf_summary(con, args.client)["posts"]
    allr = rows(con.execute("SELECT * FROM experiments WHERE client=? ORDER BY id DESC", (args.client,)))
    out({"running": [experiment_state(con, e, posts) for e in allr if e["status"] == "running"],
         "finished": [experiment_state(con, e, posts) for e in allr if e["status"] == "done"],
         "history": [{**e, "variants": json.loads(e["variants"]), "result": json.loads(e["result"] or "null")}
                     for e in allr if e["status"] in ("adopted", "closed", "stopped")][:10]})


def cmd_experiment_start(args):
    import experiments
    con = db()
    d = stdin_json()
    variants = experiments.validate(args.kind, d.get("variants"))
    if con.execute("SELECT 1 FROM experiments WHERE client=? AND kind=? AND status IN ('running','done')",
                   (args.client, args.kind)).fetchone():
        raise RuntimeError(f"Finish the current {experiments.KINDS[args.kind].lower()} test first.")
    cl = con.execute("SELECT hook_overlay FROM clients WHERE code=?", (args.client,)).fetchone()
    if not cl:
        raise RuntimeError(f"Unknown client {args.client}")
    if args.kind == "hook" and cl["hook_overlay"] == 0:
        raise RuntimeError("Hooks are hidden for this workspace. Turn on 'Show the hook on screen' under Edit workspace first.")
    cur = con.execute("INSERT INTO experiments(client,kind,variants,status,created) VALUES(?,?,?,'running',?)",
                      (args.client, args.kind, json.dumps(variants), time.time()))
    con.commit()
    out({"ok": True, "id": cur.lastrowid})


def cmd_experiment_stop(args):
    con = db()
    con.execute("UPDATE experiments SET status='stopped', ended=? WHERE id=? AND status='running'", (time.time(), args.id))
    con.commit()
    out({"ok": True})


def cmd_experiment_adopt(args):
    """Close a finished test; optionally make a style the workspace default for new clips."""
    con = db()
    e = con.execute("SELECT * FROM experiments WHERE id=?", (args.id,)).fetchone()
    if not e or e["status"] != "done":
        raise RuntimeError("That test isn't finished.")
    if args.style:
        if args.style not in json.loads(e["variants"]):
            raise RuntimeError("That style wasn't in the test.")
        con.execute(f"UPDATE clients SET {e['kind']}_style=? WHERE code=?", (args.style, e["client"]))
    con.execute("UPDATE experiments SET status=?, adopted=? WHERE id=?",
                ("adopted" if args.style else "closed", args.style or None, args.id))
    con.commit()
    out({"ok": True})


def cmd_experiments_check(args):
    """Close any running test that has reached a verdict at a checkpoint."""
    con = db()
    concluded = []
    clients = [args.client] if args.client else [r[0] for r in con.execute("SELECT DISTINCT client FROM experiments WHERE status='running'")]
    for c in clients:
        posts = perf_summary(con, c)["posts"]
        for e in rows(con.execute("SELECT * FROM experiments WHERE client=? AND status='running'", (c,))):
            st = experiment_state(con, e, posts)
            if st["live"]["verdict"]:
                con.execute("UPDATE experiments SET status='done', result=?, ended=? WHERE id=?",
                            (json.dumps(st["live"]), time.time(), e["id"]))
                concluded.append({"id": e["id"], "client": c, "kind": e["kind"], "text": st["live"]["text"]})
    con.commit()
    out({"concluded": concluded})


def main():
    p = argparse.ArgumentParser(prog="ws")
    sp = p.add_subparsers(dest="cmd", required=True)
    sp.add_parser("init")
    x = sp.add_parser("settings-set"); x.add_argument("key"); x.add_argument("value")
    sp.add_parser("clients")
    x = sp.add_parser("client-save")
    x.add_argument("--code", required=True); x.add_argument("--name", required=True)
    x.add_argument("--color", default="#c8371e"); x.add_argument("--caption-color", default="#ffffff")
    x.add_argument("--highlight-color", default="#ffd400"); x.add_argument("--authorisation", default="")
    x.add_argument("--caption-style", default="bold"); x.add_argument("--hook-style", default="")
    x.add_argument("--hook-overlay", default="on", choices=["on", "off"])
    x.add_argument("--kids", default="off", choices=["on", "off"])
    x.add_argument("--layout", default="", choices=["", "fit", "speaker", "centre"])
    x = sp.add_parser("jobs"); x.add_argument("--client", required=True)
    x = sp.add_parser("clips"); x.add_argument("--client", required=True)
    x = sp.add_parser("clip-status"); x.add_argument("--id", required=True); x.add_argument("--status", required=True)
    x.add_argument("--override", action="store_true")
    x = sp.add_parser("yt-info"); x.add_argument("--url", required=True)
    x = sp.add_parser("tick"); x.add_argument("--quiet", action="store_true")
    sp.add_parser("scheduler-status")
    x = sp.add_parser("scheduler-set"); x.add_argument("--state", choices=["on", "off", ""], default="")
    x.add_argument("--notify", choices=["on", "off", ""], default="")
    x = sp.add_parser("qc"); x.add_argument("--clip", default=""); x.add_argument("--client", default="")
    x.add_argument("--missing", action="store_true")
    x = sp.add_parser("clip-rerender"); x.add_argument("--clip", default=""); x.add_argument("--client", default="")
    x.add_argument("--caption-style", default="")
    x = sp.add_parser("process")
    x.add_argument("--client", required=True); x.add_argument("--file", default=""); x.add_argument("--url", default="")
    x.add_argument("--channel", default=""); x.add_argument("--niche", default="OTHER")
    x.add_argument("--video-id", default=""); x.add_argument("--count", default="")
    sp.add_parser("apps-get")
    x = sp.add_parser("apps-set"); x.add_argument("--platform", required=True, choices=["youtube", "tiktok", "klap"])
    x = sp.add_parser("accounts"); x.add_argument("--client", required=True)
    x = sp.add_parser("connect"); x.add_argument("--client", required=True)
    x.add_argument("--platform", required=True, choices=["youtube", "tiktok", "instagram"])
    x = sp.add_parser("disconnect"); x.add_argument("--id", required=True, type=int)
    x = sp.add_parser("tiktok-creator"); x.add_argument("--account", required=True)
    x = sp.add_parser("post-create"); x.add_argument("--clip", required=True)
    x = sp.add_parser("posts"); x.add_argument("--client", required=True)
    x = sp.add_parser("post-retry"); x.add_argument("--id", required=True, type=int)
    x = sp.add_parser("post-cancel"); x.add_argument("--id", required=True, type=int)
    x = sp.add_parser("run-due"); x.add_argument("--client", default="")
    x = sp.add_parser("collect-metrics"); x.add_argument("--client", default=""); x.add_argument("--force", action="store_true")
    x = sp.add_parser("perf"); x.add_argument("--client", required=True)
    x = sp.add_parser("post-link"); x.add_argument("--id", required=True, type=int); x.add_argument("--url", required=True)
    x = sp.add_parser("strategy"); x.add_argument("--client", required=True)
    x = sp.add_parser("strategy-propose"); x.add_argument("--client", required=True); x.add_argument("--force", action="store_true")
    x = sp.add_parser("strategy-decide"); x.add_argument("--id", required=True, type=int)
    x.add_argument("--action", required=True, choices=["approve", "dismiss"])
    x = sp.add_parser("strategy-off"); x.add_argument("--client", required=True)
    x = sp.add_parser("best-times"); x.add_argument("--client", required=True)
    x = sp.add_parser("experiments"); x.add_argument("--client", required=True)
    x = sp.add_parser("experiment-start"); x.add_argument("--client", required=True)
    x.add_argument("--kind", required=True, choices=["hook", "caption"])
    x = sp.add_parser("experiment-stop"); x.add_argument("--id", required=True, type=int)
    x = sp.add_parser("experiment-adopt"); x.add_argument("--id", required=True, type=int); x.add_argument("--style", default="")
    x = sp.add_parser("experiments-check"); x.add_argument("--client", default="")
    a = p.parse_args()
    fn = {"init": cmd_init, "settings-set": cmd_settings_set, "clients": cmd_clients, "client-save": cmd_client_save,
          "jobs": cmd_jobs, "clips": cmd_clips, "clip-status": cmd_clip_status, "qc": cmd_qc, "clip-rerender": cmd_clip_rerender,
          "tick": cmd_tick, "yt-info": cmd_yt_info, "scheduler-status": cmd_scheduler_status, "scheduler-set": cmd_scheduler_set, "process": cmd_process,
          "apps-get": cmd_apps_get, "apps-set": cmd_apps_set, "accounts": cmd_accounts, "connect": cmd_connect,
          "disconnect": cmd_disconnect, "tiktok-creator": cmd_tiktok_creator, "post-create": cmd_post_create,
          "posts": cmd_posts, "post-retry": cmd_post_retry, "post-cancel": cmd_post_cancel, "run-due": cmd_run_due,
          "collect-metrics": cmd_collect_metrics, "perf": cmd_perf, "post-link": cmd_post_link,
          "strategy": cmd_strategy, "strategy-propose": cmd_strategy_propose, "strategy-decide": cmd_strategy_decide,
          "strategy-off": cmd_strategy_off, "best-times": cmd_best_times, "experiments": cmd_experiments,
          "experiment-start": cmd_experiment_start, "experiment-stop": cmd_experiment_stop,
          "experiment-adopt": cmd_experiment_adopt, "experiments-check": cmd_experiments_check}[a.cmd]
    try:
        fn(a)
    except SystemExit:
        raise
    except Exception as e:
        out({"error": str(e)})
        sys.exit(1)


if __name__ == "__main__":
    main()
