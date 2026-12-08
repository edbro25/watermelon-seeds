"""Performance tracking: fetch stats for posted clips, and work out what performs.

Snapshots are stored over time; views at 1 hour, 24 hours and 7 days after posting are
interpolated from them (views are 0 at the moment of posting), so clips of different ages
compare fairly. Comparisons use views at 24 hours.
"""
import datetime as dt
import statistics

import publish
from publish import call, PostError, YT_API, TT_API, IG_API, IG_VERSION

H, D = 3600, 86400


# ---------- fetchers: each returns {remote_id: {views, likes, comments, shares, saves, reach}} ----------

def youtube_stats(acct_key, ids):
    tok = publish.youtube_token(acct_key)
    out = {}
    for i in range(0, len(ids), 50):
        r = call("GET", YT_API + "/youtube/v3/videos", params={"part": "statistics", "id": ",".join(ids[i:i + 50])},
                 headers={"Authorization": f"Bearer {tok}"})
        for it in r.get("items", []):
            st = it.get("statistics", {})
            out[it["id"]] = {"views": _int(st.get("viewCount")), "likes": _int(st.get("likeCount")),
                             "comments": _int(st.get("commentCount"))}
    return out


def youtube_followers(acct_key, channel_id):
    tok = publish.youtube_token(acct_key)
    r = call("GET", YT_API + "/youtube/v3/channels", params={"part": "statistics", "id": channel_id},
             headers={"Authorization": f"Bearer {tok}"})
    items = r.get("items") or []
    st = items[0].get("statistics", {}) if items else {}
    return None if st.get("hiddenSubscriberCount") else _int(st.get("subscriberCount"))


def tiktok_stats(acct_key, ids):
    tok = publish.tiktok_token(acct_key)
    out = {}
    for i in range(0, len(ids), 20):
        r = call("POST", TT_API + "/v2/video/query/",
                 params={"fields": "id,view_count,like_count,comment_count,share_count"},
                 json_body={"filters": {"video_ids": ids[i:i + 20]}}, headers={"Authorization": f"Bearer {tok}"})
        err = r.get("error") or {}
        if err.get("code") not in (None, "ok"):
            raise PostError(f"TikTok: {err.get('code')}: {err.get('message')}")
        for v in (r.get("data") or {}).get("videos", []):
            out[str(v["id"])] = {"views": _int(v.get("view_count")), "likes": _int(v.get("like_count")),
                                 "comments": _int(v.get("comment_count")), "shares": _int(v.get("share_count"))}
    return out


def tiktok_followers(acct_key):
    tok = publish.tiktok_token(acct_key)
    r = call("GET", TT_API + "/v2/user/info/", params={"fields": "follower_count"},
             headers={"Authorization": f"Bearer {tok}"})
    return _int(((r.get("data") or {}).get("user") or {}).get("follower_count"))


def instagram_stats(acct_key, ids):
    tok = publish.instagram_token(acct_key)
    out, first_err = {}, None
    for mid in ids:
        m = {}
        try:
            r = call("GET", f"{IG_API}/{IG_VERSION}/{mid}/insights",
                     params={"metric": "views,reach,likes,comments,shares,saved", "access_token": tok})
            for row in r.get("data", []):
                val = (row.get("total_value") or {}).get("value")
                if val is None and row.get("values"):
                    val = row["values"][0].get("value")
                key = {"saved": "saves"}.get(row["name"], row["name"])
                m[key] = _int(val)
        except PostError:
            # insights need instagram_manage_insights; fall back to public counts
            try:
                r = call("GET", f"{IG_API}/{IG_VERSION}/{mid}", params={"fields": "like_count,comments_count", "access_token": tok})
                m = {"likes": _int(r.get("like_count")), "comments": _int(r.get("comments_count"))}
            except PostError as e:  # e.g. the Reel was deleted: skip it, keep the others
                first_err = first_err or e
                continue
        out[mid] = m
    if ids and not out and first_err:
        raise first_err
    return out


