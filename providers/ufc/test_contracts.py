"""Deterministic UFC contract checks (synthetic test data only)."""
import unittest
import numpy as np
from collections import Counter,defaultdict
from providers.ufc.outcomes import raw,temper,CLASSES,label
from providers.ufc.market_outcomes import parse_market
from providers.ufc.markets import norm
from providers.ufc.schedule import enrich, attach_card_time
from providers.ufc.availability import apply_reports
from providers.ufc.model import bout_gender, career_gender, new_fighter, cohort, features, project
from providers.ufc.methods import project_methods
from providers.ufc.bootstrap import unique_fighter_id, parse_count
from providers.ufc.career_profiles import record, espn_profile, merge, height, reach, official_profile_page, OFFICIAL
from bs4 import BeautifulSoup

class UFCTests(unittest.TestCase):
    def setUp(self):
        self.f={"id":"f","fighter_a":"Fighter A","fighter_b":"Fighter B","fighter_a_id":"a","fighter_b_id":"b",
                "status":"scheduled","scheduled_rounds":3,"win_probability_a":.6,"win_probability_b":.4,
                "outcomes":[{"side":"a","method":"KO/TKO","round":1,"half":0,"probability":.3},
                            {"side":"a","method":"Decision","round":3,"half":1,"probability":.3},
                            {"side":"b","method":"Submission","round":2,"half":1,"probability":.2},
                            {"side":"b","method":"Decision","round":3,"half":1,"probability":.2}],
                "decision_margin_distribution":{"3":1.}}
    def test_broadcast_time_is_not_bout_time(self):
        fight = {"scheduled_time":"2026-12-05T15:00Z"}
        attach_card_time(fight, {"timeValid":True,"date":"2026-12-05T18:00Z"})
        self.assertEqual(fight["session_start_time"],"2026-12-05T18:00:00+00:00")
        self.assertNotIn("scheduled_time",fight)
        self.assertIn("session_time_source",fight)
    def test_unknown_broadcast_time_stays_unknown(self):
        for bout in ({"timeValid":False,"date":"2026-12-05T18:00Z"},
                     {"timeValid":True,"date":"2026-12-05T18:00"},
                     {"timeValid":True,"date":"TBD"}):
            fight = {}
            attach_card_time(fight,bout)
            self.assertNotIn("session_start_time",fight)
    def test_decimal_stat_counts(self):
        for value,expected in (("0.0",0),("1.0",1),("3",3),("12 of 20",12)):
            self.assertEqual(parse_count(value),expected)
        for value in ("", "NaN", "--", "1.5", "-1"):
            with self.assertRaises(ValueError):
                parse_count(value)
    def test_career_profile_does_not_overwrite_tracked_record(self):
        p=espn_profile({"displayRecord":"14-1-0","athlete":{"fullName":"Synthetic Fighter",
            "displayHeight":'5\' 11"',"displayReach":'73"',"stance":{"text":"Orthodox"}}},"test")
        row={"wins":None,"losses":None,"stats":{},"physical":{"height_in":None}}
        merge(row,p)
        self.assertEqual(row["career_record"],{"wins":14,"losses":1,"draws":0})
        self.assertEqual(row["physical"]["height_in"],71)
        self.assertEqual(row["physical"]["reach_in"],73)
        self.assertEqual(row["physical"]["stance"],"Orthodox")
        self.assertIsNone(row["wins"])
        self.assertEqual(row["stats"],{})
        self.assertIsNone(record("--"))
    def test_official_career_profile_priority_and_identity(self):
        page = BeautifulSoup("""<div class="c-hero"><h1>Synthetic Fighter</h1>
            <div class="c-hero__headline-suffix">14-1-0 (W-L-D)</div></div>
            <div><div class="c-bio__field--label">Height</div><div>71.00</div></div>
            <div><div class="c-bio__field--label">Reach</div><div>73.00</div></div>
            <div><div class="c-bio__field--label">Stance</div><div>Orthodox</div></div>
            <section>Opponent 5-2-0 (W-L-D)</section>""","html.parser")
        source = OFFICIAL+"synthetic-fighter"
        profile = official_profile_page(page,"Synthetic Fighter",source)
        self.assertIsNone(official_profile_page(page,"Another Fighter",source))
        row = {"wins":0,"losses":0,"stats":{},"physical":{}}
        merge(row,espn_profile({"displayRecord":"8-0-0","athlete":{"fullName":"Synthetic Fighter"}},"espn"))
        merge(row,profile)
        merge(row,espn_profile({"displayRecord":"8-0-0","athlete":{"fullName":"Synthetic Fighter"}},"espn"))
        self.assertEqual(row["career_record"],{"wins":14,"losses":1,"draws":0})
        self.assertEqual(row["physical"]["height_in"],71)
        self.assertEqual(row["physical"]["reach_in"],73)
        self.assertEqual(row["physical_sources"]["height_in"],source)
        self.assertEqual(row["wins"],0)
        self.assertEqual(row["stats"],{})
    def test_historical_gender(self):
        self.assertEqual(bout_gender("UFC Women's Flyweight Title Bout"), "women")
        self.assertEqual(bout_gender("Light Heavyweight Bout"), "men")
        self.assertEqual(career_gender({"history":[{"gender":"women","weight_class":"Women's Flyweight"},{"gender":None,"weight_class":"Catch Weight Bout"}]}), "women")
        self.assertEqual(career_gender({"history":[{"gender":None,"weight_class":"Open Weight Bout"}]}), "men")
        self.assertIsNone(career_gender({"history":[{"gender":None,"weight_class":None}]}))
        self.assertIsNone(career_gender({"history":[{"gender":"men"},{"gender":"women"}]}))
    def test_sparse_win_cohort_and_method_totals(self):
        a=new_fighter()
        a.update(name="Fighter A",rating=1532.)
        a["history"].append({"date":"2026-01-01","result":"W","opponent":"Previous opponent","opponent_id":"x","method":"KO/TKO"})
        self.f["date"]="2026-04-01"
        self.assertEqual(cohort(a,new_fighter()),"newcomer")
        # Fixed synthetic coefficients exercise inference, not claimed accuracy.
        weights=np.zeros(len(features(a,new_fighter(),self.f["date"])))
        weights[0]=1.
        project(self.f,{"a":a},{"newcomer":weights})
        self.assertGreater(self.f["win_probability_a"],.5)
        self.assertAlmostEqual(self.f["win_probability_a"]+self.f["win_probability_b"],1.)
        self.assertEqual(self.f["win_model_cohort"],"newcomer")
        method_state=(defaultdict(Counter,{"a":Counter({"KO/TKO":3})}),defaultdict(Counter),Counter({"KO/TKO":400,"Submission":200,"Decision":400}),{},1.)
        project_methods(self.f,method_state)
        probabilities=self.f["method_probabilities"]
        self.assertEqual(len(probabilities),6)
        for side in ("a","b"):
            self.assertAlmostEqual(sum(probabilities[self.f["fighter_"+side]+" by "+m] for m in ("KO/TKO","Submission","Decision")),self.f["win_probability_"+side])
    def test_no_evidence_no_model(self):
        self.f["date"]="2026-04-01"
        project(self.f,{},{"newcomer":np.zeros(11)})
        self.assertIsNone(self.f["win_probability_a"])
        self.assertIsNone(self.f["win_probability_b"])
    def test_duplicate_name_division_resolution(self):
        self.assertEqual(unique_fighter_id({"fly","middle"},{"fly":125,"middle":185},"Flyweight Bout"),"fly")
        self.assertIsNone(unique_fighter_id({"a","b"},{"a":125,"b":125},"Flyweight Bout"))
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
