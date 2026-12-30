"""
Nightly projections, floors, blowout risk and grading. No network access:
everything is read from the CSVs that fetch_espn.py committed under data/.

    python scripts/nightly.py project --date 2026-11-11
    python scripts/nightly.py grade   --date 2026-11-10

project  reads the pregame snapshot for --date (slate, odds, injuries) plus
         every box score before that date, and writes
           data/projections/<date>.csv   one row per player per stat
           docs/data/latest.json         what the results page shows
           docs/data/<date>.json         archive copy
grade    fills in what actually happened for --date and writes
           data/graded/<date>.csv
           docs/data/grade.json          last slate + all-nights record

The math in the MODEL section is the same code as the nba-projections skill.
Its constants are fixed on purpose. Grading reports how they are doing; it
never changes them. Change them by hand, in one commit, when the record says so.

Where each input comes from (all ESPN, via fetch_espn.py):
  player rates, minutes, logs   data/boxscores/*.csv (season to date)
  starters                      'starter' flag in recent box scores
  position (G / F / C)          'pos' in box scores
  defense by position           box scores, grouped by opponent and position
  area defense, pace            data/teamstats/*.csv (threes, paint, free throws)
  spread, total                 data/odds/<date>.csv
  injuries                      data/injuries/<date>.csv
  prop lines                    data/props/<date>.csv  (ESPN odds feed, via fetch_props.py)
"""

import argparse, csv, datetime as dt, json, math, os, pathlib, random, re, statistics, unicodedata
from collections import defaultdict
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")     # follows daylight saving time
STATS = ["PTS", "REB", "AST", "3PM"]
CEIL_STATS = ["PTS", "REB", "AST", "3PM", "STL", "BLK"]
BENCH_MIN = 18.0      # bench players at or above this many minutes are projected
STAR_PPG = 18.0
BUMP_PPG = 20.0
# Settings were frozen on this date. The plan: no changes until 15 live nights are graded,
# and then only changes that hold up on the live record as well as the replay.
MODEL_VERSION = "2026-12-30b"  # 2026-12-30b: expected lineups until teams confirm, blowout spread 13.5. 2026-12-30: fewer minutes in the first 3 games back from a long injury (owner's request). 2026-12-07: rebounds, assists and threes use the model alone. 2026-12-04: confirmed starting lineups. 2026-11-19: 2026-11-18 (fill-in starters, first game back) + line anchor, over-chance calibration, ceilings at 95%, floor caps, home edge 1.5
LIVE_FROM = dt.date(2026, 11, 12)     # first slate projected before tip by the scheduled runs
# Percentile used for bench players' points floors. Everyone else uses the 20th.
# The 12th held 81% of 439 bench cases on the replay; the 20th held only 74%.
FLOOR_Q_BENCH_PTS = float(os.environ.get("NBA_FLOOR_Q_BENCH", 0.12))
# Calibration (2026-11-19, replayed on 11/13 to 11/18; logs/2026-11-19-calibration.md).
# Line anchor: where a prop line exists, the projection is LINE_W x the model's expected value +
# (1 - LINE_W) x the line, and the simulated games are scaled to match. The line beat the model as a
# projection (points miss 5.05 vs 5.28), and players went over about half the time wherever the line
# sat against their recent games. 1.0 = off.
LINE_W = float(os.environ.get("NBA_LINE_W", 0.25))
# Rebounds, assists and threes use the model alone (2026-12-07). Replayed on the 23 live nights with no
# line mixed in, the model matched the line on the same players (average miss: rebounds 2.04 vs 2.04,
# assists 1.67 vs 1.67, threes 1.17 vs 1.18) and picked the right side of the line 52.3%, 54.4% and
# 54.4% of the time. Points kept the blend: the model alone missed by 5.12 against the line's 4.94.
LINE_W_OTHER = float(os.environ.get("NBA_LINE_W_OTHER", 1.0))
# Over chance: the simulation's chance of going over spread far wider than what happened (it said 27%
# where 47% went over, 64% where 56% did) and leaned under. Shrunk to a quarter of its lean, centered
# where the results were. "off" shows the raw simulation.
P_OVER_CAL = os.environ.get("NBA_P_OVER_CAL", "on")
CEIL_Q = float(os.environ.get("NBA_CEIL_Q", 0.95))      # ceiling percentile (0.90 was reached 16 to 26% of the time)
# Floors no closer than this to the expected value: tight floors for steady players were missed
# about 1 time in 4. 9 = no cap.
FLOOR_CAP = {"PTS": float(os.environ.get("NBA_FLOOR_CAP_PTS", 0.65)), "REB": float(os.environ.get("NBA_FLOOR_CAP_REB", 0.70)),
             "AST": float(os.environ.get("NBA_FLOOR_CAP_AST", 0.70)), "3PM": float(os.environ.get("NBA_FLOOR_CAP_TPM", 9))}
# Last season as a starting point. A player's per-minute rates and minutes are blended with
# last season's, counted as PRIOR_KMIN minutes and PRIOR_KG games of evidence, so the blend
# fades on its own as this season's sample grows. Team ratings for the game margin are blended
# the same way with PRIOR_TEAM_K games. Switched on 2026-11-12 after it beat the season
# average on all four stats on the replay (points miss 5.10 -> 5.05).
USE_PRIOR = os.environ.get("NBA_PRIOR", "on") == "on"
PRIOR_KMIN = 100.0
PRIOR_KG = 3.0
PRIOR_TEAM_K = 20.0
PRIOR_SEASON = "2025-26"
HOME_EDGE = float(os.environ.get("NBA_HOME_EDGE", 1.5))       # points the home team is worth (2.5 until 2026-11-19: home teams won by 1.0 on average, the model had them at 2.1)
RATE_K = float(os.environ.get("NBA_RATE_K", 10))           # team ratings are pulled toward average until about this many games
INJ_K = float(os.environ.get("NBA_INJ_K", 0.5))    # share of a missing player's scoring edge the team loses
B2B_PTS = float(os.environ.get("NBA_B2B", 1.5))    # points a team loses on the second night of a back-to-back
MIN_SD_STARTER = float(os.environ.get("NBA_MIN_SD_STARTER", 5.0))   # starters under 18 points a game (measured 5.3)
BUMP_MODE = os.environ.get("NBA_BUMP", "log")     # "log" = from each player's own games, "flat" = old +5% rule
# Matchup nudge for threes: "none", "pos" (position only) or "full" (threes allowed + position).
# "full" until 2026-11-12. On 1,232 replayed player-games neither kind of threes defense carried
# over, and dropping the nudge missed by slightly less (1.027 vs 1.030), so it is off. The nightly
# matchup check in the record shows whether that changes; pace still applies.
TPM_MATCHUP = os.environ.get("NBA_3PM_MATCHUP", "none")
BUMP_TRIGGER = 15.0   # a missing teammate scoring this much can move the others
BUMP_SHRINK = 4       # games without the teammate before the player's own numbers are trusted
MIN_SD_BENCH = float(os.environ.get("NBA_MIN_SD_BENCH", 6.0))   # bench minutes swing more than starters'
# Minutes fill (2026-11-18). A player ruled out leaves his minutes behind; before this the model
# gave them to nobody, so the fill-ins kept their usual minutes (CLE on 2026-11-14 had three
# players projected at 17 to 23 minutes who all played 34). Modes:
#   "promote"  ON. A player moved into the starting five plays PROMOTE_A + PROMOTE_B x his usual
#              minutes (fit on 148 promotions before 2026-11-12: a 16-minute player plays ~24).
#              With PROMOTE_POS "on" the open spot goes first to a player at the missing
#              starter's position. The only version that held up on both live and earlier nights.
#   "promote+" promote, then share what is left of the missing minutes by room (MIN_FILL_K)
#   "total"    scale everyone up until the team adds back to MIN_FILL_TARGET
#   "even"     share the missing minutes in proportion to usual minutes
#   "on"       share them by room to grow
#   "off"      the 2026-11-12b behavior
# Results for each: logs/2026-11-18-minutes-fill.md.
MIN_FILL = os.environ.get("NBA_MIN_FILL", "promote")
MIN_FILL_TARGET = float(os.environ.get("NBA_MIN_FILL_TARGET", 240.0))
MIN_FILL_MAX = float(os.environ.get("NBA_MIN_FILL_MAX", 1.25))
MIN_FILL_CAP = 40.0
PROMOTE_POS = os.environ.get("NBA_PROMOTE_POS", "on")   # "on": fill an open starting spot by position first
PROMOTE_HIST = os.environ.get("NBA_PROMOTE_HIST", "off")   # "on": pick the fill-in from who started when that starter sat before
PROMOTE_HIST_K = float(os.environ.get("NBA_PROMOTE_HIST_K", 2.0))   # formula counted as this many games
# Health (2026-11-18). On 11/06 to 11/17, players listed day-to-day who played got 77% of their usual
# minutes (20 games); players in their first game back after missing 1 to 3 got about 93% (115).
GTD_MIN = float(os.environ.get("NBA_GTD_MIN", 1.0))   # off: 0.85 helped minutes but not points on only 16 games; retry with more
RETURN_MIN = float(os.environ.get("NBA_RETURN_MIN", 0.93))   # ON: floors for those 92 players 79% -> 84% on the replay
# Back from a long injury (2026-12-30, owner's request). Players who missed LONG_ABSENCE or more of
# their team's games hurt played 83% of their usual minutes in game 2 back and 93% in game 3, then
# were normal by about game 5 (37 player-games). Missing 1 to 3 games showed no lasting drop, so those only
# keep RETURN_MIN above. Replayed on 36 of those games, minutes missed by 4.05 instead of 4.69 and points by 4.66 instead of 4.72 over the live
# season; only the rebounds gain is clear of luck. See logs/2026-12-30-return-minutes.md.
LONG_RETURN = os.environ.get("NBA_LONG_RETURN", "on")
LONG_ABSENCE = 8
LONG_RETURN_MULT = {1: 0.88, 2: 0.88, 3: 0.93}      # game back -> share of his projected minutes
# ESPN and the official report word these differently ("G League - Two-Way" is saved as "Two-Way").
NOT_INJURY = re.compile(r"g league|two-way|assignment|not injury|suspen|\brest\b|personal|coach|trade|not with team|ineligible", re.I)
# Second night of a back-to-back (warning only). A player is flagged when he has sat at least
# REST_MIN_SAT second nights this season, and at least half of those he could have played. The page says
# "likely to rest" when he has sat them all (sat again 9 of 13 times) and "might rest" otherwise (9 of 29).
REST_MIN_SAT = 2
# Streaks (display only, 2026-11-19): the highest ladder line a player has reached in every one of
# his last STREAK_MIN+ games. On this season's box scores, with the same rate before those games,
# a player on a streak cleared the line next time far more often (83% vs 66% for players who had
# cleared it 70 to 85% of the time before). Streaks of 10+ were cleared 89% of the time.
STREAK_MIN = 5
STREAK_REL = 0.5   # listed only when the line is at least half his season average (10+ for a 28-point scorer says little)
STREAK_LADDER = {"PTS": [10, 15, 20, 25, 30, 35, 40], "REB": [4, 6, 8, 10, 12, 14],
                 "AST": [3, 4, 6, 8, 10, 12], "3PM": [1, 2, 3, 4, 5]}
# Good spot (2026-11-21, display only): a streak is in a good spot when nothing about tonight's
# opponent is expected to pull him down. No sign of trouble counts as a good spot. Trouble is any of:
#   - the model's matchup factor cuts him SPOT_MATCHUP_MIN or more (position + area defense, as used in the projection)
#   - the defense has allowed SPOT_TOUGH or less of the league average to his position in that stat
#   - High blowout risk, which is when stars lose minutes
SPOT_MATCHUP_MIN = 0.97
SPOT_TOUGH = 0.88
# Opponent absences and rest that help a stat (same measured effects as KEY_ROLES below). Shown as pluses.
SPOT_HELPS = {"PTS": ("blocker", "stealer"), "REB": ("rebounder",), "AST": ("stealer",), "3PM": ()}
PROMOTE_A, PROMOTE_B = 17.7, 0.44   # fill-in starter minutes = A + B x usual (fit before 2026-11-12)
MIN_FILL_ROOM = float(os.environ.get("NBA_MIN_FILL_ROOM", 38.0))   # minutes where a player has no room left
MIN_FILL_K = float(os.environ.get("NBA_MIN_FILL_K", 1.0))         # share of the freed minutes handed out
# Confirmed starting lineups (2026-12-04, owner's request). scripts/fetch_lineups.py saves tonight's
# starters as Expected or Confirmed. A confirmed team starts exactly those players, and a confirmed
# starter counts as playing whatever the injury report said earlier.
LINEUPS = os.environ.get("NBA_LINEUPS", "on")
# Expected lineups (2026-12-15) stand in for the model's guess until a team confirms. They never bring
# back a player ruled out: his spot goes to the usual fill-in. Fewer than 4 usable names = keep the guess.
# On 12/05 to 12/14 they had 4.8 of 5 starters right against the model's 4.6.
LINEUPS_EXPECTED = os.environ.get("NBA_LINEUPS_EXPECTED", "on")
# Minutes added by role (2026-12-05 check: starters played 0.7 to 0.9 more than projected and bench
# players about 0.9 less, on every check since 11/12). 0 = off; see logs/2026-12-05-calibration.md.
ROLE_MIN_STARTER = float(os.environ.get("NBA_ROLE_MIN_STARTER", 0.0))
ROLE_MIN_BENCH = float(os.environ.get("NBA_ROLE_MIN_BENCH", 0.0))
# Games of defense before a matchup factor counts in full (position, then floor area). Lower = more matchup.
MATCHUP_FULL_AT = float(os.environ.get("NBA_MATCHUP_FULL_AT", 40))
ZONE_FULL_AT = float(os.environ.get("NBA_ZONE_FULL_AT", 20))
# A healthy regular starter sent to the bench gives back what the player who took his spot gains
# beyond the minutes injured teammates freed, up to this share of his usual minutes. A first guess,
# not fit on data: coach's-decision lineup changes have been rare so far.
LINEUP_BENCH_CUT = float(os.environ.get("NBA_LINEUP_BENCH_CUT", 0.35))

# ============================================================== MODEL (fixed)
SD = float(os.environ.get("NBA_SD", 13.5))   # spread of final margin around the point spread
                   # (13.0 until 2026-11-11, 15.0 until 2026-12-15. On 308 games through 12/14 margins landed
                   # 13.8 from the spread and 19% ended by 20+; 15 said 23%, 13.5 says 20%)
BLOWOUT = 20       # a blowout is a final margin of 20 or more
FLOOR = {'PTS': 0.70, 'REB': 0.60, 'AST': 0.60, '3PM': 0.50}   # flat rule
MIN_LOG_GAMES = 6  # games needed before a player's own log sets his floor
RECENT_W = 0.4     # weight on recent form when the log has enough games

def blend(season, recent):
    return season if recent is None else (1 - RECENT_W) * season + RECENT_W * recent

def phi(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))

def p_blowout(spread):
    s = abs(spread)
    return (1 - phi((BLOWOUT - s) / SD)) + (1 - phi((BLOWOUT + s) / SD))

def shrink(f, games, full_at):
    # pull a factor toward 1.0 while the sample is small
    return 1 + (f - 1) * min(1.0, games / full_at)

def cap(f):
    return max(0.85, min(1.15, f))

def zone_factor_pts(pts, tp, ft, f3, fpaint, fft):
    # weight each area of the floor by where this player's points come from
    if pts <= 0: return 1.0
    s3 = min(1.0, 3 * tp / pts)
    sft = min(1.0 - s3, ft / pts)
    s2 = max(0.0, 1 - s3 - sft)
    return s3 * f3 + s2 * fpaint + sft * fft

def matchup(stat, dvp_factor, opp_games, zone=None):
    pos = shrink(dvp_factor, opp_games, MATCHUP_FULL_AT)
    if stat in ('PTS', '3PM') and zone is not None:
        return cap(0.7 * shrink(zone, opp_games, ZONE_FULL_AT) + 0.3 * pos)
    return cap(pos)

def blowout_minutes(mpg):
    # used by the simulation, so by every floor. Deliberately cautious: see PROJ_CUT_30.
    if mpg >= 30: return mpg * 0.80
    if mpg >= 24: return mpg * 0.90
    return mpg

# Share of his usual minutes a 30+ minute player keeps in a blowout, for the projected
# numbers only (expected, normal game, blowout game). Measured at 0.86 to 0.88 on
# 2026-11-12 (123 graded and 220 season player-games). Floors keep the 0.80 above:
# with 0.87 in the simulation, star blowout floors held 71% instead of 80% on the replay.
PROJ_CUT_30 = 0.87

def projected_blowout_minutes(mpg):
    return mpg * PROJ_CUT_30 if mpg >= 30 else blowout_minutes(mpg)

def p20(values):
    v = sorted(values)
    k = 0.2 * (len(v) - 1)
    lo = int(math.floor(k)); hi = min(lo + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (k - lo)

def project(per_game, mpg, m, pace_factor, pb, stat, bump=1.0, log_rates=None, recent_rate=None, recent_min=None,
            min_scale=1.0, min_add=0.0):
    rate = blend(per_game / mpg, recent_rate)
    minutes = blend(mpg, recent_min)
    if min_scale > 1.0:
        minutes = max(minutes, min(minutes * min_scale, MIN_FILL_CAP))
    elif min_scale < 1.0:
        minutes *= min_scale
    if min_add and minutes > 0:
        minutes = max(1.0, min(minutes + min_add, MIN_FILL_CAP))
    mult = m * pace_factor * bump
    bmin = projected_blowout_minutes(minutes)
    normal = rate * minutes * mult
    blow = rate * bmin * mult
    expected = (1 - pb) * normal + pb * blow
    if log_rates is not None and len(log_rates) >= MIN_LOG_GAMES:
        floor, source = math.floor(p20(log_rates) * bmin * mult), 'log'
    else:
        floor, source = math.floor(blow * FLOOR[stat]), 'flat'
    return round(normal, 1), round(blow, 1), round(expected, 1), floor, source, round(minutes, 1)

# What a player keeps when his team LOSES by 20 or more, against a close game: share of his
# minutes, and his per-minute production. Measured on 32,022 player-games from 2024-25 and
# 2025-26, by his usual minutes. (In blowout wins players lose minutes but produce more per
# minute, so their totals barely drop: stars kept 93 to 98% of their points.)
LOSS_MIN = {"30+": 0.862, "24-30": 0.915, "15-24": 1.023}
LOSS_RATE = {"30+":   {"PTS": 0.880, "REB": 0.922, "AST": 0.888, "3PM": 0.848},
             "24-30": {"PTS": 0.940, "REB": 0.909, "AST": 0.904, "3PM": 0.889},
             "15-24": {"PTS": 0.968, "REB": 0.918, "AST": 1.000, "3PM": 0.915}}

def min_bucket(mpg):
    return "30+" if mpg >= 30 else ("24-30" if mpg >= 24 else "15-24")

SIMS = 10000
SEED = 2026
MIN_SD = 3.0                                   # night-to-night swing in minutes
CV = {'PTS': 0.30, 'REB': 0.35, 'AST': 0.40}   # used when a player has no usable log

def poisson(lam, rng):
    if lam <= 0: return 0
    limit = math.exp(-lam); k = 0; p = 1.0
    while True:
        p *= rng.random()
        if p <= limit: return k
        k += 1

def ladder_streak(games, s):
    """Highest ladder line reached in each of the last STREAK_MIN+ games: (line, streak length)."""
    vals = [g[s] for g in games]
    best = None
    for x in STREAK_LADDER[s]:
        k = 0
        for v in reversed(vals):
            if v < x:
                break
            k += 1
        if k >= STREAK_MIN:
            best = (x, k)
    return best


def long_streak(games, s, season_avg, top):
    """A longer streak at a lower ladder line than the highest one (top = (line, length)), still at least
    STREAK_REL of his season average: (line, streak length), or None. Longest first, then the higher line.
    On this season's box scores (313 cases with both), the longer, lower line was cleared next game 90% of
    the time against 73% for the highest line; each matched his season rate at that line (92% and 74%)."""
    if not top:
        return None
    vals, best = [g[s] for g in games], None
    for x in STREAK_LADDER[s]:
        if x >= top[0] or x < STREAK_REL * season_avg:
            continue
        k = 0
        for v in reversed(vals):
            if v < x:
                break
            k += 1
        if k > top[1] and (best is None or k > best[1] or (k == best[1] and x > best[0])):
            best = (x, k)
    return best

def streak_spot(stat, pos, matchup_f, dvp_f, blow_tag, opp_missing, opp_tired):
    """Is tonight's opponent likely to pull this stat down? Returns good flag, reasons against, pluses."""
    against, plus = [], []
    if matchup_f < SPOT_MATCHUP_MIN:
        against.append(f"defense cuts his projection {round((1 - matchup_f) * 100)}%")
    if dvp_f is not None and dvp_f <= SPOT_TOUGH:
        against.append(f"allows {round((1 - dvp_f) * 100)}% less {stat} to {pos}s")
    if blow_tag == "High":
        against.append("high blowout risk")
    if matchup_f >= 1.03:
        plus.append(f"defense lifts his projection {round((matchup_f - 1) * 100)}%")
    for x in opp_missing or []:
        if x["role"] in SPOT_HELPS.get(stat, ()):
            plus.append(f"opponent without {x['label']} {x['name']}")
    if opp_tired and stat == "PTS":
        plus.append("opponent on a back-to-back, he is rested")
    return {"good": not against, "against": against, "plus": plus}


def pct(sorted_vals, q):
    k = q * (len(sorted_vals) - 1)
    lo = int(math.floor(k)); hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo)