def instagram_followers(acct_key, ig_user):
    tok = publish.instagram_token(acct_key)
    r = call("GET", f"{IG_API}/{IG_VERSION}/{ig_user}", params={"fields": "followers_count", "access_token": tok})
    return _int(r.get("followers_count"))


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def fetch_stats(platform, acct_key, ids):
    return {"youtube": youtube_stats, "tiktok": tiktok_stats, "instagram": instagram_stats}[platform](acct_key, ids)


def fetch_followers(platform, acct_key, external_id):
    if platform == "youtube":
        return youtube_followers(acct_key, external_id)
    if platform == "tiktok":
        return tiktok_followers(acct_key)
    return instagram_followers(acct_key, external_id)


# ---------- schedule ----------

def interval_for(age):
    """How often to refresh a post's stats, by its age in seconds."""
    if age < D:
        return H
    if age < 7 * D:
        return 6 * H
    if age < 30 * D:
        return D
    return 7 * D


# ---------- analysis ----------

def views_at(posted_at, snaps, offset):
    """Views `offset` seconds after posting, interpolated; None if no snapshot is that old yet."""
    target = posted_at + offset
    pts = [(posted_at, 0)] + [(s["ts"], s["views"]) for s in snaps if s["views"] is not None]
    pts.sort()
    if pts[-1][0] < target:
        return None
    for (t0, v0), (t1, v1) in zip(pts, pts[1:]):
        if t0 <= target <= t1:
            return round(v0 + (v1 - v0) * (target - t0) / max(1, t1 - t0))
    return pts[-1][1]


def length_bucket(sec):
    if sec < 20:
        return "Under 20s"
    if sec < 40:
        return "20 to 40s"
    if sec < 60:
        return "40 to 60s"
    return "60s and over"


def hour_bucket(ts):
    h = dt.datetime.fromtimestamp(ts).hour
    if 5 <= h < 11:
        return "Morning (5 to 11)"
    if 11 <= h < 15:
        return "Midday (11 to 3)"
    if 15 <= h < 19:
        return "Afternoon (3 to 7)"
    if 19 <= h < 24:
        return "Evening (7 to 12)"
    return "Night (12 to 5)"


PLATFORM = {"youtube": "YouTube Shorts", "tiktok": "TikTok", "instagram": "Instagram Reels"}


