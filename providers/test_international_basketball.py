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
