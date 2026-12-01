"""Offline UFC market adapter regression tests."""
import unittest
from unittest.mock import patch
from datetime import datetime, timezone
from collections import Counter, defaultdict
from providers.ufc.markets import discover_events, selected_books, norm
from providers.ufc.market_outcomes import parse_market
from providers.ufc.outcomes import CLASSES, project_outcomes

class UFCMarketTests(unittest.TestCase):
    @patch("providers.ufc.markets.api_get")
    @patch.dict("os.environ", {"UFC_ODDS_SPORT":""})
    def test_discovery_accepts_ufc_subleagues_not_other_promotions(self, get):
        get.return_value=[
            {"id":1,"league":{"name":"UFC Fight Night","slug":"ufc-fight-night"}},
            {"id":2,"league":{"name":"PFL","slug":"pfl"}},
        ]
        self.assertEqual([e["id"] for e in discover_events("test",datetime.now(timezone.utc))],[1])
        self.assertEqual(get.call_args.args[1]["sport"],"mixed-martial-arts")
        self.assertNotIn("league",get.call_args.args[1])

    @patch("providers.ufc.markets.api_get")
    @patch.dict("os.environ", {"UFC_ODDS_BOOKMAKERS":""})
    def test_use_existing_bookmaker_selection(self,get):
        get.return_value={"bookmakers":[{"name":"Bet365"},"FanDuel"]}
        self.assertEqual(selected_books("test"),"Bet365,FanDuel")

    def test_method_quote_without_round_distribution(self):
        fight={"fighter_a":"A Fighter","fighter_b":"B Fighter",
               "method_probabilities":{"A Fighter by KO/TKO":.25,
                                       "A Fighter by Decision":.2,"B Fighter by Decision":.15}}
        q=parse_market(fight,"methodofvictory",{"label":"A Fighter by KO/TKO","odds":"3.5"},"FanDuel",norm,True)
        self.assertEqual(q[0]["odds"],250)
        self.assertEqual(q[0]["probability"],.25)
        q=parse_market(fight,"fighttogothedistance",{"label":"Yes","odds":"2.5"},"FanDuel",norm,True)
        self.assertAlmostEqual(q[0]["probability"],.35)

    def test_sparse_outcomes_require_validation(self):
        fight={"fighter_a_id":"a","fighter_b_id":"b","fighter_a":"A","fighter_b":"B",
               "scheduled_rounds":3,"win_probability_a":.6,"win_probability_b":.4}
        state=(defaultdict(Counter),defaultdict(Counter),
               defaultdict(float,{k:1/len(CLASSES) for k in CLASSES}),1.,defaultdict(Counter),None)
        project_outcomes(fight,state)
        self.assertNotIn("outcomes",fight)
        project_outcomes(fight,state[:-1]+(1.,))
        self.assertAlmostEqual(sum(r["probability"] for r in fight["outcomes"]),1)
        self.assertTrue(all(r["round"]<=3 for r in fight["outcomes"]))

if __name__=="__main__":unittest.main()
