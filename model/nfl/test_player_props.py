import unittest
from model.nfl.prop_distributions import weekly_sample, historical_distributions, projected_stat
from model.nfl.player_prop_edges import projection_lookup
from providers.nfl.nfl_odds import normalize_player_props, identify_prop_type

class NFLPropTests(unittest.TestCase):
    def test_combined_player_prop_market(self):
        market = {"name": "Player Props", "odds": [
            {"label": "Test Receiver (Receiving Yards)", "hdp": 49.5, "over": "1.91", "under": "1.91"},
            {"label": "Test QB (Passing Yards)", "hdp": 225.5, "over": "2.10", "under": "1.80"},
            {"label": "Test Receiver (Longest Reception)", "hdp": 9.5, "over": "3.060"},
            {"label": "Test Receiver (First Half Receiving Yards)", "hdp": 24.5, "over": "1.91", "under": "1.91"},
            {"label": "Test Receiver (Receptions)", "hdp": 4.5, "over": "NaN", "under": "0"}
        ]}
        rows = normalize_player_props("Test Book", [market])
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["player_name"], "Test Receiver")
        self.assertEqual(rows[0]["prop_type"], "receiving_yards")
        self.assertEqual(rows[0]["over_odds"], -110)
        self.assertEqual(rows[1]["over_odds"], 110)
        self.assertIsNone(rows[2]["under_odds"])
        self.assertIsNone(identify_prop_type("Team Passing Yards"))

    def test_separate_market(self):
        rows = normalize_player_props("Test Book", [{"name": "Passing Yards", "odds":[
            {"player":"Test QB","hdp":200.5,"over":"1.91","under":"1.91"}]}])
        self.assertEqual(rows[0]["prop_type"], "passing_yards")

    def test_historical_sd_and_cutoff(self):
        rows = [weekly_sample({"week":i,"season":2026,"receiving_yards":i*10},2026) for i in range(1,9)]
        model = {"receiving":{"yards":40}}
        result = historical_distributions(rows,"2026_6_A_B",model)
        self.assertEqual(result["receiving_yards"]["games"],5)
        self.assertAlmostEqual(result["receiving_yards"]["sd"],15.811388,places=5)
        self.assertEqual(historical_distributions(rows,"2026_5_A_B",model),{})
        self.assertEqual(historical_distributions(rows+[rows[0]],"2026_6_A_B",model),{})
        self.assertIsNone(weekly_sample({"season":2026,"receiving_yards":10},2026))

    def test_missing_and_constant_samples(self):
        rows = [weekly_sample({"week":i,"season":2026,"receiving_yards":0},2026) for i in range(1,7)]
        self.assertEqual(historical_distributions(rows,"2026_7_A_B",{"receiving":{"yards":40}}),{})
        self.assertEqual(projected_stat({"baseline":{"receiving":{"yards":500}}},"receiving_yards"),None)

    def test_exact_game_and_nested_projection(self):
        p={"game_id":"g1","player_id":"x","player":"Test Receiver","projection":{"receiving":{"yards":55}}}
        q=dict(p,game_id="g2")
        ids,names=projection_lookup({"players":[p,q]})
        self.assertEqual(names["g1:testreceiver"],p)
        self.assertEqual(ids["g2:x"],q)
        self.assertEqual(projected_stat(p,"receiving_yards"),55)
        _,names=projection_lookup({"players":[p,dict(p,player_id="y")]})
        self.assertIsNone(names["g1:testreceiver"])

if __name__=="__main__":
    unittest.main()