def simulate_game(home_spread, players, game_index):
    rng = random.Random(SEED + game_index)
    out = {p['name']: {s: [] for s in p['stats']} for p in players}
    blow_flags = []
    margins = []        # home team's simulated final margin, one per run
    for _ in range(SIMS):
        margin = rng.gauss(-home_spread, SD)
        blow = abs(margin) >= BLOWOUT
        blow_flags.append(blow)
        margins.append(margin)
        for p in players:
            base = blowout_minutes(p['minutes']) if blow else p['minutes']
            mins = max(0.0, rng.gauss(base, p.get('min_sd', MIN_SD)))
            for s, d in p['stats'].items():
                mean = d['rate'] * mins * d['mult']
                if s == '3PM':
                    v = poisson(mean, rng)
                else:
                    lr = d.get('log_rates')
                    if lr and len(lr) >= MIN_LOG_GAMES and sum(lr) > 0:
                        v = rng.choice(lr) / (sum(lr) / len(lr)) * mean
                    else:
                        v = max(0.0, rng.gauss(mean, CV[s] * mean))
                    v = int(v + 0.5)
                out[p['name']][s].append(v)
    simulate_game.margins = margins     # kept on the side so the return value stays as the skill has it
    return out, blow_flags

def summarize(vals, blow_flags, line=None):
    sv = sorted(vals)
    bv = sorted(v for v, b in zip(vals, blow_flags) if b)
    res = {'sim_mean': round(sum(vals) / len(vals), 1),
           'floor': int(pct(sv, 0.20)),
           'blowout_floor': int(pct(bv, 0.20)) if len(bv) >= 200 else None,
           'p_over': None}
    if line is not None:
        res['p_over'] = round(sum(1 for v in vals if v > line) / len(vals), 3)
    return res
# ========================================================== end MODEL (fixed)


def fnum(v, default=None):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default

def made(v):
    try:
        return float(str(v).split("-")[0])
    except (ValueError, IndexError):
        return 0.0

def read_csv(path):
    if not path.exists():
        return []
    with path.open(newline="") as f:
        return list(csv.DictReader(f))

def write_csv(rows, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    cols = []                      # union of keys, so rows saved by an older version still fit
    for r in rows:
        for k in r:
            if k not in cols:
                cols.append(k)
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, restval="")
        w.writeheader()
        w.writerows(rows)

def norm(name):
    """Same player, different spellings: drop accents, punctuation and suffixes."""
    n = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    n = re.sub(r"[^a-z ]", "", n)
    return " ".join(w for w in n.split() if w not in ("jr", "sr", "ii", "iii", "iv"))

def tag(spread):
    """Blowout tag by the size of the spread: over 5 is Medium, 10 and up is High. Set on the spread, not
    the percentage, so a change to SD does not move a game to another tag."""
    s = abs(spread)
    return "Low" if s <= 5 else ("Medium" if s < 10 else "High")


# ------------------------------------------------------------------- history

def fix_centers(players):
    """ESPN lists many centers as forwards (Wembanyama, Sabonis, Gafford and others).

    When a team's starting five has no listed center, the starting forward who rebounds and
    blocks the most per minute is the one playing center. A forward who fills that spot in
    at least 60% of his starts, and at least 5 times, is treated as a center everywhere."""
    def listed(p):
        return max(("G", "F", "C"), key=lambda k: sum(1 for g in p["games"] if g["pos"] == k))
    def big(p):
        mins = sum(g["MIN"] for g in p["games"])
        return (sum(g["REB"] for g in p["games"]) + 2 * sum(g["BLK"] for g in p["games"])) / mins if mins else 0.0
    pos = {pid: listed(p) for pid, p in players.items() if p["games"]}
    lineups = defaultdict(list)
    for pid, p in players.items():
        for g in p["games"]:
            if g["starter"]:
                lineups[(g["gid"], g["team"])].append(pid)
    at_five = defaultdict(int)
    for five in lineups.values():
        if any(pos[x] == "C" for x in five):
            continue
        forwards = [x for x in five if pos[x] == "F"]
        if forwards:
            at_five[max(forwards, key=lambda x: big(players[x]))] += 1
    fixed = []
    for pid, n in at_five.items():
        starts = sum(1 for g in players[pid]["games"] if g["starter"])
        if n >= 5 and n >= 0.6 * starts:
            for g in players[pid]["games"]:
                g["pos"] = "C"
            players[pid]["center_fix"] = True
            fixed.append(players[pid]["name"])
    return fixed


def load_history(data, before):
    """Every finished game before `before` (a date). Returns player and team logs."""
    players = defaultdict(lambda: {"name": None, "games": []})
    team_games = defaultdict(list)      # team -> list of that team's game rows
    allowed_pos = defaultdict(lambda: defaultdict(lambda: defaultdict(float)))  # team -> gid -> (pos,stat)
    for path in sorted((data / "teamstats").glob("*.csv")):
        d = dt.date.fromisoformat(path.stem)
        if d >= before:
            continue
        rows = read_csv(path)
        for r in rows:
            r["_date"] = d
            team_games[r["team"]].append(r)
        opp_of = {(r["game_id"], r["team"]): r["opp"] for r in rows}
        for r in read_csv(data / "boxscores" / f"{path.stem}.csv"):
            if str(r.get("dnp", "")).lower() == "true":
                continue
            mins = fnum(r.get("MIN"), 0.0)
            if not mins:
                continue
            g = {"date": d, "team": r["team"], "MIN": mins, "gid": r["game_id"],
                 "opp": opp_of.get((r["game_id"], r["team"])),
                 "PTS": fnum(r.get("PTS"), 0.0), "REB": fnum(r.get("REB"), 0.0),
                 "AST": fnum(r.get("AST"), 0.0), "3PM": made(r.get("3PT")),
                 "FTM": made(r.get("FT")),
                 "STL": fnum(r.get("STL"), 0.0), "BLK": fnum(r.get("BLK"), 0.0),
                 "starter": str(r.get("starter", "")).lower() == "true",
                 "pos": (r.get("pos") or "F")[-1] if (r.get("pos") or "") not in ("G", "F", "C") else r.get("pos")}
            p = players[r["player_id"]]
            p["name"] = r["player"]
            p["games"].append(g)
    fix_centers(players)        # before the defense-by-position tables are built
    for p in players.values():
        for g in p["games"]:
            if g["opp"]:
                for s in STATS:
                    allowed_pos[g["opp"]][g["gid"]][(g["pos"], s)] += g[s]
    return players, team_games, allowed_pos


def team_tables(team_games, allowed_pos):
    """Per-team defense and pace, each already divided by league average."""
    def poss(r):
        v = [fnum(r.get(k)) for k in ("FGA", "OREB", "TOV", "FTA")]
        return None if None in v else v[0] - v[1] + v[2] + 0.44 * v[3]

    by_game = {(r["game_id"], r["team"]): r for rows in team_games.values() for r in rows}
    raw = {}
    for team, rows in team_games.items():
        allow = defaultdict(list); pace = []; pf = 0.0; pa = 0.0
        for r in rows:
            o = by_game.get((r["game_id"], r["opp"]))
            if not o:
                continue
            for s in CEIL_STATS + ["FTM", "PAINT"]:
                v = fnum(o.get(s))
                if v is not None:
                    allow[s].append(v)
            a, b = poss(r), poss(o)
            if a is not None and b is not None:
                pace.append((a + b) / 2)
                pf += fnum(r.get("PTS"), 0.0); pa += fnum(o.get("PTS"), 0.0)
        raw[team] = {"games": len(rows),
                     "allow": {s: statistics.mean(v) for s, v in allow.items() if v},
                     "pace": statistics.mean(pace) if pace else None,
                     "off": pf / sum(pace) if pace else None,      # points per possession
                     "def": pa / sum(pace) if pace else None}
    lg = {}
    for s in CEIL_STATS + ["FTM", "PAINT"]:
        vals = [t["allow"][s] for t in raw.values() if s in t["allow"]]
        lg[s] = statistics.mean(vals) if vals else None
    paces = [t["pace"] for t in raw.values() if t["pace"]]
    lg_pace = statistics.mean(paces) if paces else None

    # defense vs position: per game allowed to each position group
    dvp_raw = defaultdict(dict)
    for team, games in allowed_pos.items():
        n = len(games)
        for pos in ("G", "F", "C"):
            for s in STATS:
                dvp_raw[team][(pos, s)] = sum(g.get((pos, s), 0.0) for g in games.values()) / n
    dvp = defaultdict(dict)
    for key in [(p, s) for p in ("G", "F", "C") for s in STATS]:
        vals = [dvp_raw[t][key] for t in dvp_raw]
        avg = statistics.mean(vals) if vals else 0
        for t in dvp_raw:
            dvp[t][key] = dvp_raw[t][key] / avg if avg else 1.0
    offs = [t["off"] for t in raw.values() if t["off"]]
    lg["PPP"] = statistics.mean(offs) if offs else None
    return raw, lg, lg_pace, dvp


def fair_line(p):
    """Win chance as a no-fee moneyline."""
    p = max(0.01, min(0.99, p))
    return int(round(-100 * p / (1 - p))) if p >= 0.5 else int(round(100 * (1 - p) / p))


def team_absences(team, by_team, out_ids, gtd_ids, team_games, date):
    """Scoring a team is missing tonight: rotation players who are Out or have not played lately.

    A player's edge is what he scores beyond an average teammate in the same minutes.
    It is scaled by the share of team games he played, because the team's season
    numbers already include the games he missed."""
    rows = team_games.get(team, [])
    days = sorted({r["_date"] for r in rows})
    if not days:
        return 0.0, []
    cutoff = days[-4:][0]
    ppm = statistics.mean(fnum(r["PTS"], 0.0) for r in rows) / 240.0
    lost, names = 0.0, []
    for pid, pr in by_team.get(team, []):
        missing = pid in out_ids or (pr["last_date"] < cutoff and pid not in gtd_ids)
        if not missing or pr["gp"] < 3 or pr["mpg"] < 15:
            continue
        edge = max(0.0, pr["PTS"] - pr["mpg"] * ppm) * min(1.0, pr["gp"] / len(days))
        if edge > 0:
            lost += edge
            names.append(pr["name"])
    return lost, names


# Absences that change the OTHER team's night. Measured on 2024-25 and 2025-26, each team
# against itself: steals leader out -> opponent +1.6 points; top rebounder out -> opponent
# +1.8 rebounds and +2.2 paint points; shot blocker out -> opponent +1.8 paint points; lead
# playmaker out -> about one fewer possession for both teams. Notes only: no number changes.
KEY_ROLES = (("rebounder", "top rebounder", lambda pr: pr["REB"] >= 9 and pr["mpg"] >= 26),
             ("blocker", "shot blocker", lambda pr: pr["BLK"] >= 1.4 and pr["mpg"] >= 24),
             ("stealer", "steals leader", lambda pr: pr["STL"] >= 1.5 and pr["mpg"] >= 26),
             ("playmaker", "lead playmaker", lambda pr: pr["AST"] >= 7 and pr["mpg"] >= 28))


def key_absences(team, by_team, out_ids, gtd_ids, team_games):
    days = sorted({r["_date"] for r in team_games.get(team, [])})
    if not days:
        return []
    cutoff = days[-4:][0]
    out = []
    for pid, pr in by_team.get(team, []):
        missing = pid in out_ids or (pr["last_date"] < cutoff and pid not in gtd_ids)
        if not missing or pr["gp"] < 5:
            continue
        for key, label, test in KEY_ROLES:
            if test(pr):
                out.append({"role": key, "label": label, "name": pr["name"]})
    return out


def on_back_to_back(team, team_games, date):
    return any(r["_date"] == date - dt.timedelta(days=1) for r in team_games.get(team, []))


def injury_days(data, before):
    """player id -> dates he was listed out hurt (not resting, suspended, or in the G League)."""
    out = defaultdict(set)
    for p in sorted((data / "injuries").glob("????-??-??.csv")):
        d = dt.date.fromisoformat(p.stem)
        if d >= before:
            continue
        for r in read_csv(p):
            if (r.get("status") or "").strip().lower() in ("out", "doubtful") and not NOT_INJURY.search(r.get("type") or ""):
                out[r["player_id"]].add(d)
    return out


def return_status(games, team, team_games, hurt):
    """{"missed", "game"}: team games his last injury absence cost him and which game back tonight is.
    None when he has not missed any, or the gap was not an injury or came with a change of team."""
    played = {g["date"] for g in games}
    days = sorted({r["_date"] for r in team_games.get(team, [])})
    i = len(days) - 1
    while i >= 0 and days[i] in played:
        i -= 1
    back = len(days) - 1 - i
    end = i
    while i >= 0 and days[i] not in played:
        i -= 1
    gap = days[i + 1:end + 1]
    if not gap or not hurt.intersection(gap) or any(gap[0] <= g["date"] <= gap[-1] for g in games):
        return None
    if any(g["team"] != team for g in games if g["date"] > gap[0]) or (games and games[-1]["team"] != team):
        return None
    return {"missed": len(gap), "game": back + 1}


def second_nights(games, team, team_games):
    """[sat, chances]: back-to-backs where he played the first night, and how many second nights he sat."""
    played = {g["date"] for g in games if g["team"] == team}
    days = {r["_date"] for r in team_games.get(team, [])}
    ch = [d + dt.timedelta(days=1) for d in played if d + dt.timedelta(days=1) in days]
    return [sum(1 for d in ch if d not in played), len(ch)]


def load_prior(data):
    """Last season's per-minute rates, minutes and team scoring, or empty if switched off."""
    if not USE_PRIOR:
        return {}, {}
    players = {}
    for r in read_csv(data / "prior" / f"players_{PRIOR_SEASON}.csv"):
        m, gp = fnum(r["minutes"], 0.0), fnum(r["gp"], 0.0)
        if m >= 300 and gp >= 1:
            players[r["player_id"]] = {"gp": gp, "mpg": m / gp,
                                       "rate": {"PTS": fnum(r["pts"], 0.0) / m, "REB": fnum(r["reb"], 0.0) / m,
                                                "AST": fnum(r["ast"], 0.0) / m, "3PM": fnum(r["tpm"], 0.0) / m}}
    t = read_csv(data / "prior" / f"teams_{PRIOR_SEASON}.csv")
    teams = {}
    if t:
        mf = statistics.mean(fnum(r["pts_for"]) for r in t); ma = statistics.mean(fnum(r["pts_against"]) for r in t)
        teams = {r["team"]: {"off": fnum(r["pts_for"]) / mf, "def": fnum(r["pts_against"]) / ma} for r in t}
    return players, teams


def game_prediction(home, away, raw, lg, lg_pace, spread, total, home_minus=0.0, away_minus=0.0, prior=None):
    """Projected score and win chance from team scoring and defense per possession."""
    h, a, L = raw.get(home), raw.get(away), lg.get("PPP")
    if not h or not a or not L or not lg_pace or not all((h["off"], h["def"], a["off"], a["def"], h["pace"], a["pace"])):
        return None
    def r(t, k, avg):
        return avg + (t[k] - avg) * t["games"] / (t["games"] + RATE_K)
    poss = r(h, "pace", lg_pace) * r(a, "pace", lg_pace) / lg_pace
    hp = poss * r(h, "off", L) * r(a, "def", L) / L + HOME_EDGE / 2 - home_minus
    ap = poss * r(a, "off", L) * r(h, "def", L) / L - HOME_EDGE / 2 - away_minus
    if prior and home in prior and away in prior:
        # the margin leans on last season's team strength; the total stays on this season's scoring
        def rp(team, t, k):
            return (t[k] * t["games"] + PRIOR_TEAM_K * L * prior[team][k]) / (t["games"] + PRIOR_TEAM_K)
        m2 = (poss * rp(home, h, "off") * rp(away, a, "def") / L + HOME_EDGE / 2 - home_minus) \
            - (poss * rp(away, a, "off") * rp(home, h, "def") / L - HOME_EDGE / 2 - away_minus)
        tot = hp + ap
        hp, ap = (tot + m2) / 2, (tot - m2) / 2
    pw = phi((hp - ap) / SD)
    out = {"home_pts": round(hp, 1), "away_pts": round(ap, 1), "margin": round(hp - ap, 1),
           "total": round(hp + ap, 1), "home_win": round(pw, 3),
           "home_ml": fair_line(pw), "away_ml": fair_line(1 - pw),
           "market_home_win": round(phi(-spread / SD), 3) if spread is not None else None,
           "market_home_pts": None, "market_away_pts": None}
    if spread is not None and total is not None:
        out["market_home_pts"] = round((total - spread) / 2, 1)
        out["market_away_pts"] = round((total + spread) / 2, 1)
    return out


def player_profile(p):
    g = p["games"]
    n = len(g)
    mpg = sum(x["MIN"] for x in g) / n
    prof = {"name": p["name"], "gp": n, "mpg": mpg, "team": g[-1]["team"],
            "pos": max(("G", "F", "C"), key=lambda k: sum(1 for x in g if x["pos"] == k)),
            "last_date": g[-1]["date"],
            "start_share": sum(1 for x in g[-5:] if x["starter"]) / len(g[-5:]),
            "FTM": sum(x["FTM"] for x in g) / n,
            "STL": sum(x["STL"] for x in g) / n, "BLK": sum(x["BLK"] for x in g) / n}
    for s in STATS:
        prof[s] = sum(x[s] for x in g) / n
    last5 = g[-5:]
    prof["recent_min"] = sum(x["MIN"] for x in last5) / len(last5) if len(last5) >= 3 else None
    q = [x for x in g if x["MIN"] >= 15]
    last10 = q[-10:]
    prof["log_rates"] = {s: [x[s] / x["MIN"] for x in q] for s in STATS}
    tot_min = sum(x["MIN"] for x in last10)
    prof["recent_rate"] = ({s: sum(x[s] for x in last10) / tot_min for s in STATS}
                           if len(last10) >= 5 and tot_min else None)
    return prof


# ------------------------------------------------------------------- project

def write_checker_prices(date, docs, games_out, kalshi, run_utc, run_time_et):
    """Kalshi asks for the page's parlay checker: player id -> stat -> line -> ask."""
    prices = {}
    for g in games_out:
        for t in g["teams"]:
            for p in t["players"]:
                rows = {s: {str(n): q["ask"] for n, q in sorted(kalshi.get((norm(p["name"]), s), {}).items())} for s in p["stats"]}
                rows = {s: v for s, v in rows.items() if v}
                if rows:
                    prices[p["id"]] = rows
    out = {"date": str(date), "run_utc": run_utc, "updated_et": run_time_et, "prices": prices}
    (docs / "data" / "checker.json").write_text(json.dumps(out, separators=(",", ":")))
    return len(prices)


