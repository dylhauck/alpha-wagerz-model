"""Regression checks for separated UFC / career slate analysis."""
import unittest
from bs4 import BeautifulSoup
from providers.ufc.scopes import ufc_summaries, attach_ufc_summaries, scope_projections
from providers.ufc.career_profiles import official_career_stats, merge
from providers.ufc.feed import validate_probabilities

class ScopeTests(unittest.TestCase):
    def test_full_ufc_counts_not_last_ten(self):
        history=[{"id":str(i),"date":f"2025-01-{i+1:02}","fighter_a_id":"a","fighter_b_id":"b",
                  "winner_id":"a" if i<11 else "b","method":"KO/TKO","round":"1","time":"2:30"}
                 for i in range(12)]
        s=ufc_summaries(history,{"a"})["a"]
        self.assertEqual((s["bouts"],s["wins"],s["losses"],s["ko_wins"]),(12,11,1,11))
        self.assertEqual(s["average_minutes"],2.5)
        self.assertEqual(s["win_streak"],0)
        lookup={"a":{"career_record":{"wins":20,"losses":2,"draws":0}},
                "new":{"wins":0,"losses":0,"other":0}}
        attach_ufc_summaries(lookup,history,{"a","new"})
        self.assertEqual(lookup["a"]["career_record"]["wins"],20)
        self.assertEqual(lookup["a"]["ufc_stats"]["wins"],11)
        self.assertEqual(lookup["new"]["ufc_stats"]["bouts"],0)

    def test_official_method_reconciliation(self):
        page=BeautifulSoup("<h2>Win by Method</h2>KO/TKO 12 (86%) DEC 2 (14%)<h2>Info</h2>","html.parser")
        record={"wins":14,"losses":1,"draws":0}
        s=official_career_stats(page,record)
        self.assertEqual((s["ko_wins"],s["decision_wins"],s["submission_wins"]),(12,2,0))
        self.assertAlmostEqual(s["finish_rate"],12/14)
        self.assertEqual(official_career_stats(page,{"wins":15}),{})
        row={}
        merge(row,{"career_record":record,"career_record_source":"test","career_stats":s})
        merge(row,{"career_record":{"wins":15,"losses":1,"draws":0},"career_record_source":"test"})
        self.assertNotIn("career_stats",row)

    def test_scope_missing_model_does_not_reuse_market_forecast(self):
        fight={"fighter_a":"A","fighter_b":"B","fighter_a_id":"a","fighter_b_id":"b",
               "date":"2026-12-05","win_probability_a":.8,"win_probability_b":.2}
        scopes=scope_projections(fight,{}, {},None,None,None,{})
        self.assertEqual(set(scopes),{"career","ufc"})
        self.assertIsNone(scopes["career"]["win_probability_a"])
        self.assertEqual(scopes["career"]["method_probabilities"],{})
        self.assertEqual(fight["win_probability_a"],.8)

    def test_invalid_scope_methods(self):
        with self.assertRaises(ValueError):
            validate_probabilities({"fighter_a":"A","fighter_b":"B","win_probability_a":.6,
                "win_probability_b":.4,"method_probabilities":{"A by KO/TKO":.6}})

if __name__=="__main__":unittest.main()
