"""Offline regression tests for the professional MMA pipeline."""
import unittest
from bs4 import BeautifulSoup
from collections import defaultdict
from providers.ufc.collect import CACHE, read
from providers.ufc.professional import (parse_history, career_summary, before, consistent,
    career_features, rating_estimate, project_career, project_career_methods)

class ProfessionalTests(unittest.TestCase):
    def test_source_identity_and_pro_only(self):
        page=BeautifulSoup("""<h1>Synthetic Fighter</h1>
        <div class="winloses win">Wins 1</div><div class="winloses lose">Losses 0</div>
        <div class="module fight_history"><h2>Fight History - Pro</h2><table>
        <tr><td><span class="final_result win">win</span></td>
        <td><a href="/fighter/Other-1">Other</a></td>
        <td><a href="/events/Event-1">Event</a><span class="sub_line">Jan / 02 / 2020</span></td>
        <td><b>KO (Punch)</b></td><td>2</td><td>1:30</td></tr></table></div>
        <div class="module fight_history"><h2>Fight History - Amateur</h2><table></table></div>
        ""","html.parser")
        profile=parse_history(page,"Synthetic Fighter","https://www.sherdog.com/fighter/Synthetic-Fighter-2")
        self.assertIsNone(parse_history(page,"Wrong Fighter","test"))
        self.assertEqual(len(profile["bouts"]),1)
        self.assertEqual(profile["bouts"][0]["minutes"],6.5)
        self.assertEqual(career_summary(profile["bouts"])["ko_wins"],1)
        self.assertEqual(before(profile,"2020-01-02"),[])
        self.assertIsNone(career_features(profile,"2020-01-02",{},{}))

    def test_verified_daniyalbekov_history(self):
        profile=read(CACHE/"professional_verified_seed.json",{})["anvarbekdaniyalbekov"]
        bouts=before(profile,"2026-12-01")
        s=career_summary(bouts)
        self.assertEqual((s["wins"],s["losses"],s["bouts"]),(14,1,15))
        self.assertEqual((s["ko_wins"],s["submission_wins"],s["decision_wins"]),(12,0,2))
        self.assertEqual(s["win_streak"],3)
        self.assertAlmostEqual(s["finish_rate"],12/14)
        self.assertGreater(rating_estimate(profile,"2026-12-01",{},{}),1500)
        self.assertNotIn("strikes",s)
        self.assertTrue(consistent(profile,{"career_record":{"wins":14,"losses":1,"draws":0}},"2026-12-01"))
        self.assertFalse(consistent(profile,{"career_record":{"wins":15,"losses":1,"draws":0}},"2026-12-01"))
        self.assertTrue(consistent(profile,{"career_record":{"wins":8,"losses":0,"draws":0},"career_record_source":"https://espn.com"},"2026-12-01"))

    def test_no_unvalidated_probability_override(self):
        f={"fighter_a_id":"a","fighter_b_id":"b","date":"2026-12-01",
           "win_probability_a":.55,"win_probability_b":.45}
        state=({}, {}, {}, {}, None, None)
        project_career(f,state,{})
        project_career_methods(f,state,{})
        self.assertEqual(f["win_probability_a"],.55)
        self.assertNotIn("method_probabilities",f)

if __name__=="__main__":unittest.main()
