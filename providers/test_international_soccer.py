import unittest
from providers.international_soccer import COMPETITIONS, league_matches, settle_pick, ticket_groups, grade_groups, competition_module
from providers.mls import update

class InternationalSoccerTests(unittest.TestCase):
    def test_leagues(self):
        self.assertEqual(len(COMPETITIONS),8)
        self.assertTrue(league_matches({"slug":"england-premier-league"},COMPETITIONS["Premier League"][1]))
        self.assertFalse(league_matches({"slug":"england-premier-league-women"},COMPETITIONS["Premier League"][1]))
        self.assertFalse(league_matches({"slug":"usa-mls"},COMPETITIONS["Premier League"][1]))
    def test_module_isolation(self):
        orig=update.ESPN
        a=competition_module("Premier League");b=competition_module("La Liga")
        self.assertTrue(a.ESPN.endswith("/eng.1"))
        self.assertTrue(b.ESPN.endswith("/esp.1"))
        self.assertNotEqual(a.CACHE,b.CACHE)
        self.assertEqual(update.ESPN,orig)
    def test_settlement(self):
        g={"game_id":"1","away_team":"A","home_team":"H","scores":{"Full Game":[1,2]},"status":"STATUS_FULL_TIME"}
        for cat,label,expected in [("Moneylines","H ML","win"),("Moneylines","Draw ML","loss"),("Spreads","A +1","push"),("Spreads","H -1.5","loss"),("Over / Unders","Over 2.5","win"),("Anytime Goal Scorer","P to score","pending")]:
            self.assertEqual(settle_pick({"category":cat,"label":label},g,[]),expected)
    def test_tickets(self):
        picks=[{"game_id":str(i),"category":"Moneylines","label":"H ML","matchup":"A @ H","odds":110,"probability":.7} for i in range(15)]
        groups=ticket_groups(picks)
        for name,threshold in [("Parlays:Moneylines",6),("Lottos:Moneylines",101)]:
            self.assertTrue(groups[name])
            for t in groups[name]:
                self.assertGreaterEqual(t["d"],threshold)
                self.assertEqual(len(t["legs"]),len({p["game_id"] for p in t["legs"]}))
        self.assertEqual(len(groups["Straight Bets:Moneylines"]),6)
        results={str(i):{"game_id":str(i),"away_team":"A","home_team":"H","scores":{"Full Game":[1,2]}} for i in range(15)}
        graded=grade_groups(groups,results,[])
        self.assertEqual(graded["Parlays:Moneylines"][0]["grade"],"win")
        self.assertNotIn("grade",groups["Parlays:Moneylines"][0])

class SlateRetentionTests(unittest.TestCase):
    def test_today_survives_kickoff_and_final(self):
        from datetime import datetime,date,timezone
        from providers.international_soccer import select_slates
        from providers.mls.update import stamp
        now=datetime(2026,12,9,20,30,tzinfo=timezone.utc)
        games=[{"game_id":str(i),"game_date":day,"game_datetime_utc":day+"T17:45:00+00:00","state":state}
               for i,(day,state) in enumerate([("2026-12-08","post"),("2026-12-09","post"),("2026-12-09","in"),("2026-12-09","unknown"),("2027-01-19","pre"),("2027-01-20","pre")])]
        dates,active=select_slates(games,date(2026,12,9),now,stamp)
        self.assertEqual(dates,["2026-12-09","2027-01-19"])
        self.assertEqual({g["game_id"] for g in active},{"1","2","3","4"})

if __name__=="__main__":unittest.main()
