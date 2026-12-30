"""Expected lineups replace the model's guess at the starting five, without ever starting a player
who is ruled out. Runs the real projection step on the saved Dec 13 data with made-up lineups."""
import contextlib, csv, datetime as dt, io, json, pathlib, shutil, sys, tempfile, unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import nightly

DATE, GAME = dt.date(2026, 12, 13), "401910102"      # LAC at SA
FOLDERS = ("boxscores", "teamstats", "prior")


class ExpectedLineups(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.data = pathlib.Path(cls.tmp.name) / "data"
        for f in FOLDERS:
            (cls.data / f).mkdir(parents=True)
            for p in (ROOT / "data" / f).glob("*.csv"):
                if not p.stem.startswith("2026-") or p.stem < str(DATE):
                    shutil.copy(p, cls.data / f)
        for f in ("slate", "odds"):
            (cls.data / f).mkdir()
            rows = [r for r in nightly.read_csv(ROOT / "data" / f / f"{DATE}.csv") if r["game_id"] == GAME]
            cls.put(f, rows)
        cls.base = cls.run_model([], [])

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    @classmethod
    def put(cls, folder, rows, cols=None):
        (cls.data / folder).mkdir(exist_ok=True)
        with (cls.data / folder / f"{DATE}.csv").open("w", newline="") as f:
            w = csv.DictWriter(f, cols or list(rows[0])); w.writeheader(); w.writerows(rows)

    @classmethod
    def run_model(cls, lineup, out, status="Expected"):
        """{"roles": {name: role}, "block": SA's block on the page} with this five and these players Out."""
        cls.put("lineups", [{"team": "SA", "player": n, "pos": "", "status": status, "source": "t", "updated": ""} for n in lineup],
                ["team", "player", "pos", "status", "source", "updated"])
        ids = {r["player"]: r["player_id"] for p in sorted((cls.data / "boxscores").glob("*.csv")) for r in nightly.read_csv(p)}
        cls.put("injuries", [{"game_id": GAME, "team": "SA", "player_id": ids[n], "player": n, "status": "Out"} for n in out],
                ["game_id", "team", "player_id", "player", "status"])
        docs = pathlib.Path(cls.tmp.name) / "docs"
        with mock.patch.object(nightly, "SIMS", 200), contextlib.redirect_stdout(io.StringIO()):
            nightly.run_project(DATE, cls.data, docs, lock=False)
        g = json.loads((docs / "data" / f"{DATE}.json").read_text())["games"][0]
        block = next(t for t in g["teams"] if t["team"] == "SA")
        return {"roles": {p["name"]: p["role"] for p in block["players"]}, "min": {p["name"]: p["min"] for p in block["players"]}, "block": block}

    def five(self, r):
        return sorted(n for n, role in r["roles"].items() if role == "starter")

    def setUp(self):
        self.guess = self.five(self.base)
        self.bench = next(n for n, role in self.base["roles"].items() if role == "bench")
        self.swap = self.guess[:4] + [self.bench]

    def test_expected_five_starts(self):
        r = self.run_model(self.swap, [])
        self.assertEqual(self.five(r), sorted(self.swap))
        self.assertEqual(r["block"]["lineup"]["status"], "expected")

    def test_ruled_out_player_never_starts_and_the_spot_is_filled(self):
        r = self.run_model(self.swap, [self.guess[0]])
        self.assertNotIn(self.guess[0], r["roles"])
        self.assertEqual(len(self.five(r)), 5)
        self.assertTrue(set(self.swap) - {self.guess[0]} <= set(self.five(r)))

    def test_too_few_known_names_keeps_the_guess(self):
        r = self.run_model(self.swap[:2] + ["No Body", "Nobody Else", "Third Unknown"], [])
        self.assertEqual(self.five(r), self.guess)
        self.assertIsNone(r["block"]["lineup"])

    def test_unknown_fifth_starter_is_not_replaced_by_a_guess(self):
        r = self.run_model(self.guess[:4] + ["Brand New"], [])
        self.assertEqual(self.five(r), self.guess[:4])
        self.assertEqual(r["block"]["lineup"]["unknown"], ["Brand New"])

    def test_confirmed_still_beats_the_injury_list(self):
        r = self.run_model(self.swap, [self.guess[0]], status="Confirmed")
        self.assertEqual(self.five(r), sorted(self.swap))
        self.assertEqual(r["block"]["lineup"]["status"], "confirmed")

    def test_same_five_changes_nothing(self):
        self.assertEqual(self.run_model(self.guess, [])["min"], self.base["min"])

    def test_off_switch(self):
        with mock.patch.object(nightly, "LINEUPS_EXPECTED", "off"):
            self.assertEqual(self.five(self.run_model(self.swap, [])), self.guess)


class Blowout(unittest.TestCase):
    def test_setting(self):
        self.assertEqual(nightly.SD, 13.5)
        self.assertAlmostEqual(nightly.p_blowout(0), 0.138, places=3)

    def test_tags_stay_on_the_same_spreads(self):
        def old(s):           # the rule until 2026-12-15: 21% and 27% with a setting of 15
            p = (1 - nightly.phi((20 - s) / 15)) + (1 - nightly.phi((20 + s) / 15))
            return "Low" if p < 0.21 else ("Medium" if p <= 0.27 else "High")
        for half in range(0, 50):
            self.assertEqual(nightly.tag(half / 2), old(half / 2), half / 2)
            self.assertEqual(nightly.tag(-half / 2), old(half / 2), -half / 2)


if __name__ == "__main__":
    unittest.main()
