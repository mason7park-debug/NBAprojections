"""The official report prints its words about 2 points apart, closer than pdfplumber's default gap,
so "Game Date" came back as "GameDate", no header was found and every report read as 0 rows."""
import csv, datetime as dt, io, pathlib, sys, tempfile, unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))
import fetch_injuries as fi

try:
    import pdfplumber                          # noqa: F401
    from reportlab.pdfgen import canvas
    HAVE = True
except ImportError:
    HAVE = False

X = [20, 100, 170, 240, 400, 560, 640]
HEAD = ["Game Date", "Game Time", "Matchup", "Team", "Player Name", "Current Status", "Reason"]


def make_pdf(pages, header_every_page=True, gap=2.2):
    """Words placed one by one with no space characters between them, like the real report."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(842, 595))

    def cell(x, y, text):
        for w in text.split():
            c.drawString(x, y, w)
            x += c.stringWidth(w, "Helvetica", 8) + gap
    for n, rows in enumerate(pages):
        c.setFont("Helvetica", 8)
        cell(20, 560, "Injury Report: 12/15/26 05:30 PM")
        y = 540
        if n == 0 or header_every_page:
            for x, h in zip(X, HEAD):
                cell(x, y, h)
            y -= 16
        for r in rows:
            for x, t in zip(X, r):
                cell(x, y, t)
            y -= 16
        cell(400, 20, f"Page {n + 1} of {len(pages)}")
        c.showPage()
    c.save()
    return buf.getvalue()


P1 = [["12/15/2026", "08:00 (ET)", "SAS@CLE", "San Antonio Spurs", "Fox, De'Aaron", "Out", "Injury/Illness - Right Hamstring; Strain"],
      ["", "", "", "", "Harper, Dylan", "Questionable", "Injury/Illness - Left Ankle; Sprain"],
      ["", "", "", "Cleveland Cavaliers", "Porter Jr., Craig", "Available", "Injury/Illness - Illness;"],
      ["", "", "", "", "Mobley, Evan", "Questionable", "Injury/Illness - Illness; Illness"]]
P2 = [["", "11:00 (ET)", "DEN@POR", "Denver Nuggets", "Jones, Spencer", "Out", "Injury/Illness - Thumb; Sprain"],
      ["", "", "", "Portland Trail Blazers", "", "", "NOT YET SUBMITTED"],
      ["12/16/2026", "07:00 (ET)", "NYK@BOS", "New York Knicks", "Brunson, Jalen", "Out", "Rest"]]


@unittest.skipUnless(HAVE, "needs pdfplumber and reportlab")
class Parse(unittest.TestCase):
    def check(self, body):
        rows = fi.parse_pdf(body)
        got = [(r["date"], fi.team_code(r["team"], r["matchup"]), fi.flip_name(r["player"]), r["status"]) for r in rows]
        self.assertEqual(got, [
            ("12/15/2026", "SA", "De'Aaron Fox", "Out"), ("12/15/2026", "SA", "Dylan Harper", "Questionable"),
            ("12/15/2026", "CLE", "Craig Porter Jr.", "Available"), ("12/15/2026", "CLE", "Evan Mobley", "Questionable"),
            ("12/15/2026", "DEN", "Spencer Jones", "Out"), ("12/15/2026", "POR", "", "NOT YET SUBMITTED"),
            ("12/16/2026", "NY", "Jalen Brunson", "Out")])
        self.assertEqual(rows[0]["reason"], "Injury/Illness - Right Hamstring; Strain")

    def test_header_on_every_page(self):
        self.check(make_pdf([P1, P2]))

    def test_header_on_first_page_only(self):
        self.check(make_pdf([P1, P2], header_every_page=False))

    def test_wide_word_gap(self):
        self.check(make_pdf([P1, P2], gap=3.6))


class Names(unittest.TestCase):
    def test_run_together(self):
        self.assertEqual(fi.team_code("LosAngelesLakers", "LAL@UTA"), "LAL")
        self.assertEqual(fi.team_code("SanAntonioSpurs", ""), "SA")

    def test_player_ids(self):
        idx = {("POR", "yang hansen"): "1", ("*", "yang hansen"): "1", ("NO", "herbert jones"): "2", ("*", "herbert jones"): "2",
               ("OKC", "jalen williams"): "3", ("OKC", "jaylin williams"): "4", ("SA", "dylan harper"): "5", ("*", "dylan harper"): "5"}
        self.assertEqual(fi.find_id(idx, "SA", "Dylan Harper"), "5")
        self.assertEqual(fi.find_id(idx, "CLE", "Dylan Harper"), "5")       # ESPN still has him on his old team
        self.assertEqual(fi.find_id(idx, "POR", "Hansen Yang"), "1")        # names the other way round
        self.assertEqual(fi.find_id(idx, "NO", "Herb Jones"), "2")          # short first name, only one H. Jones
        self.assertEqual(fi.find_id(idx, "OKC", "J Williams"), "")          # two of them: do not guess
        self.assertEqual(fi.find_id(idx, "CHA", "Michael Ajayi"), "")

    def test_dates(self):
        for t in ("12/15/2026", "12/15/26", "Dec 15, 2026"):
            self.assertEqual(fi.report_date(t), dt.date(2026, 12, 15))
        self.assertIsNone(fi.report_date("soon"))


@unittest.skipUnless(HAVE, "needs pdfplumber and reportlab")
class Build(unittest.TestCase):
    def test_official_wins_and_unfiled_team_keeps_espn(self):
        with tempfile.TemporaryDirectory() as t:
            d = pathlib.Path(t)
            def put(folder, cols, rows):
                (d / folder).mkdir(exist_ok=True)
                with (d / folder / "2026-12-15.csv").open("w", newline="") as f:
                    w = csv.writer(f); w.writerow(cols); w.writerows(rows)
            put("slate", ["game_id", "home", "away"], [["1", "CLE", "SA"], ["2", "POR", "DEN"]])
            put("baseline", ["player_id", "player", "team"], [["10", "De'Aaron Fox", "SA"], ["11", "Dylan Harper", "SA"],
                ["12", "Evan Mobley", "CLE"], ["13", "Spencer Jones", "DEN"], ["14", "Jrue Holiday", "POR"], ["15", "Craig Porter Jr.", "CLE"]])
            put("injuries", ["game_id", "team", "player_id", "player", "status", "type"],
                [["1", "SA", "11", "Dylan Harper", "Out", "Ankle"], ["2", "POR", "14", "Jrue Holiday", "Out", "Shoulder"]])
            now = dt.datetime(2026, 12, 15, 17, 30, tzinfo=fi.ET)
            with mock.patch.object(fi, "espn_feed", return_value={}), \
                 mock.patch.object(fi, "latest_pdf", return_value=(make_pdf([P1, P2]), now)):
                self.assertTrue(fi.build(dt.date(2026, 12, 15), d, now))
            got = {r["player_id"]: (r["status"], r["source"]) for r in fi.read_csv(d / "injuries" / "2026-12-15.csv")}
            self.assertEqual(got, {"10": ("Out", "nba-official"), "11": ("Questionable", "nba-official"),
                                   "12": ("Questionable", "nba-official"), "13": ("Out", "nba-official"),
                                   "14": ("Out", "espn")})


if __name__ == "__main__":
    unittest.main()
