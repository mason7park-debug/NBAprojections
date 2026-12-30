# Minutes after an injury, 2026-12-30 (model 2026-12-30)

Owner's request: warn about players coming back from injury, above all long ones. His view was that a
couple of missed games should not need it. The record agrees.

Players listed out hurt, nights from 11/19 (when first games back were already trimmed 7%). Minutes against the projection,
and against the player's own last 10 games before the absence. All other player-games: +0.1, 16.5% short by 5+.

| missed | game back | n | vs projection | short by 5+ | share of usual minutes |
|---|---|---|---|---|---|
| 1 | first | 80 | +1.5 | 16% | 99% |
| 2 | first | 25 | -0.3 | 24% | 93% |
| 3 | first | 10 | +4.0 | 0% | 106% |
| 4 to 7 | second | 16 | -0.6 | 12% | 95% |
| **8+** | **second** | 16 | **-4.5** | **56%** | **83%** |
| **8+** | **third** | 15 | **-2.4** | 33% | 93% |

## What changed
`NBA_LONG_RETURN`: minutes x0.88 in games 1 and 2 back, x0.93 in game 3, after 8+ missed games hurt.

**Corrected the same day.** The first version of this log scaled the graded rows and claimed the points miss
since Dec 6 fell from 4.55 to 4.03. That was too high. Every live night (11/12 to 12/29) rerun through the real
script with the cut off and on, 36 player-games by players it applies to:

| average miss | off | on | floor held, off -> on |
|---|---|---|---|
| minutes | 4.69 | 4.05 | |
| points | 4.72 | 4.66 | 89% -> 89% |
| rebounds | 2.32 | 2.12 | 83% -> 86% |
| assists | 1.48 | 1.42 | 83% -> 89% |
| threes | 1.12 | 1.12 | 92% -> 97% |

Points since Dec 6: 5.52 -> 5.45 (25). Resampling players, only the rebounds gain is clear of zero. Setting the cut
without each player's own games, the minutes miss is still 4.15. Nobody else's numbers move, and the overall points
miss stays 4.87. Only 2 first games back were projected, so game 1 borrows game 2's number. The sample is small; recheck at 80+.

## Warning only
Second night of a back-to-back: players who logged 24+ minutes the night before sat 13% of the time, against 4%
otherwise. It is a few players: James, Embiid and VanVleet had sat all 4 of theirs. Flagged at 2+ sat and half or more.
Tested with only what was known each day (15+ minutes the night before): flagged players sat 18 of 42 times (43%),
everyone else 11%. Split by record: sat every one so far, 9 of 13 ("likely to rest"); at least half, 9 of 29 ("might rest").
