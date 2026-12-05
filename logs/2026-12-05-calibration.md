# Calibration and matchup-proof check, 2026-12-05 (no settings changed)

Checked on 21 live nights (11/12 to 12/04) and a full replay of every night from 10/30.

## Calibration: fine as is
Last 10 live nights (11/23 to 12/04, 1,123 player-games per stat):

| stat | bias | miss | season-avg miss | floor hit | ceiling passed |
|---|---|---|---|---|---|
| PTS | +0.06 | 4.70 | 4.82 | 85.6% | 5.4% |
| REB | +0.12 | 1.91 | 1.94 | 87.7% | 5.3% |
| AST | +0.10 | 1.48 | 1.48 | 89.8% | 4.5% |
| 3PM | +0.03 | 0.98 | 0.99 | 94.2% | 3.7% |

Over chances match what happened (said 40-50%: 48%; said 50-60%: 52%). Threes "at least" chances
match (68/68, 40/42, 21/21). Ceilings are now reached about 5% of the time, the target.

## Minutes by role: real, but fixing it does not move the stats
Live nights: stars +0.6, other starters +0.9, bench -0.9 minutes (actual minus projected). Starters
run +1.7 in games decided by under 10 and -2.4 in 20+ point games. Replays with the new
`NBA_ROLE_MIN_STARTER` / `NBA_ROLE_MIN_BENCH` settings:

| version | live min miss | live PTS miss | earlier min miss | earlier PTS miss |
|---|---|---|---|---|
| now (0 / 0) | 4.351 | 4.885 | 4.321 | 4.986 |
| +0.5 / -0.5 | 4.278 | 4.878 | 4.302 | 4.984 |
| +0.8 / -0.8 | 4.251 | 4.876 | 4.306 | 4.986 |

Minutes get better, stats change in the third decimal, and earlier-night PTS bias goes from -0.07
to -0.21. Left off (default 0). Worth turning on only if minutes are shown as their own number.

## Matchup-proof (scripts/matchup_proof.py)
Leave-one-game-out: how much a player's output moves when the opponent allows more or less to his
position (1 = moves fully with the defense factor, 0 = not at all), 250 players with 12+ games of
15+ minutes.

| stat | league | by group |
|---|---|---|
| PTS | 0.16 | centers 0.04, forwards 0.12, guards 0.24; under 10 ppg 0.31, stars 0.13 |
| REB | 0.26 | centers 0.32, stars 0.37 |
| AST | 0.28 | guards 0.45, forwards 0.02 |
| 3PM | 0.12 | (model already ignores the matchup for threes) |

**Players:** splitting each player's games into odd and even, the two halves' sensitivity
correlates at r = 0.09 (PTS), 0.06 (REB), -0.09 (AST), 0.14 (3PM). With about 20 games each, a
"matchup-proof player" list would be noise. Recheck around 40 games.

**Weaker matchup in the model** (`NBA_MATCHUP_FULL_AT` 40 -> 100, `NBA_ZONE_FULL_AT` 20 -> 80):
live PTS miss 4.885 -> 4.888, earlier 4.986 -> 4.994. No gain; the 0.85-1.15 cap already keeps the
adjustment small. Left as is. Live misses by matchup agree: tough-matchup PTS +0.29, soft +0.14.
