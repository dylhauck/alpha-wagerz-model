"""Offline UFC market adapter regression tests."""
import unittest
from unittest.mock import patch
from datetime import datetime, timezone
from collections import Counter, defaultdict
from providers.ufc.markets import discover_events, selected_books, selected_names, priced_events, norm, match_event, recover_events
from providers.ufc.market_outcomes import parse_market, numbered_orientation
from providers.ufc.markets import recover_partial_snapshots, market_families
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

    def test_numbered_bet365_specialty_rows(self):
        fight={"fighter_a":"Robert Bryczek","fighter_b":"Anvarbek Daniyalbekov",
               "scheduled_rounds":3,
               "method_probabilities":{"Anvarbek Daniyalbekov by KO/TKO":.25},
               "outcomes":[{"side":"b","method":"KO/TKO","round":1,"half":0,"probability":.25},
                           {"side":"a","method":"Decision","round":3,"half":1,"probability":.75}]}
        # Schema and decimal prices from observed provider diagnostics;
        # the ML is a test fixture, not a claim about current odds.
        rows_=[{"label":label,"home":price} for label,price in (
            ("By Decision or Technical Decision (1)","3.50"),
            ("By Decision or Technical Decision (2)","3.80"),
            ("By KO, TKO or DQ (1)","2.65"),("By KO, TKO or DQ (2)","12.00"),
            ("By Submission (1)","21.00"),("By Submission (2)","8.00"))]
        items=[{"name":"ML","odds":[{"home":"1.42","away":"3.05"}]},
               {"name":"Method of Victory","odds":rows_}]
        self.assertIs(numbered_orientation(items,"bet365 NJ",norm),True)
        q=parse_market(fight,"methodofvictory",rows_[2],"bet365 NJ",norm,False,numbered_home=True)
        self.assertEqual((q[0]["pick"],q[0]["odds"],q[0]["probability"]),
                         ("Anvarbek Daniyalbekov by KO/TKO",165,.25))
        self.assertEqual(parse_market(fight,"methodofvictory",rows_[2],"bet365 NJ",norm,False),[])
        reversed_items=[{"name":"ML","odds":[{"home":"3.05","away":"1.42"}]},items[1]]
        self.assertIs(numbered_orientation(reversed_items,"bet365 NJ",norm),False)
        even=[{"name":"ML","odds":[{"home":"1.90","away":"1.90"}]},items[1]]
        self.assertIsNone(numbered_orientation(even,"bet365 NJ",norm))
        q=parse_market(fight,"roundbetting",{"label":"Round 1 (1)","home":"5.50"},
                       "bet365 NJ",norm,False,numbered_home=True)
        self.assertEqual(q[0]["pick"],"Anvarbek Daniyalbekov wins in round 1")
        self.assertEqual(q[0]["probability"],.25)
        q=parse_market(fight,"roundbetting",{"label":"Round 1 (Either)","home":"3.75"},
                       "bet365 NJ",norm,False)
        self.assertEqual(q[0]["probability"],.25)
        self.assertEqual(parse_market(fight,"roundbetting",{"label":"Round 4 (1)","home":"5.50"},
                                      "bet365 NJ",norm,False,numbered_home=True),[])

    def test_distance_label_under_price_and_bet365_spread(self):
        fight={"fighter_a":"A","fighter_b":"B","scheduled_rounds":3,
               "decision_margin_distribution":{"3":1.0},
               "outcomes":[{"side":"a","method":"KO/TKO","round":1,"half":0,"probability":.2},
                           {"side":"b","method":"Submission","round":2,"half":0,"probability":.3},
                           {"side":"a","method":"Decision","round":3,"half":1,"probability":.4},
                           {"side":"b","method":"Decision","round":3,"half":1,"probability":.1}]}
        for book in ("BetRivers","bet365 NJ"):
            q=parse_market(fight,"fighttogothedistance",{"label":"Yes","under":"2.00"},book,norm,True)
            self.assertEqual((q[0]["odds"],q[0]["probability"]),(100,.5))
            q=parse_market(fight,"fighttogothedistance",{"label":"No","under":"1.76"},book,norm,True)
            self.assertEqual(q[0]["odds"],-132)
            self.assertEqual(q[0]["probability"],.5)
        q=parse_market(fight,"spread",{"hdp":-3.5,"home":"1.90","away":"1.90"},"bet365 NJ",norm,True)
        self.assertAlmostEqual(q[0]["probability"],.2)
        self.assertAlmostEqual(q[1]["probability"],.8)
        self.assertEqual(parse_market(fight,"fighttogothedistance",{"label":"Yes","under":"2.0","odds":"3.0"},"BetRivers",norm,True),[])

    @patch("providers.ufc.markets.api_get")
    def test_partial_market_recovery_preserves_existing_quotes(self,get):
        ml={"name":"ML","odds":[{"home":"1.5","away":"2.7"}]}
        method={"name":"Method of Victory","odds":[{"label":"By Submission (1)","home":"5.0"}]}
        before={"id":42,"status":"pending","bookmakers":{"bet365 NJ":[ml]}}
        snapshots={"42":before,"43":{"id":43,"bookmakers":{"bet365 NJ":[ml]}}}
        get.return_value=[{"id":42,"status":"pending","bookmakers":{"bet365 NJ":[ml,method]}},
                          {"id":43,"status":"pending","bookmakers":{"bet365 NJ":[method]}},
                          {"id":999,"bookmakers":{"bet365 NJ":[ml,method]}}]
        diagnostics={}
        recover_partial_snapshots("test",snapshots,["42","43"],"bet365 NJ",diagnostics)
        self.assertEqual(market_families(snapshots["42"]),{"moneyline","method"})
        self.assertEqual(market_families(snapshots["43"]),{"moneyline"})
        self.assertNotIn("999",snapshots)
        self.assertEqual(diagnostics["partial_market_recovery"]["improved"],1)
        self.assertEqual(get.call_count,1)
        self.assertIn("Method of Victory",get.call_args.args[1]["markets"])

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
