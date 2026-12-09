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

class AlphaPicksRefreshTests(unittest.TestCase):
    def test_all_categories_and_long_price_alternatives(self):
        picks=[]
        for i in range(5):
            for c in ("Moneylines","Spreads","Over / Unders","Player Props","Anytime Goal Scorer"):
                for odds,prob,label in [(100,.7,"short"),(400,.35,"long")]:
                    picks.append({"game_id":str(i),"category":c,"label":c+label+str(i),"odds":odds,"probability":prob})
        groups=ticket_groups(picks)
        for c in ("Moneylines","Spreads","Over / Unders","Player Props","Combos","Anytime Goal Scorer"):
            for mode,minimum in (("Straight Bets",1),("Parlays",6),("Lottos",101)):
                ts=groups[mode+":"+c]
                self.assertTrue(ts,(mode,c))
                self.assertLessEqual(len(ts),6)
                for t in ts:
                    self.assertGreaterEqual(t["d"],minimum)
                    self.assertEqual(len(t["legs"]),len({p["game_id"] for p in t["legs"]}))
        one=ticket_groups(picks[:10])
        self.assertFalse(one["Parlays:Combos"])
    def test_future_refresh_and_started_freeze(self):
        from datetime import datetime,timezone
        from providers.international_soccer import refresh_slate_tickets
        day="2026-12-12";now=datetime(2026,12,9,tzinfo=timezone.utc)
        games=[{"game_id":str(i),"state":"pre","game_datetime_utc":day+"T20:00:00Z","picks":[
            {"game_id":str(i),"category":"Player Props","label":"Player "+str(i),"odds":200,"probability":.6}]} for i in range(5)]
        stored={day:{"Parlays:Player Props":[]}}
        fresh=refresh_slate_tickets(stored,day,games,now,update.stamp)
        self.assertTrue(fresh["Parlays:Player Props"])
        self.assertTrue(fresh["Lottos:Player Props"])
        games[0]["state"]="in"
        games[1]["picks"]=[]
        self.assertEqual(refresh_slate_tickets(stored,day,games,now,update.stamp),fresh)
    def test_alternate_lines_and_combo_settlement(self):
        from providers.international_soccer import alternate_full_game_lines
        quotes=alternate_full_game_lines(update,"FanDuel",[{"name":"Totals","odds":[{"hdp":2.5,"over":"1.90","under":"2.0"},{"hdp":3.5,"over":"3.0","under":"1.4"},{"hdp":3,"over":"2.0","under":"2.0"}]}])
        self.assertEqual([x["line"] for x in quotes],[2.5,3.5])
        from providers.mls import player_props as pp
        g={"game_id":"1","status":"STATUS_FULL_TIME"}
        p={"player_id":"p","team_id":"a","stat":"score_or_assist","side":"over","line":.5}
        rows=[{"game_id":"1","player_id":"p","team_id":"a","goals":1,"assists":0}]
        self.assertEqual(pp.settle_prop(p,g,rows),"win")
        self.assertEqual(pp.settle_prop(dict(p,stat="score_and_assist"),g,rows),"loss")
        self.assertEqual(pp.settle_prop(p,g,[dict(rows[0],assists=None)]),"pending")

if __name__=="__main__":unittest.main()
