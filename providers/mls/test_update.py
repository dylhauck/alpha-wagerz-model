import unittest
from providers.mls.update import model_probs,distribution,parse_game,parse_markets,candidates,train
class MLSTests(unittest.TestCase):
    def test_three_way(self):
        m=model_probs(1,1)
        self.assertAlmostEqual(m["away_win_probability"]+m["draw_probability"]+m["home_win_probability"],1)
        self.assertAlmostEqual(m["away_win_probability"],m["home_win_probability"])
        self.assertGreater(m["draw_probability"],0)
        self.assertAlmostEqual(sum(distribution(2)),1)
    def test_markets(self):
        m=parse_markets("Fanatics",[{"name":"ML","odds":[{"away":200,"draw":220,"home":-110}]},{"name":"Totals HT","odds":[{"hdp":.5,"over":-110,"under":-110}]},{"name":"Spread","odds":[{"hdp":-.25,"away":-110,"home":-110}]}])
        self.assertEqual(m["Full Game"]["moneyline"]["draw"],220)
        self.assertEqual(m["1H"]["total"]["line"],.5)
        self.assertNotIn("spread",m["Full Game"])
        self.assertEqual(len(candidates({"game_id":"1","away_team":"A","home_team":"H"},model_probs(1,2),m["Full Game"],[])),3)
    def test_regulation_only(self):
        teams={"1":{"abbr":"A"},"2":{"abbr":"H"}}
        e={"id":"9","date":"2026-10-01T22:00:00Z","competitions":[{"competitors":[{"homeAway":"away","team":{"id":"1"},"score":"3","linescores":[{"value":1},{"value":1},{"value":1}]},{"homeAway":"home","team":{"id":"2"},"score":"2","linescores":[{"value":1},{"value":1},{"value":0}]}],"status":{"type":{"state":"post","completed":True,"name":"STATUS_FINAL_AET"}}}]}
        self.assertEqual(parse_game(e,teams)["scores"]["Full Game"],[2,2])
    def test_sparse(self):
        f,v=train([])
        self.assertIsNone(f({"away_team_id":"1","home_team_id":"2","neutral":False},"Full Game"))
