import unittest
from providers.international_basketball import eligible, gender, scores
class InternationalBasketballTests(unittest.TestCase):
    def test_leagues(self):
        self.assertFalse(eligible({"slug":"usa-nba","name":"USA - NBA"}))
        self.assertTrue(eligible({"slug":"iceland-women","name":"Iceland Women"}))
        self.assertEqual(gender({"slug":"china-wcba"}),"Women")
    def test_periods(self):
        e={"status":"settled","scores":{"away":80,"home":84,"periods":{f"q{i}":{"away":20,"home":21} for i in range(1,5)}}}
        self.assertEqual(scores(e)["1H"],[40,42])
        self.assertEqual(scores(e)["Q4"],[20,21])
        self.assertEqual(scores({"status":"pending","scores":e["scores"]}),{})
        self.assertEqual(scores({"status":"settled","scores":{"away":80,"home":84}}),{"Full Game":[80,84]})

    def test_metadata(self):
        from providers.international_basketball import participant_logo, observed_tables
        self.assertEqual(participant_logo({"homeLogo":"https://example.org/team.png"},"home"),"https://example.org/team.png")
        self.assertIsNone(participant_logo({"homeLogo":"javascript:alert(1)"},"home"))
        self.assertIsNone(participant_logo({"awayLogo":"https://example.org/team.png"},"home"))
        teams={"a":{"gender":"Men","league":"A","league_slug":"a","team_name":"A","seasons":{"2026":{"games":2,"win_pct":100,"points_g":80,"allowed_g":70}}},"b":{"gender":"Men","league":"B","league_slug":"b","team_name":"B","seasons":{"2026":{"games":2,"win_pct":0,"points_g":70,"allowed_g":80}}}}
        observed_tables(teams,2026)
        self.assertEqual(teams["a"]["seasons"]["2026"]["observed_rank"],1)
        self.assertEqual(teams["b"]["seasons"]["2026"]["observed_rank"],1)

    def test_competition_normalization(self):
        from providers.international_competitions import competition_name
        self.assertEqual(competition_name("International - Euroleague Women, Main Round, Group E"),"International - Euroleague Women")
        self.assertEqual(competition_name("International - South American Championship, Women, Knockout Stage"),"International - South American Championship, Women")
        self.assertEqual(gender({"name":"Argentina - LNB"}),"Men")
        self.assertFalse(eligible({"slug":"international-u18","name":"International - U18 Eurobasket"}))
