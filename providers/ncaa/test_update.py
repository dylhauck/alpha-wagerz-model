import unittest
from providers.ncaa.update import CONFIG, college_league, period_scores, season_for, train
from datetime import date
from providers.ncaa.ats import parse_table, match_records

class CollegeTests(unittest.TestCase):
    def test_football_schedule_labels(self):
        from providers.ncaa.update import football_schedule_metadata
        for event,competition,season_type,expected in [
            ({"week":{"number":0}},{},2,"Week 0"),
            ({"week":{"number":12}},{},2,"Week 12"),
            ({},{"week":{"number":"13"}},2,"Week 13"),
            ({"week":{"number":15}},{"notes":[{"headline":"SEC Championship"}]},2,"SEC Championship"),
            ({"week":{"number":1}},{"notes":[{"headline":"Frisco Football Classic"}]},3,"Frisco Football Classic"),
            ({},{"notes":[{"headline":"CFP First Round - Game 1"}]},3,"CFP First Round"),
            ({},{"notes":[{"headline":"CFP Quarterfinal at the Rose Bowl"}]},3,"CFP Quarterfinal"),
            ({},{"notes":[{"headline":"College Football Playoff Semifinal"}]},3,"CFP Semifinal"),
            ({},{"notes":[{"headline":"CFP National Championship"}]},3,"National Championship"),
            ({"week":{"number":1}},{},3,"Postseason"),
            ({"week":{"number":"invalid"}},{},2,None),
        ]:
            with self.subTest(expected=expected):
                self.assertEqual(football_schedule_metadata(event,competition,season_type)["schedule_label"],expected)

    def test_football_scoreboard_week_fallback(self):
        from pathlib import Path
        from unittest.mock import patch
        from providers.ncaa.update import scoreboard
        season={"year":2026,"type":2}
        raw={"season":season,"week":{"number":12},"events":[
            {"season":season}, {"season":season,"week":0},
            {"season":{"year":2026,"type":3}}, {"season":{"year":2025,"type":2}}]}
        with patch("providers.ncaa.update.fetch",return_value=raw), patch("providers.ncaa.update.now") as clock:
            from datetime import datetime,timezone
            clock.return_value=datetime(2026,11,20,tzinfo=timezone.utc)
            games=scoreboard("football",date(2026,11,20),Path("."))
        self.assertEqual(games[0]["week"],{"number":12})
        self.assertEqual(games[1]["week"],0)
        self.assertNotIn("week",games[2])
        self.assertNotIn("week",games[3])

    def test_football_schedule_metadata_survives_event_normalization(self):
        from datetime import datetime,timezone
        from unittest.mock import patch
        from providers.ncaa.update import event_record
        event={"id":"100","season":{"year":2026,"type":3},"week":{"number":1},
               "competitions":[{"date":"2026-12-16T02:00:00Z","status":{"type":{"state":"pre"}},
               "notes":[{"headline":"Frisco Football Classic"}],
               "competitors":[{"homeAway":"away","team":{"id":"1","displayName":"Example Away"}},
                              {"homeAway":"home","team":{"id":"2","displayName":"Example Home"}}]}]}
        with patch("providers.ncaa.update.now",return_value=datetime(2026,12,15,12,tzinfo=timezone.utc)):
            game=event_record("football",event,{})
        self.assertEqual(game["schedule_label"],"Frisco Football Classic")
        self.assertEqual(game["week"],1)
        self.assertEqual(game["season_type"],3)
        self.assertEqual(game["event_name"],"Frisco Football Classic")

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
    def test_basketball_archive_nested_lines(self):
        import numpy as np
        self.assertEqual(period_scores(CONFIG["basketball"],np.array([30,40]),np.array([32,35]),70,67),
                         {"1H":[30,32],"2H":[40,35]})
        self.assertEqual(period_scores(CONFIG["basketball"],'[{"value":30},{"value":40}]',"[32,35]",70,67),
                         {"1H":[30,32],"2H":[40,35]})
        self.assertEqual(period_scores(CONFIG["basketball"],np.array([30,40]),np.array([32,35]),71,67),{})

    def test_basketball_half_fallback_uses_validated_full_game_history(self):
        from datetime import timedelta
        games=[]
        for i in range(130):
            a=30+i%9; h=33+i%7
            aa=35+i%5; hh=36+i%11
            games.append({"date":str(date(2025,11,1)+timedelta(days=i)),
                          "away":"1","home":"2","neutral":True,
                          "scores":{"Full Game":[a+aa,h+hh],"1H":[a,h],"2H":[aa,hh]}})
        for i in range(8):
            games.append({"date":str(date(2026,4,1)+timedelta(days=i)),
                          "away":"3","home":"4","neutral":True,
                          "scores":{"Full Game":[65+i,80-i]}})
        forecast,validation=train("basketball",games)
        direct=forecast("1","2","1H",True)
        self.assertTrue(direct)
        self.assertNotIn("method",direct)
        for period in ("1H","2H"):
            estimate=forecast("3","4",period,True)
            self.assertEqual(estimate["method"],"full_game_half_share")
            self.assertEqual(estimate["sample_games"],8)
            self.assertGreaterEqual(estimate["half_share_samples"],50)
            self.assertGreaterEqual(validation["fallback_"+period]["residual_samples"],50)
            self.assertGreater(estimate["margin_sd"],0)
            self.assertGreater(estimate["total_sd"],0)
            self.assertAlmostEqual(estimate["away_win_probability"]+estimate["home_win_probability"],100)
            self.assertIsNone(forecast("unknown","4",period,True))
        self.assertIsNone(forecast("3","unknown","Full Game",True))
        short,diag=train("basketball",games[:60]+games[-8:])
        self.assertIsNone(short("3","4","1H",True))
        football,_=train("football",games)
        self.assertIsNone(football("3","4","1H",True))

    def test_college_market_probabilities_and_period_audit(self):
        from providers.ncaa.update import add_moneyline_probabilities, college_market_snapshot, missing_college_periods
        market={"moneyline":{"away":-103,"home":-119}}
        add_moneyline_probabilities(market)
        self.assertAlmostEqual(market["moneyline"]["away_no_vig_probability"],.4828745129939633)
        self.assertAlmostEqual(market["moneyline"]["home_no_vig_probability"],.5171254870060367)
        invalid={"moneyline":{"away":0,"home":-119}}
        add_moneyline_probabilities(invalid)
        self.assertNotIn("away_no_vig_probability",invalid["moneyline"])
        payload={"bookmakers":{"Fanatics":[
            {"name":"ML 1Q","odds":[{"away":-115,"home":-115}]},
            {"name":"Totals 2Q","odds":[{"hdp":7.5,"over":-110,"under":-110}]},
            {"name":"ML 2H","odds":[{"away":-110,"home":-110,"draw":250}]}
        ],"OtherBook":[{"name":"Totals 4Q","odds":[{"hdp":7.5,"over":-110,"under":-110}]}]}}
        full,periods,quotes,audit=college_market_snapshot("football",payload,["Fanatics"])
        self.assertEqual(periods["Q2"]["total"]["line"],7.5)
        self.assertIn("Q1",periods)
        self.assertNotIn("2H",periods)
        self.assertNotIn("Q4",periods)
        self.assertNotIn("OtherBook",audit)
        self.assertIn("ML 2H",audit["Fanatics"]["names"])
        self.assertIn("2H",missing_college_periods("football",periods))
        self.assertEqual(audit["Fanatics"]["periods"]["Q2"],["total"])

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
    def test_previous_football_availability_is_display_only(self):
        from providers.ncaa.availability import previous_game_reports
        teams={"1":{"name":"One Owls","abbr":"ONE","aliases":["One"]},"2":{"name":"Two Bears","abbr":"TWO","aliases":["Two"]}}
        game={"game_id":"11","game_date":"2026-12-12","away_team_id":"1","home_team_id":"2"}
        history={"10":{"id":"10","date":"2026-11-28","away":"1","home":"2"}}
        root="https://kickoffstatus.com"
        html='<p>latest official report (Game Day) posted Sat Nov 28, 9:00 AM PT</p><p>Source: official conference availability report</p><h3>One 1 Out</h3><table><tr><th>Player</th><th>Pos</th><th>Status</th></tr><tr><td>Test Player #5</td><td>RB</td><td>Out</td></tr></table>'
        pages={root+"/teams/":'<a href="/teams/one/">One</a><a href="/teams/two/">Two</a>',root+"/teams/one/":'<a href="/games/2026-11-28-one-at-two/">Previous</a>',root+"/teams/two/":'<a href="/games/2026-11-28-one-at-two/">Previous</a>',root+"/games/2026-11-28-one-at-two/":html}
        current=[]
        rows,diag=previous_game_reports(teams,[[game]],history,date(2026,12,7),current,{},get=pages.__getitem__)
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["previous_game_date"],"2026-11-28")
        self.assertEqual(rows[0]["team_id"],"1")
        self.assertEqual(current,[])
        self.assertEqual(diag["matched_teams"],1)
        coverage={"sources":{"public_availability":{"reported_teams_by_game":{"11":["1"]}}}}
        self.assertEqual(previous_game_reports(teams,[[game]],history,date(2026,12,7),current,coverage,get=pages.__getitem__)[0],[])
        self.assertEqual(previous_game_reports(teams,[[game]],history,date(2026,12,25),current,{},get=pages.__getitem__)[0],[])
    def test_navy_charlotte_previous_report_alias_and_opponent_link(self):
        from providers.ncaa.availability import previous_game_reports,kickoff_links
        teams={"2426":{"name":"Navy Midshipmen","abbr":"NAVY","aliases":["Navy"]},
               "2429":{"name":"Charlotte 49ers","abbr":"CLT","aliases":["UNC Charlotte"]},
               "349":{"name":"Army Black Knights","abbr":"ARMY","aliases":["Army"]},
               "9999":{"name":"Other School","abbr":"OTHER","aliases":["Charlotte"]}}
        game={"game_id":"20","game_date":"2026-12-12","away_team_id":"2426","home_team_id":"349"}
        history={"10":{"id":"10","date":"2026-11-28","away":"2426","home":"2429"}}
        root="https://kickoffstatus.com"
        pages={root+"/teams/":'<a href="/teams/navy/">Navy</a><a href="/teams/unc-charlotte/">Charlotte</a>',
               root+"/teams/navy/":'<p>No historical link on this page</p>',
               root+"/teams/unc-charlotte/":'<a href="/games/2026-11-28-navy-at-charlotte/">Previous</a>',
               root+"/games/2026-11-28-navy-at-charlotte/":'<p>latest official report (Game Day) posted Sat Nov 28, 7:00 AM PT</p><p>Source: official American availability report</p><h3>Navy 1 Out 1 Quest.</h3><table><tr><th>Player</th><th>Pos</th><th>Status</th></tr><tr><td>Example Player #5</td><td>RB</td><td>Out</td></tr><tr><td>Another Player #6</td><td>LB</td><td>Questionable</td></tr></table>'}
        rows,diag=previous_game_reports(teams,[[game]],history,date(2026,12,7),[],{},get=pages.__getitem__)
        self.assertEqual(len(rows),2)
        self.assertEqual({r["status"] for r in rows},{"Out","Questionable"})
        self.assertTrue(all(r["team_id"]=="2426" and r["previous_opponent_id"]=="2429" and r["previous_game_date"]=="2026-11-28" for r in rows))
        self.assertEqual(diag["team_results"]["2426"]["status"],"reported")
        self.assertEqual(diag["team_results"]["349"]["status"],"no_recent_completed_game")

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
    def test_basketball_opening_field_goals(self):
        import pandas as pd
        from providers.ncaa.basketball_details import opening_events,box_split
        def play(order,points,made,pid,team=1):
            return {"game_id":10,"game_play_number":order,"period_number":1,"shooting_play":True,
                    "points_attempted":points,"scoring_play":made,"score_value":points if made else 0,"athlete_id_1":pid,"team_id":team}
        rows=[play(3,2,True,102,2),play(1,1,True,100),play(2,3,False,101)]
        result=opening_events(pd.DataFrame(rows))["10"]
        self.assertEqual(result["shot_player"],"101")
        self.assertEqual(result["basket_player"],"102")
        rows[2]["athlete_id_1"]=None
        self.assertEqual(opening_events(pd.DataFrame(rows)),{})
        split=box_split([{"stats":{"fgm":1,"fga":2,"min":20}},{"stats":{"fgm":3,"fga":10,"min":30}}])
        self.assertAlmostEqual(split["fg_pct"],4/12,places=4)
        self.assertEqual(split["min_per_game"],25)
        self.assertIsNone(split["ft_pct"])

    def test_basketball_lineups_and_matchups(self):
        from providers.ncaa.basketball_details import build_basketball
        teams={"1":{"abbr":"ONE"},"2":{"abbr":"TWO"}}
        roster={tid:{str(i):{"name":f"Player {i}","position":"G"} for i in range(start,start+5)} for tid,start in (("1",101),("2",201))}
        historical={str(i):{"season":2027,"date":f"2026-11-{i%28+1:02d}","away":"1","home":"2"} for i in range(60)}
        logs={pid:{gid:{"date":g["date"],"season":2027,"team_id":tid,"starter":True,"position":"G","stats":{"min":20,"pts":5}} for gid,g in historical.items()} for tid,players in roster.items() for pid in players}
        openings={gid:{"shot_player":"101","shot_team":"1","basket_player":"201","basket_team":"2"} for gid in historical}
        game={"game_id":"999","game_date":"2026-12-03","away_team_id":"1","home_team_id":"2","away_team":"ONE","home_team":"TWO"}
        hist,models,_=build_basketball([[game]],2027,logs,historical,roster,teams,[],openings,[2026,2027])
        self.assertEqual(hist[0]["away_players"][0]["splits"]["current_season"]["games"],60)
        self.assertEqual(models[0]["status"],"estimated")
        self.assertEqual(len(models[0]["players"]),10)
        self.assertAlmostEqual(sum(p["probability"] for p in models[0]["players"])+models[0]["other_player_probability"],100,places=3)
        blocked=[{"team_id":"1","player_name":"Player 101","status":"Out"}]
        self.assertEqual(build_basketball([[game]],2027,logs,historical,roster,teams,blocked,openings,[2026,2027])[1][0]["status"],"unavailable")
    def test_basketball_season_averages_are_not_opponent_history(self):
        from providers.ncaa.basketball_details import matchup_rows
        teams={"1":{"abbr":"ONE"},"2":{"abbr":"TWO"},"3":{"abbr":"THREE"}}
        rosters={"1":{"101":{"name":"Test Player","position":"G"},"102":{"name":"New Player","position":"F"}},"2":{}}
        owners={"101":{"1"},"102":{"1"}}
        game={"game_id":"99","game_date":"2026-12-03","away_team_id":"1","home_team_id":"2","away_team":"ONE","home_team":"TWO"}
        history={"10":{"date":"2026-11-01","away":"1","home":"3"},"11":{"date":"2026-11-02","away":"1","home":"3"},"12":{"date":"2026-12-04","away":"1","home":"3"}}
        logs={"101":{gid:{"date":g["date"],"season":2027,"team_id":"1","stats":{"min":20,"pts":pts,"fgm":fgm,"fga":fga}} for (gid,g),(pts,fgm,fga) in zip(history.items(),[(10,3,6),(20,5,14),(99,30,40)])}}
        rows=matchup_rows(game,2027,logs,history,rosters,teams,owners,[2026,2027])["away_players"]
        player=next(r for r in rows if r["player_id"]==101)["splits"]
        self.assertEqual(player["current_season"]["games"],0)
        self.assertEqual(player["season_averages"]["games"],2)
        self.assertEqual(player["season_averages"]["pts_per_game"],15)
        self.assertEqual(player["season_averages"]["fg_pct"],.4)
        self.assertIsNone(player["season_averages"]["ft_pct"])
        newcomer=next(r for r in rows if r["player_id"]==102)["splits"]["season_averages"]
        self.assertEqual(newcomer["games"],0)
        self.assertIsNone(newcomer["pts_per_game"])
        unavailable=matchup_rows(game,2027,{},history,rosters,teams,owners,[2026])["away_players"]
        self.assertTrue(all(r["splits"]["season_averages"]["games"] is None for r in unavailable))
if __name__=="__main__":unittest.main()
