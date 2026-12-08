"""A/B tests for hook styles and caption styles.

Tests run between clips, not by posting one clip twice: each new clip in a workspace is given
one of the styles under test, keeping the groups the same size. Reposting a clip with a new hook
would look like duplicate content to the platforms and split its audience.

Judging a test:
  - the unit is a clip. Each post's 24-hour views are divided by its platform's median (so a
    big TikTok audience doesn't favour whatever TikTok got), and a clip's score is the average of
    the logs of those ratios across the platforms it went to
  - checks happen only at fixed checkpoints (8, 16, 24, 32, 40 rated clips per style), each using
    the first N clips per style, so checking often can't manufacture a winner
  - at a checkpoint, the leading style wins if a permutation test puts p below 0.016 against every
    other style (0.016 at each of five looks keeps the overall false-alarm rate near 5%; divided
    further when testing three styles) and it leads by at least 10%
  - after 40 clips per style with no winner, the test ends as "no reliable difference"
"""
import math
import random
import statistics

from captions import CAPTION_STYLES, CAPTIONS_OFF

HOOK_STYLES = {
    "question": {"label": "Question", "about": "Asks the viewer a direct question the clip answers.",
                 "prompt": "a direct question the clip answers"},
    "bold_claim": {"label": "Bold claim", "about": "States the clip's most surprising claim flatly.",
                   "prompt": "the clip's most surprising claim, stated flatly"},
    "curiosity": {"label": "Curiosity gap", "about": "Teases the payoff without giving it away.",
                  "prompt": "a tease of the payoff that doesn't give it away"},
    "number": {"label": "Number", "about": "Leads with a specific number, amount or list.",
               "prompt": "a lead with a specific number, amount or list from the clip (only if the clip has one; "
                         "otherwise a concrete detail)"},
    "you": {"label": "Talk to 'you'", "about": "Speaks straight to the viewer.",
            "prompt": "speaking straight to the viewer, using 'you'"},
    "story": {"label": "Story opener", "about": "Opens like a story, at a moment in time.",
              "prompt": "a story opener that drops the viewer into a moment in time"},
}

KINDS = {"hook": "Hook style", "caption": "Caption style"}
CHECKPOINTS = (8, 16, 24, 32, 40)
ALPHA_LOOK = 0.016
MIN_LIFT = 1.1
ITERS = 4000


def styles(kind):
    return HOOK_STYLES if kind == "hook" else CAPTION_STYLES


def label(kind, sid):
    if kind == "caption" and sid == CAPTIONS_OFF:
        return "Off"
    return styles(kind).get(sid, {}).get("label", sid)


def catalog():
    cat = {k: [{"id": i, "label": v["label"], "about": v["about"]} for i, v in styles(k).items()] for k in KINDS}
    # "Off" is a workspace choice, not a style to A/B test, so it is not in CAPTION_STYLES
    cat["caption"].append({"id": CAPTIONS_OFF, "label": "Off",
                           "about": "No captions from us: for videos that already have their own subtitles."})
    return cat


def validate(kind, variants):
    if kind not in KINDS:
        raise RuntimeError("Unknown test type.")
    variants = list(dict.fromkeys(variants or []))
    if not 2 <= len(variants) <= 3:
        raise RuntimeError("Pick two or three styles to compare.")
    bad = [v for v in variants if v not in styles(kind)]
    if bad:
        raise RuntimeError(f"Unknown style: {', '.join(bad)}")
    return variants


def assign(counts, variants, k, rng=None):
    """Styles for the next k clips, keeping the groups balanced (ties broken at random)."""
    rng = rng or random.Random()
    counts = {v: counts.get(v, 0) for v in variants}
    out = []
    for _ in range(k):
        low = min(counts.values())
        pick = rng.choice([v for v in variants if counts[v] == low])
        counts[pick] += 1
        out.append(pick)
    return out


def hook_prompt(variants):
    """Extra Grok instructions asking for one hook per style."""
    if not variants:
        return ""
    spec = "\n".join(f'  - "{v}": {HOOK_STYLES[v]["prompt"]}' for v in variants if v in HOOK_STYLES)
    keys = ", ".join(f'"{v}": "..."' for v in variants)
    return ("\nOn-screen hooks: for every clip also return \"hooks\": {" + keys + "}, one hook per style below. "
            "Each is under 8 words, true to what the speaker actually says, and never puts words in their mouth:\n"
            + spec + "\n")


# ---------- analysis ----------

