"""Replay the parlay builder on past nights and grade it.

    python scripts/backtest_parlays.py --from 2026-10-30 --to 2026-11-28 --work /tmp/bt

Copies the repo to --work, replays each night with `nightly.py project` (fresh, nothing locked,
only box scores from before that night), grades the combos from that night's box scores, and
prints the record split at LIVE_FROM. Every candidate leg is dumped to <work>/legs/ so the
leg calibration (PARLAY_CAL) can be checked. Uses the calibration in the environment if set.
"""
import argparse, csv, datetime as dt, os, pathlib, shutil, subprocess, sys
from collections import defaultdict

ap = argparse.ArgumentParser()
ap.add_argument("--from", dest="start", default="2026-10-30")
ap.add_argument("--to", dest="end", default="2026-11-28")
ap.add_argument("--work", default="/tmp/bt")
a = ap.parse_args()
repo = pathlib.Path(__file__).resolve().parent.parent
work = pathlib.Path(a.work)
if work.exists():
    shutil.rmtree(work)
shutil.copytree(repo, work, ignore=shutil.ignore_patterns(".git"))
shutil.rmtree(work / "data" / "parlays", ignore_errors=True)
(work / "legs").mkdir()
env = dict(os.environ, NBA_PARLAY_DUMP=str(work / "legs"))
d, end = dt.date.fromisoformat(a.start), dt.date.fromisoformat(a.end)
sys.path.insert(0, str(work / "scripts"))
while d <= end:
    if (work / "data" / "slate" / f"{d}.csv").exists() and (work / "data" / "boxscores" / f"{d}.csv").exists():
        subprocess.run([sys.executable, "scripts/nightly.py", "project", "--date", str(d)], cwd=work, env=env,
                       check=True, stdout=subprocess.DEVNULL)
        import nightly
        nightly.grade_parlays(d, work / "data")
        print("replayed", d, flush=True)
    d += dt.timedelta(days=1)
