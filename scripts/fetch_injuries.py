"""
Tonight's injury report, from the most accurate source that answers.

Runs right after `fetch_espn.py --mode pregame` and rewrites data/injuries/<date>.csv.

Sources, best first:
  1. The NBA's official injury report. Teams are required to file it, and the league
     republishes it every 15 minutes as a PDF on ak-static.cms.nba.com. It has the
     statuses ESPN copies, plus "Available" for players who were listed and cleared.
  2. ESPN's league-wide injuries feed. Adds the news comment for each player
     ("questionable due to illness", "on a minutes restriction"), which the per-game
     summary feed does not have.
  3. ESPN's per-game summary feed, already saved by fetch_espn.py. Used for any team
     the official report does not cover yet.

For each team on tonight's slate the official report wins when that team has filed.
A team marked NOT YET SUBMITTED, or missing from the report, keeps ESPN's list.

Output columns (the first six are the ones the model reads, unchanged):
  game_id, team, player_id, player, status, type, source, note, restriction, updated

Statuses on the output: Out, Doubtful, Questionable, Probable (official) or ESPN's own
(Out, Day-To-Day, ...). Players the official report lists as Available are left off,
because the model treats anyone on the file it does not recognise as not playing.

The parsed official report is also kept as data/injuries_official/<date>.csv.

Needs pdfplumber (pip install pdfplumber). Without it, or if nba.com cannot be
reached, the run still writes the ESPN version and says so.
"""

import argparse
import csv
import datetime as dt
import io
import json
import pathlib
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
PDF_URL = "https://ak-static.cms.nba.com/referee/injury/Injury-Report_{stamp}.pdf"
ESPN_INJ = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/injuries"
UA = "nba-projections/1.0 (personal research project)"

LOOKBACK_SLOTS = 48          # 15-minute slots to step back looking for the newest PDF (12 hours)
STATUSES = ("Out", "Doubtful", "Questionable", "Probable", "Available")
RESTRICTION = re.compile(
    r"minutes?[- ](restriction|limit|cap)|limited minutes|restricted minutes|on a minutes"
    r"|(limited|capped|held) (to|at) (about |around |roughly |approximately )?\d+(-\d+)? minutes|(monitor|manage|limit)(ing)? his (minutes|workload|playing time)",
    re.I)

# NBA full team names -> ESPN abbreviations (what the rest of the repo uses)
TEAMS = {
    "atlanta hawks": "ATL", "boston celtics": "BOS", "brooklyn nets": "BKN",
    "charlotte hornets": "CHA", "chicago bulls": "CHI", "cleveland cavaliers": "CLE",
    "dallas mavericks": "DAL", "denver nuggets": "DEN", "detroit pistons": "DET",
    "golden state warriors": "GS", "houston rockets": "HOU", "indiana pacers": "IND",
    "la clippers": "LAC", "los angeles clippers": "LAC", "los angeles lakers": "LAL",
    "memphis grizzlies": "MEM", "miami heat": "MIA", "milwaukee bucks": "MIL",
    "minnesota timberwolves": "MIN", "new orleans pelicans": "NO", "new york knicks": "NY",
    "oklahoma city thunder": "OKC", "orlando magic": "ORL", "philadelphia 76ers": "PHI",
    "phoenix suns": "PHX", "portland trail blazers": "POR", "sacramento kings": "SAC",
    "san antonio spurs": "SA", "toronto raptors": "TOR", "utah jazz": "UTAH",
    "washington wizards": "WSH",
}
# NBA's three-letter codes in the Matchup column -> ESPN's
NBA_CODE = {"GSW": "GS", "NOP": "NO", "NYK": "NY", "SAS": "SA", "UTA": "UTAH", "WAS": "WSH"}

COLS = ["game_id", "team", "player_id", "player", "status", "type",
        "source", "note", "restriction", "updated"]


# ------------------------------------------------------------------ helpers