def write_no_games(date, data, docs):
    """Point the page at an empty slate. Only latest.json is written, so the dated
    files, the record and grading never see a no-game day."""
    nxt = None
    p = data / "no_games" / f"{date}.json"
    if p.exists():
        try:
            nxt = json.loads(p.read_text()).get("next")
        except ValueError:
            nxt = None
    # The page shows this slate's full report on a no-game day.
    past = sorted(f.stem for f in (docs / "data").glob("????-??-??.json") if f.stem < str(date))
    payload = {
        "date": str(date), "no_games": True, "next": nxt, "last_slate": past[-1] if past else None, "games": [],
        "run_time_et": dt.datetime.now(ET).strftime("%Y-%m-%d %I:%M %p ET"),
        "run_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "model": MODEL_VERSION,
    }
    (docs / "data").mkdir(parents=True, exist_ok=True)
    (docs / "data" / "latest.json").write_text(json.dumps(payload, separators=(",", ":")))
    print(f"wrote no-games page for {date}" + (f" (next slate {nxt['date']})" if nxt else ""))



def apply_rosters(profs, data, date):
    """Put each player on the team ESPN lists him on today, so a traded player is projected
    for his new team before he has played for it. A player on no roster (waived, released)
    is dropped. Uses the newest data/rosters file from the last 3 days; without one, or with
    fewer than 30 teams in it, every player keeps the team of his last game."""
    files = sorted(f for f in (data / "rosters").glob("????-??-??.csv")
                   if str(date) >= f.stem >= str(dt.date.fromisoformat(str(date)) - dt.timedelta(days=3)))
    if not files:
        return []
    rows = read_csv(files[-1])
    if len({r["team"] for r in rows}) < 30:
        return []
    team_of = {r["player_id"]: r["team"] for r in rows}
    moved, gone = [], []
    for pid in list(profs):
        pr = profs[pid]
        now = team_of.get(pid)
        if now is None:
            gone.append(f"{pr['name']} ({pr['team']})")
            del profs[pid]
        elif now != pr["team"]:
            pr["traded_from"] = pr["team"]
            pr["team"] = now
            moved.append(f"{pr['name']} {pr['traded_from']} to {now}")
    notes = []
    if moved:
        notes.append("Roster moves since their last game: " + ", ".join(sorted(moved)) + ".")
    if gone:
        print("not on any roster, not projected: " + ", ".join(sorted(gone)))
    return notes

