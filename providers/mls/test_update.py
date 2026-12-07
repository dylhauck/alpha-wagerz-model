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

    def test_official_availability_round_pending_and_none(self):
        from providers.mls.availability import parse_official
        teams={"21300":{"name":"Charlotte FC"},"189":{"name":"New England Revolution"},"9727":{"name":"Vancouver Whitecaps"},"1":{"name":"Other FC"}}
        html='<h1>Player Availability Report</h1><p><strong>UPDATED THROUGH:</strong> Conference Semifinals</p><p>Charlotte FC</p><ul><li><strong>OUT:</strong> Test Player (knee)</li></ul><p>New England Revolution</p><ul><li>Report will be available on Saturday</li></ul><p>Vancouver Whitecaps FC</p><ul><li>QUESTIONABLE: Another Player (foot)</li></ul><p>Other FC</p><ul><li>None</li></ul>'
        rows,meta=parse_official(html,teams)
        self.assertEqual(meta["round"],"Conference Semifinals")
        self.assertEqual(rows["21300"][0]["status"],"Out")
        self.assertIsNone(rows["21300"][0]["player_id"])
        self.assertIsNone(rows["21300"][0]["reported"])
        self.assertEqual(rows["9727"][0]["status"],"Questionable")
        self.assertEqual(rows["1"],[])
        self.assertNotIn("189",rows)
        self.assertIn("189",meta["pending_teams"])
        with self.assertRaises(ValueError):parse_official("<p>Access denied</p>",teams)
    def test_espn_nested_recent_and_wrong_team(self):
        from datetime import date
        from providers.mls.availability import parse_espn
        teams={"1":{"name":"One"},"2":{"name":"Two"}}
        row={"athlete":{"id":"7","displayName":"Example Player","team":{"id":"1"}},"status":"Out","date":"2026-12-06"}
        payload={"injuries":[{"id":"1","injuries":[row,dict(row,date="2026-10-01"),dict(row,athlete={"id":"8","displayName":"Wrong Team","team":{"id":"2"}})]}]}
        rows=parse_espn(payload,teams,date(2026,12,7))
        self.assertEqual(len(rows["1"]),1)
        self.assertEqual(rows["1"][0]["player_id"],"7")
        self.assertEqual(parse_espn(payload,teams,date(2026,12,7),"2"),{})

    def test_balanced_player_history_daily_and_full_backfill(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from providers.mls import update
        teams={"1":{"abbr":"A"},"2":{"abbr":"H"}}
        games=[{"game_id":str(year)+"-"+str(i),"game_date":str(year)+"-11-01",
                "away_team_id":"1","home_team_id":"2","scores":{"Full Game":[1,0]}}
               for year in (2025,2026) for i in range(40)]
        def get(path,params):
            self.assertEqual(path,"summary")
            return {"rosters":[{"team":{"id":"1"},"roster":[{"athlete":{"id":"10","displayName":"Example Player"},"starter":True,"stats":[{"name":"goals","value":1}]}]}]}
        with TemporaryDirectory() as tmp,patch.object(update,"CACHE",Path(tmp)),patch.object(update,"get",side_effect=get) as fetch:
            rows,coverage=update.player_history(games,teams)
            self.assertEqual(fetch.call_count,60)
            self.assertEqual(coverage["by_season"]["2025"]["matches_with_players"],30)
            self.assertEqual(coverage["by_season"]["2026"]["matches_with_players"],30)
            self.assertEqual(len(rows),60)
            self.assertEqual(coverage["remaining_matches"],20)
            self.assertEqual(update.aggregate_players([r for r in rows if r["game_date"].startswith("2025")])[0]["goals"],30)
            fetch.reset_mock()
            rows,coverage=update.player_history(games,teams,full_backfill=True)
            self.assertEqual(fetch.call_count,20)
            self.assertEqual(coverage["matches_with_players"],80)
            self.assertEqual(coverage["remaining_matches"],0)
            self.assertEqual(coverage["by_season"]["2025"]["matches_with_players"],40)
            fetch.reset_mock()
            update.player_history(games,teams,full_backfill=True)
            fetch.assert_not_called()

    def test_player_history_missing_responses_are_not_cached(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from providers.mls import update
        teams={"1":{"abbr":"A"},"2":{"abbr":"H"}}
        games=[{"game_id":"1","game_date":"2025-11-01","away_team_id":"1",
                "home_team_id":"2","scores":{"Full Game":[1,0]}}]
        with TemporaryDirectory() as tmp,patch.object(update,"CACHE",Path(tmp)),patch.object(update,"get",return_value={}):
            rows,coverage=update.player_history(games,teams,full_backfill=True)
            self.assertEqual(rows,[])
            self.assertEqual(coverage["requests_without_rows"],1)
            self.assertEqual(coverage["remaining_matches"],1)
            self.assertFalse((Path(tmp)/"summaries"/"1.json").exists())