def clip_scores(posts, kind, exp_id):
    """{style: [(clip created order key, clip score)]} for clips in this test that have 24-hour numbers."""
    rated = [p for p in posts if p.get("v24h") is not None]
    meds = {}
    for p in rated:
        meds.setdefault(p["platform"], []).append(p["v24h"])
    meds = {k: max(1, statistics.median(v)) for k, v in meds.items()}
    clips = {}
    for p in rated:
        if p.get(f"{kind}_exp") != exp_id or not p.get(f"{kind}_style"):
            continue
        c = clips.setdefault(p["clip_id"], {"style": p[f"{kind}_style"], "order": p.get("clip_created") or 0, "logs": []})
        c["logs"].append(math.log(max(1, p["v24h"]) / meds[p["platform"]]))
    arms = {}
    for cid, c in clips.items():
        arms.setdefault(c["style"], []).append((c["order"], cid, sum(c["logs"]) / len(c["logs"])))
    return {k: [x[2] for x in sorted(v)] for k, v in arms.items()}


def perm_p(a, b, seed, iters=ITERS):
    """Two-sided permutation test on the difference in means."""
    obs = abs(statistics.fmean(a) - statistics.fmean(b))
    pool, na = a + b, len(a)
    rng = random.Random(seed)
    hits = 0
    for _ in range(iters):
        rng.shuffle(pool)
        if abs(statistics.fmean(pool[:na]) - statistics.fmean(pool[na:])) >= obs - 1e-12:
            hits += 1
    return (hits + 1) / (iters + 1)


def analyse(exp, posts, made):
    """exp: dict with id, kind, variants (list). made: {style: clips made}. Returns the test's state."""
    kind, variants = exp["kind"], exp["variants"]
    arms = clip_scores(posts, kind, exp["id"])
    rows = []
    for v in variants:
        xs = arms.get(v, [])
        rows.append({"style": v, "label": label(kind, v), "made": made.get(v, 0), "rated": len(xs),
                     "lift": round(math.exp(statistics.fmean(xs)), 2) if xs else None})
    n_min = min(r["rated"] for r in rows)
    look = max([c for c in CHECKPOINTS if n_min >= c], default=None)
    nxt = next((c for c in CHECKPOINTS if c > n_min), None)
    res = {"arms": rows, "checkpoint": look, "next_checkpoint": nxt, "verdict": None}

    if all(r["rated"] for r in rows):
        lead = max(rows, key=lambda r: r["lift"])
        others = [r for r in rows if r is not lead]
        res["leader"] = lead["style"]
        res["lead_by"] = round(min(lead["lift"] / r["lift"] for r in others), 2)

    if look:
        first = {v: arms[v][:look] for v in variants}
        means = {v: statistics.fmean(xs) for v, xs in first.items()}
        lead = max(variants, key=lambda v: means[v])
        alpha = ALPHA_LOOK / (len(variants) - 1)
        comps = []
        for v in variants:
            if v == lead:
                continue
            p = perm_p(first[lead], first[v], seed=f"{exp['id']}:{look}:{v}")
            comps.append({"style": v, "label": label(kind, v), "ratio": round(math.exp(means[lead] - means[v]), 2),
                          "p": round(p, 4)})
        if all(c["p"] < alpha and c["ratio"] >= MIN_LIFT for c in comps):
            res["verdict"] = {"winner": lead, "label": label(kind, lead), "checkpoint": look, "vs": comps}
        elif look == CHECKPOINTS[-1]:
            res["verdict"] = {"winner": None, "checkpoint": look, "vs": comps, "leader": lead}
    res["text"] = describe(kind, res)
    return res


def describe(kind, r):
    v = r["verdict"]
    if v and v["winner"]:
        fp = lambda x: "p < 0.001" if x < 0.001 else f"p = {x:.3f}"
        vs = "; ".join(f"{c['ratio']:.1f}× the views of {c['label']} ({fp(c['p'])})" for c in v["vs"])
        return (f"{v['label']} wins: {vs}, from the first {v['checkpoint']} clips per style with 24-hour numbers. "
                "A gap this size would rarely happen by chance.")
    if v:
        return (f"No reliable difference after {v['checkpoint']} clips per style. "
                "These styles perform about the same for this audience, so use whichever you prefer.")
    n_min = min(a["rated"] for a in r["arms"])
    if not r["checkpoint"]:
        need = CHECKPOINTS[0] - n_min
        lead = ""
        if r.get("leader"):
            lead = f" {label(kind, r['leader'])} leads so far ({r['lead_by']:.1f}×), but it's too early to read anything into that."
        return f"Collecting results: {need} more clip{'s' if need != 1 else ''} with 24-hour numbers needed in the smallest group before the first check.{lead}"
    return (f"No winner at the {r['checkpoint']}-clip check: the gap could still be chance. "
            f"{label(kind, r['leader'])} leads so far ({r['lead_by']:.1f}×). Next check at {r['next_checkpoint']} clips per style.")