def run_project(date, data, docs, now=None, lock=True):
    slate = read_csv(data / "slate" / f"{date}.csv")
    if not slate:
        print(f"no games found for {date}; nothing to project")
        if lock:    # live run for today, not a replay: tell the page there are no games
            write_no_games(date, data, docs)
        return
    odds = {r["game_id"]: r for r in read_csv(data / "odds" / f"{date}.csv")}
    inj = read_csv(data / "injuries" / f"{date}.csv")
    # Only these statuses mean "might play". Anything else on the report (Out, Suspension,
    # and any status not seen before) is treated as not playing.
    maybe = ("day-to-day", "questionable", "probable", "game time decision", "gtd")
    gtd_ids = {r["player_id"] for r in inj if (r.get("status") or "").strip().lower() in maybe}
    out_ids = {r["player_id"] for r in inj} - gtd_ids
    limits = {r["player_id"]: r.get("note") or "" for r in inj if r["player_id"] in gtd_ids and r.get("restriction") == "yes"}
    hurt_days = injury_days(data, date)
    lines = {}      # prop lines, matched by ESPN player id when the file has one, by name otherwise
    for r in read_csv(data / "props" / f"{date}.csv"):
        v = fnum(r.get("line"))
        if v is None:
            continue
        if r.get("player_id"):
            lines[(r["player_id"], r["stat"])] = v
        if r.get("player"):
            lines[(norm(r["player"]), r["stat"])] = v

    kalshi = load_kalshi(data, date)
    players, team_games, allowed_pos = load_history(data, date)
    chaos = chaos_table(data, date)
    raw, lg, lg_pace, dvp = team_tables(team_games, allowed_pos)
    profs = {pid: player_profile(p) for pid, p in players.items() if p["games"]}
    prior_players, prior_teams = load_prior(data)
    for pid, pr in profs.items():       # "a_" values are what the projection uses; raw season averages stay as they are
        pri = prior_players.get(pid)
        pr["a_mpg"] = ((pr["mpg"] * pr["gp"] + PRIOR_KG * pri["mpg"]) / (pr["gp"] + PRIOR_KG)
                       if pri and pri["gp"] >= 20 else pr["mpg"])
        for s in STATS:
            rate = pr[s] / pr["mpg"]
            if pri:
                rate = (pr[s] * pr["gp"] + PRIOR_KMIN * pri["rate"][s]) / (pr["mpg"] * pr["gp"] + PRIOR_KMIN)
            pr["a_" + s] = rate * pr["a_mpg"]
    roster_notes = apply_rosters(profs, data, date)
    by_team = defaultdict(list)
    for pid, pr in profs.items():
        by_team[pr["team"]].append((pid, pr))

    promo_hist = {}      # player -> his minutes in earlier starts while tonight's missing starter sat

    # Confirmed or expected lineups: team -> the ESPN ids of the starters we have history for, plus any we do not
    confirmed, lineup_notes = {}, []
    if LINEUPS == "on":
        lu, lu_status = defaultdict(list), {}
        for r in read_csv(data / "lineups" / f"{date}.csv"):
            if r.get("status") == "Confirmed" or (r.get("status") == "Expected" and LINEUPS_EXPECTED == "on"):
                lu[r["team"]].append(r["player"])
                lu_status[r["team"]] = r["status"].lower()
        out_names = {norm(r.get("player")) for r in inj if r.get("player_id") in out_ids}
        for team, names in lu.items():
            known = {norm(pr["name"]): pid for pid, pr in by_team.get(team, [])}
            last = defaultdict(list)    # "Herb Jones" vs "Herbert Jones": same team, same last name, same initial
            for pid, pr in by_team.get(team, []):
                w = norm(pr["name"]).split()
                if w:
                    last[(w[0][:1], w[-1])].append(pid)

            def match(n):
                if norm(n) in known:
                    return known[norm(n)]
                w = norm(n).split()
                hit = last.get((w[0][:1], w[-1])) if w else None
                return hit[0] if hit and len(hit) == 1 else None
            ids = [match(n) for n in names if match(n)]
            unknown = sorted(n for n in names if not match(n))
            if lu_status[team] == "expected":
                ids = [i for i in ids if i not in out_ids]
                unknown = [n for n in unknown if norm(n) not in out_names]
                if len(ids) < 4:
                    continue                    # not enough to go on: keep the model's guess
            confirmed[team] = {"ids": ids, "unknown": unknown, "status": lu_status[team]}
            if lu_status[team] == "confirmed":
                out_ids.difference_update(ids)      # starting tonight, so playing
                gtd_ids.difference_update(ids)
            if confirmed[team]["unknown"]:
                lineup_notes.append(f"{team}: {lu_status[team]} starter(s) with no games on file, not projected: "
                             + ", ".join(confirmed[team]["unknown"]) + ".")

    def returning(pid, team):
        return return_status(players[pid]["games"], team, team_games, hurt_days.get(pid, set()))

    def health_mult(pid, pr, team):
        """Fewer minutes for a player listed day-to-day, or in his first game back after missing a few."""
        f = 1.0
        if pid in gtd_ids:
            f *= GTD_MIN
        days = sorted({r["_date"] for r in team_games.get(team, [])})
        missed = sum(1 for d_ in days if d_ > pr["last_date"])
        if 1 <= missed <= 3 and not pr.get("traded_from"):     # new team's dates say nothing about a traded player
            f *= RETURN_MIN
        rs = returning(pid, team)
        if LONG_RETURN == "on" and rs and rs["missed"] >= LONG_ABSENCE:
            f *= LONG_RETURN_MULT.get(rs["game"], 1.0)
        return f

    def available(team):
        recent_dates = sorted({r["_date"] for r in team_games.get(team, [])})[-4:]
        cutoff = recent_dates[0] if recent_dates else date
        cands = []
        for pid, pr in by_team.get(team, []):
            if pid in out_ids:
                continue
            if pr["last_date"] < cutoff and pid not in gtd_ids:
                continue          # has not played lately and is not on the report
            cands.append((pid, pr))
        return cands

    def min_scale(team, starters=()):
        """Per player: how much to stretch his minutes to cover teammates ruled out tonight."""
        if MIN_FILL == "off":
            return {}
        if MIN_FILL in ("promote", "promote+"):
            return promote_scale(team, starters)
        cands = available(team)
        usual = {pid: blend(pr["a_mpg"], pr["recent_min"]) for pid, pr in cands}
        have = sum(usual.values())
        if not have:
            return {}
        if MIN_FILL == "total":
            f = min(MIN_FILL_MAX, max(1.0, MIN_FILL_TARGET / have))
            return {pid: f for pid in usual}
        # the minutes of players ruled out who were still in the rotation in the team's last
        # 4 games; a longer absence is already in his teammates' recent minutes
        days = sorted({r["_date"] for r in team_games.get(team, [])})[-4:]
        cutoff = days[0] if days else date
        freed = MIN_FILL_K * sum(blend(pr["a_mpg"], pr["recent_min"]) for pid, pr in by_team.get(team, [])
                                 if pid in out_ids and pr["last_date"] >= cutoff and pr["gp"] >= 3)
        if not freed:
            return {}
        if MIN_FILL == "even":
            f = min(MIN_FILL_MAX, (have + freed) / have)
            return {pid: f for pid in usual}
        # "on": shared by room to grow, so a 20-minute player takes far more than a 35-minute star
        room = {pid: m * max(0.0, MIN_FILL_ROOM - m) for pid, m in usual.items()}
        tot = sum(room.values())
        if not tot:
            return {}
        return {pid: min(MIN_FILL_MAX, (m + freed * room[pid] / tot) / m) if m else 1.0
                for pid, m in usual.items()}

    def promote_scale(team, starters):
        """A player moved into the starting five takes most of the missing starter's minutes:
        PROMOTE_A + PROMOTE_B x his usual minutes (fit on 148 promotions before 2026-11-12).
        "promote+" also shares what the missing players leave beyond that by room to grow."""
        usual = {pid: blend(pr["a_mpg"], pr["recent_min"]) for pid, pr in available(team)}
        out = {}
        gained = 0.0
        for pid, pr in starters:
            m = usual.get(pid)
            if pr["start_share"] < 0.5 and m:
                new = PROMOTE_A + PROMOTE_B * m
                h = promo_hist.get(pid) if PROMOTE_HIST == "on" else None
                if h:   # his own minutes as a fill-in starter, trusted more as the games add up
                    new = (sum(h) + PROMOTE_HIST_K * new) / (len(h) + PROMOTE_HIST_K)
                new = min(MIN_FILL_CAP, max(m, new))
                out[pid] = new / m
                gained += new - m
        if MIN_FILL == "promote+":
            days = sorted({r["_date"] for r in team_games.get(team, [])})[-4:]
            cutoff = days[0] if days else date
            freed = MIN_FILL_K * sum(blend(pr["a_mpg"], pr["recent_min"]) for pid, pr in by_team.get(team, [])
                                     if pid in out_ids and pr["last_date"] >= cutoff and pr["gp"] >= 3)
            left = max(0.0, freed - gained)
            room = {pid: m * max(0.0, MIN_FILL_ROOM - m) for pid, m in usual.items() if pid not in out}
            tot = sum(room.values())
            if left and tot:
                for pid, r in room.items():
                    m = usual[pid]
                    out[pid] = min(MIN_FILL_MAX, (m + left * r / tot) / m) if m else 1.0
        return out

    def pool(team):
        cands = available(team)
        c = confirmed.get(team)
        if c and len(c["ids"]) >= 4:
            have = {pid for pid, _ in cands}
            cands += [(pid, pr) for pid, pr in by_team.get(team, []) if pid in c["ids"] and pid not in have]
            starters = sorted([x for x in cands if x[0] in c["ids"]], key=lambda x: -x[1]["mpg"])
            sid = {x[0] for x in starters}
            bench = sorted([x for x in cands if x[0] not in sid and x[1]["mpg"] >= BENCH_MIN and x[1]["gp"] >= 3],
                           key=lambda x: -x[1]["mpg"])
            if len(starters) + len(c["unknown"]) >= 5 or c["status"] == "confirmed":
                return starters, bench
            # one of the expected five is ruled out: fill his spot below, the usual way
        else:
            starters = sorted([c for c in cands if c[1]["start_share"] >= 0.5],
                              key=lambda c: (-c[1]["start_share"], -c[1]["mpg"]))[:5]
        sid = {c[0] for c in starters}
        if len(starters) < 5:      # fill open spots with the heaviest-minute players left
            rest = sorted([c for c in cands if c[0] not in sid and c[1]["gp"] >= 3],
                          key=lambda c: (-c[1]["start_share"], -c[1]["recent_min"] if c[1]["recent_min"] else -c[1]["mpg"]))
            if PROMOTE_POS == "on":
                # like for like: each open spot goes first to a player at the missing starter's position
                days = sorted({r["_date"] for r in team_games.get(team, [])})[-4:]
                cut = days[0] if days else date
                gone = sorted([(pid, pr) for pid, pr in by_team.get(team, [])
                               if pid in out_ids and pr["start_share"] >= 0.5 and pr["last_date"] >= cut],
                              key=lambda c: -c[1]["mpg"])
                all_days = {r["_date"] for r in team_games.get(team, [])}
                for gid_, g in gone[:5 - len(starters)]:
                    pick = None
                    if PROMOTE_HIST == "on":
                        # who started when this player sat out earlier this season
                        away = all_days - {x["date"] for x in players[gid_]["games"] if x["team"] == team}
                        best, best_n = None, 0
                        for c in rest:
                            if c[0] in sid:
                                continue
                            mins = [x["MIN"] for x in players[c[0]]["games"]
                                    if x["team"] == team and x["starter"] and x["date"] in away]
                            if len(mins) > best_n:
                                best, best_n = c, len(mins)
                                promo_hist[c[0]] = mins
                        pick = best
                    if pick is None:
                        pick = next((c for c in rest if c[1]["pos"] == g["pos"] and c[0] not in sid), None)
                    if pick:
                        starters.append(pick); sid.add(pick[0])
                rest = [c for c in rest if c[0] not in sid]
            starters += rest[:5 - len(starters)]
            sid = {c[0] for c in starters}
        bench = sorted([c for c in cands if c[0] not in sid and c[1]["mpg"] >= BENCH_MIN and c[1]["gp"] >= 3],
                       key=lambda c: -c[1]["mpg"])
        return starters, bench

    def lineup_trim(team, starters, fill):
        """Confirmed or expected lineup only: a healthy regular starter moved to the bench gives back the minutes
        the player who took his spot gained beyond what injured teammates freed up."""
        if team not in confirmed:
            return fill
        sid = {pid for pid, _ in starters}
        cands = available(team)
        usual = {pid: blend(pr["a_mpg"], pr["recent_min"]) for pid, pr in cands}
        demoted = [pid for pid, pr in cands if pr["start_share"] >= 0.5 and pid not in sid and usual.get(pid)]
        if not demoted:
            return fill
        gained = sum((fill.get(pid, 1.0) - 1.0) * usual.get(pid, 0.0) for pid, pr in starters if pr["start_share"] < 0.5)
        days = sorted({r["_date"] for r in team_games.get(team, [])})[-4:]
        cutoff = days[0] if days else date
        freed = MIN_FILL_K * sum(blend(pr["a_mpg"], pr["recent_min"]) for pid, pr in by_team.get(team, [])
                                 if pid in out_ids and pr["last_date"] >= cutoff and pr["gp"] >= 3)
        extra = max(0.0, gained - freed)
        out = dict(fill)
        for pid in demoted:
            m = usual[pid]
            cut = min(extra / len(demoted), LINEUP_BENCH_CUT * m)
            out[pid] = out.get(pid, 1.0) * (m - cut) / m
        return out

    def lineup_info(team, starters):
        """For the page: what the confirmed or expected lineup changed from the usual starting five."""
        c = confirmed.get(team)
        if not c:
            return None
        sid = {pid for pid, _ in starters}
        return {"status": c["status"],
                "new": [pr["name"] for pid, pr in starters if pr["start_share"] < 0.5],
                "benched": [pr["name"] for pid, pr in available(team) if pr["start_share"] >= 0.5 and pid not in sid],
                "unknown": c["unknown"]}

    def out_scorers(team):
        """Scorers this team is missing tonight: on the report as Out, or not seen lately."""
        days = sorted({r["_date"] for r in team_games.get(team, [])})
        cutoff = days[-4:][0] if days else date
        trigger = BUMP_PPG if BUMP_MODE == "flat" else BUMP_TRIGGER
        res = []
        for pid, pr in by_team.get(team, []):
            missing = pid in out_ids or (BUMP_MODE != "flat" and pr["last_date"] < cutoff and pid not in gtd_ids)
            if missing and pr["PTS"] >= trigger and pr["gp"] >= 3:
                share = min(1.0, pr["gp"] / max(1, len(days)))
                res.append((pid, pr, share))
        return res

    def teammate_bump(pid, team, outs, stat):
        """How this player's per-minute rate changes without the missing teammates.

        Compared with his season rate, which already includes any games the teammate
        missed, so a long absence is not counted twice. With few such games the number
        is pulled toward a small default lift."""
        if BUMP_MODE == "flat":
            return min(1.10, 1.0 + 0.05 * len(outs))
        mine = [g for g in players[pid]["games"] if g["MIN"] >= 15 and g["team"] == team]
        tot_min = sum(g["MIN"] for g in mine)
        base = sum(g[stat] for g in mine) / tot_min if tot_min else 0.0
        b = 1.0
        for opid, opr, share in outs:
            prior = 1.0 + (0.05 if opr["PTS"] >= BUMP_PPG else 0.03) * share
            seen = {g["date"] for g in players[opid]["games"]}
            wo = [g for g in mine if g["date"] not in seen]
            wmin = sum(g["MIN"] for g in wo)
            # points only: assists without a teammate were too noisy to beat the default on the replay
            if stat == "PTS" and len(mine) >= 5 and wo and wmin and base > 0:
                ratio = (sum(g[stat] for g in wo) / wmin) / base
                b *= prior + (ratio - prior) * len(wo) / (len(wo) + BUMP_SHRINK)
            else:
                b *= prior
        return max(0.90, min(1.25, b))

    games_out, proj_rows, notes, pred_rows = [], [], [], []
    playing = {t for g in slate for t in (g["home"], g["away"])}
    official = {r.get("team") for r in inj if r.get("source") == "nba-official"} & playing
    notes += lineup_notes + roster_notes
    slate = sorted(slate, key=lambda r: (r["date"], r["game_id"]))

    # Lock at tip: a game that has started keeps the numbers from the last run before it tipped.
    now = now or dt.datetime.now(dt.timezone.utc)
    old_games, old_rows, old_preds = {}, defaultdict(list), {}
    prev = docs / "data" / f"{date}.json"
    if lock and prev.exists():
        try:
            old_games = {g["game_id"]: g for g in json.loads(prev.read_text())["games"]}
        except (ValueError, KeyError):
            old_games = {}
        for r in read_csv(data / "projections" / f"{date}.csv"):
            old_rows[r["game_id"]].append(r)
        old_preds = {r["game_id"]: r for r in read_csv(data / "gamepreds" / f"{date}.csv")}

    def dvp_block(opp):
        """What this defense has allowed to each position so far, against the league average (raw)."""
        return {pos: {s: round(dvp.get(opp, {}).get((pos, s), 1.0), 3) for s in STATS} for pos in ("G", "F", "C")}

    def tip_of(g):
        return dt.datetime.fromisoformat(g["date"].replace("Z", "+00:00"))

    parlay_legs = []
    for gi, g in enumerate(slate):
        home, away, gid = g["home"], g["away"], g["game_id"]
        started = lock and tip_of(g) <= now
        if started and gid in old_games and old_rows.get(gid):
            kept = old_games[gid]
            kept["locked"] = True
            if not kept.get("pred"):     # saved before game predictions existed; uses pre-date history only
                kept["pred"] = game_prediction(home, away, raw, lg, lg_pace, kept.get("spread"), kept.get("total"),
                                               prior=prior_teams)
                if kept["pred"]:
                    old_preds[gid] = dict({"date": str(date), "game_id": gid, "home": home, "away": away,
                                           "spread": kept.get("spread"), "market_total": kept.get("total")}, **kept["pred"])
            for tb in kept.get("teams", []):   # descriptive only; saved numbers are not touched
                if "dvp" not in tb:
                    tb["dvp"] = dvp_block(tb["opp"])
                    tb["opp_games"] = raw.get(tb["opp"], {}).get("games", 0)
                for e in tb.get("players", []):
                    for s in STATS:
                        if s in e.get("stats", {}) and "chaos" not in e["stats"][s]:
                            e["stats"][s]["chaos"] = chaos.get((e["id"], s))
            games_out.append(kept)
            proj_rows.extend(old_rows[gid])
            if gid in old_preds:
                pred_rows.append(old_preds[gid])
            continue
        if started:
            notes.append(f"{away} at {home}: already under way at run time with no earlier run saved, so this is not a pregame number.")
        o = odds.get(gid, {})
        spread, total = fnum(o.get("spread")), fnum(o.get("over_under"))
        adj = {}
        for t in (home, away):
            lost, names = team_absences(t, by_team, out_ids, gtd_ids, team_games, date)
            b2b = on_back_to_back(t, team_games, date)
            adj[t] = {"missing": names, "b2b": b2b, "minus": round(INJ_K * lost + (B2B_PTS if b2b else 0.0), 1),
                      "key_out": key_absences(t, by_team, out_ids, gtd_ids, team_games)}
        pred = game_prediction(home, away, raw, lg, lg_pace, spread, total, adj[home]["minus"], adj[away]["minus"],
                               prior=prior_teams)
        if pred:
            pred["home_adj"], pred["away_adj"] = adj[home], adj[away]
        # the spread sets blowout risk; with no spread posted, the model's own margin stands in
        eff_spread = spread if spread is not None else (-pred["margin"] if pred else 0.0)
        if spread is None:
            notes.append(f"{away} at {home}: no spread posted at fetch time, so blowout risk uses "
                         + (f"the model margin ({home} {pred['margin']:+.1f})." if pred else "an even game."))
        pb = p_blowout(eff_spread)
        ph, pa = raw.get(home, {}).get("pace"), raw.get(away, {}).get("pace")
        pace_factor = ((ph + pa) / 2 / lg_pace) if ph and pa and lg_pace else 1.0

        ceil = {}
        for s in CEIL_STATS:
            a, b = raw.get(home, {}).get("allow", {}).get(s), raw.get(away, {}).get("allow", {}).get(s)
            ceil[s] = round((a + b) / 2 / lg[s], 3) if a and b and lg.get(s) else None

        sim_players, team_blocks = [], []
        for team, opp in ((away, home), (home, away)):
            od = raw.get(opp, {"games": 0, "allow": {}})
            area = {k: (od["allow"][src] / lg[src] if src in od["allow"] and lg.get(src) else 1.0)
                    for k, src in (("f3", "3PM"), ("fpaint", "PAINT"), ("fft", "FTM"))}
            outs = out_scorers(team)
            starters, bench = pool(team)
            fill = lineup_trim(team, starters, min_scale(team, starters))
            rows = []
            for role, group in (("starter", starters), ("bench", bench)):
                for pid, pr in group:
                    entry = {"id": pid, "name": pr["name"], "team": team, "opp": opp, "pos": pr["pos"],
                             "role": role, "gtd": pid in gtd_ids, "star": pr["PTS"] >= STAR_PPG,
                             "season": {s: round(pr[s], 1) for s in STATS}, "mpg": round(pr["mpg"], 1),
                             "stats": {}}
                    rs = returning(pid, team)
                    if rs and rs["missed"] >= LONG_ABSENCE and rs["game"] <= max(LONG_RETURN_MULT):
                        entry["back"] = rs
                    if adj[team]["b2b"] and pr["last_date"] == date - dt.timedelta(days=1):
                        entry["b2b"] = second_nights(players[pid]["games"], team, team_games)
                    if pid in limits:
                        entry["limit"] = limits[pid][:220]
                    sim_stats = {}
                    for s in STATS:
                        f = dvp.get(opp, {}).get((pr["pos"], s), 1.0)
                        zone = None
                        if s == "PTS":
                            zone = zone_factor_pts(pr["PTS"], pr["3PM"], pr["FTM"], area["f3"], area["fpaint"], area["fft"])
                        elif s == "3PM":
                            zone = area["f3"]
                        m = matchup(s, f, od["games"], zone)
                        if s == "3PM" and TPM_MATCHUP != "full":
                            m = 1.0 if TPM_MATCHUP == "none" else matchup(s, f, od["games"], None)
                        bump = teammate_bump(pid, team, outs, s) if (outs and s in ("PTS", "AST")) else 1.0
                        lr = pr["log_rates"][s] or None
                        rr = pr["recent_rate"][s] if pr["recent_rate"] else None
                        normal, blow, expected, rfloor, src, minutes = project(
                            pr["a_" + s], pr["a_mpg"], m, pace_factor, pb, s, bump, lr, rr, pr["recent_min"], fill.get(pid, 1.0) * health_mult(pid, pr, team),
                            ROLE_MIN_STARTER if role == "starter" else ROLE_MIN_BENCH)
                        entry["min"] = minutes
                        entry["stats"][s] = {"normal": normal, "blowout": blow, "expected": expected,
                                             "rule_floor": rfloor, "floor_source": src,
                                             "matchup": round(m, 3), "bump": round(bump, 3),
                                             "dvp": round(f, 3), "base_rate": round(pr[s] / pr["mpg"], 5),
                                             "season_avg": round(pr[s], 2),
                                             "line": lines.get((pid, s), lines.get((norm(pr["name"]), s)))}
                        sim_stats[s] = {"rate": blend(pr["a_" + s] / pr["a_mpg"], rr), "mult": m * pace_factor * bump,
                                        "log_rates": lr}
                    sim_players.append({"name": pid, "minutes": entry["min"], "stats": sim_stats,
                                        "min_sd": MIN_SD_BENCH if role == "bench" else (MIN_SD if entry["star"] else MIN_SD_STARTER)})
                    rows.append(entry)
            team_blocks.append({"team": team, "opp": opp, "area": {k: round(v, 3) for k, v in area.items()},
                                "out_scorers": [o[1]["name"] for o in outs], "min_fill": {profs[k]["name"]: round(v, 3) for k, v in fill.items() if v > 1.0}, "b2b": adj[team]["b2b"],
                                "dvp": dvp_block(opp), "opp_games": od["games"],
                                # what the other team is missing tonight, and whether it is the tired one
                                "opp_missing": adj[opp]["key_out"],
                                "opp_tired": bool(adj[opp]["b2b"] and not adj[team]["b2b"]),
                                "lineup": lineup_info(team, starters), "players": rows})

        sims, flags = simulate_game(eff_spread, sim_players, gi)
        for tb in team_blocks:
            for e in tb["players"]:
                for s in STATS:
                    st = e["stats"][s]
                    vals = sims[e["id"]][s]
                    lw = LINE_W if s == "PTS" else LINE_W_OTHER
                    st["model_expected"] = st["expected"]
                    if lw < 1.0 and st["line"] is not None and st["expected"] > 0:
                        target = lw * st["expected"] + (1 - lw) * st["line"]
                        k = max(0.6, min(1.6, target / st["expected"]))
                        vals = [int(v * k + 0.5) for v in vals]
                        sims[e["id"]][s] = vals
                        st["model_expected"] = st["expected"]
                        st["expected"] = round(st["expected"] * k, 1)
                        st["normal"], st["blowout"] = round(st["normal"] * k, 1), round(st["blowout"] * k, 1)
                    res = summarize(vals, flags, st["line"])
                    if P_OVER_CAL == "on" and res["p_over"] is not None:
                        st["sim_p_over"] = res["p_over"]
                        res["p_over"] = round(min(0.95, max(0.05, 0.495 + 0.25 * (res["p_over"] - 0.45))), 3)
                    if s == "PTS" and e["role"] == "bench" and FLOOR_Q_BENCH_PTS != 0.20:
                        res["floor"] = int(pct(sorted(vals), FLOOR_Q_BENCH_PTS))
                        bv = sorted(v for v, b in zip(vals, flags) if b)
                        if len(bv) >= 200:
                            res["blowout_floor"] = int(pct(bv, FLOOR_Q_BENCH_PTS))
                    # Ceiling: the number he reaches in his best 1 simulated game in 20 (CEIL_Q). Display only.
                    st["ceiling"] = int(pct(sorted(vals), CEIL_Q))
                    # Blown-out floor: the number reached in 80% of the simulated games his team LOST by 20+,
                    # with the measured drop in minutes and per-minute production applied. Display only:
                    # it does not change any other number.
                    if e["min"]:
                        b_ = min_bucket(e["min"]); is_home = e["team"] == home
                        k_ = LOSS_RATE[b_][s] * LOSS_MIN[b_] / (blowout_minutes(e["min"]) / e["min"])
                        lv = sorted(v * k_ for v, m_ in zip(vals, simulate_game.margins)
                                    if (m_ <= -BLOWOUT if is_home else m_ >= BLOWOUT))
                        st["loss_floor"] = min(int(pct(lv, 0.20)), res["floor"]) if len(lv) >= 100 else None
                    else:
                        st["loss_floor"] = None
                    pg_ = players[e["id"]]["games"]
                    sk = ladder_streak(pg_, s)
                    srate = lambda x: round(sum(1 for g_ in pg_ if g_[s] >= x) / len(pg_), 3) if pg_ else None
                    st["streak"] = ({"line": sk[0], "games": sk[1],
                                     "model": round(sum(1 for v in vals if v >= sk[0]) / len(vals), 3),
                                     "season_rate": srate(sk[0]),
                                     "last5": [g[s] for g in pg_[-5:]]} if sk else None)
                    lk = long_streak(pg_, s, e["season"][s], sk)
                    if lk:
                        st["streak"]["long"] = {"line": lk[0], "games": lk[1], "season_rate": srate(lk[0]),
                                                "model": round(sum(1 for v in vals if v >= lk[0]) / len(vals), 3)}
                    st["chaos"] = chaos.get((e["id"], s))
                    if st["streak"]:
                        st["streak"]["spot"] = streak_spot(s, e["pos"], st["matchup"], st["dvp"], tag(eff_spread),
                                                           tb["opp_missing"], tb["opp_tired"])
                    if e["min"] and e["min"] >= PARLAY_MIN_MIN and not e["gtd"]:
                        n_ = len(vals)
                        kq = kalshi.get((norm(e["name"]), s), {})
                        for r_ in sorted(set(PARLAY_RUNGS[s]) | set(kq)):
                            hit = sum(1 for v in vals if v >= r_) / n_
                            kp = kq.get(r_)
                            if PARLAY_RAW_LO <= hit <= PARLAY_RAW_HI or (kp and KALSHI_RAW_LO <= hit <= PARLAY_RAW_HI):
                                sp_ = streak_spot(s, e["pos"], st["matchup"], st["dvp"], tag(eff_spread), tb["opp_missing"], tb["opp_tired"])
                                parlay_legs.append({"gid": gid, "game": f"{away} @ {home}", "tip": g["date"],
                                                    "player_id": e["id"], "name": e["name"], "team": e["team"],
                                                    "opp": e["opp"], "stat": s, "line": r_, "p_raw": round(hit, 4),
                                                    "p": parlay_cal(hit), "expected": st["expected"],
                                                    "spot_against": sp_["against"],
                                                    "ask": kp["ask"] if kp else None, "bid": kp["bid"] if kp else None,
                                                    "ticker": kp["ticker"] if kp else "",
                                                    "last10": sum(1 for g_ in players[e["id"]]["games"][-10:] if g_[s] >= r_),
                                                    "n10": len(players[e["id"]]["games"][-10:]),
                                                    "bits": int("".join("1" if v >= r_ else "0" for v in vals), 2)})
                    if s == "3PM":      # a floor of 0 says little, so threes also get "at least" chances
                        st["at_least"] = {str(k): round(sum(1 for v in vals if v >= k) / len(vals), 3) for k in (1, 2, 3)}
                    # whole-number rounding can push a tiny floor above the expected value
                    res["floor"] = min(res["floor"], int(st["expected"]), int(FLOOR_CAP[s] * st["expected"]))
                    if res["blowout_floor"] is not None:
                        res["blowout_floor"] = min(res["blowout_floor"], res["floor"])
                    st.update(floor=res["floor"], blowout_floor=res["blowout_floor"],
                              p_over=res["p_over"], sim_mean=res["sim_mean"])
                    st["gap"] = (res["floor"] - st["line"]) if st["line"] is not None else None
                    # the model's own number against the line, before any blend: shown in place of the over chance,
                    # which did worse than a flat 50% on the live nights (Brier 0.255 vs 0.250)
                    st["vs_line"] = (round((st["model_expected"] - st["line"]) / st["line"], 3)
                                     if st["line"] else None)
                    # 20% away from the line, and at least 1.5 in absolute terms so small numbers do not all flag
                    st["check"] = bool(st["line"] and abs(st["expected"] - st["line"]) / st["line"] >= 0.20
                                       and abs(st["expected"] - st["line"]) >= 1.5)
                    if st["expected"] >= 5 and abs(res["sim_mean"] - st["expected"]) / st["expected"] > 0.05:
                        notes.append(f"{e['name']} {s}: simulation average {res['sim_mean']} vs expected {st['expected']}.")
                    proj_rows.append({
                        "date": str(date), "game_id": gid, "player_id": e["id"], "player": e["name"],
                        "team": e["team"], "opp": e["opp"], "role": e["role"], "star": e["star"], "stat": s,
                        "minutes": e["min"], "normal": st["normal"], "blowout": st["blowout"],
                        "expected": st["expected"], "floor": st["floor"], "blowout_floor": st["blowout_floor"],
                        "p_over": st["p_over"], "rule_floor": st["rule_floor"],
                        "floor_source": st["floor_source"], "line": st["line"],
                        "streak_line": st["streak"]["line"] if st["streak"] else None,
                        "streak_games": st["streak"]["games"] if st["streak"] else None,
                        "streak_model": st["streak"]["model"] if st["streak"] else None,
                        "streak_spot": (st["streak"]["spot"]["good"] if st["streak"] else None),
                        "spread": spread, "p_blowout": round(pb, 3),
                        # kept so the morning grade can check whether matchups carry over
                        "pos": e["pos"], "dvp": st["dvp"], "area3": tb["area"]["f3"], "base_rate": st["base_rate"],
                        "season_avg": st["season_avg"], "model": MODEL_VERSION, "loss_floor": st["loss_floor"],
                        "ceiling": st["ceiling"],
                        "chaos": st["chaos"]["score"] if st.get("chaos") else None,
                        "p_ge1": st.get("at_least", {}).get("1", ""), "p_ge2": st.get("at_least", {}).get("2", ""),
                        "p_ge3": st.get("at_least", {}).get("3", "")})
        games_out.append({"game_id": gid, "home": home, "away": away, "tip": g["date"],
                          "spread": spread, "total": total, "favorite": o.get("details"),
                          "p_blowout": round(pb, 3), "tag": tag(eff_spread), "locked": False, "pred": pred,
                          "pace": round(pace_factor, 3), "ceiling": ceil, "teams": team_blocks})
        if pred:
            pred_rows.append(dict({"date": str(date), "game_id": gid, "home": home, "away": away,
                                   "spread": spread, "market_total": total},
                                  **{k: v for k, v in pred.items() if not isinstance(v, dict)}))

    # target games by stat
    targets = {}
    for s in CEIL_STATS:
        ranked = sorted([g for g in games_out if g["ceiling"].get(s)],
                        key=lambda g: (-g["ceiling"][s], -(g["total"] or 0)))
        picks = []
        for g in ranked[:2]:
            if g["ceiling"][s] < 1.03:
                continue
            tops = []
            if s in STATS:
                everyone = [e for tb in g["teams"] for e in tb["players"]]
                tops = [{"name": e["name"], "team": e["team"], "expected": e["stats"][s]["expected"]}
                        for e in sorted(everyone, key=lambda e: -e["stats"][s]["expected"])[:3]]
            picks.append({"away": g["away"], "home": g["home"], "index": g["ceiling"][s],
                          "total": g["total"], "tag": g["tag"], "players": tops})
        targets[s] = picks

    # floors closest to the line (called "Safest lines" until 2026-12-15); the payload key stays "safest"
    flat = [(e, s, e["stats"][s]) for g in games_out for tb in g["teams"] for e in tb["players"] for s in STATS]
    # the floor closest to (or above) the line, then the model's own lead over it
    with_line = sorted([x for x in flat if x[2]["line"] and x[2]["line"] >= TRUSTED_MIN_LINE[x[1]]],
                       key=lambda x: (-(x[2]["floor"] / x[2]["line"]), -(x[2]["vs_line"] or 0)))
    no_line = sorted([x for x in flat if x[2]["line"] is None and x[0]["star"] and x[2]["expected"] >= 3],
                     key=lambda x: -(x[2]["floor"] / x[2]["expected"]))
    safest = [{"name": e["name"], "team": e["team"], "stat": s, "line": st["line"], "p_over": st["p_over"],
               "vs_line": st["vs_line"], "model_expected": st["model_expected"],
               "floor": st["floor"], "blowout_floor": st["blowout_floor"], "loss_floor": st.get("loss_floor"),
               "expected": st["expected"]}
              for e, s, st in (with_line + no_line)[:10]]

    # Streaks: longest first, then the higher line
    streaks = {s: sorted([{"name": e["name"], "team": e["team"], "gid": g["game_id"], "season": e["season"][s],
                           "expected": e["stats"][s]["expected"], "prop": e["stats"][s]["line"],
                           **e["stats"][s]["streak"]}
                          for g in games_out for tb in g["teams"] for e in tb["players"] if e["stats"][s].get("streak")
                          and e["stats"][s]["streak"]["line"] >= STREAK_REL * e["season"][s]],
                         key=lambda x: (-x["games"], -x["line"])) for s in STATS}
    # Hot and in a good spot: streaks where nothing about tonight's opponent should pull him down
    hot_spots = {s: [x for x in streaks[s] if x["spot"]["good"]] for s in STATS}

    # Coin flips: players who land far from their projection, either way, more than most (display only)
    coin_flips = {s: sorted([{"name": e["name"], "team": e["team"], "opp": e["opp"], "gid": g["game_id"],
                              "expected": e["stats"][s]["expected"], "floor": e["stats"][s]["floor"],
                              "ceiling": e["stats"][s].get("ceiling"), **e["stats"][s]["chaos"]}
                             for g in games_out for tb in g["teams"] for e in tb["players"]
                             if (e["stats"][s].get("chaos") or {}).get("score", 0) >= CHAOS_FLAG
                             and e["stats"][s]["expected"] >= CHAOS_LIST_MIN[s]],
                            key=lambda x: -x["score"]) for s in STATS}

    hist_dates = sorted({r["_date"] for rows in team_games.values() for r in rows})
    n_log = sum(1 for r in proj_rows if r["floor_source"] == "log")
    now_et = dt.datetime.now(ET)
    open_tips = [tip_of(g) for g in slate if tip_of(g) > now]
    hours_early = (min(open_tips) - now).total_seconds() / 3600 if open_tips else 0
    payload = {
        "date": str(date), "run_time_et": now_et.strftime("%Y-%m-%d %I:%M %p ET"),
        "run_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "model": MODEL_VERSION,
        "early_run": hours_early > 3,
        "games": games_out, "targets": targets, "safest": safest, "streaks": streaks, "hot_spots": hot_spots, "coin_flips": coin_flips,
        "method": {
            "history_days": len(hist_dates),
            "history_from": str(hist_dates[0]) if hist_dates else None,
            "history_to": str(hist_dates[-1]) if hist_dates else None,
            "log_floors": n_log, "flat_floors": len(proj_rows) - n_log,
            "lines_found": sum(1 for r in proj_rows if fnum(r["line"]) is not None),
            "players": len(proj_rows) // len(STATS),
            "locked_games": sum(1 for g in games_out if g.get("locked")),
            "centers_fixed": sorted(p["name"] for p in players.values() if p.get("center_fix")),
            "sd": SD, "official_injuries": len(official), "slate_teams": len(playing),
            "notes": notes[:40],
        },
    }
    payload["leans"] = update_leans(date, data, games_out, payload["run_utc"])
    payload["trusted"] = update_trusted(date, data, games_out, parlay_legs, payload["run_utc"])
    payload["floorsoft"] = update_floorsoft(date, data, games_out, kalshi, payload["run_utc"])
    payload["floorsoft_replay"] = FLOORSOFT_REPLAY   # shown until the first pick is graded
    payload["parlays"] = update_parlays(date, data, games_out, parlay_legs, now=now, live=lock,
                                       out_ids=out_ids, kalshi=kalshi, slate=slate)
    write_csv(proj_rows, data / "projections" / f"{date}.csv")
    if pred_rows:
        write_csv(pred_rows, data / "gamepreds" / f"{date}.csv")
    (docs / "data").mkdir(parents=True, exist_ok=True)
    for name in ("latest.json", f"{date}.json"):
        (docs / "data" / name).write_text(json.dumps(payload, separators=(",", ":")))
    write_checker_prices(date, docs, games_out, kalshi, payload["run_utc"], payload["run_time_et"])
    print(f"projected {payload['method']['players']} players in {len(games_out)} games for {date}")
    print(f"floors: {n_log} from player logs, {len(proj_rows) - n_log} flat rule; lines found: {payload['method']['lines_found']}")



