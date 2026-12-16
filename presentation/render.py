"""Render the presentation walkthrough from the captured frames and the voiceover lines.

Inputs (all under presentation/.work): frames/ + frames/log.json from capture.mjs, vo/NN.wav from
script.txt, perf_sample.png. Output: presentation/walkthrough.mp4
"""
import json, math, re, subprocess, sys, wave
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont, ImageFilter

HERE = Path(__file__).resolve().parent; WORK = HERE / ".work"; REPO = HERE.parent
FPS, SW, SH = 30, 1920, 1080
BG, INK, MUTE, RIND, FLESH = (10, 14, 12), (228, 236, 231), (124, 140, 132), (155, 230, 81), (255, 61, 110)
CREDIT = "Demo video: Foundation for Economic Education · CC BY"


def font(sz, wt=600, mono=False):
    f = ImageFont.truetype("/System/Library/Fonts/SFNSMono.ttf" if mono else "/System/Library/Fonts/SFNS.ttf", sz)
    vals = []
    for a in f.get_variation_axes():
        n = a["name"].decode() if isinstance(a["name"], bytes) else a["name"]
        vals.append(min(a["maximum"], max(a["minimum"], wt)) if n == "Weight" else min(a["maximum"], max(a["minimum"], sz)) if n == "Optical Size" else a["default"])
    f.set_variation_by_axes(vals)
    return f


ease = lambda x: 0.5 - 0.5 * math.cos(math.pi * max(0, min(1, x)))
mix = lambda c, k: tuple(int(v * k + BG[i] * (1 - k)) for i, v in enumerate(c))

# ---- voiceover + scenes ----
lines = [l.split("|", 1) for l in (HERE / "script.txt").read_text().strip().splitlines()]
dur = {}
for n, _ in lines:
    with wave.open(str(WORK / f"vo/{n}.wav")) as w:
        dur[n] = w.getnframes() / w.getframerate()
LEAD, TAIL = 0.45, 0.55
EXTRA = {"04": 2.5, "05": 1.0, "08": 1.5, "10": 1.4}
scenes, t = [], 0.0
for n, text in lines:
    d = LEAD + dur[n] + TAIL + EXTRA.get(n, 0)
    scenes.append({"n": n, "text": text, "start": t, "dur": d}); t += d
TOTAL = t

# ---- captured frames ----
log = json.loads((WORK / "frames/log.json").read_text())
def seq(*labels):
    return [x for x in log if x["label"] in labels]
_cache = {}
def load(file):
    if file not in _cache:
        if len(_cache) > 6: _cache.clear()
        _cache[file] = Image.open(WORK / "frames" / file).convert("RGB")
    return _cache[file]
def play(frames, t, d, r0, r1=None, speed=None):
    """Show captured frames across the scene, keeping their real relative pacing (or evenly when speed='even')."""
    if speed == "even":
        f = frames[min(len(frames) - 1, int(len(frames) * t / d))]
    else:
        a, b = frames[0]["t"], frames[-1]["t"]; want = a + (b - a) * min(1, t / (d * 0.92))
        f = [x for x in frames if x["t"] <= want + 1e-6][-1]
    im = load(f["file"]); r1 = r1 or r0; k = ease(t / d)
    r = [p + (q - p) * k for p, q in zip(r0, r1)]
    x0, y0 = max(0, r[0]), max(0, r[1])
    return im.resize((SW, SH), Image.BICUBIC, box=(x0, y0, min(im.width, x0 + r[2]), min(im.height, y0 + r[3])))
R = lambda x, y, w: (x, y, w, w * 9 / 16)

# ---- cards ----
grid = Image.new("RGB", (SW, SH), BG); g = ImageDraw.Draw(grid)
for x in range(0, SW, 48): g.line([(x, 0), (x, SH)], fill=(16, 22, 18))
for y in range(0, SH, 48): g.line([(0, y), (SW, y)], fill=(16, 22, 18))
glow = Image.new("L", (SW, SH)); ImageDraw.Draw(glow).ellipse((900, -500, 2400, 600), fill=90)
grid = Image.composite(Image.new("RGB", (SW, SH), (20, 46, 28)), grid, glow.filter(ImageFilter.GaussianBlur(220)))
icon = Image.open(REPO / "brand/watermelon-seeds-icon-1024.png").convert("RGBA")

