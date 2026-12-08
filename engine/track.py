"""Speaker tracking for vertical reframing.

Samples frames from a clip, finds faces with Apple's Vision framework (on-device),
links them into tracks, measures mouth movement per track, and decides who is
speaking in each stretch. The result is a list of shots, each with a fixed
horizontal crop centre, which the renderer turns into hard cuts between speakers.
"""
import json
import statistics
import subprocess
import tempfile
from pathlib import Path

SAMPLE_FPS = 6          # frames analysed per second
WINDOW = 1.0            # seconds of mouth movement compared when picking the speaker
MIN_SHOT = 1.6          # shortest time we hold on one speaker before cutting
MATCH_DIST = 0.12       # max horizontal jump (fraction of width) to call it the same face


def _vision_faces(path):
    """Return faces in one image: [{x, y, w, h, mouth}] in 0..1 coords, origin top-left."""
    import Vision
    from Foundation import NSURL

    req = Vision.VNDetectFaceLandmarksRequest.alloc().init()
    handler = Vision.VNImageRequestHandler.alloc().initWithURL_options_(NSURL.fileURLWithPath_(str(path)), None)
    ok, _err = handler.performRequests_error_([req], None)
    faces = []
    if not ok:
        return faces
    for obs in req.results() or []:
        bb = obs.boundingBox()
        x, y, w, h = bb.origin.x, bb.origin.y, bb.size.width, bb.size.height
        mouth = None
        lm = obs.landmarks()
        lips = lm.innerLips() if lm else None
        if lips is not None and lips.pointCount() > 2:
            pts = lips.normalizedPoints()
            ys = [pts[i].y for i in range(lips.pointCount())]
            mouth = max(ys) - min(ys)  # relative to face box height
        faces.append({"x": x + w / 2, "y": 1 - (y + h / 2), "w": w, "h": h, "mouth": mouth,
                      "conf": float(obs.confidence())})
    return faces


def sample_faces(src, start, dur, ffmpeg="ffmpeg"):
    """Detect faces on frames sampled from [start, start+dur). Returns [(t, faces)]."""
    tmp = Path(tempfile.mkdtemp(prefix="yc_trk_"))
    try:
        subprocess.run([ffmpeg, "-v", "error", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", str(src),
                        "-vf", f"fps={SAMPLE_FPS},scale=640:-2", "-q:v", "4", str(tmp / "f%05d.jpg")],
                       check=True, capture_output=True)
        out = []
        for i, f in enumerate(sorted(tmp.glob("f*.jpg"))):
            faces = [fc for fc in _vision_faces(f) if fc["conf"] > 0.5 and fc["h"] > 0.06]
            out.append((i / SAMPLE_FPS, faces))
        return out
    finally:
        for f in tmp.glob("*"):
            f.unlink()
        tmp.rmdir()


def build_tracks(samples):
    """Link detections across frames by horizontal position. Returns {track_id: [(t, face)]}."""
    tracks, last = {}, {}
    nxt = 0
    for t, faces in samples:
        used = set()
        for fc in sorted(faces, key=lambda f: -f["h"]):
            best, bd = None, MATCH_DIST
            for tid, (lt, lf) in last.items():
                if tid in used or t - lt > 2.0:
                    continue
                d = abs(lf["x"] - fc["x"])
                if d < bd:
                    best, bd = tid, d
            if best is None:
                best, nxt = nxt, nxt + 1
                tracks[best] = []
            used.add(best)
            tracks[best].append((t, fc))
            last[best] = (t, fc)
    # drop flickers: tracks seen in under 15% of frames
    n = max(1, len(samples))
    return {k: v for k, v in tracks.items() if len(v) >= max(3, 0.15 * n)}


def _activity(track, t0, t1):
    """Mouth movement for one track in [t0, t1): spread of mouth openness, plus a size bonus."""
    vals = [f["mouth"] for t, f in track if t0 <= t < t1 and f["mouth"] is not None]
    if len(vals) < 3:
        return -1.0
    size = statistics.mean(f["h"] for t, f in track if t0 <= t < t1)
    return statistics.pstdev(vals) + 0.02 * size


