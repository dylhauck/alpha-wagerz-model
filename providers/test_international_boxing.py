import unittest
from providers.international_boxing import parse,result,eligible
class BoxingTests(unittest.TestCase):
    def test_result(self):
        e={"id":1,"league":{"name":"Professional Boxing"},"home":"A Boxer","away":"B Boxer","date":"2026-12-01T19:00:00Z","status":"settled","winner":"home","method":"TKO"}
        self.assertEqual(result(e,parse(e))["method"],"KO/TKO")
        self.assertIsNone(result(dict(e,winner=None),parse(e)))
        self.assertFalse(eligible({"league":{"name":"Amateur Boxing"}}))

    def test_history_requires_league(self):
        from unittest.mock import patch
        from providers import international_boxing as boxing
        calls=[]
        def get(endpoint,**params):
            calls.append((endpoint,params))
            if endpoint=="leagues":return [{"slug":"professional-boxing","name":"Professional Boxing"}]
            if endpoint=="historical/events":self.assertEqual(params["league"],"professional-boxing")
            return []
        with patch.object(boxing,"get",side_effect=get),patch.object(boxing,"read",side_effect=lambda n,d:d),patch.object(boxing,"save"),patch.object(boxing,"configured_books",return_value=[]),patch.object(boxing,"refresh_free",return_value=([],{})):boxing.run()
        self.assertTrue(any(e=="historical/events" for e,p in calls))

    def test_outcome_distribution(self):
        from providers.international_boxing import project_outcomes
        f={"fighter_a":"A","fighter_b":"B","win_probability_a":.6,"win_probability_b":.4}
        project_outcomes(f,.05,.7)
        self.assertAlmostEqual(f["win_probability_a"]+f["win_probability_b"]+f["draw_probability"],1)
        self.assertAlmostEqual(sum(f["method_probabilities"].values()),.95)
    def test_no_unvalidated_rate(self):
        from providers.international_boxing import observed_rate_model
        self.assertIsNone(observed_rate_model([1,0])[0])
