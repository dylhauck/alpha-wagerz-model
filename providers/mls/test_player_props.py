import unittest
from providers.mls import update as u, player_props as pp

class SoccerPlayerPropsTests(unittest.TestCase):
    def test_market_names_and_all_books(self):
        from providers.bookmakers import DEFAULT_BOOKS
        for book in DEFAULT_BOOKS:
            result=u.parse_markets(book,[{"name":"Player Shots","label":"Example Player","odds":[{"hdp":2.5,"over":"1.91","under":"1.95"}]},
                 {"name":"Player Shots on Target","odds":[{"label":"Example Player","hdp":.5,"over":"2.10"}]},
                 {"name":"Player To Assist","odds":[{"label":"Example Player","odds":"3.0"}]},
                 {"name":"Player Shots on Target Outside Box","odds":[{"label":"Example Player","hdp":.5,"over":"2.10"}]}])
            q=result["Full Game"]["player_props"]
            self.assertEqual([x["stat"] for x in q],["shots","shots_on_target","assists"])
            self.assertTrue(all(x["bookmaker"]==book for x in q))
            self.assertEqual(q[2]["over"],200)
    def test_matchup_identity_missing_and_availability(self):
        g={"game_id":"next","game_date":"2026-12-10","away_team_id":"a","home_team_id":"b","away_team":"A","home_team":"B"}
        player={"player_id":"1","team_id":"a","player":"Example Player"}
        rows=[{**player,"game_id":str(i),"game_date":f"2026-11-{i+1:02d}","opponent_id":"b" if i<3 else "c","shots":3 if i<6 else 1} for i in range(12)]
        q={"player":"Example Player","stat":"shots","line":2.5,"over":110,"under":-110,"bookmaker":"FanDuel"}
        args=(g,[player],{"a":{"1"}},{},{},{"Full Game":{"player_props":[q]}},rows,[],[],u.norm)
        profile=pp.player_game_data(*args)[0]
        self.assertEqual(profile["opponent_stats"]["games"],3)
        self.assertEqual(profile["opponent_stats"]["shots"],3)
        self.assertIsNone(profile["opponent_stats"]["assists"])
        self.assertEqual(profile["props"][0]["over_probability"],.5)
        self.assertEqual(len(pp.prop_candidates(g,[profile])),2)
        unavailable=list(args);unavailable[3]={"a":[{"player_id":"1","status":"Out"}]}
        self.assertIsNone(pp.player_game_data(*unavailable)[0]["props"][0]["over_probability"])
        no_roster=list(args);no_roster[2]={}
        self.assertEqual(pp.player_game_data(*no_roster),[])
        duplicate=list(args);duplicate[1]=[player,{**player,"player_id":"2","team_id":"b"}];duplicate[2]={"a":{"1"},"b":{"2"}}
        self.assertTrue(all(not p["props"] for p in pp.player_game_data(*duplicate)))
    def test_head_to_head_and_regulation(self):
        g={"game_id":"new","game_date":"2026-12-10","away_team_id":"a","home_team_id":"b"}
        past=[{**g,"game_id":str(i),"game_date":f"2026-11-{i+1:02d}","scores":{"Full Game":[1,0]},"status":"STATUS_FULL_TIME"} for i in range(2)]
        self.assertEqual([x["game_id"] for x in pp.head_to_head(g,past)],["1","0"])
        p={"player_id":"1","team_id":"a","stat":"shots","line":2.5,"side":"over"}
        rows=[{"game_id":"1","player_id":"1","team_id":"a","shots":3}]
        self.assertEqual(pp.settle_prop(p,past[1],rows),"win")
        self.assertEqual(pp.settle_prop(p,past[1],[]),"pending")
        self.assertEqual(pp.regulation_rows([dict(past[1],status="STATUS_FINAL_AET")],rows),[])
