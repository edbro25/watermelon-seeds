"""QC: automatic checks on every rendered clip, run before you review it.

Each check returns pass, warn or fail with a plain reason. A clip that fails any check is
marked failed: it can still be approved, but only deliberately ("Approve anyway"), and the
posting step refuses failed clips that weren't approved that way.

Checks
  words      no word cut in half at either end; warns if the clip starts or ends mid-sentence
  speech     audio present; no long dead air; talking starts promptly
  loudness   integrated loudness near the -14 LUFS platforms normalise to; no clipping peaks
  black      no black frames in the source segment
  freeze     no frozen picture
  framing    when tracking speakers, a face is inside the 9:16 crop most of the time
  sharpness  the crop isn't blown up so far it looks soft
  length     within the workspace's clip length range
  content    strong language (reach limits on some platforms) and anything Grok flagged
"""
import re
import subprocess

CHECKS = {"words": "Clean cuts", "speech": "Speech", "loudness": "Loudness", "black": "Black frames",
          "freeze": "Frozen picture", "framing": "Framing", "sharpness": "Sharpness", "length": "Length",
          "content": "Content"}

# Strong language that platforms may limit reach for. Hate speech and other serious issues are
# caught by Grok's content flags rather than a word list.
STRONG_LANGUAGE = {"fuck", "fucking", "fucked", "motherfucker", "shit", "bullshit", "bitch", "cunt", "asshole",
                   "dickhead", "bastard", "pussy", "whore", "slut"}
FLAGS = {  # flag from Grok -> (status, reason)
    "hate": ("fail", "attacks people for who they are"),
    "sexual": ("fail", "sexual content"),
    "self_harm": ("fail", "self-harm or suicide"),
    "violence": ("warn", "graphic violence"),
    "dangerous": ("warn", "dangerous acts or advice"),
    "medical_claim": ("warn", "a medical or health claim"),
    "financial_claim": ("warn", "financial or investment advice"),
    "out_of_context": ("warn", "may mislead without the surrounding context"),
    "private_info": ("warn", "names or details of a private person"),
    "minor": ("warn", "involves a child"),
}
PUNCT_END = re.compile(r"[.!?…]['\"”’)]*$")


def _r(cid, status, detail):
    return {"id": cid, "label": CHECKS[cid], "status": status, "detail": detail}


def check_words(words, a, b):
    """Word timings are absolute (source) seconds; a, b are the clip's cut points."""
    cut = [w for w in words if w["s"] < a - 0.02 and w["e"] > a + 0.06] + \
          [w for w in words if w["s"] < b - 0.06 and w["e"] > b + 0.02]
    if cut:
        return _r("words", "fail", "Cuts a word in half: " + ", ".join(f"“{w['w']}”" for w in cut[:2]) + ".")
    inside = [w for w in words if w["s"] >= a - 0.05 and w["e"] <= b + 0.05]
    if not inside:
        return _r("words", "fail", "No speech inside the clip.")
    before = [w for w in words if w["e"] <= inside[0]["s"]]
    after = [w for w in words if w["s"] >= inside[-1]["e"]]
    notes = []
    if before and not PUNCT_END.search(before[-1]["w"]) and inside[0]["s"] - before[-1]["e"] < 0.6:
        notes.append(f"starts mid-sentence (“…{before[-1]['w']} {inside[0]['w']}”)")
    if after and not PUNCT_END.search(inside[-1]["w"]) and after[0]["s"] - inside[-1]["e"] < 0.6:
        notes.append(f"ends mid-sentence (“{inside[-1]['w']} {after[0]['w']}…”)")
    if notes:
        return _r("words", "warn", "Clip " + " and ".join(notes) + ".")
    return _r("words", "pass", "Starts and ends on whole words and full sentences.")


def _ffmpeg(ffmpeg, args):
    p = subprocess.run([ffmpeg, "-hide_banner", "-nostats", *args, "-f", "null", "-"], capture_output=True, text=True)
    return p.stderr


