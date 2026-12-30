"""
Watch for confirmed starting lineups and rerun tonight's projections when one changes the picture.

Run by .github/workflows/lineup-watch.yml. One run loops for up to MAX_MINUTES:

  (Started more than EARLY_MIN before the first open tip, a run quits at once. GitHub starts the
  evening schedule about 10 hours late, and those runs used to sleep through the day and hit the
  time limit before the first game. The nightly workflow now starts this one when it is due.)

  every POLL_MIN minutes (POLL_NEAR_MIN when a tip is close), from WINDOW_MIN before the
  first open tip until every game has tipped:
    1. sync with main (this loop never holds unsaved work between checks)
    2. scripts/fetch_lineups.py
    3. for each game that has not tipped, compare each confirmed five with the five the
       model started on the page. Different -> refresh the slate, odds, injuries and Kalshi
       prices and rerun scripts/nightly.py project. The same refresh runs when the page is
       REFRESH_MIN minutes old, so a late scratch shows up without a lineup change.
    4. commit and push if the lineup file or the projections changed

A confirmed lineup that matches the model's guess is saved (the page shows it as
confirmed) but does not trigger a rerun. Games that have tipped stay locked as before.

  python scripts/lineup_watch.py            # loop
  python scripts/lineup_watch.py --once     # one check, for testing or a manual run
  python scripts/lineup_watch.py --due      # prints yes when the watch should be running now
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
EARLY_MIN = 150                                                       # no point starting earlier than this before a tip
REFRESH_MIN = float(os.environ.get("LINEUP_REFRESH_MIN", 30))         # refresh injuries and projections this often
RETRY_MIN = 10                                                        # wait this long after a refresh that did not land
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


def next_step(now, tip_times, started):
    """("done" | "early" | "wait" | "check", minutes to wait). started = this run has already checked once."""
    upcoming = sorted(t for t in tip_times if t > now)
    if not upcoming:
        return "done", 0
    left = (upcoming[0] - now).total_seconds() / 60
    if left > EARLY_MIN and not started:
        return "early", 0
    if left > WINDOW_MIN:
        return "wait", left - WINDOW_MIN
    return "check", 0


def due(now, tip_times):
    """Should a watch be running now? Asked by the nightly workflow after every run."""
    return next_step(now, tip_times, started=False)[0] in ("wait", "check")


def refresh_due(now, run_utc, last_try):
    """Is the page REFRESH_MIN old? A refresh that failed is tried again after RETRY_MIN, not on every check."""
    if last_try and (now - last_try).total_seconds() < RETRY_MIN * 60:
        return False
    if not run_utc:
        return True
    made = dt.datetime.fromisoformat(run_utc.replace("Z", "+00:00"))
    return (now - made).total_seconds() >= REFRESH_MIN * 60


def page_run_utc(date):
    try:
        return json.loads((pathlib.Path("docs/data") / f"{date}.json").read_text()).get("run_utc")
    except (OSError, ValueError):
        return None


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
                 ["scripts/fetch_props.py", "--out", "data"],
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


def check(date, last_try=None):
    """One look at the lineups. Returns when projections were last rerun by this watch."""
    now = dt.datetime.now(dt.timezone.utc)
    sh(sys.executable, "scripts/fetch_lineups.py", "--out", "data", "--docs", "docs")
    lineup_news = sh("git", "diff", "--quiet", "--", f"data/lineups/{date}.csv") != 0 or \
        sh("git", "ls-files", "--error-unmatch", f"data/lineups/{date}.csv") != 0
    stale = stale_teams(date, now)
    if stale:
        log(f"  confirmed lineup differs from the model for {', '.join(stale)}: rerunning projections")
        rerun()
        publish(f"lineups: rerun for {', '.join(stale)} {dt.datetime.now(ET).strftime('%Y-%m-%d %H:%M ET')}")
        return now
    if refresh_due(now, page_run_utc(date), last_try):
        log("  page is due for a refresh: rerunning projections")
        rerun()
        publish(f"refresh: {dt.datetime.now(ET).strftime('%Y-%m-%d %H:%M ET')}")
        return now
    if lineup_news:
        publish(f"lineups: {dt.datetime.now(ET).strftime('%Y-%m-%d %H:%M ET')}")
    else:
        sh("git", "checkout", "--quiet", "--", "docs/data/lineups.json")   # only the check time moved
        log("  no lineup news")
    return last_try


def say_unfinished():
    """Tell the workflow that games are left, so it starts the next watch."""
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write("unfinished=yes\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--due", action="store_true", help="print yes or no and stop; reads the slate on disk")
    a = ap.parse_args()
    date = dt.datetime.now(ET).date()          # one run watches one day
    if a.due:
        print("yes" if due(dt.datetime.now(dt.timezone.utc), tips(date).values()) else "no")
        return 0
    start, checked, last_try = time.monotonic(), False, None
    while True:
        sync()
        now = dt.datetime.now(dt.timezone.utc)
        step, wait = next_step(now, tips(date).values(), started=checked or a.once)
        if step == "done":
            log(f"no games left to tip on {date}; done")
            return 0
        if step == "early":
            log("too early to watch; the nightly run starts this again closer to tip")
            return 0
        if step == "wait" and not a.once:
            nap = min(wait, 15)
            log(f"lineup window opens in {wait:.0f} min; checking again in {nap:.0f} min")
        else:
            log("checking lineups")
            last_try, checked = check(date, last_try), True
            if a.once:
                return 0
            near = min(t for t in tips(date).values() if t > now) - now <= dt.timedelta(minutes=45)
            nap = POLL_NEAR_MIN if near else POLL_MIN
        if (time.monotonic() - start) / 60 + nap > MAX_MINUTES:
            log("time limit for this run reached; starting the next one")
            say_unfinished()
            return 0
        time.sleep(max(nap, 0.5) * 60)


if __name__ == "__main__":
    sys.exit(main())
