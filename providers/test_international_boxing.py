import unittest
from providers.international_boxing import parse,result,eligible
class BoxingTests(unittest.TestCase):
    def test_result(self):
        e={"id":1,"league":{"name":"Professional Boxing"},"home":"A Boxer","away":"B Boxer","date":"2026-12-01T19:00:00Z","status":"settled","winner":"home","method":"TKO"}
        self.assertEqual(result(e,parse(e))["method"],"KO/TKO")
        self.assertIsNone(result(dict(e,winner=None),parse(e)))
        self.assertFalse(eligible({"league":{"name":"Amateur Boxing"}}))
