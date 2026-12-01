"""Deterministic UFC contract checks (synthetic test data only)."""
import unittest
from collections import Counter,defaultdict
from providers.ufc.outcomes import raw,temper,CLASSES,label
from providers.ufc.market_outcomes import parse_market
from providers.ufc.markets import norm
from providers.ufc.schedule import enrich
from providers.ufc.availability import apply_reports
from providers.ufc.model import bout_gender, career_gender

class UFCTests(unittest.TestCase):
    def setUp(self):
        self.f={"id":"f","fighter_a":"Fighter A","fighter_b":"Fighter B","fighter_a_id":"a","fighter_b_id":"b",
                "status":"scheduled","scheduled_rounds":3,"win_probability_a":.6,"win_probability_b":.4,
                "outcomes":[{"side":"a","method":"KO/TKO","round":1,"half":0,"probability":.3},
                            {"side":"a","method":"Decision","round":3,"half":1,"probability":.3},
                            {"side":"b","method":"Submission","round":2,"half":1,"probability":.2},
                            {"side":"b","method":"Decision","round":3,"half":1,"probability":.2}],
                "decision_margin_distribution":{"3":1.}}
    def test_historical_gender(self):
        self.assertEqual(bout_gender("UFC Women's Flyweight Title Bout"), "women")
        self.assertEqual(bout_gender("Light Heavyweight Bout"), "men")
        self.assertEqual(career_gender({"history":[{"gender":"women","weight_class":"Women's Flyweight"},{"gender":None,"weight_class":"Catch Weight Bout"}]}), "women")
        self.assertEqual(career_gender({"history":[{"gender":None,"weight_class":"Open Weight Bout"}]}), "men")
        self.assertIsNone(career_gender({"history":[{"gender":None,"weight_class":None}]}))
        self.assertIsNone(career_gender({"history":[{"gender":"men"},{"gender":"women"}]}))
    def test_distribution(self):
        p=temper(raw(Counter(),Counter(),defaultdict(float),3),1.2)
        self.assertAlmostEqual(sum(p),1)
        self.assertTrue(all(v==0 for v,(m,r,h) in zip(p,CLASSES) if r>3))
    def test_totals(self):
        q=parse_market(self.f,"totalrounds",{"hdp":1.5,"over":-110,"under":-110},"DraftKings",norm,True)
        self.assertEqual(len(q),2)
        self.assertAlmostEqual(q[0]["probability"],.7)
        self.assertAlmostEqual(q[1]["probability"],.3)
    def test_distance(self):
        q=parse_market(self.f,"fightdistance",{"yes":120,"no":-140},"DraftKings",norm,True)
        self.assertAlmostEqual(q[0]["probability"],.5)
    def test_method(self):
        q=parse_market(self.f,"methodofvictory",{"name":"Fighter A by KO/TKO","price":250},"DraftKings",norm,True)
        self.assertAlmostEqual(q[0]["probability"],.3)
    def test_spread(self):
        q=parse_market(self.f,"pointspread",{"hdp":-3.5,"home":120,"away":-140},"DraftKings",norm,True)
        self.assertAlmostEqual(q[0]["probability"],.3)
        self.assertAlmostEqual(q[1]["probability"],.7)
    def test_withdrawal(self):
        apply_reports([{"id":"e","fights":[self.f]}],[{"event_id":"e","fighter_id":"a","status":"withdrawn"}])
        self.assertIsNone(self.f["win_probability_a"])
        self.assertNotIn("outcomes",self.f)
        self.assertEqual(self.f["markets"],[])
    def test_round_label(self):
        self.assertEqual(label({"method":"Submission","round":"2","time":"3:30"}),("Submission",2,1))

if __name__=="__main__":
    unittest.main()