# ------------------------------------------------------------------- parlays
# Combos of "X+" legs (the format Kalshi and Polymarket use for player props) that the model
# thinks are fair at a 1.5x or 2x payout. Every leg's chance comes from the same simulation as
# the floors, so legs in the same game move together (a blowout sinks them all at once) and the
# combo chance is counted on the joint runs, not by multiplying. The simulation is too sure of
# itself on lines far from a player's average, so each leg's chance is pulled in by PARLAY_CAL,
# fitted on the replayed nights before the live record began (see logs/2026-11-30-parlays.md).
# Tracking only, not betting advice: a combo is only worth taking if the site pays at least
# the "fair" payout shown, after its fees.
PARLAY_RUNGS = {"PTS": [10, 15, 20, 25, 30, 35, 40], "REB": [4, 6, 8, 10, 12, 14],
                "AST": [2, 4, 6, 8, 10, 12], "3PM": [1, 2, 3, 4, 5]}
PARLAY_TARGETS = (1.5, 2.0)
PARLAY_MIN_MIN = 24.0            # projected minutes a leg's player needs
PARLAY_RAW_LO, PARLAY_RAW_HI = 0.60, 0.985
PARLAY_LEG_LO = 0.70             # calibrated chance a leg needs
PARLAY_POOL = 60                 # best legs searched
PARLAY_PER_GAME = 2              # most legs from one game in a combo
PARLAY_SHOW = 3                  # combos shown per target
PARLAY_BAND = 0.06               # combo chance may sit this far above 1/payout
PARLAY_CAL = (float(os.environ.get("NBA_PARLAY_CAL_A", 0.078)), float(os.environ.get("NBA_PARLAY_CAL_B", 0.888)))
# Points taken off the chance of a combo with PARLAY_SHAVE_FROM or more legs, for the error that comes
# from picking the best-looking combos out of thousands. Off (0) by default: on the Oct 30-Nov 28 replay
# the 3- and 4-leg combos did not come in under the model (logs/2026-11-30-parlays.md).
PARLAY_SHAVE = float(os.environ.get("NBA_PARLAY_SHAVE", 0.0))
PARLAY_SHAVE_FROM = 3
PARLAY_SKIP_AGAINST = os.environ.get("NBA_PARLAY_SKIP_AGAINST", "on") == "on"
PARLAY_FIELDS = ["date", "combo_id", "pick", "kalshi_payout", "target", "kind", "payout", "legs", "p_combo", "p_raw_combo", "fair_payout", "leg",
                 "game_id", "tip", "player_id", "player", "team", "opp", "stat", "line", "p_leg", "p_raw_leg",
                 "ask", "ticker", "actual", "leg_result", "result",
                 "status", "locked_utc", "kalshi_lock", "kalshi_close", "close_utc", "replaces", "swap_reason", "swapped_utc"]
# Lock: the parlays are a preview until PARLAY_LOCK_HOUR ET (or PARLAY_LOCK_BEFORE minutes before the first
# tip, if that is earlier). The first run after that freezes them. After the lock a combo changes only when one
# of its players is ruled out before his game: the old combo stays in the file as "swapped_out" and the new one
# goes in as "swap_in" with the same star number. Status values:
#   preview      built before the lock; rewritten every run; never counts toward a record
#   locked       frozen at the lock
#   swapped_out  was locked (or swapped in), then replaced because a player was ruled out
#   swap_in      the replacement
# The official record counts locked + swap_in (what was live at tip). The "as locked" record counts
# locked + swapped_out (the original 5pm picks). Rows from before this existed have no status and count in both.
PARLAY_LOCK_HOUR = 17
PARLAY_LOCK_BEFORE = 30
LIVE_STATUSES = ("locked", "swap_in")
FROZEN_STATUSES = ("locked", "swapped_out", "swap_in")


# Kalshi: prices come from scripts/fetch_kalshi.py (data/kalshi/<date>.csv). A Kalshi combo is built only
# from legs the model rates above Kalshi's ask, one leg per game (a same-game combo is priced by Kalshi's
# market makers, not as a product of the legs, so its price cannot be estimated here). The payout is an
# estimate: the product of the legs' asks plus Kalshi's taker fee. Check the real quote before buying.
KALSHI_TARGETS = (1.5, 2.0)
KALSHI_RAW_LO = 0.30          # Kalshi legs can sit lower than the fair-combo legs
KALSHI_MAX_SPREAD = 0.10      # skip a market whose bid and ask are further apart than this
KALSHI_LEG_EDGE = float(os.environ.get("NBA_KALSHI_LEG_EDGE", 0.03))   # model chance minus ask, per leg
KALSHI_MIN_EV = float(os.environ.get("NBA_KALSHI_MIN_EV", 1.05))      # model chance x payout, per combo
KALSHI_PAYOUT_SPAN = 1.35     # payout may run this far above the target (1.5x target: up to about 2x)
KALSHI_FEE = 0.07             # taker fee: 0.07 x price x (1 - price) per contract
# Kalshi combos switched off 2026-12-06: on 712 graded legs with a Kalshi price, Kalshi's ask beat the
# model (Brier 0.151 vs 0.161), and the further the model sat above the ask the worse it did (15+ points
# above: model 78%, ask 59%, hit 46%). The combos went 63-95 on the replay (model said 64%) and 16-19 live.
# Fair combos are unchanged and still show their Kalshi price. "on" brings the Kalshi combos back.
KALSHI_COMBOS = os.environ.get("NBA_KALSHI_COMBOS", "off") == "on"


def load_kalshi(data, date):
    """(player, stat) -> {line: {ask, bid, ticker}} for markets with a usable two-sided price."""
    out = defaultdict(dict)
    for r in read_csv(data / "kalshi" / f"{date}.csv"):
        ask, bid, line = fnum(r.get("yes_ask")), fnum(r.get("yes_bid")), fnum(r.get("line"))
        if ask is None or bid is None or line is None or not (0.03 <= ask <= 0.97) or bid <= 0 or ask - bid > KALSHI_MAX_SPREAD:
            continue
        out[(norm(r["player"]), r["stat"])][int(line)] = {"ask": ask, "bid": bid, "ticker": r["ticker"]}
    return out


def kalshi_payout(cost):
    return 1.0 / (cost + KALSHI_FEE * cost * (1 - cost))


def build_kalshi_parlays(legs):
    """Combos of legs priced below the model, with an estimated Kalshi payout at or above each target."""
    if not KALSHI_COMBOS:
        return {"k" + str(T): [] for T in KALSHI_TARGETS}
    from itertools import combinations
    pool = [l for l in legs if l.get("ask") and l["p"] - l["ask"] >= KALSHI_LEG_EDGE
            and not (PARLAY_SKIP_AGAINST and l["spot_against"])]
    best = {}
    for l in pool:      # one line per player and stat: the biggest edge
        k = (l["player_id"], l["stat"])
        if k not in best or l["p"] - l["ask"] > best[k]["p"] - best[k]["ask"]:
            best[k] = l
    pool = sorted(best.values(), key=lambda l: -(l["p"] - l["ask"]))[:40]
    out = {}
    for T in KALSHI_TARGETS:
        cands = []
        for n in (2, 3, 4):
            for c in combinations(pool, n):
                if len({l["gid"] for l in c}) < n:
                    continue
                cost = math.prod(l["ask"] for l in c)
                pay = kalshi_payout(cost)
                if not (T <= pay <= T * KALSHI_PAYOUT_SPAN):
                    continue
                p = math.prod(l["p"] for l in c)          # legs in different games: independent
                ev = p * pay
                if ev >= KALSHI_MIN_EV:
                    cands.append((-ev, n, c, p, pay, cost))
        cands.sort(key=lambda x: (x[0], x[1]))
        picked, used = [], set()
        for nev, n, c, p, pay, cost in cands:
            if any((l["player_id"], l["stat"]) in used for l in c):
                continue
            picked.append({"target": T, "p": round(p, 3), "p_raw": round(math.prod(l["p_raw"] for l in c), 3),
                           "fair": round(1 / p, 2), "payout": round(pay, 2), "cost": round(cost, 3), "ev": round(-nev, 3),
                           "legs": [{k: l[k] for k in ("gid", "game", "tip", "player_id", "name", "team", "opp", "stat",
                                                        "line", "p", "p_raw", "expected", "ask", "ticker")} for l in c]})
            used.update((l["player_id"], l["stat"]) for l in c)
            if len(picked) >= PARLAY_SHOW:
                break
        out["k" + str(T)] = picked
    return out


def parlay_cal(p):
    a, b = PARLAY_CAL
    return round(min(0.97, max(0.01, a + b * p)), 4)


def _popcount(x):
    return bin(x).count("1")


def build_parlays(legs, n_sims=SIMS):
    """For each target payout, the most likely combos whose model chance is just above 1/payout."""
    from itertools import combinations
    pool = [l for l in legs if l["p"] >= PARLAY_LEG_LO and not (PARLAY_SKIP_AGAINST and l["spot_against"])]
    best = {}
    for l in pool:      # one line per player and stat: keep the hardest line that still qualifies
        k = (l["player_id"], l["stat"])
        if k not in best or l["line"] > best[k]["line"]:
            best[k] = l
    pool = sorted(best.values(), key=lambda l: -l["p"])[:PARLAY_POOL]
    out = {}
    for T in PARLAY_TARGETS:
        need = 1.0 / T
        cands = []
        for n in (2, 3, 4):
            if len(pool) < n:
                break
            for c in combinations(pool, n):
                if len({l["player_id"] for l in c}) < n:
                    continue
                per = defaultdict(int)
                for l in c:
                    per[l["gid"]] += 1
                if max(per.values()) > PARLAY_PER_GAME:
                    continue
                prod_raw = math.prod(l["p_raw"] for l in c)
                prod_cal = math.prod(l["p"] for l in c)
                if prod_cal > need + 2 * PARLAY_BAND + PARLAY_SHAVE or prod_cal < need - PARLAY_BAND:
                    continue        # quick filter before the joint count
                joint = 1.0
                for gid_, k in per.items():
                    gl = [l for l in c if l["gid"] == gid_]
                    if k == 1:
                        joint *= gl[0]["p_raw"]
                    else:
                        b = gl[0]["bits"]
                        for l in gl[1:]:
                            b &= l["bits"]
                        joint *= _popcount(b) / n_sims
                p = prod_cal * (joint / prod_raw if prod_raw else 1.0)
                if n >= PARLAY_SHAVE_FROM:
                    p -= PARLAY_SHAVE
                if need <= p <= need + PARLAY_BAND:
                    cands.append((n, -p, c, p, joint))
        cands.sort(key=lambda x: (x[0], x[1]))
        picked, used = [], defaultdict(int)
        for n, _, c, p, joint in cands:
            if any(used[(l["player_id"], l["stat"])] >= 1 for l in c):
                continue        # each leg in at most one shown combo, so the list is not one idea three times
            picked.append({"target": T, "p": round(p, 3), "p_raw": round(joint, 3), "fair": round(1 / p, 2),
                           "legs": [{k: l.get(k) for k in ("gid", "game", "tip", "player_id", "name", "team", "opp",
                                                        "stat", "line", "p", "p_raw", "expected", "ask", "ticker")} for l in c]})
            for l in c:
                used[(l["player_id"], l["stat"])] += 1
            if len(picked) >= PARLAY_SHOW:
                break
        out[str(T)] = picked
    return out


# Favorites: the top combos at each payout. Fair combos first, most likely first, then Kalshi combos.
# On the Oct 30-Nov 28 replay this was the least bad of four orders tried (none made money; see
# logs/2026-11-30-kalshi.md); ranking by model chance x Kalshi payout put the model's mistakes on top.
# Records use the payout Kalshi would give (from the legs' asks) when every leg is on Kalshi.
# A favorite stays once one of its games has tipped; open slots are refilled.
FAVORITES = {1.5: 5, 2.0: 3}


def combo_kalshi_payout(ls):
    asks = [fnum(r.get("ask")) for r in ls]
    return round(kalshi_payout(math.prod(asks)), 2) if asks and None not in asks else None


def mark_favorites(rows, kept_ids):
    by = defaultdict(list)
    for r in rows:
        by[r["combo_id"]].append(r)
    for T, n in FAVORITES.items():
        cs = [ls for ls in by.values() if fnum(ls[0]["target"]) == T]
        kept = [ls for ls in cs if ls[0]["combo_id"] in kept_ids and str(ls[0].get("pick") or "").isdigit()]
        open_ = [ls for ls in cs if ls[0]["combo_id"] not in kept_ids]
        for ls in open_:
            for r in ls:
                r["pick"] = ""
        def score(ls):
            return (ls[0].get("kind") != "kalshi", fnum(ls[0]["p_combo"]))
        ranked = sorted(kept, key=lambda ls: int(ls[0]["pick"])) + sorted(open_, key=score, reverse=True)[:max(0, n - len(kept))]
        for i, ls in enumerate(ranked):
            kp = combo_kalshi_payout(ls)
            for r in ls:
                r["pick"] = str(i + 1)
                r["kalshi_payout"] = kp if kp else ""


def parlay_lock_time(date, slate):
    """5pm ET on the slate's date, or PARLAY_LOCK_BEFORE minutes before the first tip if that is earlier."""
    at = dt.datetime(date.year, date.month, date.day, PARLAY_LOCK_HOUR, tzinfo=ET).astimezone(dt.timezone.utc)
    tips = [dt.datetime.fromisoformat(g["date"].replace("Z", "+00:00")) for g in slate or []]
    if tips:
        at = min(at, min(tips) - dt.timedelta(minutes=PARLAY_LOCK_BEFORE))
    return at


def _sig(legs):
    return "-".join(sorted(f"{l['player_id']}{l['stat']}{int(fnum(l['line']))}" for l in legs))


def _combo_rows(date, key, c, cid, extra):
    kind = "kalshi" if key.startswith("k") else "model"
    out = []
    for j, l in enumerate(c["legs"]):
        out.append(dict({"date": str(date), "combo_id": cid, "target": key.lstrip("k"), "kind": kind,
                         "payout": c.get("payout", key.lstrip("k")), "legs": len(c["legs"]),
                         "p_combo": c["p"], "p_raw_combo": c["p_raw"], "fair_payout": c["fair"], "leg": j + 1,
                         "game_id": l["gid"], "tip": l["tip"], "player_id": l["player_id"], "player": l["name"],
                         "team": l["team"], "opp": l["opp"], "stat": l["stat"], "line": l["line"],
                         "p_leg": l["p"], "p_raw_leg": l["p_raw"], "ask": l.get("ask") or "", "ticker": l.get("ticker") or "",
                         "actual": "", "leg_result": "", "result": ""}, **extra))
    return out


def _price_now(ls, kalshi):
    """Estimated Kalshi payout for a combo at the current asks, or None if a leg has no usable price."""
    asks = []
    for r in ls:
        q = (kalshi or {}).get((norm(r["player"]), r["stat"]), {}).get(int(fnum(r["line"], 0)))
        if not q:
            return None
        asks.append(q["ask"])
    return round(kalshi_payout(math.prod(asks)), 2)


