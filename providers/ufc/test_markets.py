"""Offline UFC market adapter regression tests."""
import unittest
from unittest.mock import patch
from datetime import datetime, timezone
from collections import Counter, defaultdict
from providers.ufc.markets import discover_events, selected_books, selected_names, priced_events, norm, match_event, recover_events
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

    def test_nested_selection_schema(self):
        self.assertEqual(selected_names({"data":{"selectedBookmakers":[{"name":"Bet365"},"DraftKings"]}}),["Bet365","DraftKings"])
        self.assertEqual(selected_names({"unrecognized":["Bet365"]}),[])

    @patch("providers.ufc.markets.api_get")
    @patch.dict("os.environ", {"UFC_ODDS_BOOKMAKERS":"Bet365"})
    def test_do_not_add_unselected_book(self,get):
        get.return_value={"bookmakers":["FanDuel","DraftKings"]}
        self.assertEqual(selected_books("test"),"")

    @patch("providers.ufc.markets.api_get")
    def test_bookmaker_filter_checks_already_matched_fights(self,get):
        f={"fighter_a":"Robert Bryczek","fighter_b":"Anvarbek Daniyalbekov","status":"scheduled"}
        c={"date":"2026-12-05","fights":[f]}
        e={"id":42,"home":"Robert Bryczek","away":"Anvarbek Daniyalbekov",
           "date":"2026-12-05T15:00:00Z","league":{"name":"UFC"}}
        get.side_effect=lambda endpoint,params:[e] if params["bookmaker"]=="Bet365" else []
        diag={}
        result=priced_events("test",[c],"Bet365,FanDuel",datetime(2026,12,1,tzinfo=timezone.utc),diag)
        self.assertEqual([v["id"] for v in result],[42])
        self.assertEqual(diag["priced_events_by_book"]["Bet365"]["current_next_matched"],1)
        self.assertEqual(diag["priced_events_by_book"]["FanDuel"]["ufc_events"],0)

    def test_reversed_names_preserve_home_away_and_date(self):
        fight={"fighter_a":"Robert Bryczek","fighter_b":"Anvarbek Daniyalbekov"}
        card={"date":"2026-12-05"}
        events=[
            {"id":1,"home":"Daniyalbekov, Anvarbek","away":{"fullName":"Bryczek Robert"},"date":"2026-12-05T15:00:00Z"},
            {"id":2,"home":"Robert Bryczek","away":"Anvarbek Daniyalbekov","date":"2026-12-12T15:00:00Z"},
            {"id":3,"home":"Robert Bryczek","away":"Another Daniyalbekov","date":"2026-12-05T15:00:00Z"}]
        eid,a_home,_,_=match_event(fight,card,events)
        self.assertEqual(eid,"1")
        self.assertFalse(a_home)
        self.assertIsNone(match_event(fight,card,events+[dict(events[0],id=4)]))

    def test_alias_and_accent_matching(self):
        f={"fighter_a":"Israel Adesanya","fighter_b":"Shara Magomedov"}
        e={"id":5,"home":"Israel Adesanya","away":"Magomedov, Sharabutdin","date":"2026-12-05T18:00:00Z"}
        self.assertEqual(match_event(f,{"date":"2026-12-05"},[e])[:2],("5",True))

    @patch("providers.ufc.markets.api_get")
    def test_targeted_recovery_matches_both_fighters(self,get):
        fight={"fighter_a":"Robert Bryczek","fighter_b":"Anvarbek Daniyalbekov","status":"scheduled"}
        card={"date":"2026-12-05","fights":[fight]}
        event={"id":123,"home":"Daniyalbekov, Anvarbek","away":"Bryczek, Robert",
               "date":"2026-12-05T15:00:00Z","league":{"name":"UFC","slug":"ufc"}}
        get.side_effect=lambda endpoint,params: [event] if endpoint=="events/search" else []
        events=recover_events("test",[card],[],"FanDuel",datetime(2026,12,1,tzinfo=timezone.utc))
        self.assertEqual(match_event(fight,card,events)[:2],("123",False))

    def test_provider_labels_and_unmodeled_spread(self):
        fight={"fighter_a":"Robert Bryczek","fighter_b":"Anvarbek Daniyalbekov",
               "method_probabilities":{"Anvarbek Daniyalbekov by KO/TKO":.25}}
        q=parse_market(fight,"methodofvictory",
            {"label":"Daniyalbekov, Anvarbek wins by KO/TKO","odds":"3.5"},
            "FanDuel",norm,False,{"a":"Bryczek, Robert","b":"Daniyalbekov, Anvarbek"})
        self.assertEqual(q[0]["pick"],"Anvarbek Daniyalbekov by KO/TKO")
        self.assertEqual(q[0]["probability"],.25)
        q=parse_market(fight,"spread",{"hdp":-3.5,"home":"1.90","away":"1.90"},"FanDuel",norm,False)
        self.assertEqual(len(q),2)
        self.assertTrue(all(x["probability"] is None for x in q))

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
