"""Posting to YouTube Shorts, TikTok and Instagram Reels.

Secrets (developer app credentials and account tokens) live in the macOS Keychain,
service "WatermelonSeeds". Base URLs can be overridden with environment variables so the
flows can be tested against a local mock server.
"""
import base64
import hashlib
import http.server
import json
import os
import secrets
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import keyring

SERVICE = "WatermelonSeeds"
IG_VERSION = "v27.0"

GOOGLE_AUTH = os.environ.get("WS_GOOGLE_AUTH", "https://accounts.google.com/o/oauth2/v2/auth")
GOOGLE_TOKEN = os.environ.get("WS_GOOGLE_TOKEN", "https://oauth2.googleapis.com/token")
YT_API = os.environ.get("WS_YT_API", "https://www.googleapis.com")
TT_AUTH = os.environ.get("WS_TT_AUTH", "https://www.tiktok.com/v2/auth/authorize/")
TT_API = os.environ.get("WS_TT_API", "https://open.tiktokapis.com")
IG_API = os.environ.get("WS_IG_API", "https://graph.facebook.com")

TIKTOK_PORT = 8765
TIKTOK_REDIRECT = f"http://localhost:{TIKTOK_PORT}/callback/"
TT_CHUNK = 10 * 1024 * 1024


class PostError(RuntimeError):
    pass


# ---------- keychain ----------

TEST_STORE = os.environ.get("WS_SECRETS_FILE")  # tests only: keep secrets in a file, not the Keychain


def _store():
    try:
        return json.load(open(TEST_STORE))
    except (OSError, ValueError):
        return {}


def secret_get(name):
    if TEST_STORE:
        return _store().get(name)
    v = keyring.get_password(SERVICE, name)
    return json.loads(v) if v else None


def secret_set(name, value):
    if TEST_STORE:
        d = _store()
        if value is None:
            d.pop(name, None)
        else:
            d[name] = value
        json.dump(d, open(TEST_STORE, "w"))
        return
    if value is None:
        try:
            keyring.delete_password(SERVICE, name)
        except keyring.errors.PasswordDeleteError:
            pass
    else:
        keyring.set_password(SERVICE, name, json.dumps(value))


# ---------- http ----------

def call(method, url, *, params=None, form=None, body=None, json_body=None, headers=None, raw=False, timeout=120):
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    h = dict(headers or {})
    data = None
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        h.setdefault("Content-Type", "application/x-www-form-urlencoded")
    elif json_body is not None:
        data = json.dumps(json_body).encode()
        h.setdefault("Content-Type", "application/json; charset=UTF-8")
    elif body is not None:
        data = body
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            content = r.read()
            if raw:
                return r, content
            return json.loads(content) if content.strip() else {}
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="ignore")[:500]
        raise PostError(f"{method} {url.split('?')[0]} failed ({e.code}): {detail}")


def pkce():
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode(), digest.hex()


def wait_for_code(port, path, state, timeout=300):
    """Run a one-shot local web server that catches the OAuth redirect."""
    result = {}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            u = urllib.parse.urlparse(self.path)
            q = dict(urllib.parse.parse_qsl(u.query))
            if not u.path.startswith(path) or q.get("state") != state:
                self.send_response(404)
                self.end_headers()
                return
            result.update(q)
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            msg = "Connected. You can close this tab and return to Watermelon Seeds." if "code" in q else \
                "Connection was cancelled. You can close this tab."
            self.wfile.write(f"<html><body style='font:16px -apple-system;padding:40px'>{msg}</body></html>".encode())

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", port), H)
    srv.timeout = 1
    end = time.time() + timeout
    while not result and time.time() < end:
        srv.handle_request()
    srv.server_close()
    if "code" not in result:
        raise PostError(result.get("error_description") or result.get("error") or "Timed out waiting for the browser sign-in.")
    return result["code"]


def free_port():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def open_browser(url):
    if os.environ.get("WS_NO_BROWSER"):
        print(json.dumps({"event": "auth_url", "url": url}), flush=True)
    else:
        subprocess.run(["open", url], check=False)


# ---------- YouTube ----------

