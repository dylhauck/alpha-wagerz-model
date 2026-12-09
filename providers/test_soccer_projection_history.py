import unittest
from providers.soccer_projection_history import regulation_periods, merge_competition_results, display_projections
from providers.soccer_stats import display_history

class SoccerProjectionHistoryTests(unittest.TestCase):
    def game(self,gid,a,h,scores,state="post",day="2025-09-16"):
        return {"game_id":gid,"away_team_id":a,"home_team_id":h,"game_date":day,"game_datetime_utc":day+"T19:00:00+00:00","state":state,"scores":scores}
    def test_halves(self):
        self.assertEqual(regulation_periods({"Full Game":[2,1],"1H":[1,1]})["2H"],[1,0])
        self.assertNotIn("2H",regulation_periods({"Full Game":[0,0],"1H":[1,0]}))
    def test_merge(self):
        licensed=self.game("odds-1","A","B",{"Full Game":[2,1]})
        observed=self.game("10","a","b",{"Full Game":[2,1],"1H":[0,1]})
        result,added=merge_competition_results([licensed],[observed],{"a":"A","b":"B"})
        self.assertEqual(added,0)
        self.assertEqual(result[0]["scores"]["2H"],[2,0])
        self.assertNotIn("2H",licensed["scores"])
        conflict=self.game("10","a","b",{"Full Game":[3,1],"1H":[1,1]})
        result,added=merge_competition_results([licensed],[conflict],{"a":"A","b":"B"})
        self.assertNotIn("1H",result[0]["scores"])
    def test_reconstruction(self):
        forecast=lambda g,p:{"model":p}
        saved={"projections":{"Full Game":{"model":"captured"}}}
        self.assertEqual(display_projections(forecast,{},saved,False,("Full Game",)),(saved["projections"],"captured_pregame"))
        self.assertEqual(display_projections(forecast,{}, {},False,("Full Game",))[1],"historical_reconstruction")
    def test_recent_form(self):
        active=self.game("a","A","B",{},state="pre",day="2025-09-18")
        history=[self.game(str(i),"A","C",{"Full Game":[1,0]},day="2025-09-"+str(10+i)) for i in range(7)]
        history += [self.game("h","B","A",{"Full Game":[0,0]},day="2025-09-17"),self.game("future","A","B",{"Full Game":[1,0]},day="2025-09-18")]
        h2h,recent=display_history(active,history)
        self.assertEqual([r["game_id"] for r in h2h],["h"])
        self.assertEqual(len(recent["A"]),5)
        self.assertEqual(recent["A"][0]["game_id"],"h")
        self.assertEqual(len(recent["B"]),1)

if __name__=="__main__":unittest.main()
