"""
Watch for confirmed starting lineups and rerun tonight's projections when one changes the picture.

Run by .github/workflows/lineup-watch.yml. One run loops for up to MAX_MINUTES:

  every POLL_MIN minutes (POLL_NEAR_MIN when a tip is close), from WINDOW_MIN before the
  first open tip until every game has tipped:
    1. sync with main (this loop never holds unsaved work between checks)
    2. scripts/fetch_lineups.py
    3. for each game that has not tipped, compare each confirmed five with the five the
       model started on the page. Different -> refresh the slate, odds, injuries and Kalshi
       prices and rerun scripts/nightly.py project.
    4. commit and push if the lineup file or the projections changed

A confirmed lineup that matches the model's guess is saved (the page shows it as
confirmed) but does not trigger a rerun. Games that have tipped stay locked as before.

  python scripts/lineup_watch.py            # loop
  python scripts/lineup_watch.py --once     # one check, for testing or a manual run
"""

import argparse
import csv
import datetime as dt
import json
import os
import pathlib
import re
import subprocess
import sys
import time
import unicodedata
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
POLL_MIN = float(os.environ.get("LINEUP_POLL_MIN", 5))
POLL_NEAR_MIN = float(os.environ.get("LINEUP_POLL_NEAR_MIN", 3))    # within 45 minutes of a tip
WINDOW_MIN = float(os.environ.get("LINEUP_WINDOW_MIN", 90))          # start checking this long before the first tip
MAX_MINUTES = float(os.environ.get("LINEUP_MAX_MINUTES", 340))       # GitHub stops a job at 360


def log(msg):
    print(f"[{dt.datetime.now(ET).strftime('%I:%M:%S %p ET')}] {msg}", flush=True)


def sh(*cmd, check=False):
    r = subprocess.run(cmd, capture_output=True, text=True)
    out = (r.stdout + r.stderr).strip()
    if out:
        print("    " + out.replace("\n", "\n    "), flush=True)
    if check and r.returncode:
        raise RuntimeError(f"{' '.join(cmd)} failed ({r.returncode})")
    return r.returncode


def norm(name):
    n = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    n = re.sub(r"[^a-z ]", "", n)
    return " ".join(w for w in n.split() if w not in ("jr", "sr", "ii", "iii", "iv"))


def key(name):
    """First initial and last name, so "Herb Jones" and "Herbert Jones" count as one player."""
    w = norm(name).split()
    return (w[0][:1], w[-1]) if w else ("", "")


def read_csv(path):
    return list(csv.DictReader(path.open())) if path.exists() else []


def tips(date):
    out = {}
    for r in read_csv(pathlib.Path("data/slate") / f"{date}.csv"):
        out[r["game_id"]] = dt.datetime.fromisoformat(r["date"].replace("Z", "+00:00"))
    return out


def sync():
    sh("git", "fetch", "--quiet", "origin", "main")
    sh("git", "reset", "--quiet", "--hard", "origin/main", check=True)


def stale_teams(date, now):
    """Teams in games that have not tipped whose confirmed five differs from the model's starters."""
    conf = {}
    for r in read_csv(pathlib.Path("data/lineups") / f"{date}.csv"):
        if r["status"] == "Confirmed":
            conf.setdefault(r["team"], set()).add(key(r["player"]))
    if not conf:
        return []
    try:
        page = json.loads((pathlib.Path("docs/data") / f"{date}.json").read_text())
    except (OSError, ValueError):
        return sorted(conf)        # no projections for today yet: the rerun makes them
    t = tips(date)
    stale = []
    for g in page.get("games", []):
        if g.get("locked") or (g["game_id"] in t and t[g["game_id"]] <= now):
            continue
        for tb in g.get("teams", []):
            five = conf.get(tb["team"])
            if not five:
                continue
            unknown = {key(n) for n in ((tb.get("lineup") or {}).get("unknown") or [])}
            model = {key(p["name"]) for p in tb["players"] if p.get("role") == "starter"}
            if five - unknown != model:
                stale.append(tb["team"])
    return stale


def rerun():
    py = sys.executable
    for step in (["scripts/fetch_espn.py", "--mode", "pregame", "--out", "data"],
                 ["scripts/fetch_injuries.py", "--out", "data"],
                 ["scripts/fetch_kalshi.py", "--mode", "live", "--out", "data/kalshi"],
                 ["scripts/nightly.py", "project"]):
        log("  " + " ".join(step))
        sh(py, *step)      # each step saves what it got; a failed fetch leaves the last good file


def publish(msg):
    sh("git", "add", "data", "logs", "docs")
    if sh("git", "diff", "--staged", "--quiet") == 0:
        return
    sh("git", "-c", "user.name=nba-data-bot", "-c", "user.email=actions@github.com", "commit", "--quiet", "-m", msg)
    for _ in range(2):
        if sh("git", "push", "--quiet", "origin", "HEAD:main") == 0:
            log(f"  pushed: {msg}")
            return
        # the nightly workflow published in between: replay on top of it, or redo next check
        sh("git", "fetch", "--quiet", "origin", "main")
        if sh("git", "rebase", "--quiet", "origin/main") != 0:
            sh("git", "rebase", "--abort")
            log("  clashed with a newer nightly run; will redo on the next check")
            return
    log("  push failed; will redo on the next check")


def check(date):
    now = dt.datetime.now(dt.timezone.utc)
    sh(sys.executable, "scripts/fetch_lineups.py", "--out", "data", "--docs", "docs")
    lineup_news = sh("git", "diff", "--quiet", "--", f"data/lineups/{date}.csv") != 0 or \
        sh("git", "ls-files", "--error-unmatch", f"data/lineups/{date}.csv") != 0
    stale = stale_teams(date, now)
    if stale:
        log(f"  confirmed lineup differs from the model for {', '.join(stale)}: rerunning projections")
        rerun()
        publish(f"lineups: rerun for {', '.join(stale)} {dt.datetime.now(ET).strftime('%Y-%m-%d %H:%M ET')}")
    elif lineup_news:
        publish(f"lineups: {dt.datetime.now(ET).strftime('%Y-%m-%d %H:%M ET')}")
    else:
        sh("git", "checkout", "--quiet", "--", "docs/data/lineups.json")   # only the check time moved
        log("  no lineup news")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    a = ap.parse_args()
    start = time.monotonic()
    while True:
        date = dt.datetime.now(ET).date()
        sync()
        now = dt.datetime.now(dt.timezone.utc)
        upcoming = sorted(t for t in tips(date).values() if t > now)
        if not upcoming:
            log(f"no games left to tip on {date}; done")
            return 0
        wait = (upcoming[0] - now).total_seconds() / 60 - WINDOW_MIN
        if wait > 0 and not a.once:
            nap = min(wait, 15)
            log(f"first open tip at {upcoming[0].astimezone(ET).strftime('%I:%M %p ET')}; checking again in {nap:.0f} min")
        else:
            log(f"checking lineups ({len(upcoming)} games still to tip)")
            check(date)
            if a.once:
                return 0
            near = (upcoming[0] - now).total_seconds() / 60 <= 45
            nap = POLL_NEAR_MIN if near else POLL_MIN
        if (time.monotonic() - start) / 60 + nap > MAX_MINUTES:
            log("time limit for this run reached; the next scheduled run carries on")
            return 0
        time.sleep(nap * 60)


if __name__ == "__main__":
    sys.exit(main())
