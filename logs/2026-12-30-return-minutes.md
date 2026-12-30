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
Scaling the graded rows (37 player-games): points miss 3.22 -> 3.11 before Dec 6 (12) and 4.55 -> 4.03 since (25);
rebounds 2.37 -> 2.61 and 2.07 -> 1.85; assists 1.80 -> 1.69 and 1.36 -> 1.36.
Only 2 first games back were projected, so game 1 borrows game 2's number. The sample is small; recheck at 80+.

## Warning only
Second night of a back-to-back: players who logged 24+ minutes the night before sat 13% of the time, against 4%
otherwise. It is a few players: James, Embiid and VanVleet had sat all 4 of theirs. Flagged at 2+ sat and half or more.
