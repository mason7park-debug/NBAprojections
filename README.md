# NBA nightly projections

Runs by itself on GitHub Actions and publishes a results page with GitHub Pages.

- **Page:** the `docs/` folder, served by GitHub Pages (Settings, Pages, branch `main`, folder `/docs`).
- **Run it by hand:** Actions tab, "NBA nightly projections", Run workflow.
- **Schedule (US Eastern):** projections at about 11:31am, 2:31pm, 5:37pm, 6:27pm and 6:41pm, plus 8:13pm and 9:43pm for late games. Grading at about 8:43am the next day. A game that has tipped keeps the numbers from the last run before tip.

## How it works

1. `scripts/fetch_espn.py` saves the slate, odds, injuries and box scores from ESPN into `data/`.
   `scripts/fetch_injuries.py` then replaces the injury list with the NBA's official injury report
   (the newest 15-minute PDF) for every team that has filed, keeps ESPN for any team that has not,
   and adds ESPN's news comment and a `restriction` flag for minutes-restriction news. The parsed
   official report is kept in `data/injuries_official/`.
2. `scripts/nightly.py project` builds everything from those files: player projections, blowout risk, simulated floors, target games and game predictions. It writes `data/projections/`, `data/gamepreds/` and `docs/data/latest.json`.
3. `scripts/nightly.py grade` compares the last slate with the final box scores and updates the all-nights record in `docs/data/grade.json`.
4. `scripts/fetch_props.py` is optional. With an `ODDS_API_KEY` secret it adds prop lines. It has not been run with a real key yet.

The model's settings are fixed constants at the top of `scripts/nightly.py`. Grading reports how they are doing and never changes them. Change them by hand, in one commit, when the record says so.

## Frozen settings and the live record

The settings were frozen on 2026-11-12 (`MODEL_VERSION` in `scripts/nightly.py`). One change was made after that, the same night, at the owner's request: last season's numbers as a starting point (version `2026-11-12b`, data in `data/prior/`). The record on the page is split in two: nights from Oct 30 to Nov 11 were replayed or projected late, and nights from Nov 12 on are live, projected before tip by the scheduled runs. Judge the model on the live nights. No setting changes until 15 live nights are graded, and a change then has to hold up on the live record as well as the replay.

One more change was made on 2026-11-18 at the owner's request, after 6 live nights: a player moved into the starting lineup now gets most of the missing starter's minutes, and the open spot goes to a player at the same position (version `2026-11-18`). It beat the old version on both the live and the earlier nights; see `logs/2026-11-18-minutes-fill.md`. Graded rows keep their `model` value, so the record can be split at that date.

Nothing here is betting advice. Floors and win chances are estimates from small samples.

## Rosters

The pregame fetch also saves every team's current ESPN roster to `data/rosters/<date>.csv`.
The model puts each player on the team that roster lists, so a traded player is projected for
his new team (with his usual minutes and rates) before he has played a game there, and his old
team stops counting on him. A player on no roster (waived or released) is not projected. The
page lists the moves under the notes. A traded player's first game skips the "back from
missing games" minutes cut, since his new team's schedule says nothing about him. Without a
roster file from the last 3 days, or with fewer than 30 teams in it, every player keeps the team
of his last game, as before.

## Starting lineups

`scripts/fetch_lineups.py` saves tonight's starters to `data/lineups/<date>.csv` (and
`docs/data/lineups.json` for the page), each team marked Expected or Confirmed. It reads NBA.com's
daily lineups feed first and Rotowire's lineups page for any team NBA.com does not have. The NBA
does not make teams post starters before tip, so most teams confirm about 30 minutes before tip and
a few only at tip.

Until a team confirms, its Expected five replaces the model's own guess (version `2026-12-30b`), except
that a player ruled out never starts: his spot goes to the usual fill-in. With fewer than 4 usable
names the model's guess stays. Turn that off with `NBA_LINEUPS_EXPECTED=off`.

