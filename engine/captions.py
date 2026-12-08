"""Caption styles and the on-screen hook, drawn with Pillow and laid over the clip by FFmpeg.

This FFmpeg build has no libass or drawtext, so text is drawn into transparent PNGs. Every
caption frame is the same full-width band, so FFmpeg plays them as one image sequence
(concat demuxer) instead of opening one overlay input per caption.
"""
import os
import re

W, H = 1080, 1920
BAND = 520  # height of the caption band; every caption PNG is W x BAND

FONT_BLACK = ["/System/Library/Fonts/Supplemental/Arial Black.ttf",
              "/System/Library/Fonts/Supplemental/Arial Bold.ttf", "/System/Library/Fonts/Helvetica.ttc"]
FONT_BOLD = ["/System/Library/Fonts/Supplemental/Arial Bold.ttf", "/System/Library/Fonts/Helvetica.ttc"]

CAPTION_STYLES = {
    "bold": {"label": "Bold", "about": "Big capitals, about three words at a time, alternating caption and highlight colours.",
             "words": 3, "secs": 1.3, "upper": True, "font": FONT_BLACK, "size": 86, "min": 44, "stroke": 8,
             "lines": 1, "y": 0.62},
    "karaoke": {"label": "Karaoke", "about": "A short line in capitals; the word being spoken lights up in the highlight colour.",
                "words": 4, "secs": 1.8, "upper": True, "font": FONT_BLACK, "size": 76, "min": 40, "stroke": 8,
                "lines": 2, "y": 0.62},
    "pop": {"label": "Pop", "about": "One or two words at a time, extra large; strong words in the highlight colour.",
            "words": 2, "secs": 0.7, "upper": True, "font": FONT_BLACK, "size": 124, "min": 60, "stroke": 10,
            "lines": 1, "y": 0.60},
    "clean": {"label": "Clean", "about": "Normal sentence case on a dark box, lower on screen, up to two lines.",
              "words": 7, "secs": 2.6, "upper": False, "font": FONT_BOLD, "size": 58, "min": 40, "stroke": 0,
              "lines": 2, "y": 0.70, "box": (0, 0, 0, 170)},
}
DEFAULT_STYLE = "bold"
CAPTIONS_OFF = "off"  # workspace setting: render no captions

STRONG = set("""never always secret truth mistake money everyone nobody why how stop best worst biggest hard fail
failure success win lose love hate believe change life discipline fear lie wrong right million billion important
problem simple free only must every""".split())


def _font(paths, size):
    from PIL import ImageFont
    p = next((f for f in paths if os.path.exists(f)), None)
    return ImageFont.truetype(p, size) if p else ImageFont.load_default()


def chunks(words, a, b, max_words=3, max_dur=1.3):
    """Group word timings into caption chunks, times relative to the clip start."""
    ws = [w for w in words if w["s"] >= a - 0.05 and w["e"] <= b + 0.3]
    groups, cur = [], []
    for w in ws:
        if cur and (len(cur) >= max_words or w["e"] - cur[0]["s"] > max_dur or re.search(r"[.!?,]$", cur[-1]["w"])):
            groups.append(cur)
            cur = []
        cur.append(w)
    if cur:
        groups.append(cur)
    res = []
    for i, c in enumerate(groups):
        s0 = c[0]["s"] - a
        e0 = (groups[i + 1][0]["s"] - a) if i + 1 < len(groups) else c[-1]["e"] - a + 0.2
        res.append({"words": [{"w": w["w"], "s": w["s"] - a, "e": w["e"] - a} for w in c],
                    "text": " ".join(w["w"] for w in c), "s": max(0, s0), "e": max(s0 + 0.2, e0)})
    return res


def _layout(draw, tokens, font_paths, size, min_size, max_lines, stroke, width):
    """Fit coloured tokens into at most max_lines lines across `width`, shrinking the font if needed."""
    while True:
        font = _font(font_paths, size)
        space = draw.textlength(" ", font=font)
        lines, cur, cur_w = [], [], 0
        for t, col in tokens:
            tw = draw.textlength(t, font=font) + 2 * stroke
            if cur and cur_w + space + tw > width:
                lines.append(cur)
                cur, cur_w = [], 0
            cur.append((t, col, tw))
            cur_w += (space if len(cur) > 1 else 0) + tw
        if cur:
            lines.append(cur)
        widest = max((sum(x[2] for x in ln) + space * (len(ln) - 1) for ln in lines), default=0)
        if (len(lines) <= max_lines and widest <= width) or size <= min_size:
            return font, space, lines
        size -= 4