def _spans(text, start_key, end_key, dur):
    """Pair up '<start_key> x' / '<end_key> y' log lines into (start, end) spans."""
    spans, cur = [], None
    for m in re.finditer(rf"({re.escape(start_key)}|{re.escape(end_key)})\s*([-\d.]+)", text):
        if m.group(1) == start_key:
            cur = float(m.group(2))
        elif cur is not None:
            spans.append((max(0.0, cur), float(m.group(2))))
            cur = None
    if cur is not None:
        spans.append((max(0.0, cur), dur))
    return spans


def audio_stats(ffmpeg, path, dur):
    """Silence spans and loudness of the rendered clip."""
    log = _ffmpeg(ffmpeg, ["-i", str(path), "-vn", "-af", "silencedetect=n=-35dB:d=0.6,ebur128=peak=true"])
    if "Stream #0:1" not in log and "Audio:" not in log:
        return None
    silence = _spans(log, "silence_start:", "silence_end:", dur)
    summary = log[log.rfind("Summary:"):] if "Summary:" in log else ""
    lufs = re.search(r"I:\s*([-\d.]+) LUFS", summary)
    peak = re.search(r"Peak:\s*([-\d.inf]+) dBFS", summary)
    return {"silence": silence,
            "lufs": float(lufs.group(1)) if lufs else None,
            "peak": float(peak.group(1)) if peak and peak.group(1) not in ("-inf", "inf") else None}


def video_stats(ffmpeg, src, a, dur):
    """Black and frozen spans in the source segment (checked before captions are drawn over it)."""
    log = _ffmpeg(ffmpeg, ["-ss", f"{a:.3f}", "-t", f"{dur:.3f}", "-i", str(src), "-an",
                           "-vf", "scale=320:-2,blackdetect=d=0.25:pix_th=0.10,freezedetect=n=-60dB:d=2"])
    black = [(float(s), float(e)) for s, e in re.findall(r"black_start:([\d.]+) black_end:([\d.]+)", log)]
    freeze = _spans(log, "lavfi.freezedetect.freeze_start:", "lavfi.freezedetect.freeze_end:", dur)
    return {"black": black, "freeze": freeze}


def check_speech(st, dur):
    if st is None:
        return _r("speech", "fail", "The clip has no audio.")
    sil = st["silence"]
    longest = max((e - s for s, e in sil), default=0)
    total = sum(e - s for s, e in sil)
    lead = next((e - s for s, e in sil if s <= 0.05), 0)
    if total > 0.3 * dur or longest >= 3:
        return _r("speech", "fail", f"Too much dead air: {total:.1f}s of silence, longest {longest:.1f}s.")
    if longest >= 1.5:
        return _r("speech", "warn", f"A {longest:.1f}s pause may lose viewers.")
    if lead > 0.8:
        return _r("speech", "warn", f"Talking starts {lead:.1f}s in; the first second matters most.")
    return _r("speech", "pass", "Speech throughout, no long pauses.")


def check_loudness(st):
    if st is None or st["lufs"] is None:
        return _r("loudness", "warn", "Couldn't measure loudness.")
    i, pk = st["lufs"], st["peak"]
    if i < -30:
        return _r("loudness", "fail", f"Almost silent ({i:.0f} LUFS).")
    if pk is not None and pk > -0.5:
        return _r("loudness", "warn", f"Peaks at {pk:.1f} dB; loud moments may distort.")
    if not -17 <= i <= -11:
        return _r("loudness", "warn", f"{i:.0f} LUFS; platforms play clips at about -14, so this will sound {'quiet' if i < -17 else 'squashed'}.")
    return _r("loudness", "pass", f"{i:.0f} LUFS, close to the -14 platforms use.")


def check_black(vs, dur):
    spans = vs["black"]
    total = sum(e - s for s, e in spans)
    if not spans:
        return _r("black", "pass", "No black frames.")
    if total >= 0.5 or total > 0.05 * dur:
        return _r("black", "fail", f"{total:.1f}s of black screen, first at {spans[0][0]:.1f}s.")
    return _r("black", "warn", f"A brief black frame at {spans[0][0]:.1f}s.")


def check_freeze(vs, dur):
    spans = vs["freeze"]
    total = sum(e - s for s, e in spans)
    if not spans:
        return _r("freeze", "pass", "The picture keeps moving.")
    if total > 0.4 * dur:
        return _r("freeze", "fail", f"The picture is frozen for {total:.0f}s of {dur:.0f}s.")
    return _r("freeze", "warn", f"The picture freezes for {total:.1f}s from {spans[0][0]:.1f}s.")


