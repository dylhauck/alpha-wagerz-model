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


    def test_binary_combo_markets_and_observed_joint_samples(self):
        books=u.parse_markets("FanDuel",[
            {"name":"Player To Score or Assist","label":"Example Player","odds":[{"odds":"2.00"}]},
            {"name":"Player To Score and Assist","label":"Example Player","odds":[{"yes":"5.00"}]},
            {"name":"Player To Score","label":"Example Player","odds":[{"odds":"3.00"}]},
            {"name":"Player To Score or Assist HT","label":"Example Player","odds":[{"odds":"2.00"}]},
            {"name":"Player Shots on Target","label":"Example Player","odds":[{"hdp":1.5,"over":"2.10"}]}])
        self.assertEqual([q["stat"] for q in books["Full Game"]["player_props"]],["score_or_assist","score_and_assist","shots_on_target"])
        self.assertEqual(books["Full Game"]["scorers"][0]["odds"],200)
        g={"game_date":"2026-12-10"}
        player={"player":"Example Player","player_id":"1","team_id":"a"}
        rows=[{**player,"game_id":str(i),"game_date":f"2026-11-{i+1:02d}","goals":int(i<5),"assists":int(3<=i<8),"shots_on_target":2} for i in range(10)]
        rows.append({**rows[0],"game_id":"missing","assists":None})
        display=pp.display_player_props(g,[player],rows,books,[],u.norm)[0]["display_props"]
        by={(q["stat"],q["line"]):q for q in display}
        self.assertAlmostEqual(by["score_or_assist",.5]["over_probability"],8.5/11)
        self.assertAlmostEqual(by["score_and_assist",.5]["over_probability"],2.5/11)
        self.assertEqual(by["score_and_assist",.5]["over"],400)
        self.assertIsNone(by["assists",.5]["over"])
        self.assertEqual(by["shots_on_target",1.5]["over"],110)
        self.assertIsNone(pp.display_player_props(g,[{**player,"unavailable":True}],rows,books,[],u.norm)[0]["display_props"][0]["over_probability"])
        self.assertEqual(pp.observed_values([{"goals":1,"assists":None}],"score_or_assist"),[])
