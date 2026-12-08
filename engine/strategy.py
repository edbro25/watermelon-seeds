"""The Strategist: turns a workspace's results into a playbook, and the playbook into decisions.

A playbook is a set of recommendations, each backed by evidence:
  types   - weights for moment types (story, insight, ...), used to rank clips
  length  - preferred clip length range
  times   - best posting time, overall and per platform
  hooks   - examples of hooks that did well and badly, given to Grok as style guidance

Rules that keep it honest:
  - nothing is proposed from fewer than MIN_RATED posts with 24-hour numbers
  - a group only counts with at least MIN_GROUP posts
  - weights are clamped, and one clip per job is kept for exploration, so the system
    keeps testing other styles instead of locking onto early luck
  - the person approves every playbook before it is used
"""
import datetime as dt
import statistics

import metrics

MIN_RATED = 6
MIN_GROUP = 3
LIFT = 1.2
W_MIN, W_MAX = 0.6, 1.6
LENGTHS = {"Under 20s": (10, 22), "20 to 40s": (20, 42), "40 to 60s": (38, 62), "60s and over": (58, 90)}
BUCKET_HOUR = {"Morning (5 to 11)": 8, "Midday (11 to 3)": 12, "Afternoon (3 to 7)": 17,
               "Evening (7 to 12)": 20, "Night (12 to 5)": 23}
WHEN = {"Morning": "in the morning", "Midday": "around midday", "Afternoon": "in the afternoon",
        "Evening": "in the evening", "Night": "late at night"}


def _when(bucket):
    """'Morning (5 to 11)' -> 'morning, 5 to 11'"""
    name, _, hours = bucket.partition(" (")
    return f"{name.lower()}, {hours.rstrip(')')}" if hours else name.lower()


PLAT = {"youtube": "YouTube Shorts", "tiktok": "TikTok", "instagram": "Instagram Reels"}


def _groups(rows, key):
    g = {}
    for r in rows:
        g.setdefault(key(r), []).append(r)
    return g


def _rel(rows):
    """Each post's 24-hour views relative to its platform's median, so platforms compare fairly."""
    meds = {p: statistics.median([r["v24h"] for r in rs]) or 1
            for p, rs in _groups(rows, lambda r: r["platform"]).items()}
    return [{**r, "rel": r["v24h"] / meds[r["platform"]]} for r in rows]


def propose(summary):
    """Build a playbook proposal from metrics.summarise() output. Returns None if evidence is thin."""
    rated = [r for r in summary["posts"] if r["v24h"] is not None]
    if len(rated) < MIN_RATED:
        return None
    rows = _rel(rated)
    recs = []

    # moment types
    weights, strong, weak = {}, [], []
    for t, rs in _groups(rows, lambda r: r["type"]).items():
        if len(rs) < MIN_GROUP or t in ("unknown", None):
            continue
        lift = statistics.median([r["rel"] for r in rs])
        weights[t] = round(min(W_MAX, max(W_MIN, lift)) * 20) / 20
        (strong if lift >= LIFT else weak if lift <= 1 / LIFT else []).append((t, lift, len(rs)))
    if strong or weak:
        strong.sort(key=lambda x: -x[1])
        weak.sort(key=lambda x: x[1])
        parts = [f"{t.title()} {l:.1f}× ({n} posts)" for t, l, n in strong + weak]
        title = ("Favour " + " and ".join(t for t, _, _ in strong[:2]) + " moments") if strong else \
            ("Use fewer " + " and ".join(t for t, _, _ in weak[:2]) + " moments")
        recs.append({"id": "types", "title": title,
                     "detail": "Views at 24 hours compared with each platform's median: " + "; ".join(parts) + ".",
                     "data": {"weights": weights}})

    # clip length
    lg = [(b, statistics.median([r["rel"] for r in rs]), len(rs))
          for b, rs in _groups(rows, lambda r: metrics.length_bucket(r["length"])).items() if len(rs) >= MIN_GROUP]
    if len(lg) >= 2:
        best = max(lg, key=lambda x: x[1])
        if best[1] >= LIFT:
            lo, hi = LENGTHS[best[0]]
            recs.append({"id": "length", "title": f"Aim for clips {best[0].lower()}",
                         "detail": f"{best[0]} clips reach {best[1]:.1f}× the median ({best[2]} posts). "
                                   f"New clips will target {lo} to {hi} seconds.",
                         "data": {"bucket": best[0], "min": lo, "max": hi}})

    # posting times
    def best_bucket(rs):
        g = [(b, statistics.median([r["rel"] for r in x]), len(x))
             for b, x in _groups(rs, lambda r: metrics.hour_bucket(r["posted_at"])).items() if len(x) >= MIN_GROUP]
        if len(g) < 2:
            return None
        b = max(g, key=lambda x: x[1])
        return b if b[1] >= LIFT else None

    overall = best_bucket(rows)
    by_plat = {}
    for p, rs in _groups(rows, lambda r: r["platform"]).items():
        b = best_bucket(rs)
        if b:
            by_plat[p] = b
    if overall or by_plat:
        bits = [f"{PLAT[p]}: {_when(b[0])} ({b[1]:.1f}×, {b[2]} posts)" for p, b in by_plat.items()]
        if overall:
            bits.insert(0, f"Overall: {_when(overall[0])} ({overall[1]:.1f}×, {overall[2]} posts)")
        top = (overall or next(iter(by_plat.values())))[0].split(" (")[0]
        recs.append({"id": "times", "title": "Post " + WHEN.get(top, top.lower()),
                     "detail": "; ".join(bits) + ". The Post dialog will offer these times.",
                     "data": {"overall": overall[0] if overall else None,
                              "by_platform": {p: b[0] for p, b in by_plat.items()}}})

    # hook examples
    with_hooks = [r for r in rows if r.get("hook")]
    if len(with_hooks) >= MIN_RATED:
        srt = sorted(with_hooks, key=lambda r: -r["rel"])
        seen, good, bad = set(), [], []
        for r in srt:
            if r["hook"] not in seen and r["rel"] >= LIFT and len(good) < 5:
                good.append({"hook": r["hook"], "lift": round(r["rel"], 1), "platform": r["platform"]})
                seen.add(r["hook"])
        for r in reversed(srt):
            if r["hook"] not in seen and r["rel"] <= 1 / LIFT and len(bad) < 3:
                bad.append({"hook": r["hook"], "lift": round(r["rel"], 1), "platform": r["platform"]})
                seen.add(r["hook"])
        if good:
            recs.append({"id": "hooks", "title": "Write hooks like your best performers",
                         "detail": "Top hooks: " + "; ".join(f"“{g['hook']}” ({g['lift']}×)" for g in good[:3]) + ".",
                         "data": {"good": good, "weak": bad}})

    if not recs:
        return None
    dates = [r["posted_at"] for r in rated]
    return {"recs": recs, "basis": {"rated": len(rated), "from": min(dates), "to": max(dates)}}


