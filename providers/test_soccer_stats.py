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