def youtube_connect():
    app = secret_get("app:youtube")
    if not app:
        raise PostError("Add your YouTube OAuth client ID and secret in Settings first.")
    port = free_port()
    redirect = f"http://127.0.0.1:{port}"
    verifier, challenge, _ = pkce()
    state = secrets.token_urlsafe(16)
    open_browser(GOOGLE_AUTH + "?" + urllib.parse.urlencode({
        "client_id": app["client_id"], "redirect_uri": redirect, "response_type": "code",
        "scope": "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly",
        "access_type": "offline", "prompt": "consent", "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256"}))
    code = wait_for_code(port, "/", state)
    tok = call("POST", GOOGLE_TOKEN, form={
        "code": code, "client_id": app["client_id"], "client_secret": app["client_secret"],
        "redirect_uri": redirect, "grant_type": "authorization_code", "code_verifier": verifier})
    token = {"access_token": tok["access_token"], "refresh_token": tok.get("refresh_token"),
             "expires_at": time.time() + tok.get("expires_in", 3600) - 60}
    ch = call("GET", YT_API + "/youtube/v3/channels", params={"part": "snippet", "mine": "true"},
              headers={"Authorization": f"Bearer {token['access_token']}"})
    items = ch.get("items") or []
    if not items:
        raise PostError("That Google account has no YouTube channel.")
    return {"external_id": items[0]["id"], "name": items[0]["snippet"]["title"]}, token


def youtube_token(acct_key):
    t = secret_get(acct_key)
    if not t:
        raise PostError("This YouTube account needs reconnecting.")
    if time.time() >= t.get("expires_at", 0):
        app = secret_get("app:youtube") or {}
        if not t.get("refresh_token"):
            raise PostError("YouTube sign-in expired. Reconnect the account.")
        r = call("POST", GOOGLE_TOKEN, form={"client_id": app.get("client_id"), "client_secret": app.get("client_secret"),
                                             "refresh_token": t["refresh_token"], "grant_type": "refresh_token"})
        t.update(access_token=r["access_token"], expires_at=time.time() + r.get("expires_in", 3600) - 60)
        secret_set(acct_key, t)
    return t["access_token"]


def youtube_post(acct_key, path, opts, progress):
    token = youtube_token(acct_key)
    size = os.path.getsize(path)
    status = {"privacyStatus": opts.get("privacy", "public"), "selfDeclaredMadeForKids": bool(opts.get("made_for_kids"))}
    if opts.get("publish_at"):
        status.update(privacyStatus="private", publishAt=opts["publish_at"])
    meta = {"snippet": {"title": opts["title"][:100], "description": opts.get("description", "")[:5000],
                        "tags": opts.get("tags", [])[:30], "categoryId": opts.get("category", "22")},
            "status": status}
    progress("Starting upload to YouTube")
    resp, _ = call("POST", YT_API + "/upload/youtube/v3/videos",
                   params={"uploadType": "resumable", "part": "snippet,status"}, json_body=meta, raw=True,
                   headers={"Authorization": f"Bearer {token}", "X-Upload-Content-Type": "video/mp4",
                            "X-Upload-Content-Length": str(size)})
    loc = resp.headers.get("Location")
    if not loc:
        raise PostError("YouTube did not return an upload address.")
    progress("Uploading video to YouTube")
    with open(path, "rb") as f:
        video = call("PUT", loc, body=f.read(), timeout=900,
                     headers={"Authorization": f"Bearer {token}", "Content-Type": "video/mp4", "Content-Length": str(size)})
    vid = video.get("id")
    if not vid:
        raise PostError(f"YouTube upload finished without a video ID: {str(video)[:200]}")
    return {"remote_id": vid, "url": f"https://youtube.com/shorts/{vid}",
            "status": "scheduled" if opts.get("publish_at") else "posted",
            "note": "Uploads from an unverified Google API project stay private until Google audits the project."}


# ---------- TikTok ----------

def tiktok_connect():
    app = secret_get("app:tiktok")
    if not app:
        raise PostError("Add your TikTok client key and secret in Settings first.")
    verifier, _, challenge_hex = pkce()
    state = secrets.token_urlsafe(16)
    open_browser(TT_AUTH + "?" + urllib.parse.urlencode({
        "client_key": app["client_key"], "scope": "user.info.basic,user.info.stats,video.list,video.publish,video.upload",
        "response_type": "code", "redirect_uri": TIKTOK_REDIRECT, "state": state,
        "code_challenge": challenge_hex, "code_challenge_method": "S256"}))
    code = wait_for_code(TIKTOK_PORT, "/callback", state)
    tok = call("POST", TT_API + "/v2/oauth/token/", form={
        "client_key": app["client_key"], "client_secret": app["client_secret"], "code": code,
        "grant_type": "authorization_code", "redirect_uri": TIKTOK_REDIRECT, "code_verifier": verifier})
    if "access_token" not in tok:
        raise PostError(f"TikTok sign-in failed: {tok}")
    token = {"access_token": tok["access_token"], "refresh_token": tok.get("refresh_token"),
             "expires_at": time.time() + tok.get("expires_in", 86400) - 60, "open_id": tok.get("open_id")}
    me = call("GET", TT_API + "/v2/user/info/", params={"fields": "open_id,display_name"},
              headers={"Authorization": f"Bearer {token['access_token']}"})
    user = (me.get("data") or {}).get("user") or {}
    return {"external_id": user.get("open_id") or tok.get("open_id"), "name": user.get("display_name") or "TikTok account"}, token


