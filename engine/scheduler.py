"""Background scheduler: a macOS launchd agent that runs `ws.py tick` every few minutes.

The agent lives in ~/Library/LaunchAgents and runs as you, in your login session, whether or
not the app is open. Each tick posts anything due, refreshes stats on their normal schedule,
checks A/B tests and playbook suggestions, and can show a notification. launchd doesn't run
jobs while the Mac sleeps; a tick missed during sleep runs when it wakes.
"""
import fcntl
import os
import plistlib
import subprocess
import sys
from pathlib import Path

LABEL = os.environ.get("WS_SCHED_LABEL", "com.watermelonseeds.scheduler")
INTERVAL = 300  # seconds
ENGINE = Path(__file__).resolve().parent


def plist_path():
    return Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"


def _domain():
    return f"gui/{os.getuid()}"


def _launchctl(*args):
    return subprocess.run(["/bin/launchctl", *args], capture_output=True, text=True)


def install(app_dir, interval=INTERVAL):
    """Write the agent's plist and (re)load it. Returns status()."""
    logs = Path(app_dir) / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    env = {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin", "PYTHONUNBUFFERED": "1"}
    # carry over Watermelon Seeds overrides (a custom data folder, test hosts), never anything else
    env.update({k: v for k, v in os.environ.items() if k.startswith("WS_")})
    plist = {
        "Label": LABEL,
        "ProgramArguments": [sys.executable, str(ENGINE / "ws.py"), "tick"],
        "WorkingDirectory": str(ENGINE),
        "EnvironmentVariables": env,
        "StartInterval": int(interval),
        "RunAtLoad": True,
        "ProcessType": "Background",
        "LowPriorityIO": True,
        "Nice": 10,
        "StandardOutPath": str(logs / "scheduler.out.log"),
        "StandardErrorPath": str(logs / "scheduler.err.log"),
    }
    p = plist_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    _launchctl("bootout", f"{_domain()}/{LABEL}")
    with open(p, "wb") as f:
        plistlib.dump(plist, f)
    r = _launchctl("bootstrap", _domain(), str(p))
    if r.returncode != 0 and not loaded():
        raise RuntimeError(f"macOS refused to start the background agent: {(r.stderr or r.stdout).strip()[:300]}")
    return status()


def uninstall():
    _launchctl("bootout", f"{_domain()}/{LABEL}")
    try:
        plist_path().unlink()
    except FileNotFoundError:
        pass
    return status()


def loaded():
    return _launchctl("print", f"{_domain()}/{LABEL}").returncode == 0


def status():
    p = plist_path()
    info = {"label": LABEL, "installed": p.exists(), "loaded": loaded(), "interval": INTERVAL, "problem": None}
    if p.exists():
        try:
            d = plistlib.loads(p.read_bytes())
            info["interval"] = d.get("StartInterval", INTERVAL)
            prog = d.get("ProgramArguments", [])
            if any(not Path(x).exists() for x in prog[:2]):
                info["problem"] = "The engine has moved since background running was turned on. Turn it off and on again."
        except Exception:
            info["problem"] = "The background agent's settings file can't be read."
        if not info["loaded"] and not info["problem"]:
            info["problem"] = "Turned on but not running. It may be switched off in System Settings › General › Login Items."
    return info


class Lock:
    """Non-blocking exclusive lock on a file, so two runs of the same job never overlap."""

    def __init__(self, path):
        self.path = Path(path)
        self.f = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.f = open(self.path, "w")
        try:
            fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.f.close()
            self.f = None
        return self.f is not None

    def __exit__(self, *exc):
        if self.f:
            fcntl.flock(self.f, fcntl.LOCK_UN)
            self.f.close()


def notify(title, text):
    """A macOS notification. Text goes in as an AppleScript argument, never as script."""
    script = 'on run argv\ndisplay notification (item 2 of argv) with title (item 1 of argv)\nend run'
    try:
        subprocess.run(["/usr/bin/osascript", "-e", script, title, text[:220]], capture_output=True, timeout=10)
    except Exception:
        pass
