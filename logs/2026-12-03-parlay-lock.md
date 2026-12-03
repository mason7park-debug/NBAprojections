# Parlay lock (Dec 3, 2026)

The parlays used to rebuild on every run until tip, so they changed on every refresh.

## What changed
- **Preview, then lock.** Before 5pm ET (or 30 minutes before the first tip, if earlier) the parlays are a
  preview, rebuilt every run and marked `status=preview`. The first run after that time builds them once more and
  freezes them (`status=locked`, `locked_utc`). Previews never count toward a record.
- **Swaps only for ruled-out players.** After the lock, if a player in a combo is ruled out before his game, that
  combo stays in the file as `swapped_out` (with `swap_reason` and `swapped_utc`) and the best open replacement goes
  in as `swap_in`, keeping the same star number. Nothing else moves a locked pick.
- **Two records.** The live record counts what was showing at tip (`locked` + `swap_in`). The "as locked" record
  counts the original picks (`locked` + `swapped_out`), so swaps can be judged. Rows from before this change have no
  status and count in both.
- **Price log.** Every run after the lock writes each live combo's estimated Kalshi payout to
  `data/parlays/prices/<date>.csv` until its first game tips. `kalshi_lock` is the payout at the lock and
  `kalshi_close` the last one before tip; the record shows how often the starred picks' payout shrank (market
  moved toward the pick) or grew.
- **Missed lock.** If no run landed after the lock time, grading treats the last preview as locked and says so in
  `swap_reason`.
- New scheduled runs at about 5:03pm and 7:07pm ET.

Tested on Dec 1 and Dec 2 in a scratch copy: preview at 2pm, lock at 5:10pm, a made-up "Out" for a starred
player at 6pm (swapped once, not again on later runs), then grading for both records.
