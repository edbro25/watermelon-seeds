"""Create an isolated Watermelon Seeds home for presentations.

Everything lives under presentation/.work: its own database (WS_HOME) and its own video library.
The demo accounts use ids 901-903, which have no login saved in the Keychain, so nothing made
here can ever be posted. The real database, videos, accounts and background scheduler are untouched.
"""
import json, os, shutil, sqlite3, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
WORK = HERE / ".work"
HOME = WORK / "home"
LIB = WORK / "library"
REAL = Path.home() / "Library/Application Support/WatermelonSeeds"
PY = REPO / "engine/.venv/bin/python"
DEMO_ACCOUNTS = [(901, "instagram", "@watermelonseedsclips"), (902, "tiktok", "watermelonseedclips"), (903, "youtube", "Watermelon Seeds")]


def has_secret(name):
    r = subprocess.run(["security", "find-generic-password", "-s", "WatermelonSeeds", "-a", name], capture_output=True)
    return r.returncode == 0


def engine(*args):
    env = {**os.environ, "WS_HOME": str(HOME)}
    r = subprocess.run([str(PY), "ws.py", *args], cwd=REPO / "engine", env=env, capture_output=True, text=True, check=True)
    return r.stdout


def main():
    assert HOME.resolve() != REAL.resolve()
    for aid, _, _ in DEMO_ACCOUNTS:
        if has_secret(f"acct:{aid}"):
            sys.exit(f"Refusing: a login is saved for acct:{aid}, so a demo post could go out.")
    if "--fresh" in sys.argv:
        shutil.rmtree(WORK, ignore_errors=True)
    HOME.mkdir(parents=True, exist_ok=True)
    LIB.mkdir(parents=True, exist_ok=True)
    engine("init")  # creates the schema in the demo home
    engine("settings-set", "library", str(LIB))
    engine("client-save", "--code", "SEEDS", "--name", "Watermelon Seeds", "--color", "#c8371e", "--caption-color", "#ffffff",
           "--highlight-color", "#ffd400", "--authorisation",
           "Presentation demo. Source: Foundation for Economic Education, licensed Creative Commons Attribution (CC BY).",
           "--caption-style", "bold", "--hook-style", "", "--hook-overlay", "on", "--kids", "off", "--layout", "speaker")
    con = sqlite3.connect(HOME / "ws.db")
    for aid, plat, name in DEMO_ACCOUNTS:
        con.execute("INSERT OR IGNORE INTO accounts(id,client,platform,name,external_id,created) VALUES(?,?,?,?,?,?)",
                    (aid, "SEEDS", plat, name, f"demo-{aid}", time.time()))
    con.commit()
    print(json.dumps({"home": str(HOME), "library": str(LIB)}))


if __name__ == "__main__":
    main()
