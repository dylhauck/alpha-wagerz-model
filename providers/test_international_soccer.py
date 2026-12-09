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
if __name__=="__main__":unittest.main()
