"""
Tonight's starting lineups, marked Expected or Confirmed.

Writes:
  data/lineups/<date>.csv     one row per starter: team, player, pos, status, source, updated
  docs/data/lineups.json      the same, grouped by team, for the page

Sources, best first:
  1. NBA.com's daily lineups feed (the one behind nba.com/players/todays-lineups).
     Each starter is "Expected" until the team's lineup is confirmed by an official
     NBA source, then "Confirmed".
  2. Rotowire's public lineups page. Same idea: "Expected Lineup" or "Confirmed Lineup".
     Used for any team the NBA feed does not have, or when nba.com cannot be reached
     (stats.nba.com has blocked cloud IPs before; see README).

The NBA does not make teams post starters before tip, so most confirmations come in
about 30 minutes before tip and a few only at tip. A team is only marked Confirmed when
a source says so. Standard library only.

  python scripts/fetch_lineups.py --out data --docs docs
"""

import argparse
import csv
import datetime as dt
import html
import json
import pathlib
import re
import sys
import unicodedata
import urllib.request
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
NBA_URL = "https://stats.nba.com/js/data/leaders/00_daily_lineups_{ymd}.json"
ROTO_URL = "https://www.rotowire.com/basketball/nba-lineups.php"
BROWSER_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
COLS = ["team", "player", "pos", "status", "source", "updated"]

# NBA / Rotowire codes -> ESPN abbreviations (what the rest of the repo uses)
CODE = {"GSW": "GS", "NOP": "NO", "NYK": "NY", "SAS": "SA", "UTA": "UTAH", "WAS": "WSH",
        "PHO": "PHX", "BRK": "BKN", "CHO": "CHA", "NOR": "NO"}


def espn(code):
    code = (code or "").strip().upper()
    return CODE.get(code, code)


def norm(name):
    """Same as nightly.norm: drop accents, punctuation and suffixes."""
    n = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    n = re.sub(r"[^a-z ]", "", n)
    return " ".join(w for w in n.split() if w not in ("jr", "sr", "ii", "iii", "iv"))


def get(url, headers, timeout=15):
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def from_nba(date):
    """{team: {"status", "players": [(name, pos)]}} from NBA.com, or {} if it does not answer."""
    url = NBA_URL.format(ymd=date.strftime("%Y%m%d"))
    try:
        raw = get(url, {"User-Agent": BROWSER_UA, "Referer": "https://www.nba.com/",
                        "Origin": "https://www.nba.com", "Accept": "application/json"})
        games = json.loads(raw).get("games", [])
    except Exception as e:      # blocked, timed out, not posted yet
        print(f"  nba.com lineups: no answer ({type(e).__name__}: {e})")
        return {}
    out = {}
    for g in games:
        for side in ("homeTeam", "awayTeam"):
            t = g.get(side) or {}
            ps = [p for p in t.get("players", []) if p.get("position")]   # starters carry a position
            if len(ps) < 5:
                continue
            status = "Confirmed" if all((p.get("lineupStatus") or "").lower() == "confirmed" for p in ps) else "Expected"
            stamp = max((p.get("timestamp") or "" for p in ps), default="")
            out[espn(t.get("teamAbbreviation"))] = {
                "status": status, "updated": stamp,
                "players": [(p.get("playerName") or f"{p.get('firstName', '')} {p.get('lastName', '')}".strip(),
                             p.get("position", "")) for p in ps[:5]]}
    print(f"  nba.com lineups: {len(out)} teams, {sum(v['status'] == 'Confirmed' for v in out.values())} confirmed")
    return out


