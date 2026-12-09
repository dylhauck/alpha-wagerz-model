import unittest
from providers.soccer_stats import source_team_matches, fixture_matches, player_rows

class SoccerStatsTests(unittest.TestCase):
    def test_fixture_crosswalk_score_and_time(self):
        teams={"a":{"name":"Arsenal FC","abbr":"ARS"},"h":{"name":"Real Madrid","abbr":"RMA"}}
        src={"1":{"name":"Arsenal"},"2":{"name":"Real Madrid"}}
        crosswalk=source_team_matches(teams,src)
        self.assertEqual(crosswalk,{"1":"a","2":"h"})
        game={"game_id":"odds-1","game_date":"2026-12-01","game_datetime_utc":"2026-12-01T20:00:00Z",
              "away_team_id":"a","home_team_id":"h","scores":{"Full Game":[1,2]}}
        fixture={"fixture":{"id":123,"date":"2026-12-01T20:00:00Z","status":{"short":"FT"}},
                 "teams":{"away":{"id":1},"home":{"id":2}},"score":{"fulltime":{"away":1,"home":2}}}
        self.assertEqual(fixture_matches([game],[fixture],crosswalk),{"odds-1":fixture})
        self.assertEqual(fixture_matches([game],[dict(fixture,score={"fulltime":{"away":9,"home":2}})],crosswalk),{})
        self.assertEqual(fixture_matches([game],[fixture,dict(fixture,fixture={**fixture["fixture"],"id":124})],crosswalk),{})
        payload=[{"team":{"id":1},"players":[{"player":{"id":7,"name":"Example Player"},"statistics":[
            {"games":{"minutes":90,"position":"F","substitute":False},"goals":{"total":1,"assists":None},"shots":{"total":3,"on":2}}]}]}]
        row=player_rows(payload,game,teams,crosswalk)[0]
        self.assertEqual(row["player_id"],"af-7")
        self.assertEqual(row["opponent_id"],"h")
        self.assertEqual(row["shots_on_target"],2)
        self.assertIsNone(row["assists"])
        self.assertEqual(row["starts"],1)
    def test_ambiguous_team(self):
        teams={"a":{"name":"Arsenal FC"},"b":{"name":"Arsenal"}}
        self.assertEqual(source_team_matches(teams,{"1":{"name":"Arsenal"}}),{})

    def test_espn_enrichment_id_mapping_and_denial(self):
        from types import SimpleNamespace
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from datetime import date
        from providers.soccer_stats import enrich_espn
        from providers.mls import update
        game={"game_id":"odds-1","game_date":"2026-12-01","game_datetime_utc":"2026-12-01T20:00:00Z",
              "away_team_id":"a","home_team_id":"h","scores":{"Full Game":[1,2]}}
        upcoming={**game,"game_id":"odds-2","game_date":"2026-12-10","scores":{}}
        teams={"a":{"name":"Arsenal FC","abbr":"ARS"},"h":{"name":"Real Madrid","abbr":"RMA"}}
        row={"game_id":"espn-1","game_date":"2026-12-01","team_id":"1","opponent_id":"2","player_id":"7","player":"Example Player","goals":1}
        def parse(e,source):
            source.update({"1":{"name":"Arsenal","abbr":"ARS"},"2":{"name":"Real Madrid","abbr":"RMA"}})
            return {**game,"game_id":"espn-1","away_team_id":"1","home_team_id":"2","status":"STATUS_FULL_TIME"}
        with TemporaryDirectory() as tmp:
            m=SimpleNamespace(CACHE=Path(tmp),get=lambda *a,**k:{"events":[{}]},write=update.write,parse_game=parse,
                player_history=lambda *a,**kw:([row],{}),roster=lambda *a:{"1":{"7"}})
            rows,rosters,reports,coverage=enrich_espn(m,"eng.1",[game],[upcoming],teams,date(2026,12,9),lambda *a:{"1":None})
            self.assertEqual(rows[0]["game_id"],"odds-1")
            self.assertEqual(rows[0]["team_id"],"a")
            self.assertEqual(rosters,{"a":{"7"}})
            self.assertEqual(coverage["matches_with_players"],1)
        with TemporaryDirectory() as tmp:
            def denied(*a,**k):raise RuntimeError("denied")
            m=SimpleNamespace(CACHE=Path(tmp),get=denied)
            rows,rosters,reports,coverage=enrich_espn(m,"eng.1",[game],[upcoming],teams,date(2026,12,9),lambda *a:{})
            self.assertEqual(rows,[])
            self.assertEqual(coverage["status"],"espn_unavailable")

    def test_team_balanced_backfill_prevents_one_sided_coverage(self):
        from providers.mls.update import balanced_team_queue
        games=[{"game_id":str(i),"game_date":f"2026-12-{i+1:02d}","away_team_id":"a","home_team_id":"x"} for i in range(12)]
        games.extend({"game_id":"b"+str(i),"game_date":f"2026-11-{i+1:02d}","away_team_id":"b","home_team_id":"y"} for i in range(8))
        queue=balanced_team_queue(games,{"a","b"},{"a":12},target=5)
        self.assertTrue(all(g["away_team_id"]=="b" for g in queue[:5]))
        self.assertEqual(len({g["game_id"] for g in queue}),len(games))
        self.assertEqual(len(balanced_team_queue(games,{"a","b"})),len(games))

    def test_single_day_backfill_continues_after_one_failed_date(self):
        from types import SimpleNamespace
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from datetime import date
        from providers.soccer_stats import enrich_espn
        from providers.mls import update
        import requests
        teams={"a":{"name":"Arsenal","abbr":"ARS"},"b":{"name":"Chelsea","abbr":"CHE"}}
        games=[{"game_id":"odds-"+str(n),"game_date":f"2026-11-{n:02d}","game_datetime_utc":f"2026-11-{n:02d}T20:00:00Z",
                "away_team_id":"a","home_team_id":"b","scores":{"Full Game":[1,2]}} for n in (1,2,3)]
        called=[]
        def get(path,params):
            key=params["dates"];called.append(key)
            self.assertEqual(len(key),8)
            if key.endswith("03"):raise requests.HTTPError("bad day")
            return {"events":[{"day":key[-2:]}]}
        def parse(e,source):
            source.update({"1":{"name":"Arsenal","abbr":"ARS"},"2":{"name":"Chelsea","abbr":"CHE"}})
            g=next(g for g in games if g["game_date"].endswith(e["day"]))
            return {**g,"game_id":"espn-"+e["day"],"away_team_id":"1","home_team_id":"2","status":"STATUS_FULL_TIME"}
        def summaries(games,teams,**kw):
            return [{"game_id":g["game_id"],"game_date":g["game_date"],"team_id":"1","opponent_id":"2","player_id":"7","goals":1} for g in games],{}
        with TemporaryDirectory() as tmp:
            m=SimpleNamespace(CACHE=Path(tmp),get=get,write=update.write,parse_game=parse,player_history=summaries,roster=lambda *a:{"1":{"7"}})
            rows,_,_,coverage=enrich_espn(m,"eng.1",games,games[:1],teams,date(2026,12,9),lambda *a:{})
            self.assertEqual(len(called),3)
            self.assertEqual(len(rows),2)
            self.assertEqual(coverage["matches_with_players"],2)
            self.assertEqual(len(coverage["errors"]),1)

    def test_observed_cross_provider_club_aliases(self):
        from providers.soccer_stats import source_team_matches
        pairs=[("Inter Milano","Internazionale"),("Bodoe/Glimt","Bodo/Glimt"),
               ("Fenerbahce Istanbul","Fenerbahce"),("Racing Club De Lens","Lens"),
               ("Lille OSC","Lille"),("Como 1907","Como"),("Real Betis Seville","Real Betis"),
               ("SK Slovan Bratislava","Slovan Bratislava"),("Athletic Bilbao","Athletic Club"),
               ("Hamburger SV","Hamburg"),("Udinese Calcio","Udinese"),("Frosinone Calcio","Frosinone")]
        teams={str(i):{"name":a} for i,(a,b) in enumerate(pairs)}
        source={"s"+str(i):{"name":b} for i,(a,b) in enumerate(pairs)}
        self.assertEqual(source_team_matches(teams,source),{"s"+str(i):str(i) for i in range(len(pairs))})


    def test_display_history_is_pre_match_deduped_and_separates_form(self):
        from providers.soccer_stats import display_history
        def game(gid,day,a,h,state="post"):
            return {"game_id":gid,"game_date":day,"game_datetime_utc":day+"T20:00:00Z",
                    "away_team_id":a,"home_team_id":h,"state":state,"scores":{"Full Game":[0,0]}}
        target=game("next","2026-12-09","a","b","pre")
        previous=game("one","2025-04-01","b","a")
        h2h,form=display_history(target,[previous,dict(previous,game_id="duplicate"),
            game("form","2026-12-01","a","c"),game("today","2026-12-09","a","b"),
            game("future","2027-01-01","a","b"),game("live","2026-12-08","a","b","in")])
        self.assertEqual([r["game_id"] for r in h2h],["one"])
        self.assertEqual([r["game_id"] for r in form["a"]],["form","one"])
        self.assertEqual([r["game_id"] for r in form["b"]],["one"])

    def test_display_opponent_stats_uses_only_observed_pre_match_appearances(self):
        from providers.soccer_stats import display_opponent_stats
        g={"game_date":"2026-12-09"}
        details=[{"player_id":"7","opponent_id":"b","opponent_stats":{"games":0}}]
        row={"player_id":"7","opponent_id":"b","game_id":"one","game_date":"2025-04-01","goals":1}
        result=display_opponent_stats(g,details,[row,row,dict(row,game_id="future",game_date="2026-12-10"),dict(row,game_id="other",opponent_id="c")])
        self.assertEqual(result[0]["opponent_stats"]["games"],1)
        self.assertEqual(result[0]["opponent_stats"]["goals"],1)