def plan_shots(samples, dur, src_aspect, out_aspect=9 / 16):
    """Decide crop centres over time.

    Returns (shots, info): shots = [{"start", "end", "cx", "track"}], cx is the crop centre
    as a fraction of source width. A single wide crop that already holds every face wins.
    """
    tracks = build_tracks(samples)
    crop_w = out_aspect / src_aspect  # crop width as fraction of source width
    if not tracks:
        return [{"start": 0.0, "end": dur, "cx": 0.5, "track": None}], {"faces": 0, "mode": "centre"}

    centre = {k: statistics.median(f["x"] for _, f in v) for k, v in tracks.items()}
    xs = sorted(centre.values())
    if len(tracks) == 1 or xs[-1] - xs[0] < crop_w * 0.7:
        cx = (xs[0] + xs[-1]) / 2
        return [{"start": 0.0, "end": dur, "cx": cx, "track": None}], {"faces": len(tracks), "mode": "single"}

    # Speaker per window, with hysteresis so we do not cut on every syllable.
    step = 1 / SAMPLE_FPS
    picks, t = [], 0.0
    while t < dur:
        scores = {k: _activity(v, t - WINDOW / 2, t + WINDOW / 2) for k, v in tracks.items()}
        best = max(scores, key=scores.get)
        picks.append((t, best if scores[best] > 0 else None))
        t += step
    shots, cur, since = [], None, 0.0
    for t, k in picks:
        k = k if k is not None else cur
        if cur is None:
            cur, since = k, t
        elif k != cur and t - since >= MIN_SHOT:
            shots.append({"start": since, "end": t, "track": cur})
            cur, since = k, t
    shots.append({"start": since, "end": dur, "track": cur})
    shots[0]["start"] = 0.0
    # merge any too-short tail into the previous shot
    merged = []
    for s in shots:
        if merged and (s["end"] - s["start"] < MIN_SHOT * 0.6 or s["track"] == merged[-1]["track"]):
            merged[-1]["end"] = s["end"]
        else:
            merged.append(s)
    for s in merged:
        pts = [f["x"] for t, f in tracks.get(s["track"], []) if s["start"] <= t < s["end"]]
        s["cx"] = statistics.median(pts) if pts else centre.get(s["track"], 0.5)
    return merged, {"faces": len(tracks), "mode": "speaker", "cuts": len(merged) - 1}


def coverage(samples, shots, src_aspect, out_aspect=9 / 16):
    """Share of sampled frames with a face where at least one face sits inside the crop.

    Returns (coverage or None if no frame had a face, share of frames that had a face)."""
    half = out_aspect / src_aspect / 2
    with_face = inside = 0
    for t, faces in samples:
        if not faces:
            continue
        with_face += 1
        shot = next((s for s in shots if s["start"] <= t < s["end"]), shots[-1])
        if any(abs(f["x"] - shot["cx"]) <= half - f["w"] * 0.25 for f in faces):
            inside += 1
    n = len(samples) or 1
    return (round(inside / with_face, 3) if with_face else None), round(with_face / n, 3)


def crop_x_expr(shots, src_w, crop_w_px):
    """FFmpeg expression for the crop's x offset, switching per shot. Wrap it in single quotes."""
    def x_for(cx):
        return int(min(max(cx * src_w - crop_w_px / 2, 0), src_w - crop_w_px))
    expr = str(x_for(shots[-1]["cx"]))
    for s in reversed(shots[:-1]):
        expr = f"if(lt(t,{s['end']:.3f}),{x_for(s['cx'])},{expr})"
    return expr


if __name__ == "__main__":  # quick check: python track.py image.jpg
    import sys
    print(json.dumps(_vision_faces(sys.argv[1]), indent=1))
