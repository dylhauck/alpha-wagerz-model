import unittest
from providers.ncaa.update import CONFIG, college_league, period_scores, season_for, train
from datetime import date
from providers.ncaa.ats import parse_table, match_records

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
    def test_ats_table(self):
        header="<h1>NCAA Basketball Team ATS Trends - All Games, 2026-2027</h1><table><tr><th>Team</th><th>ATS Record</th><th>Cover %</th></tr>"
        rows="".join(f"<tr><td>School {i}</td><td>5-3-1</td><td>62.5%</td></tr>" for i in range(101))
        html=header+rows+"<tr><td>Invalid</td><td>5-3-1</td><td>90.0%</td></tr></table>"
        result=parse_table(html,2027)
        self.assertEqual(len(result),101)
        self.assertEqual(result["School 0"]["games_with_line"],9)
        self.assertEqual(result["School 0"]["ats_pct"],62.5)
        with self.assertRaises(ValueError):parse_table(html,2026)

    def test_football_ats_season_and_sport(self):
        header="<h1>College Football Team ATS Trends - All Games, 2025</h1><table><tr><th>Team</th><th>ATS Record</th><th>Cover %</th></tr>"
        rows="".join(f"<tr><td>School {i}</td><td>7-4-1</td><td>63.6%</td></tr>" for i in range(101))
        html=header+rows+"</table>"
        result=parse_table(html,2025,"football")
        self.assertEqual(len(result),101)
        self.assertEqual(result["School 0"]["record"],"7-4-1")
        self.assertEqual(result["School 0"]["ats_pct"],63.64)
        for year,sport in ((2026,"football"),(2025,"basketball")):
            with self.assertRaises(ValueError):parse_table(html,year,sport)
        with self.assertRaises(ValueError):
            parse_table(html.replace("All Games","As Favorite"),2025,"football")

    def test_ats_identity_join(self):
        teams={"1":{"name":"Texas State Bobcats","aliases":["Texas State"]},
               "2":{"name":"Texas Longhorns","aliases":["Texas"]},
               "3":{"name":"Miami Hurricanes","aliases":["Miami"]},
               "4":{"name":"Miami RedHawks","aliases":["Miami"]}}
        records={"Texas St":{"wins":5},"Texas":{"wins":4},"Miami":{"wins":9},"Unknown":{"wins":1}}
        mapped,unmatched=match_records(records,teams,set(teams))
        self.assertEqual(mapped,{"1":{"wins":5},"2":{"wins":4}})
        self.assertEqual(unmatched,["Miami","Unknown"])
    def test_injury_grouped_and_flat(self):
        from providers.ncaa.injuries import parse_espn,merge_reports
        teams={"1":{"abbr":"ONE","name":"One Owls"},"2":{"abbr":"TWO","name":"Two Bears"}}
        x={"athlete":{"id":"123","displayName":"Test Player","position":{"abbreviation":"G"}},"status":"Out","date":"2026-12-03"}
        flat={**x,"team":{"id":"1"}}
        self.assertEqual(parse_espn({"injuries":[{"id":"1","injuries":[x]}]},teams),parse_espn({"injuries":[flat]},teams))
        self.assertEqual(parse_espn({"injuries":[flat]},teams,"2"),[])
        self.assertEqual(parse_espn({"injuries":[]},teams),[])
        self.assertEqual(len(merge_reports(parse_espn({"injuries":[flat,flat]},teams))),1)
        newer={**flat,"status":"Available","date":"2026-12-04"}
        self.assertEqual(merge_reports(parse_espn({"injuries":[flat,newer]},teams)),[])

    def test_secondary_injury_team_join(self):
        from providers.ncaa.injuries import parse_action
        teams={"1":{"abbr":"ONE","name":"One Owls"},"2":{"abbr":"TWO","name":"Two Bears"}}
        html="<table><tr><th>Name</th><th>Pos</th><th>Status</th><th>Injury</th><th>Update</th><th>Updated</th></tr><tr><td colspan='6'>One Owls</td></tr><tr><td>Test Player</td><td>G</td><td>Out</td><td>Knee</td><td>report</td><td>Dec 2</td></tr><tr><td colspan='6'>Unknown Team</td></tr><tr><td>Other Player</td><td>G</td><td>Out</td><td>Knee</td><td>report</td><td>Dec 2</td></tr></table>"
        rows,unknown=parse_action(html,teams,date(2026,12,3))
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["team_id"],"1")
        self.assertIsNone(rows[0]["player_id"])
        self.assertEqual(unknown,["Unknown Team"])
        with self.assertRaises(ValueError):parse_action("<html>blocked</html>",teams,date(2026,12,3))
    def test_anytime_td_parser(self):
        from providers.touchdown_markets import parse_anytime
        items=[{"name":"Player Props","odds":[
            {"label":"Example Player (Anytime TD)","hdp":.5,"over":"2.50"},
            {"label":"Example Player (First TD)","hdp":.5,"over":"6"},
            {"label":"Example Player (Anytime TD)","hdp":1.5,"over":"7"},
            {"label":"Example Player (Passing TDs)","hdp":.5,"over":"1.5"},
            {"label":"Example Player (Anytime TD)","hdp":.5,"under":"2.5"}]}]
        quotes=parse_anytime("DraftKings",items)
        self.assertEqual(len(quotes),1)
        self.assertEqual((quotes[0]["player_name"],quotes[0]["yes_odds"]),("Example Player",150))

    def test_college_td_observed_games(self):
        from providers.touchdown_markets import college_td_baseline
        rows=[{"season":2026,"team_id":"1","stats":{"rush_tds":int(i<2),"pass_tds":4}} for i in range(5)]
        result=college_td_baseline(rows,2026,"1")
        self.assertEqual(result["games_with_td"],2)
        self.assertAlmostEqual(result["touchdown_probability"],100*3/7,places=5)
        self.assertIsNone(college_td_baseline(rows,2026,"2"))
        self.assertIsNone(college_td_baseline(rows[:4],2026,"1"))
    def test_football_archive_linescores(self):
        import pandas as pd
        from providers.ncaa.period_history import attach_linescores
        games={"10":{"season":2026,"away":"1","home":"2","scores":{"Full Game":[17,10]}}}
        rows=[{"game_id":10,"team_id":tid,"period":p,"value":v,"season":2026}
              for tid,scores in ((1,[7,3,0,7]),(2,[0,7,3,0])) for p,v in enumerate(scores,1)]
        self.assertEqual(attach_linescores(games,pd.DataFrame(rows),2026),1)
        self.assertEqual(games["10"]["scores"]["1H"],[10,7])
        self.assertEqual(games["10"]["scores"]["2H"],[7,3])
        bad={"10":{"season":2026,"away":"1","home":"2","scores":{"Full Game":[18,10]}}}
        self.assertEqual(attach_linescores(bad,pd.DataFrame(rows),2026),0)
        self.assertNotIn("Q1",bad["10"]["scores"])
    def test_public_availability(self):
        from providers.ncaa.availability import kickoff_links,parse_kickoff,parse_basketball
        teams={"1":{"name":"One Owls","abbr":"ONE","aliases":["One"]},"2":{"name":"Two Bears","abbr":"TWO","aliases":["Two"]}}
        g={"game_id":"10","game_date":"2026-12-04","away_team_id":"1","home_team_id":"2"}
        links=kickoff_links('<a href="/games/2026-12-04-one-at-two/">game</a><a href="/games/2026-12-05-one-at-two/">wrong date</a>',[[g]],teams)
        self.assertEqual(len(links),1)
        html='<p>latest official report (Initial) posted Wed Dec 2, 5:10 PM PT</p><p>Source: official conference availability report</p><h3>One 1 Out</h3><table><tr><th>Player</th><th>Pos</th><th>Status</th></tr><tr><td>Test Player #5</td><td>RB</td><td>Out</td></tr></table><h2>Unofficial Injury Notes</h2><table><tr><th>Player</th><th>Pos</th><th>Status</th></tr><tr><td>Other Player</td><td>RB</td><td>Out</td></tr></table>'
        rows=parse_kickoff(html,g,teams,date(2026,12,3),links[0][0])
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["player_name"],"Test Player")
        self.assertEqual(rows[0]["team_id"],"1")
        bb='<h3>One Owls</h3><table><tr><th>Player</th><th>Status</th><th>Injury</th><th>Updated</th></tr><tr><td>Test Player<span>G</span></td><td>Out</td><td>Knee</td><td>Dec 2</td></tr></table>'
        records,_=parse_basketball(bb,teams,date(2026,12,3))
        self.assertEqual(records[0]["player_name"],"Test Player")
        self.assertEqual(records[0]["position"],"G")
    def test_college_graph_without_odds_and_history(self):
        from providers.touchdown_markets import college_td_quotes
        from providers.ncaa.matchup_history import matchup_players
        teams={"1":{"abbr":"ONE"},"2":{"abbr":"TWO"}}
        game={"game_id":"10","game_date":"2026-12-04","away_team_id":"1","home_team_id":"2","away_team":"ONE","home_team":"TWO"}
        roster={"1":{"123":{"name":"Test Player","position":"RB"},"124":{"name":"New Player","position":"WR"}},"2":{}}
        players=[{"player_id":"123","player_name":"Test Player","team_id":"1","td_baseline":{"touchdown_probability":50,"sample_games":6,"games_with_td":3}}]
        models,quotes,_=college_td_quotes({},[[game]],[],players,teams,[],None,rosters=roster)
        self.assertEqual(len(models),1)
        self.assertEqual(models[0]["position"],"RB")
        self.assertEqual(models[0]["player"],"Test Player")
        self.assertEqual(quotes,[])
        blocked=[{"team_id":"1","player_name":"Test Player","status":"Out"}]
        self.assertEqual(college_td_quotes({},[[game]],[],players,teams,blocked,None,rosters=roster)[0],[])
        history={"5":{"away":"1","home":"2","date":"2026-11-01"},"6":{"away":"1","home":"2","date":"2026-12-05"}}
        logs={"123":{k:{"team_id":"1","stats":{"rush_yards":70,"rush_tds":1}} for k in history}}
        rows=matchup_players(game,logs,history,roster,teams)["away"]
        self.assertEqual(rows[0]["games_vs_opponent"],1)
        self.assertEqual(rows[0]["rush_yards_per_game"],70)
        self.assertNotIn("targets_per_game",rows[0])
        self.assertEqual(rows[1]["games_vs_opponent"],0)
if __name__=="__main__":unittest.main()