def summarise(posts, snaps_by_post, followers):
    """posts: dicts with id, platform, posted_at, clip fields. Returns the Performance view's data."""
    rows = []
    for p in posts:
        snaps = snaps_by_post.get(p["id"], [])
        last = snaps[-1] if snaps else {}
        views = last.get("views")
        eng = sum(last.get(k) or 0 for k in ("likes", "comments", "shares", "saves"))
        rows.append({
            "post_id": p["id"], "clip_id": p["clip_id"], "title": p.get("title") or p["clip_id"],
            "platform": p["platform"], "account": p.get("account_name"), "url": p.get("url"),
            "posted_at": p["posted_at"], "niche": p.get("niche") or "OTHER", "type": p.get("type") or "unknown",
            "hook": p.get("hook"), "strategy_id": p.get("strategy_id"),
            "hook_style": p.get("hook_style"), "caption_style": p.get("caption_style"),
            "hook_exp": p.get("hook_exp"), "caption_exp": p.get("caption_exp"), "clip_created": p.get("clip_created"),
            "length": round(p.get("length") or 0, 1),
            "v1h": views_at(p["posted_at"], snaps, H), "v24h": views_at(p["posted_at"], snaps, D),
            "v7d": views_at(p["posted_at"], snaps, 7 * D),
            "views": views, "likes": last.get("likes"), "comments": last.get("comments"),
            "shares": last.get("shares"), "saves": last.get("saves"),
            "engagement": round(eng / views, 4) if views else None, "updated": last.get("ts"),
        })
    rows.sort(key=lambda r: -(r["views"] or 0))
    rated = [r for r in rows if r["v24h"] is not None]
    med = statistics.median([r["v24h"] for r in rated]) if rated else None
    pmed = {}
    for r in rated:
        pmed.setdefault(r["platform"], []).append(r["v24h"])
    pmed = {k: statistics.median(v) or 1 for k, v in pmed.items()}
    rel = {r["post_id"]: r["v24h"] / pmed[r["platform"]] for r in rated}

    dims = {"platform": lambda r: PLATFORM.get(r["platform"], r["platform"]), "niche": lambda r: r["niche"].title(),
            "type": lambda r: r["type"].title(), "length": lambda r: length_bucket(r["length"]),
            "hour": lambda r: hour_bucket(r["posted_at"])}
    names = {"platform": "Platform", "niche": "Niche", "type": "Moment type", "length": "Clip length", "hour": "Time posted"}
    breakdowns, insights = [], []
    for key, fn in dims.items():
        groups = {}
        for r in rated:
            groups.setdefault(fn(r), []).append(r)
        items = sorted(({"label": k, "n": len(v), "median_v24h": statistics.median([x["v24h"] for x in v]),
                         "engagement": _mean([x["engagement"] for x in v])} for k, v in groups.items()),
                       key=lambda g: -g["median_v24h"])
        breakdowns.append({"key": key, "name": names[key], "groups": items})
        # Lift: platforms compare on raw views; every other dimension compares each post with its own
        # platform's median, so a big TikTok audience doesn't make "whatever TikTok did" look best.
        if key == "platform":
            lifts = {g["label"]: g["median_v24h"] / med for g in items} if med else {}
        else:
            lifts = {k: statistics.median([rel[x["post_id"]] for x in v]) for k, v in groups.items()}
        solid = sorted((g for g in items if g["n"] >= 3), key=lambda g: -lifts.get(g["label"], 0))
        if med and len(solid) >= 2 and lifts[solid[0]["label"]] > 1.2:
            g, lift = solid[0], lifts[solid[0]["label"]]
            than = "the median views" if key == "platform" else "their platform's usual views"
            insights.append({"dimension": names[key], "label": g["label"], "n": g["n"], "lift": round(lift, 2),
                             "text": f"{names[key]}: {g['label']} clips reach {lift:.1f}× {than} at 24 hours ({g['n']} posts)."})
    insights.sort(key=lambda i: -i["lift"])

    week = 7 * D
    now = max([f["ts"] for f in followers] or [0])
    accts = {}
    for f in followers:
        accts.setdefault(f["account_id"], []).append(f)
    follow = []
    for aid, series in accts.items():
        series.sort(key=lambda f: f["ts"])
        cur = series[-1]
        base = next((f for f in series if f["ts"] >= now - week), series[0])
        follow.append({"account_id": aid, "name": cur.get("name"), "platform": cur.get("platform"),
                       "followers": cur["followers"], "change_7d": (cur["followers"] or 0) - (base["followers"] or 0),
                       "since": base["ts"], "series": [[f["ts"], f["followers"]] for f in series[-60:]]})

    total_views = sum(r["views"] or 0 for r in rows)
    total_eng = sum(sum(r.get(k) or 0 for k in ("likes", "comments", "shares", "saves")) for r in rows)
    return {
        "totals": {"posts": len(rows), "tracked": sum(1 for r in rows if r["views"] is not None),
                   "views": total_views, "median_v24h": med, "rated": len(rated),
                   "engagement": round(total_eng / total_views, 4) if total_views else None,
                   "updated": max([r["updated"] or 0 for r in rows] or [0]) or None},
        "insights": insights[:4], "breakdowns": breakdowns, "followers": follow, "posts": rows,
    }


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return round(sum(xs) / len(xs), 4) if xs else None
