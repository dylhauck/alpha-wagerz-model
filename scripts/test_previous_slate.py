"""Regression coverage for archived final-score reconciliation and settlement."""
import unittest
from unittest.mock import patch
from scripts.previous_slate import match_final, period_scores, incomplete, resolve_result, grade_selection, summary_facts

def team(side, code, score, periods):
    return {"homeAway":side,"team":{"abbreviation":code},"score":str(score),
            "linescores":[{"period":str(i+1),"value":str(n)} for i,n in enumerate(periods)]}

def game():
    return {"id":"espn:123","away":"NYK","home":"CHA","start":"2026-12-11T00:00:00Z",
            "feeds":{},"projection":{},"selections":[]}

def event(away="NY", home="CHA", date="2026-12-11T00:00:00Z"):
    return {"id":"123","competitions":[{"id":"123","date":date,
        "status":{"type":{"completed":True,"state":"post","name":"STATUS_FINAL"}},
        "competitors":[team("away",away,114,[28,30,26,30]),team("home",home,103,[25,26,25,27])]}]}

class PreviousSlateTests(unittest.TestCase):
    def test_alias_and_periods(self):
        r=match_final(game(),[event()],"nba")
        self.assertEqual((r["away_score"],r["home_score"]),(114,103))
        self.assertEqual(r["periods"]["1H"],[58,51])
        self.assertEqual(r["periods"]["2H"],[56,52])
        self.assertEqual(r["periods"]["Q4"],[30,27])
    def test_wrong_matchup_and_date(self):
        self.assertIsNone(match_final(game(),[event(away="BOS")],"nba"))
        self.assertIsNone(match_final(game(),[event(date="2026-12-12T00:00:00Z")],"nba"))
    def test_missing_quarter_preserves_known_periods(self):
        r=period_scores(team("away","NY",114,[28,30,26]),team("home","CHA",103,[25,26,25]),"nba")
        self.assertEqual(r["1H"],[58,51])
        self.assertNotIn("2H",r)
        self.assertNotIn("Q4",r)
    def test_retry_empty_periods_and_summary_fallback(self):
        g=game()
        g["result"]={"event_id":"123","away_score":114,"home_score":103,"periods":{},"facts":{"players":{"x":{"pts":12}}}}
        self.assertTrue(incomplete(g,"nba"))
        with patch("scripts.previous_slate.get_json",return_value={"header":event()}):
            r=resolve_result(g,[],"nba")
        self.assertEqual(r["periods"]["Q2"],[30,26])
        self.assertFalse(incomplete(dict(g,result=r),"nba"))
    def test_summary_does_not_grade_wrong_matchup(self):
        with patch("scripts.previous_slate.get_json",return_value={"header":event(away="BOS")}):
            self.assertFalse(resolve_result(game(),[],"nba"))
    def test_grade_archived_team_markets(self):
        g=game()
        g["result"]=match_final(g,[event()],"nba")
        for label,period,expected in [
            ("NYK ML",None,"win"),("CHA +5.5 spread",None,"loss"),
            ("Over 206.5",None,"win"),("Under 217",None,"push"),
            ("NYK Over 110.5",None,"win"),("Over 53.5","Q2","win"),
            ("NYK -2.5 spread","1st Half","win"),("Under 108.5","2nd Half","win")]:
            self.assertEqual(grade_selection(label,g,"nba",period),expected)
    def test_player_combo_and_goal(self):
        g=game()
        g["result"]={"away_score":114,"home_score":103,"facts":{"players":{"exampleplayer":{"pts":22,"reb":8,"ast":5,"g":0}}}}
        self.assertEqual(grade_selection("Example Player Over 34.5 PRA",g,"nba"),"win")
        self.assertEqual(grade_selection("Example Player · Anytime Goal",g,"nhl"),"loss")

if __name__=="__main__":
    unittest.main()