def update_parlays(date, data, games_out, legs, now=None, live=False, out_ids=(), kalshi=None, slate=None):
    """Preview until the lock, frozen after it, with a swap only when a player is ruled out. See PARLAY_LOCK_HOUR."""
    path = data / "parlays" / f"{date}.csv"
    now = now or dt.datetime.now(dt.timezone.utc)
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    lock_at = parlay_lock_time(date, slate)
    tipped = {g["game_id"] for g in games_out if g.get("locked")}
    old = read_csv(path)
    frozen = any(r.get("status") in FROZEN_STATUSES for r in old)
    open_legs = [l for l in legs if l["gid"] not in tipped]
    swaps = []

    if not live or (not frozen and now >= lock_at):
        # replay, or the first run after the lock: build once and freeze
        kept_ids = {r["combo_id"] for r in old if r["game_id"] in tipped and r.get("status") != "preview"} if live else set()
        rows = [r for r in old if r["combo_id"] in kept_ids]
        fresh = build_parlays(open_legs)
        fresh.update(build_kalshi_parlays(open_legs))
        for key, combos in fresh.items():
            for i, c in enumerate(combos):
                cid = f"{key}x-{i + 1}-" + _sig(c["legs"])
                if cid not in kept_ids:
                    rows += _combo_rows(date, key, c, cid, {"status": "locked", "locked_utc": stamp})
        mark_favorites(rows, kept_ids)
        by = defaultdict(list)
        for r in rows:
            by[r["combo_id"]].append(r)
        for ls in by.values():
            kp = combo_kalshi_payout(ls)
            for r in ls:
                r["kalshi_lock"] = r["kalshi_close"] = kp if kp else ""
                r["close_utc"] = stamp if kp else ""
        state = "locked"
    elif not frozen:
        # before the lock: a preview, rebuilt every run
        rows = []
        fresh = build_parlays(open_legs)
        fresh.update(build_kalshi_parlays(open_legs))
        for key, combos in fresh.items():
            for i, c in enumerate(combos):
                rows += _combo_rows(date, key, c, f"{key}x-{i + 1}-" + _sig(c["legs"]), {"status": "preview"})
        mark_favorites(rows, set())
        state = "preview"
    else:
        # locked: keep every row; swap a combo only if one of its players has been ruled out before his game
        rows, state = old, "locked"
        by = defaultdict(list)
        for r in rows:
            by[r["combo_id"]].append(r)
        fresh = None
        present = {_sig(ls) for cid, ls in by.items() if ls[0].get("status") in LIVE_STATUSES}
        for cid, ls in list(by.items()):
            r0 = ls[0]
            if r0.get("status") not in LIVE_STATUSES or any(r["game_id"] in tipped for r in ls):
                continue
            gone = [r["player"] for r in ls if r["player_id"] in out_ids]
            if not gone:
                continue
            if fresh is None:
                fresh = build_parlays(open_legs)
                fresh.update(build_kalshi_parlays(open_legs))
            why = ", ".join(gone) + " ruled out"
            for r in ls:
                r.update(status="swapped_out", swap_reason=why, swapped_utc=stamp)
            present.discard(_sig(ls))
            T, pick = fnum(r0["target"]), r0.get("pick") or ""
            if pick:        # a starred pick: best open combo at the same payout, fair or Kalshi, ranked like the stars
                cands = [(k, c) for k, cs in fresh.items() if fnum(k.lstrip("k")) == T for c in cs]
                cands.sort(key=lambda kc: (kc[0].startswith("k"), -kc[1]["p"]))
            else:           # an unstarred combo: best open combo of the same kind and payout
                key = ("k" if r0.get("kind") == "kalshi" else "") + str(T)
                cands = [(key, c) for c in fresh.get(key, [])]
            new = next(((k, c) for k, c in cands if _sig(c["legs"]) not in present
                        and not any(l["player_id"] in out_ids for l in c["legs"])), None)
            entry = {"why": why, "out": [f"{r['player']} {int(fnum(r['line']))}+ {r['stat']}" for r in ls],
                     "pick": int(pick) if str(pick).isdigit() else None, "target": T, "time_utc": stamp, "in": None}
            if new:
                k, c = new
                ncid = f"{k}s-{len(by) + 1}-" + _sig(c["legs"])
                nrows = _combo_rows(date, k, c, ncid, {"status": "swap_in", "locked_utc": r0.get("locked_utc") or "",
                                                       "replaces": cid, "swap_reason": why, "swapped_utc": stamp, "pick": pick})
                kp = combo_kalshi_payout(nrows)
                for r in nrows:
                    r["kalshi_payout"] = kp if (kp and pick) else ""
                    r["kalshi_lock"] = r["kalshi_close"] = kp if kp else ""
                    r["close_utc"] = stamp if kp else ""
                rows += nrows
                by[ncid] = nrows
                present.add(_sig(c["legs"]))
                entry["in"] = [f"{l['name']} {l['line']}+ {l['stat']}" for l in c["legs"]]
            swaps.append(entry)
        # price log: the estimated Kalshi payout for every live combo, each run until its first game tips
        log = []
        for cid, ls in by.items():
            if ls[0].get("status") not in LIVE_STATUSES or any(r["game_id"] in tipped for r in ls):
                continue
            kp = _price_now(ls, kalshi)
            if kp is None:
                continue
            for r in ls:
                r["kalshi_close"], r["close_utc"] = kp, stamp
            log.append({"run_utc": stamp, "combo_id": cid, "pick": ls[0].get("pick") or "", "target": ls[0]["target"],
                        "kind": ls[0].get("kind"), "kalshi_lock": ls[0].get("kalshi_lock") or "", "kalshi_now": kp,
                        "asks": " ".join(str(fnum(r.get("ask"))) for r in ls)})
        if log:
            pp = data / "parlays" / "prices" / f"{date}.csv"
            write_csv_fields(read_csv(pp) + log, pp, ["run_utc", "combo_id", "pick", "target", "kind", "kalshi_lock", "kalshi_now", "asks"])

    if rows:
        path.parent.mkdir(parents=True, exist_ok=True)
        write_csv_fields(rows, path, PARLAY_FIELDS)
    if os.environ.get("NBA_PARLAY_DUMP"):       # replays only: every candidate leg, for fitting PARLAY_CAL
        write_csv_fields([{k: v for k, v in l.items() if k not in ("bits", "spot_against")} | {"against": len(l["spot_against"])}
                          for l in legs], pathlib.Path(os.environ["NBA_PARLAY_DUMP"]) / f"{date}.csv",
                         ["gid", "game", "tip", "player_id", "name", "team", "opp", "stat", "line", "p_raw", "p",
                          "expected", "against", "ask", "bid", "ticker"])
    by = defaultdict(list)
    for r in rows:
        by[r["combo_id"]].append(r)
    show, gone = defaultdict(list), []
    for cid, ls in by.items():
        r0 = ls[0]
        kk = ("k" if r0.get("kind") == "kalshi" else "") + str(r0["target"])
        c = {"target": fnum(r0["target"]), "p": fnum(r0["p_combo"]), "p_raw": fnum(r0["p_raw_combo"]),
             "fair": fnum(r0["fair_payout"]), "locked": any(r["game_id"] in tipped for r in ls),
             "payout": fnum(r0.get("payout")), "kind": r0.get("kind") or "model",
             "pick": int(r0["pick"]) if str(r0.get("pick") or "").isdigit() else None,
             "kalshi_payout": fnum(r0.get("kalshi_payout")),
             "kalshi_lock": fnum(r0.get("kalshi_lock")), "kalshi_close": fnum(r0.get("kalshi_close")),
             "status": r0.get("status") or "locked", "swap_reason": r0.get("swap_reason") or "",
             "legs": [{"name": r["player"], "team": r["team"], "opp": r["opp"], "stat": r["stat"],
                       "line": fnum(r["line"]), "p": fnum(r["p_leg"]), "gid": r["game_id"],
                       "ask": fnum(r.get("ask"))} for r in ls]}
        (gone if c["status"] == "swapped_out" else show[kk]).append(c)
    locked_utc = next((r.get("locked_utc") for r in rows if r.get("locked_utc")), None)
    for s_ in swaps:
        print(f"parlay swap: {s_['why']}: {s_['out']} -> {s_['in'] or 'no replacement found'}")
    return {"targets": [str(t) for t in PARLAY_TARGETS], "kalshi_targets": ["k" + str(t) for t in KALSHI_TARGETS] if KALSHI_COMBOS else [],
            "combos": dict(show), "swapped_out": gone, "cal": list(PARLAY_CAL),
            "state": state if live else "replay", "lock_at_utc": lock_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "locked_utc": locked_utc}


def write_csv_fields(rows, path, fields):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def grade_parlays(date, data):
    """Fill in each leg and combo for --date. A leg whose player did not play voids that combo (sites differ; most void the leg)."""
    path = data / "parlays" / f"{date}.csv"
    rows, box = read_csv(path), read_csv(data / "boxscores" / f"{date}.csv")
    if not rows or not box:
        return
    act = {}
    for r in box:
        if str(r.get("dnp", "")).lower() != "true" and fnum(r.get("MIN"), 0) > 0:
            act[(r["game_id"], r["player_id"])] = {"PTS": fnum(r.get("PTS"), 0.0), "REB": fnum(r.get("REB"), 0.0),
                                   "AST": fnum(r.get("AST"), 0.0), "3PM": made(r.get("3PT"))}
    games = {r["game_id"] for r in box}
    if rows and all(r.get("status") == "preview" for r in rows):
        for r in rows:      # no run landed after the lock time: the last preview is what was showing at tip
            r["status"], r["swap_reason"] = "locked", "no run after the lock time; last preview used"
    by = defaultdict(list)
    for r in rows:
        by[r["combo_id"]].append(r)
    for cid, ls in by.items():
        if any(r["game_id"] not in games for r in ls):
            continue
        for r in ls:
            a = act.get((r["game_id"], r["player_id"]))
            if a is None:
                r["actual"], r["leg_result"] = "", "void"
            else:
                r["actual"] = a[r["stat"]]
                r["leg_result"] = "hit" if a[r["stat"]] >= fnum(r["line"]) else "miss"
        res = ("loss" if any(r["leg_result"] == "miss" for r in ls)
               else "void" if any(r["leg_result"] == "void" for r in ls) else "win")
        for r in ls:
            r["result"] = res
    write_csv_fields(rows, path, PARLAY_FIELDS)


def in_view(r, view="live"):
    """live: what was showing at tip (locked + swap_in). as_locked: the original locked picks (locked + swapped_out)."""
    st = r.get("status") or ""
    if st == "preview":
        return False
    return st != ("swapped_out" if view == "live" else "swap_in")


def parlay_history(data):
    """Every graded combo, newest night first: live nights from data/parlays, replayed ones from data/parlays_replay."""
    nights = []
    for folder, replay in (("parlays", False), ("parlays_replay", True)):
        for p in sorted((data / folder).glob("*.csv"), reverse=True):
            if not replay and dt.date.fromisoformat(p.stem) < LIVE_FROM:
                continue
            by = defaultdict(list)
            for r in read_csv(p):
                by[r["combo_id"]].append(r)
            combos = []
            for cid, ls in by.items():
                r0 = ls[0]
                if r0.get("result") not in ("win", "loss", "void") or r0.get("status") == "preview":
                    continue
                kind = r0.get("kind") or "model"
                combos.append({"kind": kind, "target": fnum(r0["target"]),
                               "status": r0.get("status") or "locked", "swap_reason": r0.get("swap_reason") or "",
                               "kalshi_lock": fnum(r0.get("kalshi_lock")), "kalshi_close": fnum(r0.get("kalshi_close")),
                               "pick": int(r0["pick"]) if str(r0.get("pick") or "").isdigit() else None,
                               "kalshi_payout": fnum(r0.get("kalshi_payout")),
                               "payout": fnum(r0.get("payout")) or fnum(r0["target"]), "p": fnum(r0["p_combo"]),
                               "result": r0["result"],
                               "legs": [{"name": r["player"], "stat": r["stat"], "line": fnum(r["line"]),
                                         "actual": fnum(r.get("actual")), "res": r.get("leg_result")} for r in ls]})
            if combos:
                combos.sort(key=lambda c: (c["pick"] is None, c["target"], c["pick"] or 0, c["status"] == "swapped_out",
                                           c["kind"] != "kalshi", -(c["p"] or 0)))
                nights.append({"date": p.stem, "replay": replay, "combos": combos})
    return nights


def parlay_confidence(data, since=None, folder="parlays"):
    """Did combos hit as often as the model said? Buckets by stated chance, plus Brier scores
    (average of (chance - result)^2, lower is better) for the model and for Kalshi on the same
    legs and combos. Kalshi's chance is its ask (a combo's is the product of its legs' asks), which
    leans a little high because the ask includes the spread."""
    edges = [0.0, 0.5, 0.6, 0.7, 0.8, 1.01]
    bk = {g: [{"lo": lo, "hi": min(hi, 1.0), "n": 0, "hit": 0, "said": 0.0} for lo, hi in zip(edges, edges[1:])] for g in ("all", "fav")}
    br = {k: {"n": 0, "model": 0.0, "kalshi": 0.0} for k in ("legs", "combos")}
    for p in sorted((data / folder).glob("*.csv")):
        if since and dt.date.fromisoformat(p.stem) < since:
            continue
        by = defaultdict(list)
        for r in read_csv(p):
            by[r["combo_id"]].append(r)
        for ls in by.values():
            r0 = ls[0]
            if r0.get("result") not in ("win", "loss") or not in_view(r0):
                continue
            y, pc_ = (1.0 if r0["result"] == "win" else 0.0), fnum(r0["p_combo"], 0)
            for g in ("all", "fav") if str(r0.get("pick") or "").isdigit() else ("all",):
                for b in bk[g]:
                    if b["lo"] <= pc_ < b["hi"]:
                        b["n"] += 1; b["hit"] += int(y); b["said"] += pc_
            asks = [fnum(r.get("ask")) for r in ls]
            for r, a in zip(ls, asks):
                if a is not None and r.get("leg_result") in ("hit", "miss"):
                    yl = 1.0 if r["leg_result"] == "hit" else 0.0
                    br["legs"]["n"] += 1
                    br["legs"]["model"] += (fnum(r["p_leg"], 0) - yl) ** 2
                    br["legs"]["kalshi"] += (a - yl) ** 2
            if asks and None not in asks:
                br["combos"]["n"] += 1
                br["combos"]["model"] += (pc_ - y) ** 2
                br["combos"]["kalshi"] += (math.prod(asks) - y) ** 2
    out = {"buckets": {g: [{"range": f"{round(b['lo'] * 100)}-{round(b['hi'] * 100)}%", "n": b["n"],
                             "hit_rate": round(b["hit"] / b["n"], 3) if b["n"] else None,
                             "said": round(b["said"] / b["n"], 3) if b["n"] else None} for b in v if b["n"]]
                       for g, v in bk.items()},
           "brier": {k: {"n": v["n"], "model": round(v["model"] / v["n"], 4) if v["n"] else None,
                         "kalshi": round(v["kalshi"] / v["n"], 4) if v["n"] else None} for k, v in br.items()}}
    return out


def parlay_record(data, since=None, folder="parlays", view="live"):
    """Combos won at their own target payout: units = payout - 1 on a win, -1 on a loss, stake 1.
    view "live" counts what was showing at tip; "as_locked" counts the original locked picks, ignoring swaps."""
    by = defaultdict(lambda: {"win": 0, "loss": 0, "void": 0, "exp": 0.0, "units": 0.0, "nights": set()})
    legs = {"hit": 0, "miss": 0, "exp": 0.0}
    swaps = 0
    move = {"n": 0, "cheaper": 0, "dearer": 0, "sum": 0.0}   # starred picks: Kalshi payout at lock vs last price before tip
    for p in sorted((data / folder).glob("*.csv")):
        if since and dt.date.fromisoformat(p.stem) < since:
            continue
        seen = set()
        for r in read_csv(p):
            if r.get("status") == "swap_in" and r["combo_id"] not in seen and r.get("leg") == "1":
                swaps += 1
            if not in_view(r, view):
                continue
            if (view == "live" and r.get("leg") == "1" and str(r.get("pick") or "").isdigit()
                    and fnum(r.get("kalshi_lock")) and fnum(r.get("kalshi_close"))):
                d = fnum(r["kalshi_close"]) - fnum(r["kalshi_lock"])
                move["n"] += 1; move["sum"] += d
                move["cheaper"] += d < -0.005; move["dearer"] += d > 0.005
            if r.get("leg_result") in ("hit", "miss"):
                legs[r["leg_result"]] += 1
                legs["exp"] += fnum(r["p_leg"], 0)
            if r["combo_id"] in seen or r.get("result") not in ("win", "loss", "void"):
                continue
            seen.add(r["combo_id"])
            T = ("k" if r.get("kind") == "kalshi" else "") + str(fnum(r["target"]))
            pay = fnum(r.get("payout")) or fnum(r["target"])
            fav = str(r.get("pick") or "").isdigit()
            for k in (T, "all" if not T.startswith("k") else "kall", f"{T}|{r['legs']}") + ((f"fav{fnum(r['target'])}",) if fav else ()):
                b = by[k]
                b[r["result"]] += 1
                b["nights"].add(p.stem)
                if r["result"] != "void":
                    b["exp"] += fnum(r["p_combo"], 0)
                    pk = (fnum(r.get("kalshi_payout")) or pay) if k.startswith("fav") else pay
                    b["units"] += (pk - 1) if r["result"] == "win" else -1
    out = {}
    for k, v in by.items():
        n = v["win"] + v["loss"]
        out[k] = {"win": v["win"], "loss": v["loss"], "void": v["void"], "nights": len(v["nights"]),
                  "win_rate": round(v["win"] / n, 3) if n else None, "expected": round(v["exp"] / n, 3) if n else None,
                  "units": round(v["units"], 2)}
    nl = legs["hit"] + legs["miss"]
    return {"by_target": out, "legs": {"hit": legs["hit"], "miss": legs["miss"],
                                       "hit_rate": round(legs["hit"] / nl, 3) if nl else None,
                                       "expected": round(legs["exp"] / nl, 3) if nl else None},
            "swaps": swaps,
            "price_move": {"n": move["n"], "payout_fell": move["cheaper"], "payout_rose": move["dearer"],
                           "avg_change": round(move["sum"] / move["n"], 3) if move["n"] else None}}


# --------------------------------------------------------------------- leans
# A lean is a side (over or under) on a posted prop line, logged before tip and graded the
# next morning. Two kinds, each with its own record:
#   claude        leans written by hand into data/leans/<date>.csv; the nightly run never touches them
#   rule:<name>   leans the nightly run writes itself from a fixed rule, rewritten each run until tip
# Tracking only. Nothing here changes a projection, and none of it is betting advice.
LEAN_BREAKEVEN = 0.524      # win rate needed to break even at -110
LEAN_EDGE = 0.15            # rule:model_edge needs the model this far from the line (and at least 1)
LEAN_DOG = 10.0             # rule:big_dog_star needs his team to be this big an underdog
LEAN_FIELDS = ["date", "game_id", "tip", "player_id", "player", "team", "opp", "stat", "line", "side",
               "source", "reason", "logged_utc", "actual", "result"]
LEAN_RULES = {
    "rule:model_edge": "The model, before it is pulled toward the line, is 15% or more (and at least 1) away from the line.",
    "rule:hot_spot": "He has cleared this line in each of his last 5 or more games, and the matchup is a good spot.",
    "rule:fill_in": "Points over for a player moved into the starting five tonight, who gets the missing starter's minutes.",
    "rule:big_dog_star": "Points under for a star whose team is a 10 point or bigger underdog, since stars lose minutes and touches in blowout losses.",
}


def rule_leans(date, games_out, run_utc):
    rows = []
    for g in games_out:
        if g.get("locked"):
            continue
        spread = fnum(g.get("spread"))
        for tb in g["teams"]:
            fills = set(tb.get("min_fill") or {})
            team_spread = None if spread is None else (spread if tb["team"] == g["home"] else -spread)
            for e in tb["players"]:
                for s in STATS:
                    st = e["stats"][s]
                    line = st.get("line")
                    if line is None:
                        continue

                    def add(source, side, reason):
                        rows.append({"date": str(date), "game_id": g["game_id"], "tip": g["tip"], "player_id": e["id"],
                                     "player": e["name"], "team": e["team"], "opp": e["opp"], "stat": s, "line": line,
                                     "side": side, "source": source, "reason": reason, "logged_utc": run_utc,
                                     "actual": "", "result": ""})
                    me = st.get("model_expected", st["expected"])
                    if abs(me - line) >= max(LEAN_EDGE * line, 1.0):
                        add("rule:model_edge", "over" if me > line else "under", f"model {me} vs line {line}")
                    sk = st.get("streak")
                    if sk and sk.get("spot", {}).get("good") and sk["line"] > line:
                        add("rule:hot_spot", "over", f"{sk['line']}+ in {sk['games']} straight, good spot")
                    if s == "PTS" and e["name"] in fills:
                        add("rule:fill_in", "over", f"moved into the starting five, {e['min']} min")
                    if s == "PTS" and e["star"] and team_spread is not None and team_spread >= LEAN_DOG:
                        add("rule:big_dog_star", "under", f"{e['team']} +{team_spread:g}, {g['tag']} blowout risk")
    return rows


def update_leans(date, data, games_out, run_utc):
    """Rewrite the rule leans for games that have not tipped; keep hand-written leans and locked games."""
    path = data / "leans" / f"{date}.csv"
    old = read_csv(path)
    locked = {g["game_id"] for g in games_out if g.get("locked")}
    keep = [r for r in old if r.get("source") == "claude" or r.get("game_id") in locked]
    rows = keep + rule_leans(date, games_out, run_utc)
    if rows:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=LEAN_FIELDS, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
    return rows


# --------------------------------------------------------------------- trusted props
# Alternate "X+" lines the model trusts, written each run until tip and graded the next morning.
# A prop qualifies only if all of these hold (fixed 2026-12-05, owner's request):
TRUSTED_MIN_P = 0.85        # 1. model chance (corrected, as in the parlays) of at least 85%
TRUSTED_MIN_LINE = {"PTS": 15, "REB": 6, "AST": 4, "3PM": 2}   # 2. a real line, not "1+ point"...
TRUSTED_MIN_SHARE = 0.60    #    ...and at least 60% of his projection
TRUSTED_LAST10 = 8          # 3. he cleared it in 8+ of his last 10 games (with 8+ games played)
#                             4. 24+ projected minutes, not questionable, no matchup flag against him
#                             5. one line per player and stat: the highest that passes 1-4
# Replay of Oct 30 to Dec 4: 199 props, 90.5% hit (live nights 90.4%), about 6 a night;
# any two of them on the same night both hit 84% of the time. See logs/2026-12-05-trusted-props.md.
# Tracking only, not betting advice.
TRUSTED_FIELDS = ["date", "game_id", "tip", "player_id", "player", "team", "opp", "stat", "line", "chance",
                  "last10", "expected", "ask", "logged_utc", "actual", "result"]