def draw_text(tokens, path, style, canvas_h=BAND, box=None, pad=28, radius=26, width=W):
    """tokens: [(text, colour)]. Draws centred lines into a transparent W x canvas_h PNG."""
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (width, canvas_h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    stroke = style["stroke"]
    font, space, lines = _layout(d, tokens, style["font"], style["size"], style["min"], style["lines"], stroke, width - 140)
    asc, desc = font.getmetrics()
    lh = asc + desc + 8
    total = lh * len(lines)
    top = max(pad, (canvas_h - total) // 2)
    box = box or style.get("box")
    if box and lines:
        widest = max(sum(x[2] for x in ln) + space * (len(ln) - 1) for ln in lines)
        x0 = (width - widest) / 2 - pad
        d.rounded_rectangle([x0, top - pad * 0.6, width - x0, top + total + pad * 0.4], radius=radius, fill=box)
    for i, ln in enumerate(lines):
        lw = sum(x[2] for x in ln) + space * (len(ln) - 1)
        x = (width - lw) / 2
        for t, col, tw in ln:
            d.text((x + stroke, top + i * lh), t, font=font, fill=col, stroke_width=stroke, stroke_fill="#000000")
            x += tw + space
    img.save(path)


def caption_frames(words, a, b, style_id, colours, tmp):
    """Draw every caption frame for a clip. Returns [(start, end, png)] relative to the clip start."""
    st = CAPTION_STYLES.get(style_id) or CAPTION_STYLES[DEFAULT_STYLE]
    cap, hi = colours.get("caption_color") or "#ffffff", colours.get("highlight_color") or "#ffd400"
    up = (lambda s: s.upper()) if st["upper"] else (lambda s: s)
    frames, n = [], 0

    def png():
        nonlocal n
        n += 1
        return os.path.join(tmp, f"cap{n:04d}.png")

    for i, c in enumerate(chunks(words, a, b, st["words"], st["secs"])):
        if style_id == "karaoke":
            ws = c["words"]
            for j, w in enumerate(ws):
                p = png()
                draw_text([(up(x["w"]), hi if k == j else cap) for k, x in enumerate(ws)], p, st)
                s0 = c["s"] if j == 0 else w["s"]
                e0 = ws[j + 1]["s"] if j + 1 < len(ws) else c["e"]
                frames.append((s0, max(s0 + 0.05, e0), p))
        else:
            if style_id == "pop":
                toks = [(up(w["w"]), hi if re.sub(r"[^a-z]", "", w["w"].lower()) in STRONG else cap) for w in c["words"]]
            elif style_id == "clean":
                toks = [(w["w"], "#ffffff") for w in c["words"]]
            else:
                toks = [(up(w["w"]), hi if i % 2 else cap) for w in c["words"]]
            p = png()
            draw_text(toks, p, st)
            frames.append((c["s"], c["e"], p))
    return frames, int(H * st["y"])


def concat_list(frames, dur, tmp):
    """Write an FFmpeg concat list that shows each frame for its time and a blank band in between."""
    from PIL import Image

    blank = os.path.join(tmp, "blank.png")
    Image.new("RGBA", (W, BAND), (0, 0, 0, 0)).save(blank)
    lines, t = ["ffconcat version 1.0"], 0.0

    def add(path, secs):
        lines.append(f"file '{os.path.basename(path)}'")
        lines.append(f"duration {max(secs, 0.001):.3f}")

    for s, e, p in sorted(frames):
        s, e = max(s, t), min(e, dur + 1)
        if e <= s:
            continue
        if s > t + 0.001:
            add(blank, s - t)
        add(p, e - s)
        t = e
    add(blank, max(0.5, dur + 1 - t))
    lines.append(f"file '{os.path.basename(blank)}'")  # the concat demuxer ignores the last entry's duration
    path = os.path.join(tmp, "captions.ffconcat")
    with open(path, "w") as f:
        f.write("\n".join(lines) + "\n")
    return path


HOOK_STYLE = {"font": FONT_BLACK, "size": 74, "min": 44, "stroke": 0, "lines": 3}


def hook_png(text, path, accent):
    """The on-screen hook: up to three lines of capitals on a box in the workspace accent colour."""
    text = re.sub(r"\s+", " ", (text or "").upper()).strip()
    if not text:
        return False
    rgb = tuple(int(accent.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4)) if re.fullmatch(r"#[0-9a-fA-F]{6}", accent or "") else (200, 55, 30)
    draw_text([(t, "#ffffff") for t in text.split(" ")], path, HOOK_STYLE, canvas_h=420, box=rgb + (255,), pad=34, radius=30)
    return True


def hook_window(dur):
    return 0.0, min(2.8, max(1.5, dur * 0.35))
