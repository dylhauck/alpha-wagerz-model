import unittest
from datetime import datetime, timezone
from providers.international_baseball import event, final, grade, candidates, tickets, settle_tickets, league_name

class InternationalBaseballTests(unittest.TestCase):
    def game(self,i):
        return {"game_id":str(i),"league":"NPB","away_name":"Away","home_name":"Home","model":{"away_win_probability":25,"home_win_probability":75,"away_margin":-2,"home_margin":2,"margin_sd":3,"projected_total":10,"total_sd":3},"market":{"moneyline":{"home":110,"away":-120},"spread":{"home_line":-1.5,"away_line":1.5,"home_odds":110,"away_odds":-120},"total":{"line":8.5,"over_odds":110,"under_odds":-120}}}
    def test_leagues(self):
        self.assertEqual(league_name({"slug":"japan-npb"}),"NPB")
        self.assertIsNone(league_name({"slug":"usa-mlb"}))
    def test_excludes_domestic_and_college(self):
        for name in ("USA - Appalachian League","USA - NCAA, Regular Season","USA - MiLB, Triple-A International League","Canada - College Baseball","Mexico - Minor League"):
            self.assertIsNone(league_name({"slug":name.lower().replace(" ","-"),"name":name}))
        self.assertEqual(league_name({"slug":"venezuela-lvbp","name":"Venezuela - LVBP"}),"Venezuela - LVBP")
        self.assertEqual(league_name({"slug":"international-world-baseball-classic"}),"World Baseball Classic")
    def test_youth_and_phase(self):
        self.assertIsNone(league_name({"slug":"international-u18","name":"International - U18 World Cup"}))
        self.assertEqual(league_name({"slug":"venezuela-lvbp-playoffs","name":"Venezuela - LVBP, Playoffs"}),"Venezuela - LVBP")
    def test_final(self):
        e={"id":1,"date":"2025-04-01T10:00:00Z","away":"A","home":"B","status":"settled","scores":{"away":3,"home":4}}
        g=event(e,"NPB","japan-npb")
        self.assertEqual(final(e,g,datetime(2026,1,1,tzinfo=timezone.utc))["home_runs"],4)
        self.assertIsNone(final(dict(e,status="pending"),g,datetime(2026,1,1,tzinfo=timezone.utc)))
    def test_grade(self):
        result={"away_runs":3,"home_runs":5}
        self.assertEqual(grade({"side":"home","kind":"moneyline","line":0},result),"win")
        self.assertEqual(grade({"side":"away","kind":"spread","line":1.5},result),"loss")
        self.assertEqual(grade({"side":"over","kind":"total","line":8},result),"push")
        self.assertEqual(grade({"side":"home","kind":"moneyline","line":0},None),"pending")
    def test_tickets(self):
        games=[self.game(i) for i in range(15)]
        groups=tickets(games)
        self.assertTrue(groups["straight:moneyline"])
        self.assertTrue(groups["parlay:moneyline"])
        self.assertTrue(groups["lotto:moneyline"])
        for key,ts in groups.items():
            self.assertLessEqual(len(ts),6)
            for t in ts:
                self.assertEqual(len(t["legs"]),len({l["game_id"] for l in t["legs"]}))
                self.assertGreaterEqual(t["odds"],-150 if key.startswith("straight") else 10000 if key.startswith("lotto") else 500)
        settled=settle_tickets(groups,{str(i):{"away_runs":3,"home_runs":5} for i in range(15)})
        self.assertEqual(settled["straight:moneyline"][0]["grade"],"win")
    def test_missing_model(self):
        self.assertEqual(candidates(dict(self.game(1),model=None)),[])
    def test_timeout_retries(self):
        from unittest.mock import patch
        from providers.international_baseball import get
        with patch.dict("os.environ",{"ODDS_API_IO_KEY":"test"}), patch("providers.international_baseball.time.sleep"), patch("providers.international_baseball.api.api_get",side_effect=[TimeoutError("read"),TimeoutError("read"),[]]) as fetch:
            self.assertEqual(get("events",league="test"),[])
            self.assertEqual(fetch.call_count,3)
    def test_no_retry_on_auth_error(self):
        from unittest.mock import patch
        from providers.international_baseball import get
        with patch.dict("os.environ",{"ODDS_API_IO_KEY":"test"}), patch("providers.international_baseball.api.api_get",side_effect=RuntimeError("HTTP 401: unauthorized")) as fetch:
            with self.assertRaises(RuntimeError):get("events")
            self.assertEqual(fetch.call_count,1)
if __name__=="__main__":unittest.main()
