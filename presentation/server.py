"""Serve the real app UI against the isolated demo home, for presentations.

Only reading, the clip process, approving and creating demo posts are allowed. Anything that
reaches a platform (run-due, connect, tiktok-creator, collect-metrics...) is refused, and the
engine always runs with WS_HOME set to presentation/.work/home.
"""
import http.server, json, os, queue, subprocess, threading, urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
UI, ENG = REPO / "app/ui", REPO / "engine"
HOME, LIB = HERE / ".work/home", HERE / ".work/library"
ENV = {**os.environ, "WS_HOME": str(HOME)}
ENV.pop("XAI_API_KEY", None)
ALLOW = {"init", "clients", "jobs", "clips", "accounts", "posts", "perf", "strategy", "experiments", "apps-get",
         "scheduler-status", "best-times", "yt-info", "clip-status", "post-create", "qc"}
listeners, running = [], {"job": False}


def broadcast(ev, payload):
    for q in list(listeners):
        q.put(json.dumps({"event": ev, "payload": payload}))


def run_job(args):
    running["job"] = True
    p = subprocess.Popen([str(ENG / ".venv/bin/python"), "ws.py", *args], cwd=ENG, env=ENV, stdout=subprocess.PIPE, text=True)
    for line in p.stdout:
        try:
            broadcast("engine-event", json.loads(line))
        except ValueError:
            pass
    broadcast("engine-exit", {"ok": p.wait() == 0})
    running["job"] = False


class H(http.server.SimpleHTTPRequestHandler):
    def __init__(s, *a, **k): super().__init__(*a, directory=str(UI), **k)
    def log_message(s, *a): pass

    def send(s, code, body, ctype="application/json"):
        s.send_response(code); s.send_header("Content-Type", ctype); s.send_header("Content-Length", str(len(body)))
        s.send_header("Cache-Control", "no-store"); s.end_headers(); s.wfile.write(body)

    def do_GET(s):
        u = urllib.parse.urlparse(s.path)
        if u.path in ("/", "/index.html"):
            html = (UI / "index.html").read_text().replace('<script src="app.js"></script>', '<script src="/__shim.js"></script><script src="app.js"></script>')
            return s.send(200, html.encode(), "text/html")
        if u.path == "/__shim.js":
            return s.send(200, (HERE / "shim.js").read_bytes(), "text/javascript")
        if u.path == "/status":
            return s.send(200, json.dumps(running).encode())
        if u.path == "/file":
            p = Path(urllib.parse.parse_qs(u.query)["p"][0]).resolve()
            if LIB.resolve() not in p.parents:
                return s.send(403, b'"outside the demo library"')
            data = p.read_bytes(); ctype = "video/mp4" if p.suffix == ".mp4" else "image/jpeg"
            rng = s.headers.get("Range")
            if rng and rng.startswith("bytes="):
                a, _, b = rng[6:].partition("-"); a = int(a); b = int(b) if b else len(data) - 1
                s.send_response(206); s.send_header("Content-Type", ctype); s.send_header("Accept-Ranges", "bytes")
                s.send_header("Content-Range", f"bytes {a}-{b}/{len(data)}"); s.send_header("Content-Length", str(b - a + 1)); s.end_headers()
                return s.wfile.write(data[a:b + 1])
            return s.send(200, data, ctype)
        if u.path == "/events":
            q = queue.Queue(); listeners.append(q)
            s.send_response(200); s.send_header("Content-Type", "text/event-stream"); s.send_header("Cache-Control", "no-store"); s.end_headers()
            try:
                while True:
                    try:
                        s.wfile.write(f"data: {q.get(timeout=15)}\n\n".encode())
                    except queue.Empty:
                        s.wfile.write(b": ping\n\n")
                    s.wfile.flush()
            except OSError:
                listeners.remove(q)
            return
        return super().do_GET()

    def do_POST(s):
        body = json.loads(s.rfile.read(int(s.headers["Content-Length"])) or b"{}")
        u = urllib.parse.urlparse(s.path)
        args = body.get("args") or []
        if u.path == "/start_job":
            if args[:1] == ["process"] and not running["job"]:
                threading.Thread(target=run_job, args=(args,), daemon=True).start()
                return s.send(200, b"null")
            return s.send(200, b"null")  # run-due and anything else: a no-op in the demo
        if u.path == "/engine":
            if not args or args[0] not in ALLOW:
                return s.send(400, json.dumps("Not available in the presentation demo").encode())
            r = subprocess.run([str(ENG / ".venv/bin/python"), "ws.py", *args], cwd=ENG, env=ENV, capture_output=True, text=True,
                               input=body.get("input"))
            if r.returncode:
                return s.send(400, json.dumps(r.stderr.strip()[-300:] or "Engine error").encode())
            return s.send(200, (r.stdout.strip().splitlines() or ["null"])[-1].encode())
        return s.send(404, b'"not found"')


if __name__ == "__main__":
    assert HOME.resolve() != (Path.home() / "Library/Application Support/WatermelonSeeds").resolve()
    print("http://127.0.0.1:8799/", flush=True)
    http.server.ThreadingHTTPServer(("127.0.0.1", 8799), H).serve_forever()