def from_rotowire():
    """Same shape as from_nba, parsed from Rotowire's lineups page."""
    try:
        page = get(ROTO_URL, {"User-Agent": BROWSER_UA, "Accept": "text/html"}, timeout=20)
    except Exception as e:
        print(f"  rotowire lineups: no answer ({type(e).__name__}: {e})")
        return {}
    out = {}
    for block in re.split(r'class="lineup is-nba', page)[1:]:
        abbrs = re.findall(r'lineup__abbr">\s*([A-Z]{2,4})\s*<', block)
        lists = re.split(r'<ul class="lineup__list', block)[1:]
        for lst in lists[:2]:
            side = "home" if lst.lstrip().startswith("is-home") or " is-home" in lst[:40] else "visit"
            if len(abbrs) < 2:
                continue
            team = espn(abbrs[1] if side == "home" else abbrs[0])
            starters = lst.split("lineup__title")[0]     # "MAY NOT PLAY" follows the five starters
            st = re.search(r'lineup__status[^"]*"[^>]*>\s*([^<]+)<', starters)
            status = "Confirmed" if st and "confirmed" in st.group(1).lower() else "Expected"
            players = []
            for li in re.findall(r'<li class="lineup__player.*?</li>', starters, flags=re.S):
                pos = re.search(r'lineup__pos">\s*([A-Z]{1,2})\s*<', li)
                name = re.search(r'title="([^"]+)"', li)
                if name:
                    players.append((html.unescape(name.group(1)).strip(), pos.group(1) if pos else ""))
            if len(players) >= 5:
                out[team] = {"status": status, "updated": "", "players": players[:5]}
    print(f"  rotowire lineups: {len(out)} teams, {sum(v['status'] == 'Confirmed' for v in out.values())} confirmed")
    return out


def merge(nba, roto, slate_teams):
    """NBA.com first; Rotowire fills teams NBA.com lacks, or confirms a team NBA.com still shows as expected."""
    res = {}
    for team in sorted(slate_teams or set(nba) | set(roto)):
        a, b = nba.get(team), roto.get(team)
        if a and (a["status"] == "Confirmed" or not b or b["status"] != "Confirmed"):
            res[team] = dict(a, source="nba.com")
        elif b:
            res[team] = dict(b, source="rotowire")
    return res


def read_csv(path):
    return list(csv.DictReader(path.open())) if path.exists() else []


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="data")
    ap.add_argument("--docs", default="docs")
    ap.add_argument("--date", help="YYYY-MM-DD; default today (US Eastern)")
    a = ap.parse_args()
    date = dt.date.fromisoformat(a.date) if a.date else dt.datetime.now(ET).date()
    data, docs = pathlib.Path(a.out), pathlib.Path(a.docs)

    slate = read_csv(data / "slate" / f"{date}.csv")
    slate_teams = {r[k] for r in slate for k in ("home", "away")}
    teams = merge(from_nba(date), from_rotowire(), slate_teams)
    if not teams:
        print("no lineups from any source; nothing written")
        return 2

    # never step back: a team confirmed earlier tonight stays confirmed if a source later drops it
    path = data / "lineups" / f"{date}.csv"
    old = {}
    for r in read_csv(path):
        old.setdefault(r["team"], {"status": r["status"], "source": r["source"], "updated": r["updated"],
                                   "players": []})["players"].append((r["player"], r["pos"]))
    for team, o in old.items():
        if o["status"] == "Confirmed" and (team not in teams or teams[team]["status"] != "Confirmed"):
            teams[team] = o

    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for team, v in teams.items():       # unchanged lineup keeps its first-seen time, so the file only changes on news
        o = old.get(team)
        if o and o["status"] == v["status"] and o["players"] == v["players"]:
            v["updated"], v["source"] = o["updated"], o["source"]
    rows = [{"team": t, "player": n, "pos": p, "status": v["status"], "source": v["source"],
             "updated": v.get("updated") or now} for t, v in sorted(teams.items()) for n, p in v["players"]]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLS)
        w.writeheader()
        w.writerows(rows)
    (docs / "data").mkdir(parents=True, exist_ok=True)
    (docs / "data" / "lineups.json").write_text(json.dumps({
        "date": str(date), "checked_utc": now,
        "teams": {t: {"status": v["status"], "source": v["source"],
                      "starters": [{"name": n, "pos": p} for n, p in v["players"]]} for t, v in teams.items()},
    }, indent=1))
    conf = sorted(t for t, v in teams.items() if v["status"] == "Confirmed")
    print(f"  wrote {path}: {len(teams)} teams, confirmed: {', '.join(conf) or 'none yet'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