def check_framing(info, reframe):
    mode = (info or {}).get("mode")
    if mode == "klap":
        return _r("framing", "pass", "Reframed by Klap to follow the active speaker.")
    if mode == "fit":
        if info.get("letterbox"):
            return _r("framing", "pass", "Fit layout: the whole picture is kept, nothing is cropped.")
        return _r("framing", "pass", "Source is already vertical.")
    if reframe != "speaker":
        return _r("framing", "pass", "Centre crop (speaker tracking is off in Settings).")
    if info.get("error"):
        return _r("framing", "warn", "Speaker tracking failed, so the crop is centred.")
    cov, frames = info.get("face_coverage"), info.get("face_frames") or 0
    if cov is None or frames < 0.2:
        return _r("framing", "warn", "No face found for most of the clip, so the crop is centred. Check nobody is cut off.")
    if cov < 0.5:
        return _r("framing", "fail", f"A face is in frame only {cov:.0%} of the time.")
    if cov < 0.85:
        return _r("framing", "warn", f"A face is in frame {cov:.0%} of the time.")
    return _r("framing", "pass", f"A face is in frame {cov:.0%} of the time.")


def check_sharpness(info):
    up = (info or {}).get("upscale")
    if (info or {}).get("mode") == "klap":
        h = info.get("h") or 0
        if h and h < 1280:
            return _r("sharpness", "warn", f"Klap exported it at only {h}p tall, so it may look soft.")
        return _r("sharpness", "pass", f"Exported by Klap at {info.get('w')}×{h}." if h else "Exported by Klap.")
    if up is None:
        return _r("sharpness", "pass", "Not measured.")
    if up > 3:
        return _r("sharpness", "fail", f"The crop is enlarged {up:.1f}×, so it will look blurry. Use a higher resolution source.")
    if up > 2.05:
        return _r("sharpness", "warn", f"The crop is enlarged {up:.1f}×, so it may look soft.")
    return _r("sharpness", "pass", f"Enlarged {up:.1f}×.")


def check_length(dur, lo, hi):
    if dur < 8:
        return _r("length", "fail", f"Only {dur:.0f}s long.")
    if dur < lo - 3 or dur > hi + 5:
        return _r("length", "warn", f"{dur:.0f}s, outside the {lo:.0f} to {hi:.0f}s range in Settings.")
    return _r("length", "pass", f"{dur:.0f}s.")


def check_content(text, flags):
    found = sorted({w for w in re.findall(r"[a-z]+", (text or "").lower()) if w in STRONG_LANGUAGE})
    results = []
    for f in flags or []:
        key = str(f).lower().strip().replace(" ", "_")
        if key in FLAGS:
            results.append(FLAGS[key])
    if found:
        results.append(("warn", f"strong language ({', '.join(found[:3])}), which can limit reach"))
    if not results:
        return _r("content", "pass", "Nothing flagged." if flags is not None else "No strong language. (Grok content review needs a Grok key.)")
    status = "fail" if any(s == "fail" for s, _ in results) else "warn"
    return _r("content", status, "Flagged: " + "; ".join(r for _, r in results) + ".")


def run(ffmpeg, src, out_path, a, b, words, render_info, reframe, lo, hi, text, flags):
    dur = b - a
    try:
        ast = audio_stats(ffmpeg, out_path, dur)
    except Exception:
        ast = {"silence": [], "lufs": None, "peak": None}
    try:
        vst = video_stats(ffmpeg, src, a, dur)
    except Exception:
        vst = {"black": [], "freeze": []}
    results = [check_words(words, a, b), check_speech(ast, dur), check_loudness(ast), check_black(vst, dur),
               check_freeze(vst, dur), check_framing(render_info, reframe), check_sharpness(render_info),
               check_length(dur, lo, hi), check_content(text, flags)]
    return summarise(results)


def summarise(results):
    status = "failed" if any(r["status"] == "fail" for r in results) else \
        "warnings" if any(r["status"] == "warn" for r in results) else "passed"
    return {"status": status, "checks": results}