def tiktok_token(acct_key):
    t = secret_get(acct_key)
    if not t:
        raise PostError("This TikTok account needs reconnecting.")
    if time.time() >= t.get("expires_at", 0):
        app = secret_get("app:tiktok") or {}
        r = call("POST", TT_API + "/v2/oauth/token/", form={
            "client_key": app.get("client_key"), "client_secret": app.get("client_secret"),
            "grant_type": "refresh_token", "refresh_token": t.get("refresh_token")})
        if "access_token" not in r:
            raise PostError("TikTok sign-in expired. Reconnect the account.")
        t.update(access_token=r["access_token"], refresh_token=r.get("refresh_token", t.get("refresh_token")),
                 expires_at=time.time() + r.get("expires_in", 86400) - 60)
        secret_set(acct_key, t)
    return t["access_token"]


def tt_call(path, token, body):
    r = call("POST", TT_API + path, json_body=body, headers={"Authorization": f"Bearer {token}"})
    err = r.get("error") or {}
    if err.get("code") not in (None, "ok"):
        raise PostError(f"TikTok: {err.get('code')}: {err.get('message')}")
    return r.get("data") or {}


def tiktok_creator(acct_key):
    return tt_call("/v2/post/publish/creator_info/query/", tiktok_token(acct_key), {})