def trusted_props(legs):
    best = {}
    for l in legs:
        if (l["p"] >= TRUSTED_MIN_P and l["line"] >= TRUSTED_MIN_LINE[l["stat"]]
                and l["line"] >= TRUSTED_MIN_SHARE * l["expected"] and l["n10"] >= 8
                and l["last10"] >= TRUSTED_LAST10 * l["n10"] / 10 and not l["spot_against"]):
            k = (l["player_id"], l["stat"])
            if k not in best or l["line"] > best[k]["line"]:
                best[k] = l
    return sorted(best.values(), key=lambda l: (l["tip"], l["game"], l["name"], l["stat"]))


def update_trusted(date, data, games_out, legs, run_utc):
    """Rewrite tonight's trusted props for games that have not tipped; keep the ones already locked."""
    path = data / "trusted" / f"{date}.csv"
    locked = {g["game_id"] for g in games_out if g.get("locked")}
    keep = [r for r in read_csv(path) if r.get("game_id") in locked]
    new = [{"date": str(date), "game_id": l["gid"], "tip": l["tip"], "player_id": l["player_id"], "player": l["name"],
            "team": l["team"], "opp": l["opp"], "stat": l["stat"], "line": l["line"], "chance": l["p"],
            "last10": f'{l["last10"]}/{l["n10"]}', "expected": l["expected"], "ask": l["ask"] if l["ask"] is not None else "",
            "logged_utc": run_utc, "actual": "", "result": ""}
           for l in trusted_props(legs) if l["gid"] not in locked]
    rows = keep + new
    if rows or path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        write_csv_fields(rows, path, TRUSTED_FIELDS)
    return rows


def grade_trusted(date, data, folder="trusted", fields=None):
    path = data / folder / f"{date}.csv"
    rows, box = read_csv(path), read_csv(data / "boxscores" / f"{date}.csv")
    if not rows or not box:
        return
    act = {(r["game_id"], r["player_id"]): {"PTS": fnum(r.get("PTS"), 0.0), "REB": fnum(r.get("REB"), 0.0),
                            "AST": fnum(r.get("AST"), 0.0), "3PM": made(r.get("3PT"))}
           for r in box if str(r.get("dnp", "")).lower() != "true" and fnum(r.get("MIN"), 0) > 0}
    games = {r["game_id"] for r in box}
    for r in rows:
        if r.get("game_id") not in games:
            continue
        a = act.get((r["game_id"], r["player_id"]))
        if a is None:
            r["actual"], r["result"] = "", "void"          # did not play
        else:
            r["actual"] = a[r["stat"]]
            r["result"] = "hit" if a[r["stat"]] >= fnum(r["line"]) else "miss"
    write_csv_fields(rows, path, fields or TRUSTED_FIELDS)


def trusted_record(data):
    tot = {"hit": 0, "miss": 0, "void": 0}
    by_stat = defaultdict(lambda: {"hit": 0, "miss": 0})
    nights = defaultdict(lambda: [0, 0])
    for p in sorted((data / "trusted").glob("*.csv")):
        for r in read_csv(p):
            res = r.get("result")
            if res in tot:
                tot[res] += 1
            if res in ("hit", "miss"):
                by_stat[r["stat"]][res] += 1
                nights[r["date"]][0 if res == "hit" else 1] += 1
    n = tot["hit"] + tot["miss"]
    return dict(tot, nights=len(nights), hit_rate=round(tot["hit"] / n, 3) if n else None,
                perfect_nights=sum(1 for h, m in nights.values() if m == 0), by_stat=dict(by_stat),
                rule={"min_chance": TRUSTED_MIN_P, "min_line": TRUSTED_MIN_LINE, "min_share": TRUSTED_MIN_SHARE,
                      "last10": TRUSTED_LAST10},
                replay={"props": 199, "hit_rate": 0.905, "pairs": 0.838, "from": "2026-10-30", "to": "2026-12-04"})


# --------------------------------------------------------------------- floor + soft matchup
# Kalshi "X+" lines at or below the simulated floor against a defense marked soft for that position.
# Fixed 2026-12-30, before the first logged pick, and tracked on new games because the replay picked
# this rule out of about two dozen, so part of its result may be luck:
FLOORSOFT_STATS = ("PTS", "REB", "AST")   # threes did not follow the matchup
FLOORSOFT_DVP = 1.12                      # the same cut-off as the soft marker on the page
FLOORSOFT_ASK = (0.55, 0.97)              # Kalshi ask
FLOORSOFT_SPREAD = 0.05                   # bid and ask at most this far apart
#                                           one line per player and stat: the highest that passes
# Logged each run until tip, graded the next morning. Tracking only, not betting advice.
FLOORSOFT_FIELDS = ["date", "game_id", "tip", "player_id", "player", "team", "opp", "pos", "stat", "line", "floor",
                    "expected", "minutes", "dvp", "gtd", "ask", "logged_utc", "actual", "result"]
# Replay with the last Kalshi ask before tip: strong since Nov 12, but a loss on the earlier nights.
FLOORSOFT_REPLAY = [{"from": "2026-11-12", "to": "2026-12-29", "nights": 42, "n": 528, "hit": 487, "hit_rate": 0.922, "price": 0.871, "roi": 0.05},
                    {"from": "2026-10-30", "to": "2026-11-11", "nights": 11, "n": 154, "hit": 127, "hit_rate": 0.825, "price": 0.843, "roi": -0.032}]


def floorsoft_props(date, games_out, kalshi, run_utc):
    rows = []
    for g in games_out:
        if g.get("locked"):
            continue
        for tb in g["teams"]:
            for e in tb["players"]:
                for s in FLOORSOFT_STATS:
                    st = e["stats"][s]
                    if (st.get("dvp") or 0) < FLOORSOFT_DVP:
                        continue
                    ok = [(n, q["ask"]) for n, q in kalshi.get((norm(e["name"]), s), {}).items()
                          if n <= st["floor"] and FLOORSOFT_ASK[0] <= q["ask"] <= FLOORSOFT_ASK[1]
                          and round(q["ask"] - q["bid"], 4) <= FLOORSOFT_SPREAD]
                    if not ok:
                        continue
                    line, ask = max(ok)
                    rows.append({"date": str(date), "game_id": g["game_id"], "tip": g["tip"], "player_id": e["id"],
                                 "player": e["name"], "team": e["team"], "opp": e["opp"], "pos": e["pos"], "stat": s,
                                 "line": line, "floor": st["floor"], "expected": st["expected"], "minutes": e["min"],
                                 "dvp": st["dvp"], "gtd": bool(e.get("gtd")), "ask": ask, "logged_utc": run_utc,
                                 "actual": "", "result": ""})
    return sorted(rows, key=lambda r: (r["tip"], r["game_id"], r["player"], r["stat"]))


def update_floorsoft(date, data, games_out, kalshi, run_utc):
    """Rewrite tonight's picks for games that have not tipped; keep the ones already locked."""
    path = data / "floorsoft" / f"{date}.csv"
    locked = {g["game_id"] for g in games_out if g.get("locked")}
    rows = [r for r in read_csv(path) if r.get("game_id") in locked] + floorsoft_props(date, games_out, kalshi, run_utc)
    if rows or path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        write_csv_fields(rows, path, FLOORSOFT_FIELDS)
    return rows


def floorsoft_tally(rows):
    """Hit rate against price, and profit per $1 staked after the taker fee."""
    z = [(r["result"] == "hit", fnum(r["ask"])) for r in rows if r.get("result") in ("hit", "miss") and fnum(r.get("ask"))]
    if not z:
        return {"n": 0, "hit": 0, "hit_rate": None, "price": None, "roi": None}
    cost = sum(a + KALSHI_FEE * a * (1 - a) for _, a in z)
    hit = sum(h for h, _ in z)
    return {"n": len(z), "hit": hit, "hit_rate": round(hit / len(z), 3), "price": round(sum(a for _, a in z) / len(z), 3),
            "roi": round((hit - cost) / cost, 3)}


def floorsoft_record(data):
    rows = [r for p in sorted((data / "floorsoft").glob("*.csv")) for r in read_csv(p)]
    done = [r for r in rows if r.get("result") in ("hit", "miss")]
    return dict(floorsoft_tally(done), void=sum(1 for r in rows if r.get("result") == "void"),
                nights=len({r["date"] for r in done}),
                by_stat={s: floorsoft_tally([r for r in done if r["stat"] == s]) for s in FLOORSOFT_STATS},
                recent=[dict(floorsoft_tally([r for r in done if r["date"] == d]), date=d)
                        for d in sorted({r["date"] for r in done}, reverse=True)[:14]],
                replay=FLOORSOFT_REPLAY)


def utc(v):
    return dt.datetime.fromisoformat(v.replace("Z", "+00:00"))


def grade_leans(date, data):
    """Fill in the result of each lean for --date. A lean logged after tip is marked late and not counted."""
    path = data / "leans" / f"{date}.csv"
    rows, box = read_csv(path), read_csv(data / "boxscores" / f"{date}.csv")
    if not rows or not box:
        return
    act = {}
    for r in box:
        if str(r.get("dnp", "")).lower() != "true" and fnum(r.get("MIN"), 0) > 0:
            act[(r["game_id"], r["player_id"])] = {"PTS": fnum(r.get("PTS"), 0.0), "REB": fnum(r.get("REB"), 0.0),
                                   "AST": fnum(r.get("AST"), 0.0), "3PM": made(r.get("3PT"))}
    games = {r["game_id"] for r in box}
    for r in rows:
        if r.get("game_id") not in games:
            continue                      # box score not in yet; try again next run
        line, a = fnum(r.get("line")), act.get((r["game_id"], r.get("player_id")))
        if r.get("logged_utc") and r.get("tip") and utc(r["logged_utc"]) > utc(r["tip"]):
            r["result"] = "late"
        elif a is None or line is None:
            r["result"], r["actual"] = "void", ""
        else:
            v = a[r["stat"]]
            r["actual"] = v
            r["result"] = "push" if v == line else ("win" if (v > line) == (r["side"] == "over") else "loss")
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=LEAN_FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def lean_record(data):
    """Record by source, over every graded date. Units assume -110: a win pays 0.909, a loss costs 1."""
    by = defaultdict(lambda: {"win": 0, "loss": 0, "push": 0, "void": 0, "late": 0, "nights": set()})
    by_stat = defaultdict(lambda: {"win": 0, "loss": 0})
    for p in sorted((data / "leans").glob("*.csv")):
        for r in read_csv(p):
            res = r.get("result")
            if res not in ("win", "loss", "push", "void", "late"):
                continue
            for key in (r["source"], "all rules" if r["source"].startswith("rule:") else None):
                if key:
                    by[key][res] += 1
                    by[key]["nights"].add(r["date"])
            if res in ("win", "loss"):
                by_stat[(r["source"], r["stat"])][res] += 1
    out = {}
    for k, v in by.items():
        n = v["win"] + v["loss"]
        out[k] = {"win": v["win"], "loss": v["loss"], "push": v["push"], "void": v["void"], "late": v["late"],
                  "nights": len(v["nights"]), "win_rate": round(v["win"] / n, 3) if n else None,
                  "units": round(v["win"] * (100 / 110) - v["loss"], 2),
                  "by_stat": {s: by_stat[(k, s)] for s in STATS if sum(by_stat[(k, s)].values())}}
    return {"breakeven": LEAN_BREAKEVEN, "rules": LEAN_RULES, "sources": out}


# --------------------------------------------------------------------- grade

def model_label(r):
    """The version a row was really made with. Rebounds, assists and threes moved to the model's own
    numbers on 2026-12-07, but MODEL_VERSION stayed at 2026-12-04 until the label was fixed."""
    m = r.get("model") or ""
    return "2026-12-07" if m == "2026-12-04" and r["date"] >= "2026-12-07" else m


def grade_one(date, data):
    proj = read_csv(data / "projections" / f"{date}.csv")
    box = read_csv(data / "boxscores" / f"{date}.csv")
    teams = read_csv(data / "teamstats" / f"{date}.csv")
    if not proj or not box or not teams:
        return None
    margin = {(r["game_id"], r["team"]): abs(fnum(r["margin"], 0)) for r in teams}
    signed = {(r["game_id"], r["team"]): fnum(r["margin"], 0) for r in teams}
    act = {}        # by game too: a player traded that day can be projected for two teams
    for r in box:
        played = str(r.get("dnp", "")).lower() != "true" and fnum(r.get("MIN"), 0) > 0
        act[(r["game_id"], r["player_id"])] = {"played": played, "MIN": fnum(r.get("MIN"), 0.0),
                               "PTS": fnum(r.get("PTS"), 0.0), "REB": fnum(r.get("REB"), 0.0),
                               "AST": fnum(r.get("AST"), 0.0), "3PM": made(r.get("3PT"))}
    out = []
    for r in proj:
        a = act.get((r["game_id"], r["player_id"]))
        r = dict(r)
        if r.get("model"):
            r["model"] = model_label(r)
        r["played"] = bool(a and a["played"])
        r["actual"] = a[r["stat"]] if r["played"] else ""
        r["actual_minutes"] = a["MIN"] if r["played"] else ""
        r["final_margin"] = margin.get((r["game_id"], r["team"]), "")
        r["team_margin"] = signed.get((r["game_id"], r["team"]), "")      # negative = his team lost
        out.append(r)
    write_csv(out, data / "graded" / f"{date}.csv")
    return out


# Coin flips (2026-12-02, display only). How far a player lands from his OWN projection, per stat,
# over his last CHAOS_WINDOW graded games. The projection already accounts for minutes, matchup and
# blowout risk, so what is left is the part nobody saw coming. Score 0-100 = average of two
# percentiles within the stat: the spread of his misses (as a share of the projection) and how often
# he lands more than CHAOS_BOOM away from it. Tested on 10/30-11/15 vs 11/16-12/01: the top 20% missed
# by 61% the next two weeks, the bottom 20% by 42%, on all four stats. Flipping between over and under
# was also tried and carried no signal (everyone sits near 50%), so it is not in the score.
CHAOS_WINDOW = 20
CHAOS_MIN_GAMES = 8
CHAOS_BOOM = 0.30
CHAOS_FLAG = 80          # score at or above this lists him under Coin flips
CHAOS_LIST_MIN = {"PTS": 10.0, "REB": 4.0, "AST": 3.0, "3PM": 1.2}   # listed only when tonight's projection is at least this
CHAOS_SCALE_MIN = {"PTS": 4.0, "REB": 2.0, "AST": 1.5, "3PM": 0.8}   # so a 0.3-three projection cannot blow up the share


def chaos_table(data, before):
    """{(player_id, stat): {score, miss, boom, games}} from graded nights before `before`."""
    logs = defaultdict(list)
    for path in sorted((data / "graded").glob("*.csv")):
        if dt.date.fromisoformat(path.stem) >= before:
            continue
        for r in read_csv(path):
            a, x = fnum(r.get("actual")), fnum(r.get("expected"))
            if str(r.get("played")) != "True" or a is None or not x or left_early(r):
                continue
            logs[(r["player_id"], r["stat"])].append((a - x) / max(x, CHAOS_SCALE_MIN.get(r["stat"], 1.0)))
    raw = {}
    for k, v in logs.items():
        v = v[-CHAOS_WINDOW:]
        if len(v) >= CHAOS_MIN_GAMES:
            raw[k] = {"miss": statistics.pstdev(v), "boom": sum(abs(z) > CHAOS_BOOM for z in v) / len(v), "games": len(v)}
    out = {}
    for s in STATS:
        ks = [k for k in raw if k[1] == s]
        if not ks:
            continue
        def prank(field):
            vals = sorted(raw[k][field] for k in ks)
            return {k: (sum(1 for z in vals if z <= raw[k][field])) / len(vals) for k in ks}
        pm, pb_ = prank("miss"), prank("boom")
        for k in ks:
            out[k] = {"score": round(100 * (pm[k] + pb_[k]) / 2), "miss": round(raw[k]["miss"], 2),
                      "boom": round(raw[k]["boom"], 2), "games": raw[k]["games"]}
    return out


def left_early(r):
    """A starter who played under half his projected minutes in a game that was not a blowout.

    Usually an injury exit, sometimes fouls or an ejection. No projection can see it coming,
    so floors are reported both with and without these players."""
    mins, proj = fnum(r.get("actual_minutes")), fnum(r.get("minutes"))
    if r.get("role") != "starter":      # a bench player losing his minutes is a real miss and still counts
        return False
    return (str(r["played"]) == "True" and mins is not None and proj and mins < 0.5 * proj
            and fnum(r.get("final_margin"), 0) < BLOWOUT)


