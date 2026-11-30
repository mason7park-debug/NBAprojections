"""Kalshi NBA player prop prices ("X+" markets). Public market data, no key.

  --mode probe     save raw samples of the API to data/kalshi/probe/ (for building the parser)
"""
import argparse, json, pathlib, sys, time, urllib.parse, urllib.request

BASE = "https://api.elections.kalshi.com/trade-api/v2"


def get(path, **params):
    q = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    url = f"{BASE}{path}" + (f"?{q}" if q else "")
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "nba-projections/1.0", "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(2 + attempt * 2)
                continue
            return {"_error": e.code, "_url": url, "_body": e.read()[:500].decode("utf8", "replace")}
        except Exception as e:      # network hiccup
            time.sleep(2)
            err = str(e)
    return {"_error": "failed", "_url": url, "_msg": err}


def probe(out):
    out.mkdir(parents=True, exist_ok=True)
    def save(name, obj):
        (out / f"{name}.json").write_text(json.dumps(obj, indent=1)[:400000])
    s = get("/series", category="Sports")
    nba = [x for x in s.get("series", []) if str(x.get("ticker", "")).upper().startswith("KXNBA")]
    save("series_nba", nba if nba else s)
    save("cutoff", get("/historical/cutoff"))
    for st in ("open", "settled"):
        save(f"markets_pts_{st}", get("/markets", series_ticker="KXNBAPTS", status=st, limit=50))
    ev = get("/events", series_ticker="KXNBAPTS", limit=20)
    save("events_pts", ev)
    hm = get("/historical/markets", series_ticker="KXNBAPTS", limit=20)
    save("historical_markets_pts", hm)
    ms = get("/markets", series_ticker="KXNBAPTS", status="settled", limit=5).get("markets") or hm.get("markets") or []
    if ms:
        m = ms[0]
        now = int(time.time())
        for name, path in (("candles", f"/series/KXNBAPTS/markets/{m['ticker']}/candlesticks"),
                           ("candles_hist", f"/historical/markets/{m['ticker']}/candlesticks")):
            save(name, get(path, start_ts=now - 40 * 86400, end_ts=now, period_interval=60))
        save("candles_batch", get("/markets/candlesticks", market_tickers=",".join(x["ticker"] for x in ms[:3]),
                                  start_ts=now - 40 * 86400, end_ts=now, period_interval=60))
        save("trades", get("/markets/trades", ticker=m["ticker"], limit=20))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", default="probe")
    ap.add_argument("--out", default="data/kalshi")
    a = ap.parse_args()
    if a.mode == "probe":
        probe(pathlib.Path(a.out) / "probe")