def tiktok_post(acct_key, path, opts, progress):
    token = tiktok_token(acct_key)
    size = os.path.getsize(path)
    chunk = size if size <= TT_CHUNK * 2 else TT_CHUNK
    count = max(1, size // chunk)
    source = {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": chunk, "total_chunk_count": count}
    if opts.get("mode") == "direct":
        if not opts.get("privacy"):
            raise PostError("Choose who can see the TikTok post.")
        info = {"title": opts.get("caption", "")[:2200], "privacy_level": opts["privacy"],
                "disable_comment": bool(opts.get("disable_comment")), "disable_duet": bool(opts.get("disable_duet")),
                "disable_stitch": bool(opts.get("disable_stitch")), "video_cover_timestamp_ms": 1000,
                "brand_content_toggle": bool(opts.get("branded")), "brand_organic_toggle": bool(opts.get("own_brand"))}
        progress("Starting TikTok post")
        data = tt_call("/v2/post/publish/video/init/", token, {"post_info": info, "source_info": source})
    else:
        progress("Sending to TikTok drafts")
        data = tt_call("/v2/post/publish/inbox/video/init/", token, {"source_info": source})
    pid, url = data.get("publish_id"), data.get("upload_url")
    if not url:
        raise PostError("TikTok did not return an upload address.")
    with open(path, "rb") as f:
        for i in range(count):
            start = i * chunk
            end = size - 1 if i == count - 1 else start + chunk - 1
            f.seek(start)
            part = f.read(end - start + 1)
            progress(f"Uploading to TikTok ({i + 1}/{count})")
            call("PUT", url, body=part, timeout=600, headers={
                "Content-Type": "video/mp4", "Content-Length": str(len(part)),
                "Content-Range": f"bytes {start}-{end}/{size}"})
    status, deadline = "PROCESSING_UPLOAD", time.time() + 300
    post_id = None
    while time.time() < deadline:
        st = tt_call("/v2/post/publish/status/fetch/", token, {"publish_id": pid})
        status = st.get("status", status)
        ids = st.get("publicaly_available_post_id") or st.get("publicly_available_post_id") or []
        post_id = ids[0] if ids else None
        if status in ("PUBLISH_COMPLETE", "SEND_TO_USER_INBOX", "FAILED"):
            if status == "FAILED":
                raise PostError(f"TikTok rejected the video: {st.get('fail_reason', 'unknown reason')}")
            break
        progress("TikTok is processing the video")
        time.sleep(float(os.environ.get("WS_POLL", "5")))
    if status == "SEND_TO_USER_INBOX":
        return {"remote_id": pid, "url": None, "status": "draft",
                "note": "Sent to TikTok. Open the TikTok app's inbox notification to finish and post it."}
    return {"remote_id": str(post_id or pid), "url": None, "status": "posted" if status == "PUBLISH_COMPLETE" else "processing",
            "note": "Unaudited TikTok apps can only post privately until TikTok approves the app."}


# ---------- Instagram ----------

def instagram_connect(token, username=""):
    """Connect an Instagram Professional account through Facebook Login for Business.

    The token is a Facebook user or system-user token with instagram_basic,
    instagram_content_publish and pages_show_list. We find the Instagram accounts linked
    to the Pages it can see.
    """
    r = call("GET", f"{IG_API}/{IG_VERSION}/me/accounts",
             params={"fields": "name,instagram_business_account{id,username}", "limit": "100", "access_token": token})
    found = [p["instagram_business_account"] for p in r.get("data", []) if p.get("instagram_business_account")]
    if not found:
        raise PostError("No Instagram Professional account is linked to a Facebook Page this token can manage.")
    want = username.lstrip("@").lower()
    if want:
        found = [a for a in found if a.get("username", "").lower() == want]
        if not found:
            raise PostError("That token cannot manage @" + want + ".")
    elif len(found) > 1:
        names = ", ".join("@" + a.get("username", "?") for a in found)
        raise PostError(f"This token manages several Instagram accounts ({names}). Enter the username to connect.")
    a = found[0]
    return {"external_id": str(a["id"]), "name": "@" + a.get("username", "instagram")}, \
        {"access_token": token, "issued_at": time.time()}


def instagram_token(acct_key):
    t = secret_get(acct_key)
    if not t:
        raise PostError("This Instagram account needs reconnecting.")
    return t["access_token"]


IG_CHUNK = 4 * 1024 * 1024


def instagram_copy(path):
    """A 720x1280 copy of the clip for Instagram, or None to send the original.

    Instagram checks the whole video inside the request that delivers its last bytes and gives up
    after about 30 seconds. A 60-second 1080p Reel takes it about 32 seconds, a 720p one about 22,
    so Instagram gets 720p (it shows Reels at about that size anyway). The 1080p master is kept."""
    import shutil, subprocess, tempfile
    ff = shutil.which("ffmpeg") or next((p for p in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg") if os.path.exists(p)), None)
    if not ff:
        return None
    fd, out = tempfile.mkstemp(prefix="ws_ig_", suffix=".mp4")
    os.close(fd)
    r = subprocess.run([ff, "-y", "-v", "error", "-i", path, "-vf", "scale=720:1280:force_original_aspect_ratio=decrease,"
                        "pad=720:1280:(ow-iw)/2:(oh-ih)/2,setsar=1", "-c:v", "libx264", "-preset", "medium", "-crf", "22",
                        "-g", "60", "-keyint_min", "60", "-sc_threshold", "0", "-profile:v", "high", "-level", "4.1",
                        "-pix_fmt", "yuv420p", "-r", "30", "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2",
                        "-movflags", "+faststart", out], capture_output=True)
    if r.returncode != 0 or os.path.getsize(out) == 0:
        os.remove(out)
        return None
    return out


def instagram_post(acct_key, ig_user, path, opts, progress):
    token = instagram_token(acct_key)
    progress("Preparing the video for Instagram")
    small = instagram_copy(path)
    try:
        return _instagram_post(token, ig_user, small or path, opts, progress)
    finally:
        if small:
            os.remove(small)


def _instagram_post(token, ig_user, path, opts, progress):
    size = os.path.getsize(path)
    progress("Creating Instagram Reel")
    c = call("POST", f"{IG_API}/{IG_VERSION}/{ig_user}/media", form={
        "media_type": "REELS", "upload_type": "resumable", "caption": opts.get("caption", "")[:2200],
        "share_to_feed": "true" if opts.get("share_to_feed", True) else "false", "access_token": token})
    cid, uri = c.get("id"), c.get("uri")
    if not cid or not uri:
        raise PostError(f"Instagram did not return an upload address: {str(c)[:200]}")
    progress("Uploading video to Instagram")
    # in chunks, so a slow connection never holds one request open for long
    with open(path, "rb") as f:
        off = 0
        while off < size:
            chunk = f.read(IG_CHUNK)
            call("POST", uri, body=chunk, timeout=300,
                 headers={"Authorization": f"OAuth {token}", "offset": str(off), "file_size": str(size)})
            off += len(chunk)
            progress(f"Uploading video to Instagram: {min(100, off * 100 // size)}%")
    deadline = time.time() + 600
    while True:
        st = call("GET", f"{IG_API}/{IG_VERSION}/{cid}", params={"fields": "status_code,status", "access_token": token})
        code = st.get("status_code")
        if code == "FINISHED":
            break
        if code in ("ERROR", "EXPIRED"):
            raise PostError(f"Instagram could not process the video: {st.get('status', code)}")
        if time.time() > deadline:
            raise PostError("Instagram took too long to process the video.")
        progress("Instagram is processing the video")
        time.sleep(float(os.environ.get("WS_POLL", "5")))
    pub = call("POST", f"{IG_API}/{IG_VERSION}/{ig_user}/media_publish", form={"creation_id": cid, "access_token": token})
    mid = pub.get("id")
    link = None
    try:
        link = call("GET", f"{IG_API}/{IG_VERSION}/{mid}", params={"fields": "permalink", "access_token": token}).get("permalink")
    except PostError:
        pass
    return {"remote_id": mid, "url": link, "status": "posted", "note": None}
