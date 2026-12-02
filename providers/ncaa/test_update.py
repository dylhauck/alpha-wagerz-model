import unittest
from providers.ncaa.update import CONFIG, college_league, period_scores, season_for, train
from datetime import date

class CollegeTests(unittest.TestCase):
    def test_periods(self):
        self.assertEqual(period_scores(CONFIG["basketball"],[30,40,8],[35,35,5],78,75),
                         {"1H":[30,35],"2H":[40,35]})
        self.assertEqual(period_scores(CONFIG["football"],[7,3,0,7],[0,7,3,0],17,10)["2H"],[7,3])
        self.assertEqual(period_scores(CONFIG["football"],[7,3],[0,7],17,10),{})
    def test_leagues(self):
        self.assertTrue(college_league(CONFIG["basketball"],{"league":{"slug":"usa-ncaab"}}))
        self.assertFalse(college_league(CONFIG["basketball"],{"league":{"slug":"usa-nba"}}))
        self.assertFalse(college_league(CONFIG["basketball"],{"league":{"slug":"usa-ncaaw"}}))
        self.assertFalse(college_league(CONFIG["football"],{"league":{"slug":"usa-nfl"}}))
    def test_seasons(self):
        self.assertEqual(season_for("basketball",date(2026,12,2)),2027)
        self.assertEqual(season_for("basketball",date(2027,2,2)),2027)
        self.assertEqual(season_for("football",date(2027,1,2)),2026)
    def test_sparse_history(self):
        forecast,status=train("basketball",[])
        self.assertIsNone(forecast("1","2","1H"))
        self.assertEqual(status,{})
if __name__=="__main__":unittest.main()