def summarize_grades(rows):
    played = [r for r in rows if str(r["played"]) == "True"]
    res = {"player_games": len({(r["date"], r["player_id"]) for r in played})}
    def f(r, k):
        return fnum(r[k])
    acc = {}
    for s in STATS:
        q = [r for r in played if r["stat"] == s]
        if not q:
            continue
        d = [f(r, "actual") - f(r, "expected") for r in q]
        fl = [r for r in q if f(r, "floor") is not None]
        bl = [r for r in q if f(r, "blowout_floor") is not None and fnum(r["final_margin"], 0) >= BLOWOUT]
        acc[s] = {"n": len(q), "bias": round(statistics.mean(d), 2),
                  "mae": round(statistics.mean(abs(x) for x in d), 2),
                  "floor_hit": round(sum(f(r, "actual") >= f(r, "floor") for r in fl) / len(fl), 3) if fl else None,
                  "blowout_floor_hit": round(sum(f(r, "actual") >= f(r, "blowout_floor") for r in bl) / len(bl), 3) if bl else None,
                  "blowout_floor_n": len(bl)}
        cz = [r for r in q if fnum(r.get("ceiling")) is not None]
        if cz:      # a ceiling should be reached about 1 time in 10
            acc[s]["ceiling_hit"] = round(sum(f(r, "actual") >= f(r, "ceiling") for r in cz) / len(cz), 3)
            acc[s]["ceiling_n"] = len(cz)
        nv = [r for r in q if fnum(r.get("season_avg")) is not None]
        if nv:      # the simplest possible projection: his season average
            acc[s]["naive_mae"] = round(statistics.mean(abs(f(r, "actual") - f(r, "season_avg")) for r in nv), 3)
            acc[s]["model_mae_same"] = round(statistics.mean(abs(f(r, "actual") - f(r, "expected")) for r in nv), 3)
        full = [r for r in fl if not left_early(r)]
        acc[s]["floor_hit_full"] = round(sum(f(r, "actual") >= f(r, "floor") for r in full) / len(full), 3) if full else None
        for src in ("log", "flat"):
            z = [r for r in q if r["floor_source"] == src]
            acc[s][f"rule_floor_hit_{src}"] = (round(sum(f(r, "actual") >= f(r, "rule_floor") for r in z) / len(z), 3) if z else None)
            acc[s][f"rule_floor_n_{src}"] = len(z)
    res["stats"] = acc
    stars = [r for r in played if r["stat"] == "PTS" and str(r["star"]) == "True"]
    res["star_floors"] = len(stars)
    res["star_floor_hit"] = round(sum(f(r, "actual") >= f(r, "floor") for r in stars) / len(stars), 3) if stars else None
    # Blowouts split by side: stars hold up when their team wins big and struggle when it loses big.
    def held(z, key):
        z = [r for r in z if f(r, key) is not None]
        return {"n": len(z), "hit": round(sum(f(r, "actual") >= f(r, key) for r in z) / len(z), 3)} if z else None
    sm = [r for r in stars if fnum(r.get("team_margin")) is not None]
    won, lost = [r for r in sm if f(r, "team_margin") >= BLOWOUT], [r for r in sm if f(r, "team_margin") <= -BLOWOUT]
    res["star_blowout_sides"] = {"won_floor": held(won, "floor"), "lost_floor": held(lost, "floor"),
                                 "lost_blowout_floor": held(lost, "blowout_floor"),
                                 "lost_loss_floor": held([r for r in lost if r.get("loss_floor") not in (None, "", "None")], "loss_floor")}
    sfull = [r for r in stars if not left_early(r)]
    res["star_floors_full"] = len(sfull)
    res["star_floor_hit_full"] = round(sum(f(r, "actual") >= f(r, "floor") for r in sfull) / len(sfull), 3) if sfull else None
    res["left_early_n"] = len({(r["date"], r["player_id"]) for r in played if left_early(r)})
    for label, test in (("close", lambda m: m < BLOWOUT), ("blowout", lambda m: m >= BLOWOUT)):
        z = [r for r in stars if test(fnum(r["final_margin"], 0))]
        res[f"star_minutes_{label}"] = ({"n": len(z), "projected": round(statistics.mean(f(r, "minutes") for r in z), 1),
                                         "actual": round(statistics.mean(f(r, "actual_minutes") for r in z), 1)} if z else None)
    # Matchup check: did players do better against defenses that had been soft at their position?
    # Baseline is the player's own pre-game rate times the minutes he actually played.
    def carry(z, key, lo, hi):
        out = {}
        for label, test in (("tough", lambda v: v <= lo), ("middle", lambda v: lo < v < hi), ("soft", lambda v: v >= hi)):
            q = [r for r in z if test(f(r, key))]
            base = sum(f(r, "base_rate") * f(r, "actual_minutes") for r in q)
            out[label] = {"n": len(q), "ratio": round(sum(f(r, "actual") for r in q) / base, 3) if base else None}
        return out
    res["matchup_check"] = {}
    for s in STATS:
        z = [r for r in played if r["stat"] == s and fnum(r.get("dvp")) is not None and fnum(r.get("base_rate"))
             and fnum(r.get("actual_minutes"), 0) >= 15]
        if z:
            res["matchup_check"][s] = carry(z, "dvp", 0.88, 1.12)
            if s == "3PM" and all(fnum(r.get("area3")) is not None for r in z):
                res["matchup_check"]["3PM_team"] = carry(z, "area3", 0.92, 1.08)
    # Threes: do the "at least 1 / 2 / 3" chances mean what they say?
    tz = [r for r in played if r["stat"] == "3PM" and fnum(r.get("p_ge1")) is not None]
    res["threes_check"] = {}
    for k in (1, 2, 3):
        rowsk = []
        for label, lo, hi in (("under 30%", 0, .3), ("30 to 50%", .3, .5), ("50 to 70%", .5, .7), ("70 to 85%", .7, .85), ("85% and up", .85, 1.01)):
            z = [r for r in tz if lo <= f(r, f"p_ge{k}") < hi]
            if z:
                rowsk.append({"bucket": label, "n": len(z), "made": round(sum(f(r, "actual") >= k for r in z) / len(z), 3)})
        if rowsk:
            res["threes_check"][str(k)] = rowsk
    buckets = [("under 50%", 0, .5), ("50 to 70%", .5, .7), ("70 to 85%", .7, .85), ("85% and up", .85, 1.01)]
    lined = [r for r in played if f(r, "p_over") is not None and f(r, "line") is not None]
    res["over_check"] = [{"bucket": b, "n": len(z), "went_over": round(sum(f(r, "actual") > f(r, "line") for r in z) / len(z), 3)}
                         for b, lo, hi in buckets for z in [[r for r in lined if lo <= f(r, "p_over") < hi]] if z]
    res["line_check"] = ({"n": len(lined),
                          "model_mae": round(statistics.mean(abs(f(r, "actual") - f(r, "expected")) for r in lined), 2),
                          "line_mae": round(statistics.mean(abs(f(r, "actual") - f(r, "line")) for r in lined), 2)} if lined else None)
    games = {}
    for r in rows:
        games[(r["date"], r["game_id"])] = (fnum(r["p_blowout"], 0), fnum(r["final_margin"]), r["team"], r["opp"], fnum(r.get("spread")))
    res["blowout_by_tag"] = {}
    for t in ("Low", "Medium", "High"):
        z = [g for g in games.values() if g[4] is not None and tag(g[4]) == t and g[1] is not None]
        res["blowout_by_tag"][t] = {"games": len(z), "ended_by_20": sum(1 for g in z if g[1] >= BLOWOUT)}
    return res, games


def grade_games(data, dates):
    """Score and winner predictions against final scores, next to the market."""
    rows = []
    for d in dates:
        final = {r["game_id"]: r for r in read_csv(data / "teamstats" / f"{d}.csv") if str(r["home"]).lower() == "true"}
        for r in read_csv(data / "gamepreds" / f"{d}.csv"):
            t = final.get(r["game_id"])
            if t:
                rows.append((r, fnum(t["PTS"]), fnum(t["OPP_PTS"])))
    if not rows:
        return None
    n = len(rows)
    out = {"games": n,
           "winner_hit": round(sum((fnum(r["margin"]) > 0) == (hp > ap) for r, hp, ap in rows) / n, 3),
           "margin_mae": round(statistics.mean(abs(fnum(r["margin"]) - (hp - ap)) for r, hp, ap in rows), 1),
           "total_mae": round(statistics.mean(abs(fnum(r["total"]) - (hp + ap)) for r, hp, ap in rows), 1),
           "team_score_mae": round(statistics.mean((abs(fnum(r["home_pts"]) - hp) + abs(fnum(r["away_pts"]) - ap)) / 2 for r, hp, ap in rows), 1)}
    m = [(r, hp, ap) for r, hp, ap in rows if fnum(r["spread"]) is not None]
    out["market_games"] = len(m)
    if m:
        sp = [x for x in m if fnum(x[0]["spread"]) != 0]
        out["market_winner_hit"] = round(sum((fnum(r["spread"]) < 0) == (hp > ap) for r, hp, ap in sp) / len(sp), 3) if sp else None
        out["market_margin_mae"] = round(statistics.mean(abs(-fnum(r["spread"]) - (hp - ap)) for r, hp, ap in m), 1)
        out["model_margin_mae_same_games"] = round(statistics.mean(abs(fnum(r["margin"]) - (hp - ap)) for r, hp, ap in m), 1)
        mt = [x for x in m if fnum(x[0]["market_total"]) is not None]
        out["market_total_mae"] = round(statistics.mean(abs(fnum(r["market_total"]) - (hp + ap)) for r, hp, ap in mt), 1) if mt else None
    # do the win chances mean what they say?
    cal = []
    for label, lo, hi in (("50 to 60%", .5, .6), ("60 to 70%", .6, .7), ("70 to 80%", .7, .8), ("80% and up", .8, 1.01)):
        z = [(max(fnum(r["home_win"]), 1 - fnum(r["home_win"])), (fnum(r["home_win"]) >= .5) == (hp > ap)) for r, hp, ap in rows]
        z = [w for p_, w in z if lo <= p_ < hi]
        if z:
            cal.append({"bucket": label, "n": len(z), "won": round(sum(z) / len(z), 3)})
    out["win_check"] = cal
    return out


# ------------------------------------------------------------------- report

CLOSE = {"PTS": 3, "REB": 2, "AST": 2, "3PM": 1}     # "close" in the stat's own units


def report_group(z):
    """How a set of graded player-stat rows did against their expected number, floor and ceiling."""
    f = lambda r, k: fnum(r.get(k))
    z = [r for r in z if f(r, "expected") is not None and f(r, "actual") is not None]
    if not z:
        return None
    stat = z[0]["stat"]
    n = len(z)
    pos = [r for r in z if f(r, "expected") > 0]
    ratios = sorted(f(r, "actual") / f(r, "expected") for r in pos)
    share = lambda test, rows=z: round(sum(1 for r in rows if test(r)) / len(rows), 3) if rows else None
    out = {"n": n,
           "avg_expected": round(statistics.mean(f(r, "expected") for r in z), 2),
           "avg_actual": round(statistics.mean(f(r, "actual") for r in z), 2),
           "bias": round(statistics.mean(f(r, "actual") - f(r, "expected") for r in z), 2),
           "mae": round(statistics.mean(abs(f(r, "actual") - f(r, "expected")) for r in z), 2),
           "reached": share(lambda r: f(r, "actual") >= f(r, "expected")),
           "within10": share(lambda r: f(r, "actual") >= 0.9 * f(r, "expected")),
           "within20": share(lambda r: f(r, "actual") >= 0.8 * f(r, "expected")),
           "close_abs": share(lambda r: f(r, "actual") >= f(r, "expected") - CLOSE[stat]),
           "way_short": share(lambda r: f(r, "actual") < 0.6 * f(r, "expected")),
           "ladder": {str(k): share(lambda r, k=k: f(r, "actual") >= k / 100 * f(r, "expected")) for k in (100, 90, 80, 70, 60, 50)},
           # the share of his expected number a player reached 4 times out of 5, and 2 times out of 3
           "reach80": round(ratios[int(0.20 * (len(ratios) - 1))], 2) if ratios else None,
           "reach67": round(ratios[int(0.33 * (len(ratios) - 1))], 2) if ratios else None}
    nv = [r for r in z if f(r, "season_avg") is not None]
    if nv:
        out["naive_mae"] = round(statistics.mean(abs(f(r, "actual") - f(r, "season_avg")) for r in nv), 2)
        out["mae_same"] = round(statistics.mean(abs(f(r, "actual") - f(r, "expected")) for r in nv), 2)
    for key, name in (("floor", "floor_hit"), ("ceiling", "ceiling_hit")):
        q = [r for r in z if f(r, key) is not None]
        out[name] = share(lambda r: f(r, "actual") >= f(r, key), q)
        out[name + "_n"] = len(q)
    lost = [r for r in z if f(r, "team_margin") is not None and f(r, "team_margin") <= -BLOWOUT]
    for key, name in (("floor", "lost_floor"), ("loss_floor", "lost_blowout_floor")):
        q = [r for r in lost if f(r, key) is not None]
        out[name] = share(lambda r: f(r, "actual") >= f(r, key), q)
        out[name + "_n"] = len(q)
    return out


def report_lines(z):
    """How projections and over chances did against the posted prop lines."""
    f = lambda r, k: fnum(r.get(k))
    z = [r for r in z if f(r, "line") is not None and f(r, "p_over") is not None and f(r, "actual") is not None]
    if not z:
        return None
    share = lambda test, rows: round(sum(1 for r in rows if test(r)) / len(rows), 3) if rows else None
    over = lambda r: f(r, "actual") > f(r, "line")
    out = {"n": len(z), "went_over": share(over, z),
           "avg_chance": round(statistics.mean(f(r, "p_over") for r in z), 3),
           "model_mae": round(statistics.mean(abs(f(r, "actual") - f(r, "expected")) for r in z), 2),
           "line_mae": round(statistics.mean(abs(f(r, "actual") - f(r, "line")) for r in z), 2),
           "model_closer": share(lambda r: abs(f(r, "actual") - f(r, "expected")) < abs(f(r, "actual") - f(r, "line")), z),
           "buckets": []}
    for label, lo, hi in (("under 30%", 0, .3), ("30 to 40%", .3, .4), ("40 to 50%", .4, .5), ("50 to 60%", .5, .6),
                          ("60 to 70%", .6, .7), ("70% and up", .7, 1.01)):
        q = [r for r in z if lo <= f(r, "p_over") < hi]
        if q:
            out["buckets"].append({"bucket": label, "n": len(q), "went_over": share(over, q),
                                   "avg_chance": round(statistics.mean(f(r, "p_over") for r in q), 3)})
    hi_, lo_ = [r for r in z if f(r, "p_over") >= 0.6], [r for r in z if f(r, "p_over") <= 0.4]
    out["lean_over"] = {"n": len(hi_), "right": share(over, hi_)}
    out["lean_under"] = {"n": len(lo_), "right": share(lambda r: f(r, "actual") < f(r, "line"), lo_)}
    fl = [r for r in z if f(r, "floor") is not None and f(r, "floor") > f(r, "line")]
    out["floor_above_line"] = {"n": len(fl), "went_over": share(over, fl)}
    return out


def build_report(every, docs):
    """Everything the Report page shows. Rebuilt from the graded files each morning."""
    played = [r for r in every if str(r["played"]) == "True"]
    groups = (("everyone", lambda r: True), ("stars", lambda r: str(r["star"]) == "True"),
              ("starters", lambda r: r["role"] == "starter" and str(r["star"]) != "True"),
              ("bench", lambda r: r["role"] == "bench"))
    sizes = {"PTS": ((25, 99, "25 or more"), (18, 25, "18 to 25"), (12, 18, "12 to 18"), (0, 12, "under 12")),
             "REB": ((8, 99, "8 or more"), (5, 8, "5 to 8"), (0, 5, "under 5")),
             "AST": ((6, 99, "6 or more"), (3, 6, "3 to 6"), (0, 3, "under 3")),
             "3PM": ((2.5, 99, "2.5 or more"), (1.5, 2.5, "1.5 to 2.5"), (0, 1.5, "under 1.5"))}

    def scope(rows):
        if not rows:
            return None
        out = {"nights": len({r["date"] for r in rows}), "player_games": len({(r["date"], r["player_id"]) for r in rows}),
               "from": min(r["date"] for r in rows), "to": max(r["date"] for r in rows), "stats": {}, "lines": {}}
        for s in STATS:
            z = [r for r in rows if r["stat"] == s]
            out["stats"][s] = {"groups": {name: report_group([r for r in z if test(r)]) for name, test in groups},
                               "by_size": [dict(report_group([r for r in z if lo <= fnum(r["expected"], 0) < hi]) or {}, label=label)
                                           for lo, hi, label in sizes[s]]}
            out["lines"][s] = report_lines(z)
        out["lines"]["all"] = report_lines(rows)
        return out

    nights = []
    for d in sorted({r["date"] for r in played}):
        z = [r for r in played if r["date"] == d]
        pts = report_group([r for r in z if r["stat"] == "PTS"])
        row = {"date": d, "live": dt.date.fromisoformat(d) >= LIVE_FROM, "players": len({r["player_id"] for r in z}),
               "games": len({r["game_id"] for r in z})}
        for s in STATS:
            g = report_group([r for r in z if r["stat"] == s])
            row[s] = {k: g.get(k) for k in ("reached", "within20", "floor_hit", "mae", "naive_mae", "bias")} if g else None
        ln = report_lines(z)
        row["lines"] = {"n": ln["n"], "went_over": ln["went_over"], "model_closer": ln["model_closer"]} if ln else None
        nights.append(row)

    last_date = max(r["date"] for r in played) if played else None
    last = [r for r in played if r["date"] == last_date]
    def card(r):
        return {"player": r["player"], "team": r["team"], "stat": r["stat"], "expected": fnum(r["expected"]),
                "actual": fnum(r["actual"]), "floor": fnum(r["floor"]), "line": fnum(r.get("line")),
                "minutes": fnum(r["actual_minutes"]), "proj_minutes": fnum(r["minutes"])}
    beats, misses = {}, {}
    for s in STATS:         # biggest beats and misses of the last slate, for each stat
        by_gap = sorted([r for r in last if r["stat"] == s], key=lambda r: fnum(r["actual"]) - fnum(r["expected"]))
        misses[s] = [card(r) for r in by_gap[:8]]
        beats[s] = [card(r) for r in by_gap[::-1][:8]]
    report = {
        "generated_et": dt.datetime.now(ET).strftime("%Y-%m-%d %I:%M %p ET"), "live_from": str(LIVE_FROM), "model": MODEL_VERSION,
        "close": CLOSE,
        "live": scope([r for r in played if dt.date.fromisoformat(r["date"]) >= LIVE_FROM]),
        "all": scope(played),
        "last": {"date": last_date, "scope": scope(last), "misses": misses, "beats": beats},
        "nights": nights,
    }
    (docs / "data").mkdir(parents=True, exist_ok=True)
    (docs / "data" / "report.json").write_text(json.dumps(report, separators=(",", ":")))
    return report


def run_grade(date, data, docs):
    grade_leans(date, data)
    grade_trusted(date, data)
    grade_trusted(date, data, "floorsoft", FLOORSOFT_FIELDS)
    grade_parlays(date, data)
    rows = grade_one(date, data)
    if rows is None:
        print(f"nothing to grade for {date} (need projections, box scores and team stats)")
        return
    last, games = summarize_grades(rows)
    last["date"] = str(date)
    last["left_early"] = sorted({f"{r['player']} ({fnum(r['actual_minutes']):.0f} min)" for r in rows if left_early(r)})
    last["did_not_play"] = sorted({r["player"] for r in rows if str(r["played"]) != "True"})
    last["blowout_calls"] = [{"game": f"{g[3]} / {g[2]}", "p_blowout": g[0], "margin": g[1]}
                             for g in sorted(games.values(), key=lambda g: -g[0])]
    every = []
    for p in sorted((data / "graded").glob("*.csv")):
        every.extend(read_csv(p))
    allnights, _ = summarize_grades(every)
    allnights["nights"] = len({r["date"] for r in every})
    last["game_preds"] = grade_games(data, [str(date)])
    allnights["game_preds"] = grade_games(data, sorted(p.stem for p in (data / "gamepreds").glob("*.csv")))
    (docs / "data").mkdir(parents=True, exist_ok=True)
    # the live record: only slates projected before tip by the scheduled runs
    live_rows = [r for r in every if dt.date.fromisoformat(r["date"]) >= LIVE_FROM]
    live = None
    if live_rows:
        live, _ = summarize_grades(live_rows)
        live["nights"] = len({r["date"] for r in live_rows})
        live["game_preds"] = grade_games(data, sorted(p.stem for p in (data / "gamepreds").glob("*.csv")
                                                      if dt.date.fromisoformat(p.stem) >= LIVE_FROM))
    (docs / "data" / "grade.json").write_text(json.dumps(
        {"last": last, "all": allnights, "live": live, "live_from": str(LIVE_FROM), "model": MODEL_VERSION,
         "leans": lean_record(data), "trusted": trusted_record(data), "floorsoft": floorsoft_record(data), "parlays": parlay_record(data, LIVE_FROM),
         "parlays_as_locked": parlay_record(data, LIVE_FROM, view="as_locked"),
         "parlays_replay": parlay_record(data, None, "parlays_replay"), "parlay_history": parlay_history(data),
         "parlay_conf": parlay_confidence(data, LIVE_FROM), "parlay_conf_replay": parlay_confidence(data, None, "parlays_replay")},
        separators=(",", ":")))
    build_report(every, docs)
    s = last["stats"].get("PTS", {})
    print(f"graded {date}: {last['player_games']} player-games, PTS bias {s.get('bias')} MAE {s.get('mae')}, "
          f"floor hit {s.get('floor_hit')}; all nights: {allnights['nights']}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["project", "grade"])
    ap.add_argument("--date", help="YYYY-MM-DD; default is today (US Eastern) for project, yesterday for grade")
    ap.add_argument("--data", default="data")
    ap.add_argument("--docs", default="docs")
    ap.add_argument("--now", help="testing: pretend the run happens at this UTC time (ISO format)")
    a = ap.parse_args()
    today = dt.datetime.now(ET).date()
    if a.date:
        date = dt.date.fromisoformat(a.date)
    else:
        date = today if a.cmd == "project" else today - dt.timedelta(days=1)
    data, docs = pathlib.Path(a.data), pathlib.Path(a.docs)
    if a.cmd == "grade":
        if a.date:
            return run_grade(date, data, docs)
        # no date given: catch up on the last few days, oldest first, so a missed morning heals itself
        for back in (4, 3, 2, 1):
            run_grade(today - dt.timedelta(days=back), data, docs)
        return
    now = dt.datetime.fromisoformat(a.now).replace(tzinfo=dt.timezone.utc) if a.now else None
    # a past date is a replay: every game is projected fresh, nothing is locked
    run_project(date, data, docs, now=now, lock=(date >= today))


if __name__ == "__main__":
    main()
