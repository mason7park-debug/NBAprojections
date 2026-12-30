"""A player traded during the day can be projected for two teams on one date. Each row must be
graded on the game it belongs to, never on whatever game he ended up playing in."""
import csv, datetime as dt, pathlib, sys, tempfile, unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))
import nightly

DATE = dt.date(2026, 12, 13)
BOX = ["game_id", "team", "player_id", "player", "dnp", "MIN", "PTS", "3PT", "REB", "AST"]


def put(path, rows, cols=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols or list(rows[0]))
        w.writeheader()
        w.writerows(rows)


class TradedPlayer(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = d = pathlib.Path(self.tmp.name)
        put(d / "boxscores" / f"{DATE}.csv", [
            dict(zip(BOX, ["G2", "NO", "7", "Traded Guy", "False", 34, 28, "3-6", 7, 1])),
            dict(zip(BOX, ["G1", "BKN", "8", "Other Guy", "False", 30, 12, "1-2", 4, 5]))])
        put(d / "teamstats" / f"{DATE}.csv", [
            {"game_id": "G1", "team": "BKN", "margin": -5}, {"game_id": "G2", "team": "NO", "margin": 3}])

    def tearDown(self):
        self.tmp.cleanup()

    def test_projection_rows(self):
        put(self.data / "projections" / f"{DATE}.csv", [
            {"date": str(DATE), "game_id": g, "player_id": "7", "player": "Traded Guy", "team": t, "stat": "PTS",
             "model": "2026-12-07"} for g, t in (("G1", "BKN"), ("G2", "NO"))])
        old, new = nightly.grade_one(DATE, self.data)
        self.assertFalse(old["played"])
        self.assertEqual(old["actual"], "")
        self.assertTrue(new["played"])
        self.assertEqual(new["actual"], 28.0)
        self.assertEqual(new["actual_minutes"], 34.0)

    def test_leans(self):
        put(self.data / "leans" / f"{DATE}.csv", [
            {"date": str(DATE), "game_id": g, "player_id": "7", "stat": "PTS", "line": 20, "side": "over"}
            for g in ("G1", "G2")], nightly.LEAN_FIELDS)
        nightly.grade_leans(DATE, self.data)
        self.assertEqual([r["result"] for r in nightly.read_csv(self.data / "leans" / f"{DATE}.csv")], ["void", "win"])

    def test_trusted(self):
        put(self.data / "trusted" / f"{DATE}.csv", [
            {"date": str(DATE), "game_id": g, "player_id": "7", "stat": "PTS", "line": 15} for g in ("G1", "G2")],
            nightly.TRUSTED_FIELDS)
        nightly.grade_trusted(DATE, self.data)
        self.assertEqual([r["result"] for r in nightly.read_csv(self.data / "trusted" / f"{DATE}.csv")], ["void", "hit"])

    def test_parlays(self):
        put(self.data / "parlays" / f"{DATE}.csv", [
            {"date": str(DATE), "combo_id": c, "game_id": g, "player_id": "7", "stat": "PTS", "line": 15, "status": "locked"}
            for c, g in (("a", "G1"), ("b", "G2"))], nightly.PARLAY_FIELDS)
        nightly.grade_parlays(DATE, self.data)
        self.assertEqual([r["result"] for r in nightly.read_csv(self.data / "parlays" / f"{DATE}.csv")], ["void", "win"])


class VersionLabel(unittest.TestCase):
    """Rebounds, assists and threes went to the model's own numbers on 2026-12-07, but the label
    was left at 2026-12-04."""
    def test_label(self):
        f = nightly.model_label
        self.assertEqual(f({"date": "2026-12-06", "model": "2026-12-04"}), "2026-12-04")
        self.assertEqual(f({"date": "2026-12-07", "model": "2026-12-04"}), "2026-12-07")
        self.assertEqual(f({"date": "2026-12-20", "model": "2026-12-15"}), "2026-12-15")
        self.assertEqual(f({"date": "2026-11-13", "model": ""}), "")
        self.assertGreaterEqual(nightly.MODEL_VERSION, "2026-12-07")


if __name__ == "__main__":
    unittest.main()
