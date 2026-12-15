"""GitHub starts the watch's evening schedule about 10 hours late, so it used to sleep through the
day and hit its time limit before the first tip. When to start, quit and refresh is tested here."""
import datetime as dt, os, pathlib, sys, tempfile, unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))
import lineup_watch as lw


def et(h, m=0):
    return dt.datetime(2026, 12, 15, h, m, tzinfo=lw.ET)


class NextStep(unittest.TestCase):
    night = [et(19), et(20), et(22, 30)]

    def test_morning_start_quits_at_once(self):
        self.assertEqual(lw.next_step(et(9, 56), self.night, started=False)[0], "early")

    def test_evening_start(self):
        self.assertEqual(lw.next_step(et(17), self.night, started=False), ("wait", 30))
        self.assertEqual(lw.next_step(et(17, 30), self.night, started=False)[0], "check")

    def test_late_game_is_still_watched(self):
        self.assertEqual(lw.next_step(et(22, 29), self.night, started=True)[0], "check")
        self.assertEqual(lw.next_step(et(22, 30), self.night, started=True)[0], "done")

    def test_gap_between_afternoon_and_night_games_does_not_quit(self):
        self.assertEqual(lw.next_step(et(15, 30), [et(15), et(21)], started=True)[0], "wait")

    def test_no_games(self):
        self.assertEqual(lw.next_step(et(17), [], started=False)[0], "done")


class Due(unittest.TestCase):
    def test_nightly_runs_start_it_in_time(self):
        self.assertFalse(lw.due(et(16), [et(19)]))
        self.assertTrue(lw.due(et(17), [et(19)]))
        self.assertTrue(lw.due(et(19, 30), [et(19), et(22)]))
        self.assertFalse(lw.due(et(22), [et(19), et(22)]))
        self.assertFalse(lw.due(et(17), []))

    def test_due_never_starts_a_run_that_would_quit(self):
        for minutes in range(0, 24 * 60, 10):
            now = et(0) + dt.timedelta(minutes=minutes)
            if lw.due(now, NextStep.night):
                self.assertIn(lw.next_step(now, NextStep.night, started=False)[0], ("wait", "check"))


class Refresh(unittest.TestCase):
    def test_refresh_when_page_is_old(self):
        now = et(20).astimezone(dt.timezone.utc)
        stamp = lambda m: (now - dt.timedelta(minutes=m)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.assertFalse(lw.refresh_due(now, stamp(12), None))
        self.assertTrue(lw.refresh_due(now, stamp(31), None))
        self.assertTrue(lw.refresh_due(now, None, None))

    def test_a_failing_refresh_is_not_retried_every_check(self):
        now = et(20).astimezone(dt.timezone.utc)
        self.assertFalse(lw.refresh_due(now, None, now - dt.timedelta(minutes=4)))
        self.assertTrue(lw.refresh_due(now, None, now - dt.timedelta(minutes=11)))


class WholeDay(unittest.TestCase):
    """Runs main() against a fake clock, started the way the nightly workflow starts it."""

    def day(self, tip_times, nightly, extra_starts=()):
        clock, checks, runs = [et(8)], [], []

        class Clock(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return clock[0].astimezone(tz)
        fake = mock.Mock(wraps=dt, datetime=Clock, timezone=dt.timezone, timedelta=dt.timedelta)
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(lw, "dt", fake), mock.patch.object(lw, "sync"), mock.patch.object(lw, "log"), \
             mock.patch.object(lw, "tips", lambda d: {str(i): t for i, t in enumerate(tip_times)} if d == et(8).date() else {}), \
             mock.patch.object(lw, "check", lambda d, last: checks.append(clock[0])), \
             mock.patch.object(lw.time, "monotonic", lambda: clock[0].timestamp()), \
             mock.patch.object(lw.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + dt.timedelta(seconds=s))), \
             mock.patch.object(sys, "argv", ["lineup_watch.py"]):
            free_at = et(0)
            for start in sorted(list(nightly) + list(extra_starts)):
                if start < free_at or (start not in extra_starts and not lw.due(start, tip_times)):
                    continue
                clock[0] = start
                while True:
                    out = os.path.join(tmp, f"out{len(runs)}")
                    with mock.patch.dict(os.environ, {"GITHUB_OUTPUT": out}):
                        began = clock[0]
                        lw.main()
                        runs.append((clock[0] - began).total_seconds() / 60)
                    if not os.path.exists(out):
                        break
                free_at = clock[0]
        return checks, runs

    def covered(self, checks, tip_times):
        for t in tip_times:
            self.assertTrue(any(dt.timedelta(0) <= t - c <= dt.timedelta(minutes=6) for c in checks), f"nothing just before {t}")

    nightly = [et(h, m) for h in range(8, 20) for m in (0, 30) if (h, m) != (16, 0)]

    def test_weeknight(self):
        tips = [et(19), et(19, 30), et(20), et(21), et(22, 30)]
        checks, runs = self.day(tips, self.nightly)
        self.covered(checks, tips)
        self.assertLessEqual(max(runs), lw.MAX_MINUTES)

    def test_late_github_start_in_the_morning_does_not_block_the_evening(self):
        tips = [et(19), et(22)]
        checks, runs = self.day(tips, self.nightly, extra_starts=[et(9, 56), et(11, 10)])
        self.covered(checks, tips)
        self.assertEqual(runs[:2], [0, 0])

    def test_weekend_afternoon_into_night(self):
        tips = [et(13), et(15, 30), et(18), et(20, 30), et(22, 30)]
        checks, runs = self.day(tips, self.nightly)
        self.covered(checks, tips)
        self.assertGreater(len(runs), 1)          # one run cannot cover it, so it must have handed over

    def test_two_late_games_like_dec_15(self):
        tips = [et(20), et(23)]
        self.covered(self.day(tips, self.nightly)[0], tips)


if __name__ == "__main__":
    unittest.main()
