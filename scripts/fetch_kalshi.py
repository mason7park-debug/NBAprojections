"""Kalshi NBA player prop prices ("X+" markets). Public market data, no key, standard library only.

  --mode live      open markets for today's slate, current ask/bid -> data/kalshi/<date>.csv
  --mode history   for --start..--end, the last hourly price before each game's tip -> data/kalshi/<date>.csv
  --mode probe     raw API samples to data/kalshi/probe/ (for checking the format)

One row per market: player, stat, line (the "X" in X+), yes_ask / yes_bid in dollars (a 0.84 ask
means 84 cents for a contract paying $1, an implied 84% chance), when that price was taken, volume,
and the result once settled. Games are matched to data/slate/<date>.csv by date and teams.
"""
import argparse, csv, datetime as dt, json, pathlib, re, sys, time, urllib.error, urllib.parse, urllib.request
from zoneinfo import ZoneInfo

BASE = "https://api.elections.kalshi.com/trade-api/v2"
ET = ZoneInfo("America/New_York")
SERIES = {"KXNBAPTS": "PTS", "KXNBAREB": "REB", "KXNBAAST": "AST", "KXNBA3PT": "3PM"}
KAL = {"GS": "GSW", "NY": "NYK", "SA": "SAS", "NO": "NOP", "UTAH": "UTA", "WSH": "WAS"}   # ESPN -> Kalshi codes
FIELDS = ["date", "game_id", "tip", "event_ticker", "ticker", "stat", "player", "line", "yes_ask", "yes_bid",
          "price_ts", "open_time", "volume", "result"]
CALLS = [0]


def get(path, **params):
    q = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    url = f"{BASE}{path}" + (f"?{q}" if q else "")
    err = ""
    for attempt in range(5):
        CALLS[0] += 1
        time.sleep(0.07)                     # stays under the public read limit
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "nba-projections/1.0", "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            err = f"HTTP {e.code}: {e.read()[:300].decode('utf8', 'replace')}"
            if e.code in (429, 500, 502, 503, 504):
                time.sleep(2 + 2 * attempt)
                continue
            break
        except Exception as e:
            err = str(e)
            time.sleep(2)
    print(f"  ! {url}: {err}", file=sys.stderr)
    return {}


def paged(path, key, **params):
    out, cursor = [], None
    while True:
        d = get(path, cursor=cursor, limit=1000, **params)
        out.extend(d.get(key) or [])
        cursor = d.get("cursor")
        if not cursor or not d.get(key):
            return out


def series_list():
    """The four player-stat series, if Kalshi has them under these tickers."""
    found = {}
    for t, stat in SERIES.items():
        d = get(f"/series/{t}")
        if d.get("series"):
            found[t] = stat
        else:
            print(f"  series {t} not found", file=sys.stderr)
    return found


def slate_games(data, date):
    p = data / "slate" / f"{date}.csv"
    if not p.exists():
        return {}
    games = {}
    for r in csv.DictReader(open(p)):
        a, h = KAL.get(r["away"], r["away"]), KAL.get(r["home"], r["home"])
        code = date.strftime("%y%b%d").upper()
        for k in (code + a + h, code + h + a):
            games[k] = r
    return games


def parse_market(m, stat):
    title = m.get("title") or m.get("no_sub_title") or ""
    mt = re.match(r"\s*(.+?):\s*(\d+)\+", title) or re.match(r"\s*(.+?):\s*(\d+)\+", m.get("no_sub_title") or "")
    if not mt:
        return None
    line = int(mt.group(2))
    if m.get("floor_strike") is not None and abs(float(m["floor_strike"]) + 0.5 - line) > 0.01:
        return None      # title and strike disagree; skip rather than guess
    return {"ticker": m["ticker"], "event_ticker": m["event_ticker"], "stat": stat, "player": mt.group(1).strip(),
            "line": line, "open_time": m.get("open_time", ""), "volume": m.get("volume_fp", m.get("volume", "")),
            "result": m.get("result", ""),
            "yes_ask": m.get("yes_ask_dollars"), "yes_bid": m.get("yes_bid_dollars")}


def event_game(event_ticker, games):
    tail = event_ticker.split("-", 1)[1] if "-" in event_ticker else ""
    return games.get(tail)


