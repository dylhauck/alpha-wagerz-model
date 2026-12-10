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
        with patch.object(boxing,"get",side_effect=get),patch.object(boxing,"read",side_effect=lambda n,d:d),patch.object(boxing,"save"),patch.object(boxing,"configured_books",return_value=[]):boxing.run()
        self.assertTrue(any(e=="historical/events" for e,p in calls))