def card(label, heads, t):
    im = grid.copy(); dr = ImageDraw.Draw(im)
    dr.text((160, 250), label, font=font(26, 500, True), fill=mix(RIND, ease(t / 0.6)))
    y = 320
    for i, (txt, col, size) in enumerate(heads):
        k = ease((t - 0.35 - i * 0.9) / 0.7)
        if k > 0:
            layer = Image.new("RGBA", (SW, SH)); ImageDraw.Draw(layer).text((160, y + (1 - k) * 18), txt, font=font(size, 650), fill=col + (int(255 * k),))
            im.paste(layer, (0, 0), layer)
        y += size * 1.25
    return im

def end_card(t):
    im = grid.copy(); a = ease(t / 0.8)
    ic = icon.resize((240, 240), Image.LANCZOS); m = Image.new("L", (240, 240)); ImageDraw.Draw(m).rounded_rectangle((0, 0, 239, 239), 54, fill=int(255 * a))
    im.paste(ic, (SW // 2 - 120, 220), m); dr = ImageDraw.Draw(im)
    for txt, f, col, y, delay in (("Watermelon Seeds", font(84, 700), INK, 500, 0), ("Plant one video, grow a feed.", font(40, 500), FLESH, 620, 0.9)):
        k = ease((t - delay) / 0.8); w = dr.textlength(txt, font=f); dr.text(((SW - w) / 2, y), txt, font=f, fill=mix(col, k))
    f = font(22, 450); k = ease((t - 1.6) / 0.8)
    for i, ln in enumerate(["Demo video: “Startup Founder, Geoff Graham on Building a Business During a Recession”",
                            "Foundation for Economic Education, licensed Creative Commons Attribution (CC BY). Clips shown were not posted."]):
        w = dr.textlength(ln, font=f); dr.text(((SW - w) / 2, 730 + i * 34), ln, font=f, fill=mix(MUTE, k))
    return im

def badge(im, txt, col=FLESH, xy=(60, 50)):
    dr = ImageDraw.Draw(im); f = font(24, 600, True); w = dr.textlength(txt, font=f)
    box = Image.new("RGBA", im.size); ImageDraw.Draw(box).rounded_rectangle((xy[0], xy[1], xy[0] + w + 36, xy[1] + 48), 12, fill=(6, 9, 8, 225), outline=col + (255,), width=2)
    im.paste(box, (0, 0), box); ImageDraw.Draw(im).text((xy[0] + 18, xy[1] + 10), txt, font=f, fill=col)
    return im

def credit(im):
    dr = ImageDraw.Draw(im); f = font(19, 450); w = dr.textlength(CREDIT, font=f)
    box = Image.new("RGBA", im.size); ImageDraw.Draw(box).rounded_rectangle((SW - w - 76, 22, SW - 40, 60), 10, fill=(6, 9, 8, 200))
    im.paste(box, (0, 0), box); ImageDraw.Draw(im).text((SW - w - 58, 30), CREDIT, font=f, fill=(190, 200, 194))
    return im

# crop rectangles on the 3200x2000 captures (set after looking at the frames)
CROP = json.loads((HERE / "crops.json").read_text())
proc = seq("process"); real = proc[-1]["t"] - proc[0]["t"] if proc else 0

def frame_for(s, t):
    n, d = s["n"], s["dur"]
    if n == "01":
        return card("WATERMELON SEEDS", [("Every long video hides", INK, 96), ("a few moments worth sharing.", INK, 96)], t) if t < 4.6 else \
               card("WATERMELON SEEDS", [("Hours of cutting and posting.", MUTE, 72), ("Now it takes minutes.", FLESH, 96)], t - 4.6)
    if n == "02":
        return card("WHY WE BUILT IT", [("Short clips are how people", INK, 76), ("discover creators.", INK, 76),
                                        ("→  Does the heavy lifting", RIND, 52), ("→  Keeps a person in charge", RIND, 52), ("→  Private, on your own Mac", RIND, 52)], t * 0.8)
    if n == "03": return credit(play(seq("empty", "type-url", "preview", "ready"), t, d, *CROP["input"]))
    if n == "04":
        im = play(proc, t, d, *CROP["process"], speed="even")
        k = min(1, t / (d * 0.92)); secs = int(real * k)
        return credit(badge(im, f"▶▶ SPED UP {max(1, round(real / (d * 0.92)))}×   {secs // 60}:{secs % 60:02d} real time", RIND))
    if n == "05": return credit(play(seq("play"), t, d, *CROP["play"], speed="even"))
    if n == "06": return credit(play(seq("qc"), t, d, *CROP["qc"]))
    if n == "07": return credit(play(seq("list", "approved1", "approved2"), t, d, *CROP["review"]))
    if n == "08":
        im = credit(play(seq("approved-list", "dialog", "dialog-instagram", "dialog-tiktok", "dialog-youtube", "dialog-later", "scheduled-top", "scheduled"), t, d, *CROP["post"]))
        return badge(im, "DEMO ACCOUNTS · NOTHING IS POSTED", MUTE, (60, SH - 118))
    if n == "09":
        sp = Image.open(WORK / "perf_sample.png").convert("RGB") if "perf" not in _cache else _cache["perf"]; _cache["perf"] = sp
        k = ease(t / d); r = [p + (q - p) * k for p, q in zip(CROP["perf"][0], CROP["perf"][1])]
        im = sp.resize((SW, SH), Image.BICUBIC, box=(r[0], r[1], r[0] + r[2], r[1] + r[3]))
        return badge(im, "SAMPLE DATA", FLESH)
    if n == "10": return end_card(t)

# ---- subtitles ----
subs = []
for s in scenes:
    parts = [p.strip() for p in re.split(r"(?<=[.?!])\s+", s["text"]) if p.strip()]
    total = sum(len(p) for p in parts); t0 = s["start"] + LEAD
    for p in parts:
        dd = dur[s["n"]] * len(p) / total; subs.append((t0, t0 + dd, p)); t0 += dd
SF = font(38, 560)
def subtitle(im, t):
    for a, b, txt in subs:
        if a <= t < b:
            dr = ImageDraw.Draw(im); lns, cur = [], ""
            for w in txt.split():
                if dr.textlength((cur + " " + w).strip(), font=SF) > 1300: lns.append(cur); cur = w
                else: cur = (cur + " " + w).strip()
            lns.append(cur); lh = 52; h = lh * len(lns) + 28; y = SH - 70 - h; wmax = max(dr.textlength(l, font=SF) for l in lns)
            box = Image.new("RGBA", (SW, SH)); ImageDraw.Draw(box).rounded_rectangle(((SW - wmax) / 2 - 28, y, (SW + wmax) / 2 + 28, y + h), 16, fill=(6, 9, 8, 215))
            im.paste(box, (0, 0), box); dr = ImageDraw.Draw(im)
            for i, l in enumerate(lns):
                w = dr.textlength(l, font=SF); dr.text(((SW - w) / 2, y + 12 + i * lh), l, font=SF, fill=(245, 248, 246))
    return im

# ---- render ----
only = sys.argv[1:]  # optional: scene numbers to preview as stills
if only:
    for s in scenes:
        if s["n"] in only:
            for k in (0.1, 0.5, 0.95):
                subtitle(frame_for(s, s["dur"] * k), s["start"] + s["dur"] * k).save(WORK / f"preview_{s['n']}_{int(k * 100)}.png")
    sys.exit()
ff = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{SW}x{SH}", "-r", str(FPS), "-i", "-",
                       "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p", str(WORK / "video_only.mp4")], stdin=subprocess.PIPE)