def write(rows, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    rows.sort(key=lambda r: (r["tip"], r["player"], r["stat"], int(r["line"])))
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def run_live(data, out, date):
    games = slate_games(data, date)
    if not games:
        print(f"no slate for {date}")
        return
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    path = out / f"{date}.csv"
    old = {r["ticker"]: r for r in csv.DictReader(open(path))} if path.exists() else {}
    rows = {}
    for s, stat in series_list().items():
        for m in paged("/markets", "markets", series_ticker=s, status="open"):
            g = event_game(m.get("event_ticker", ""), games)
            pm = parse_market(m, stat) if g else None
            if not pm:
                continue
            tip = g["date"]
            if tip <= now and pm["ticker"] in old:
                continue          # game under way: keep the last pregame price
            pm.update(date=str(date), game_id=g["game_id"], tip=tip, price_ts=now)
            rows[pm["ticker"]] = pm
    for t, r in old.items():          # markets that closed at tip keep their last pregame row
        if t not in rows and r["tip"] <= now:
            rows[t] = r
    write(list(rows.values()), path)
    print(f"kalshi {date}: {len(rows)} markets, {CALLS[0]} calls")


def run_history(data, out, start, end):
    ser = series_list()
    d = start
    while d <= end:
        games = slate_games(data, d)
        if not games:
            d += dt.timedelta(days=1)
            continue
        lo = dt.datetime.combine(d, dt.time(6), ET).astimezone(dt.timezone.utc)
        hi = lo + dt.timedelta(days=1, hours=6)
        rows = []
        for s, stat in ser.items():
            ms = paged("/markets", "markets", series_ticker=s, min_close_ts=int(lo.timestamp()), max_close_ts=int(hi.timestamp()))
            by_event = {}
            for m in ms:
                g = event_game(m.get("event_ticker", ""), games)
                pm = parse_market(m, stat) if g else None
                if not pm or not pm["open_time"] or pm["open_time"] >= g["date"]:
                    continue      # listed after tip (in-game market): not a pregame price
                pm.update(date=str(d), game_id=g["game_id"], tip=g["date"], yes_ask="", yes_bid="", price_ts="")
                by_event.setdefault(pm["event_ticker"], []).append(pm)
            for ev, pms in by_event.items():
                tip = dt.datetime.fromisoformat(pms[0]["tip"].replace("Z", "+00:00"))
                t0 = int(min(dt.datetime.fromisoformat(p["open_time"].replace("Z", "+00:00")) for p in pms).timestamp())
                for i in range(0, len(pms), 100):
                    chunk = pms[i:i + 100]
                    cd = get("/markets/candlesticks", market_tickers=",".join(p["ticker"] for p in chunk),
                             start_ts=t0, end_ts=int(tip.timestamp()), period_interval=60)
                    by_t = {x.get("market_ticker"): x.get("candlesticks") or [] for x in cd.get("markets", [])}
                    for p in chunk:
                        cs = [c for c in by_t.get(p["ticker"], []) if c.get("end_period_ts", 0) <= tip.timestamp()]
                        if not cs:
                            continue
                        c = max(cs, key=lambda c: c["end_period_ts"])
                        p["yes_ask"] = (c.get("yes_ask") or {}).get("close_dollars", "")
                        p["yes_bid"] = (c.get("yes_bid") or {}).get("close_dollars", "")
                        p["price_ts"] = dt.datetime.fromtimestamp(c["end_period_ts"], dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                rows.extend(p for p in pms if p["yes_ask"] not in ("", None))
        write(rows, out / f"{d}.csv")
        print(f"kalshi {d}: {len(rows)} priced pregame markets, {CALLS[0]} calls so far", flush=True)
        d += dt.timedelta(days=1)


def probe(out):
    out.mkdir(parents=True, exist_ok=True)
    print(json.dumps({t: bool(get(f"/series/{t}").get("series")) for t in SERIES}))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["live", "history", "probe"], default="live")
    ap.add_argument("--data", default="data")
    ap.add_argument("--out", default="data/kalshi")
    ap.add_argument("--date")
    ap.add_argument("--start", default="2026-10-30")
    ap.add_argument("--end")
    a = ap.parse_args()
    data, out = pathlib.Path(a.data), pathlib.Path(a.out)
    today = dt.datetime.now(ET).date()
    if a.mode == "probe":
        probe(out / "probe")
    elif a.mode == "history":
        run_history(data, out, dt.date.fromisoformat(a.start), dt.date.fromisoformat(a.end) if a.end else today - dt.timedelta(days=1))
    else:
        run_live(data, out, dt.date.fromisoformat(a.date) if a.date else today)