def norm(name):
    """Same as nightly.norm: drop accents, punctuation and suffixes."""
    n = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    n = re.sub(r"[^a-z ]", "", n)
    return " ".join(w for w in n.split() if w not in ("jr", "sr", "ii", "iii", "iv"))


def flip_name(last_first):
    """'Moore Jr., Wendell' -> 'Wendell Moore Jr.'"""
    if "," not in last_first:
        return last_first.strip()
    last, first = last_first.split(",", 1)
    return f"{first.strip()} {last.strip()}".strip()


def read_csv(path):
    return list(csv.DictReader(path.open())) if path.exists() else []


def write_csv(rows, path, cols):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    print(f"  wrote {path}  ({len(rows)} rows)")


def http_get(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


# ------------------------------------------------------- official NBA report

def latest_pdf(now_et):
    """Step back 15 minutes at a time until a report PDF answers. Returns (bytes, stamp)."""
    t = now_et.replace(minute=now_et.minute - now_et.minute % 15, second=0, microsecond=0)
    net_errors = 0
    for _ in range(LOOKBACK_SLOTS):
        stamp = t.strftime("%Y-%m-%d_%I_%M%p")
        try:
            body = http_get(PDF_URL.format(stamp=stamp))
            if body[:4] == b"%PDF":
                return body, t
        except urllib.error.HTTPError:
            pass                                   # that slot was not published; keep going
        except Exception as exc:                  # cannot reach the server at all
            net_errors += 1
            print(f"  official report: {exc}", file=sys.stderr)
            if net_errors >= 2:
                return None, None
        time.sleep(0.15)
        t -= dt.timedelta(minutes=15)
    return None, None


def parse_pdf(body):
    """
    Rows of the official report as dicts: date, time, matchup, team, player, status, reason.
    A team that has not filed comes back as one row with status NOT YET SUBMITTED.

    The PDF is a table whose cells only print when they change (date, time, matchup and
    team appear on a game's first row) and whose long cells wrap onto the next line, even
    across a page break. A line with a status word starts a new player; any other line
    continues the one above.
    """
    import pdfplumber

    head_words = ("Game Date", "Game Time", "Matchup", "Team", "Player Name",
                  "Current Status", "Reason")
    keys = ("date", "time", "matchup", "team", "player", "status", "reason")
    rows, cur, carry = [], None, dict.fromkeys(keys[:4], "")

    with pdfplumber.open(io.BytesIO(body)) as pdf:
        for page in pdf.pages:
            words = page.extract_words(keep_blank_chars=False, use_text_flow=False)
            # find the header line and each column's left edge
            starts, head_y = {}, None
            for i, w in enumerate(words):
                for k, h in zip(keys, head_words):
                    first, *rest = h.split()
                    if w["text"] != first or k in starts:
                        continue
                    nxt = words[i + 1]["text"] if i + 1 < len(words) else ""
                    if rest and nxt != rest[0]:
                        continue
                    starts[k] = w["x0"]
                    head_y = w["top"] if head_y is None else min(head_y, w["top"])
            if len(starts) < len(keys):
                continue
            edges = sorted((x, k) for k, x in starts.items())

            lines = {}
            for w in words:
                if w["top"] <= head_y + 4:
                    continue
                key = round(w["top"] / 3)
                lines.setdefault(key, []).append(w)
            for key in sorted(lines):
                cells = dict.fromkeys(keys, "")
                for w in sorted(lines[key], key=lambda w: w["x0"]):
                    col = edges[0][1]
                    for x, k in edges:
                        if w["x0"] >= x - 2:
                            col = k
                    cells[col] = (cells[col] + " " + w["text"]).strip()
                text = " ".join(cells.values())
                if re.fullmatch(r"Page \d+ of \d+", text.strip()) or text.startswith("Injury Report:"):
                    continue
                nys = "NOT YET SUBMITTED" in text.upper()
                for k in ("date", "time", "matchup"):
                    if cells[k]:
                        carry[k] = cells[k]
                if cells["team"]:
                    if cells["status"] in STATUSES or nys:
                        carry["team"] = cells["team"]
                    else:                       # second line of a wrapped team name
                        carry["team"] = (carry["team"] + " " + cells["team"]).strip()
                        if cur is not None:
                            cur["team"] = carry["team"]
                if nys:
                    cur = dict(carry, player="", status="NOT YET SUBMITTED", reason="")
                    rows.append(cur)
                    continue
                if cells["status"] in STATUSES:
                    cur = dict(carry, player=cells["player"], status=cells["status"],
                               reason=cells["reason"])
                    rows.append(cur)
                elif cur is not None:          # wrapped text from the row above
                    if cells["player"]:
                        cur["player"] = (cur["player"] + " " + cells["player"]).strip()
                    if cells["reason"]:
                        cur["reason"] = (cur["reason"] + " " + cells["reason"]).strip()
    return rows


def team_code(team_text, matchup):
    """ESPN abbreviation for a team cell, using the matchup to settle wrapped or odd names."""
    t = norm(team_text)
    if t in TEAMS:
        return TEAMS[t]
    sides = [NBA_CODE.get(c, c) for c in re.findall(r"[A-Z]{2,4}", matchup or "")]
    best, score = None, 0
    for full, code in TEAMS.items():
        if sides and code not in sides:
            continue
        s = len(set(full.split()) & set(t.split()))
        if s > score:
            best, score = code, s
    return best


# --------------------------------------------------------------- ESPN feed

def espn_feed():
    """ESPN league-wide feed: {player_id: {...}} with the news comment."""
    try:
        d = json.loads(http_get(ESPN_INJ))
    except Exception as exc:
        print(f"  ESPN injuries feed: {exc}", file=sys.stderr)
        return {}
    out = {}
    for t in d.get("injuries", []):
        for p in t.get("injuries", []):
            ath = p.get("athlete") or {}
            pid = None
            for l in ath.get("links") or []:
                m = re.search(r"/id/(\d+)", l.get("href", ""))
                if m:
                    pid = m.group(1)
                    break
            if not pid:
                continue
            out[pid] = {
                "player_id": pid,
                "player": ath.get("displayName", ""),
                "team": (ath.get("team") or {}).get("abbreviation", ""),
                "status": p.get("status", ""),
                "type": (p.get("details") or {}).get("type", ""),
                "note": p.get("shortComment", "") or "",
                "long": p.get("longComment", "") or "",
                "updated": p.get("date", ""),
            }
    return out


# ------------------------------------------------------------------- merge

def name_index(data, date, feed):
    """(team, normalized name) -> ESPN player id, from everything on disk."""
    idx = {}
    def add(team, name, pid):
        if pid and name:
            idx.setdefault((team, norm(name)), pid)
            idx.setdefault(("*", norm(name)), pid)
    for r in read_csv(data / "baseline" / f"{date}.csv"):
        add(r.get("team"), r.get("player"), r.get("player_id"))
    for r in read_csv(data / "injuries" / f"{date}.csv"):
        add(r.get("team"), r.get("player"), r.get("player_id"))
    for f in sorted((data / "boxscores").glob("*.csv"))[-20:]:
        for r in read_csv(f):
            add(r.get("team"), r.get("player"), r.get("player_id"))
    for r in feed.values():
        add(r["team"], r["player"], r["player_id"])
    return idx


def build(date, data, now_et, use_official=True):
    slate = read_csv(data / "slate" / f"{date}.csv")
    if not slate:
        print("  no slate for today; nothing to do")
        return True
    game_of = {}
    for g in slate:
        game_of[g["home"]] = g["game_id"]
        game_of[g["away"]] = g["game_id"]

    espn_rows = read_csv(data / "injuries" / f"{date}.csv")   # per-game summary version
    feed = espn_feed()
    idx = name_index(data, date, feed)

    # ---- official
    official, stamp, filed = [], None, set()
    if use_official:
        body, stamp = latest_pdf(now_et)
        if body is None:
            print("  official report: not reachable; using ESPN for every team")
        else:
            try:
                official = parse_pdf(body)
            except ImportError:
                print("  official report: pdfplumber not installed; using ESPN", file=sys.stderr)
            except Exception as exc:
                print(f"  official report: could not read the PDF ({exc}); using ESPN",
                      file=sys.stderr)
            print(f"  official report {stamp:%Y-%m-%d %I:%M %p} ET: {len(official)} rows")

    today_mdy = f"{date:%m/%d/%Y}"
    off_rows, raw = [], []
    for r in official:
        if r["date"] and r["date"] != today_mdy:
            continue
        code = team_code(r["team"], r["matchup"])
        raw.append(dict(r, team_code=code or "", report=f"{stamp:%Y-%m-%d %H:%M}"))
        if not code or code not in game_of:
            continue
        if r["status"] == "NOT YET SUBMITTED":
            continue
        filed.add(code)
        if r["status"] == "Available":
            continue
        name = flip_name(r["player"])
        pid = idx.get((code, norm(name))) or idx.get(("*", norm(name)), "")
        reason = r["reason"]
        typ = reason.split(" - ", 1)[1] if " - " in reason else reason
        off_rows.append({
            "game_id": game_of[code], "team": code, "player_id": pid, "player": name,
            "status": r["status"], "type": typ, "source": "nba-official",
            "updated": f"{stamp:%Y-%m-%dT%H:%M} ET",
        })
    if raw:
        write_csv(raw, data / "injuries_official" / f"{date}.csv",
                  ["date", "time", "matchup", "team", "team_code", "player", "status",
                   "reason", "report"])

    # ---- ESPN for every team that has not filed
    esp = []
    seen = set()
    for r in espn_rows:
        if r.get("team") in filed or r.get("team") not in game_of:
            continue
        seen.add(r.get("player_id"))
        esp.append(dict(r, source="espn"))
    for pid, f in feed.items():                     # feed players the summary missed
        if pid in seen or f["team"] in filed or f["team"] not in game_of:
            continue
        esp.append({"game_id": game_of[f["team"]], "team": f["team"], "player_id": pid,
                    "player": f["player"], "status": f["status"], "type": f["type"],
                    "source": "espn-feed"})

    rows = off_rows + esp
    for r in rows:                                   # news comment, from ESPN, for everyone
        f = feed.get(r.get("player_id") or "")
        if f:
            r["note"] = f["note"]
            r.setdefault("updated", f["updated"])
            if not r.get("updated"):
                r["updated"] = f["updated"]
        txt = (f["note"] + " " + f["long"]) if f else ""
        r["restriction"] = "yes" if RESTRICTION.search(txt) else ""

    unmatched = [r["player"] for r in off_rows if not r["player_id"]]
    if unmatched:
        print(f"  no ESPN id for {len(unmatched)} official names (usually two-way players): "
              + ", ".join(unmatched[:12]))
    dropped = [f["player"] for pid, f in feed.items()
               if f["team"] in filed and f["status"].lower() == "out"
               and pid not in {r["player_id"] for r in off_rows}]
    if dropped:
        print("  ESPN has these Out but the official report does not: " + ", ".join(dropped))
    print(f"  teams on tonight's slate: {len(game_of)}, filed officially: {len(filed)}, "
          f"ESPN fallback: {len(set(game_of) - filed)}")

    if not rows and not espn_rows:
        print("  nothing from any source; leaving the injuries file as it was", file=sys.stderr)
        return False
    write_csv(rows, data / "injuries" / f"{date}.csv", COLS)
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="data")
    ap.add_argument("--date", help="run as if today were this date (YYYY-MM-DD)")
    ap.add_argument("--no-official", action="store_true", help="ESPN only")
    args = ap.parse_args()
    now = dt.datetime.now(ET)
    date = dt.date.fromisoformat(args.date) if args.date else now.date()
    print(f"injuries for {date}")
    ok = build(date, pathlib.Path(args.out), now, use_official=not args.no_official)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
