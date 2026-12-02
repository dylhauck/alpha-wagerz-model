import unittest
from unittest.mock import patch, Mock
from providers.ufc.espn_odds import find_bout, find_identity, parse_espn, supplement, parse_fightcenter, supplement_methods, parse_props

class ESPNFallbackTests(unittest.TestCase):
    def setUp(self):
        self.f={"id":"fight","fighter_a":"Israel Adesanya","fighter_b":"Shara Magomedov",
                "status":"scheduled","scheduled_rounds":5,"win_probability_a":.449,"win_probability_b":.551,
                "outcomes":[{"round":1,"half":0,"probability":.2,"method":"KO/TKO","side":"a"},
                            {"round":5,"half":1,"probability":.8,"method":"Decision","side":"b"}]}
        self.card={"date":"2026-12-05","fights":[self.f]}
        self.event={"name":"UFC Fight Night","id":"123","date":"2026-12-05T19:00:00Z",
                    "competitions":[{"id":"456","status":{"type":{"state":"pre","name":"STATUS_SCHEDULED"}},
                        "competitors":[{"homeAway":"away","athlete":{"fullName":"Israel Adesanya"}},
                                       {"homeAway":"home","athlete":{"fullName":"Sharabutdin Magomedov"}}]}]}
        self.data={"items":[{"provider":{"name":"Example sportsbook"},
                    "homeTeamOdds":{"moneyLine":-140},"awayTeamOdds":{"moneyLine":120},
                    "overUnder":2.5,"overOdds":-110,"underOdds":-110}]}

    def test_explicit_orientation(self):
        self.assertEqual(find_bout(self.f,self.card,[self.event]),("123","456",False))
        q=parse_espn(self.f,self.data,False,"test")
        self.assertEqual({r["pick"]:r["odds"] for r in q if r["type"]=="moneyline"},
                         {"Israel Adesanya ML":120,"Shara Magomedov ML":-140})
        self.assertAlmostEqual(next(r["probability"] for r in q if r["pick"]=="Over 2.5 rounds"),.8)

    def test_no_guesses_when_side_missing_or_ambiguous(self):
        self.event["competitions"][0]["competitors"][0].pop("homeAway")
        self.assertIsNone(find_bout(self.f,self.card,[self.event]))
        self.assertEqual(parse_espn(self.f,{"items":[{"provider":{"name":"Example"},"homeTeamOdds":{"moneyLine":0}}]},False,"test"),[])

    def test_unoriented_pair_still_allows_totals_and_named_card_quotes(self):
        for c in self.event["competitions"][0]["competitors"]:
            c.pop("homeAway")
        self.assertIsNone(find_bout(self.f,self.card,[self.event]))
        self.assertEqual(find_identity(self.f,self.card,[self.event]),("123","456",None))
        self.assertEqual({q["type"] for q in parse_espn(self.f,self.data,None,"test")},{"total"})

    @patch("providers.ufc.espn_odds.requests.get")
    def test_card_fallback_without_home_away_labels(self,get):
        import json
        for c in self.event["competitions"][0]["competitors"]:
            c.pop("homeAway")
        m={"id":"456","hme":{"dspNm":"Sharabutdin Magomedov","bets":{"provider":{"name":"Example sportsbook"},
            "odds":[{"abbreviation":"ML","values":[{"odds":"-140"}]}]}},
            "awy":{"dspNm":"Israel Adesanya","bets":{"provider":{"name":"Example sportsbook"},
            "odds":[{"abbreviation":"ML","values":[{"odds":"+120"}]}]}}}
        get.return_value.text="window['__espnfitt__'] = "+json.dumps({"page":{"content":{"gamepackage":{"cardSegs":[{"mtchs":[m]}]}}}})+";"
        diagnostics={}
        result=supplement_methods([self.card],[self.event],{},diagnostics)
        self.assertEqual({q["pick"]:q["odds"] for q in result["fight"]},{"Israel Adesanya ML":120,"Shara Magomedov ML":-140})
        self.assertEqual(diagnostics["espn_card_fallback"]["requested_fights"],1)

    def test_combat_order_not_array_position(self):
        people=self.event["competitions"][0]["competitors"]
        for c in people:c.pop("homeAway")
        people[0]["order"]=2
        people[1]["order"]=1
        people.reverse()
        self.assertEqual(find_identity(self.f,self.card,[self.event]),("123","456",False))

    def test_named_prop_and_explicit_odds_identity(self):
        self.f["method_probabilities"]={"Shara Magomedov by Submission":.1}
        props={"items":[{"athlete":{"$ref":"https://sports.core.api.espn.com/v2/sports/mma/leagues/ufc/athletes/123?lang=en"},
                         "type":{"name":"Win by Submission"},"odds":{"american":500}},
                        {"athlete":{"id":"999"},"type":{"name":"Win by Submission"},"odds":{"american":600}},
                        {"athlete":{"id":"123"},"type":{"name":"KO/TKO/DQ"},"odds":{"american":220}}]}
        q=parse_props(self.f,props,"DraftKings",{"123":"b"},"test")
        self.assertEqual(len(q),1)
        self.assertEqual(q[0]["pick"],"Shara Magomedov by Submission")
        self.assertEqual(q[0]["odds"],500)
        self.data["items"][0]["homeTeamOdds"]["athlete"]={"id":"123"}
        self.data["items"][0]["awayTeamOdds"]["athlete"]={"id":"456"}
        result=parse_espn(self.f,self.data,None,"test",{"123":"b","456":"a"})
        self.assertEqual({r["pick"]:r["odds"] for r in result if r["type"]=="moneyline"},
                         {"Israel Adesanya ML":120,"Shara Magomedov ML":-140})

    def test_named_card_method_odds(self):
        self.f["method_probabilities"]={"Shara Magomedov by Submission":.1}
        m={"hme":{"dspNm":"Sharabutdin Magomedov","bets":{"provider":{"name":"Example sportsbook"},
                "odds":[{"abbreviation":"SUB","values":[{"odds":"+500"}]},
                        {"abbreviation":"KO/TKO/DQ","values":[{"odds":"+220"}]}]}},
           "awy":{"dspNm":"Israel Adesanya"}}
        q=parse_fightcenter(self.f,m,"test")
        self.assertEqual(q[0]["pick"],"Shara Magomedov by Submission")
        self.assertEqual(q[0]["odds"],500)
        self.assertEqual(q[0]["probability"],.1)
        self.assertIsNone(q[1]["probability"])
        m["awy"]["dspNm"]="Other fighter"
        self.assertEqual(parse_fightcenter(self.f,m,"test"),[])

    @patch("providers.ufc.espn_odds.requests.get")
    def test_supplement_only_missing_markets(self,get):
        response=Mock()
        response.json.return_value=self.data
        get.return_value=response
        existing={"fight":[{"type":"moneyline","odds":135,"pick":"Israel Adesanya ML"}]}
        diagnostics={}
        result=supplement([self.card],[self.event],existing,diagnostics)
        self.assertEqual(sum(r["type"]=="moneyline" for r in result["fight"]),1)
        self.assertEqual(sum(r["type"]=="total" for r in result["fight"]),2)
        self.assertEqual(diagnostics["espn_fallback"]["quoted_fights"],1)

if __name__=="__main__":unittest.main()