# ---------- applying a playbook ----------

def rec(playbook, rid):
    for r in (playbook or {}).get("recs", []):
        if r["id"] == rid:
            return r["data"]
    return None


def guidance(playbook):
    """Extra instructions for the Grok prompt."""
    if not playbook:
        return ""
    lines = ["", "Audience playbook, learned from this workspace's own results. Follow it for most clips, "
             "but make about 1 in 5 clips a deliberately different style so we keep learning:"]
    t = rec(playbook, "types")
    if t:
        w = sorted(t["weights"].items(), key=lambda x: -x[1])
        good = [f"{k} ({v:.1f}×)" for k, v in w if v > 1.05]
        weak = [f"{k} ({v:.1f}×)" for k, v in w if v < 0.95]
        if good:
            lines.append("- Moment types this audience rewards: " + ", ".join(good) + ".")
        if weak:
            lines.append("- Moment types that underperform here: " + ", ".join(weak) + ".")
    ln = rec(playbook, "length")
    if ln:
        lines.append(f"- Preferred clip length: {ln['min']} to {ln['max']} seconds.")
    hk = rec(playbook, "hooks")
    if hk:
        lines.append("- Hooks that performed well (match their energy and directness, do not copy them): "
                     + "; ".join(f"“{g['hook']}”" for g in hk["good"]) + ".")
        if hk.get("weak"):
            lines.append("- Hooks that fell flat: " + "; ".join(f"“{g['hook']}”" for g in hk["weak"]) + ".")
        lines.append("- Write captions in the style of the strong hooks.")
    return "\n".join(lines) + "\n"


def length_range(playbook, lo, hi):
    ln = rec(playbook, "length")
    return (ln["min"], ln["max"]) if ln else (lo, hi)


def rank(moments, playbook, n):
    """Order candidate moments by score × type weight, keeping one exploration slot."""
    t = rec(playbook, "types")
    if not t or not moments:
        return moments[:n]
    w = t["weights"]

    def adj(m):
        return float(m.get("score") or 0.5) * w.get((m.get("type") or "").lower(), 1.0)

    ordered = sorted(moments, key=adj, reverse=True)
    if n >= 4 and len(ordered) > n:
        keep = ordered[:n - 1]
        rest = [m for m in moments if m not in keep]
        explore = max(rest, key=lambda m: float(m.get("score") or 0))  # best clip by raw quality, any style
        explore["explore"] = True
        keep.append(explore)
    else:
        keep = ordered[:n]
    return sorted(keep, key=lambda m: float(m.get("start", 0)))


def best_time(playbook, platform, now=None):
    """Next good posting time (unix seconds) for a platform, or None."""
    tm = rec(playbook, "times")
    if not tm:
        return None
    bucket = tm["by_platform"].get(platform) or tm.get("overall")
    if not bucket:
        return None
    now = now or dt.datetime.now().timestamp()
    d = dt.datetime.fromtimestamp(now).replace(minute=0, second=0, microsecond=0, hour=BUCKET_HOUR[bucket])
    while d.timestamp() < now + 15 * 60:
        d += dt.timedelta(days=1)
    return d.timestamp()