XF = 0.35
for f in range(int(TOTAL * FPS)):
    t = f / FPS; i = max(j for j, s in enumerate(scenes) if s["start"] <= t); s = scenes[i]
    im = frame_for(s, t - s["start"]); end = s["start"] + s["dur"]
    if i + 1 < len(scenes) and t > end - XF:
        im = Image.blend(im, frame_for(scenes[i + 1], 0), (t - (end - XF)) / XF)
    if f < 12: im = Image.blend(Image.new("RGB", im.size, BG), im, f / 12)
    if t > TOTAL - 0.6: im = Image.blend(im, Image.new("RGB", im.size, BG), (t - (TOTAL - 0.6)) / 0.6)
    ff.stdin.write(subtitle(im, t).tobytes())
ff.stdin.close(); ff.wait()
ins, flt = [], []
for k, s in enumerate(scenes):
    ins += ["-i", str(WORK / f"vo/{s['n']}.wav")]; ms = int((s["start"] + LEAD) * 1000); flt.append(f"[{k}]adelay={ms}|{ms}[a{k}]")
flt.append("".join(f"[a{k}]" for k in range(len(scenes))) + f"amix=inputs={len(scenes)}:normalize=0,apad,atrim=0:{TOTAL:.2f},loudnorm=I=-16:TP=-1.5[out]")
subprocess.run(["ffmpeg", "-v", "error", "-y", *ins, "-filter_complex", ";".join(flt), "-map", "[out]", "-ar", "48000", str(WORK / "vo_full.wav")], check=True)
subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(WORK / "video_only.mp4"), "-i", str(WORK / "vo_full.wav"), "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
                "-shortest", "-movflags", "+faststart", str(HERE / "walkthrough.mp4")], check=True)
print(f"done {TOTAL:.1f}s")