Confirmed lineups (version `2026-12-04`, at the owner's request) go further. A confirmed
team starts exactly those five; a confirmed starter counts as playing even if the injury report
listed him; the fill-in starter minutes work as before; and a healthy regular starter sent to the
bench gives back the extra minutes his replacement picks up (up to 35% of his own, a first guess).
Turn it off with `NBA_LINEUPS=off`.

The **Lineup watch** workflow (`.github/workflows/lineup-watch.yml`, `scripts/lineup_watch.py`)
is started by the nightly workflow once the first open tip is under 2.5 hours away (GitHub runs its
own schedule about 10 hours late, so that is only a backup) and loops by itself: from 90 minutes before
the first open tip it checks the lineups every 5 minutes, every 3 when a tip is under 45 minutes
away. When a confirmed five differs from the five on the page, it refreshes the slate, injuries and
Kalshi prices, reruns the projections and publishes. A confirmed five that matches is saved and
shown as confirmed without a rerun. It also refreshes injuries, lines and projections whenever the page
is 30 minutes old. It stops once every game has tipped, and starts a new run of itself if it reaches
its time limit with games left. Run it by hand from the
Actions tab, or check once locally with `python scripts/lineup_watch.py --once`.

## Tests

`python -m unittest discover -s tests` (needs `pip install pdfplumber reportlab`). They cover grading
traded players, reading the official injury report, and when the lineup watch starts, refreshes and
stops. The **Tests** workflow runs them on every pull request and also tries to read tonight's real
injury report with `python scripts/fetch_injuries.py --check`, which writes nothing.

## Leans

`data/leans/<date>.csv` holds sides on posted prop lines, logged before tip and graded the next
morning (`result`: win, loss, push, void if he did not play, late if logged after tip). Two kinds:
`claude` rows are written by hand and the nightly run never changes them; `rule:<name>` rows are
written by every run from fixed rules (see `LEAN_RULES` in `scripts/nightly.py`) and frozen at tip.
The record by source, against the 52.4% needed at -110, is in `docs/data/grade.json` under `leans`
and on the page under Leans. Tracking only; nothing here feeds a projection.

## Parlays

Every run also builds combos of "X+" lines (10+ points, 6+ rebounds, 2+ threes, and so on), the
format Kalshi and Polymarket use for player props, aimed at a 1.5x and a 2x payout. Each combo's
chance is counted on the same 10,000 simulated games as the floors, so legs in the same game move
together. Legs need 24+ projected minutes, no day-to-day tag and no matchup flag against them.
Combos go to `data/parlays/<date>.csv`, are frozen at tip like leans, and are graded the next
morning; the live record is on the page under Parlays. `scripts/backtest_parlays.py` replays past
nights; the first replay is in `logs/2026-11-30-parlays.md`. Tracking only, not betting advice.

## Parlay checker

`docs/checker.js` lets you build a parlay on the page and flags what could sink it: more than two
lines above the simulated floor, players projected under 28 minutes or questionable, the riskiest
leg, and the parlay's price against its legs multiplied. Leg prices come from
`docs/data/checker.json`, written by each projection run. When no parlay price is typed in, it
assumes 5% on top of the legs plus Kalshi's 7% x P x (1 - P) fee. It changes no projection.

## Floor + soft matchup

A rule on trial. `data/floorsoft/<date>.csv` holds every Kalshi points, rebounds or assists line at or
below the simulated floor against a defense 12%+ above average for that position, asking 55 to 97 cents
with a gap of 5 cents or less (highest line per player and stat). Picks are rewritten each run until
tip and graded the next morning at the last logged ask, after the fee. Replay: +5.0% since Nov 12
(528 picks), -3.2% on Oct 30 to Nov 11 (154). The rule was fixed on 2026-12-30; judge it on games since.

## Minutes watch

The page lists players whose minutes are less certain: questionable, in their first three games back
after 8+ missed games hurt, at risk of resting on the second night of a back-to-back (sat 2+ of them: "likely to rest"
if all, "might rest" if at least half), or with a minutes limit in ESPN's note. Since model `2026-12-30` the long-injury group
also gets fewer projected minutes (x0.88, x0.88, x0.93). `NBA_LONG_RETURN=off` turns that off. See
`logs/2026-12-30-return-minutes.md`.

## Layout

```
.github/workflows/nba-data.yml   scheduled fetch (pregame + results)
scripts/fetch_espn.py            THE FETCHER -- ESPN, works from Actions
scripts/fetch_lineups.py         tonight's starters (NBA.com, then Rotowire)
scripts/lineup_watch.py          reruns projections when a confirmed lineup differs
scripts/calibrate.py             margin SD and MAE-threshold calculations
scripts/minutes_by_margin.py     per-player minutes split by final margin
scripts/fetch_nba_data.py        nba.com fetcher (blocked; kept for retry)
scripts/run_and_push.sh          local runner (unused; kept for retry)
scripts/com.mason.nbadata.plist  launchd schedule for the local runner
data/                            committed snapshots (written by Actions)
logs/                            projection logs, written before tip
```

## Data source: ESPN

`scripts/fetch_espn.py` pulls from ESPN's public endpoints. No API key, no
auth, standard library only.

**Why not stats.nba.com.** It blackholes datacenter IPs (requests time out
rather than erroring), so GitHub Actions failed on all five endpoints
2026-11-06. It was *also* unreachable from a residential connection the same
evening, so the local-runner fallback failed too. ESPN works from cloud
runners, so the fetch runs on Actions.

`scripts/fetch_nba_data.py` (nba.com) and `scripts/run_and_push.sh` +
`com.mason.nbadata.plist` (local runner) are kept for manual retry. If nba.com
becomes reachable again it restores the tracking stats ESPN lacks.

### What ESPN provides

| Need | Available | Notes |
|---|---|---|
| Season baselines | yes | 400 players, per-game and totals |
| Box scores | yes | incl. OREB/DREB split, DNP flag |
| Volume drivers | yes | FGA, 3PA, FTA, FGM, TO |
| Slate + schedule | yes | |
| Injury reports | yes | per game, with status and type |
| Spread + total | yes | DraftKings, same call as the box score |
| Rebound chances | **no** | nba.com tracking only |
| Potential assists | **no** | nba.com tracking only |

Injuries and odds arrive in the same per-game `summary` call as the box score,
so three sources collapse into one and the Odds API is not needed for spreads.

The two missing tracking fields degrade the projection model: REB falls back
to minutes x rebound rate, and AST loses its volume term entirely. See the
skill for how that changes the approach.

### Gotcha: duplicate labels

ESPN returns per-game and season-total values under the *same* short label,
and the order differs by category (in `general`, REB total comes BEFORE REB
per-game; in `offensive`, per-game comes first). Only `displayNames`
distinguishes them. Selecting on `labels` alone silently yields season totals
as per-game averages — this produced "Luka Doncic, 65 rebounds per game"
before it was fixed. Totals are preserved with a `_total` suffix.

## Schedule

GitHub Actions, twice daily:

| Cron (UTC) | ET | Mode | What |
|---|---|---|---|
| `43 13 * * *` | ~8:43am | results | previous night's box scores |
| `37 22 * * *` | ~5:37pm | pregame | slate, odds, injuries, baselines |

GitHub's scheduler slips 5-20 minutes. Run manually any time from the Actions
tab via **Run workflow**.

Exit codes: `0` clean, `1` partial fetch, `2` nothing fetched at all.

## Reading the data from an agent

```
https://raw.githubusercontent.com/<user>/nba-data/main/data/baseline/<date>.csv
```

Public repo required for unauthenticated reads.

## Open calibration questions

Two numbers in the skill are assumptions, not measurements:

- **Margin SD** (skill assumes 12). Needs to be SD of margin *around the
  closing spread*, not raw margin SD. Run
  `python scripts/calibrate.py --margin data/gamelogs/<season>.csv --spreads spreads.csv`.
- **MAE threshold vs baseline** (skill assumes 0.5). Run
  `python scripts/calibrate.py --threshold --log logs/rolling.csv` once a log
  exists. At 20 slates × 30 players the detection floor is ~0.46, so 0.5 is
  right at the edge of what's distinguishable from noise.
