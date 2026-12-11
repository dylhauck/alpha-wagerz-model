import unittest
from datetime import datetime, timezone
from unittest.mock import patch
from providers.boxing_free import display_name, identity, parse_result, parse_rankings, normalize_history, add_ranked_fighters, refresh_free
from providers.boxing_quotes import market_consensus, parse_quotes, recover_boxing_markets
from providers.international_boxing import eligible, parse

def bout(**kwargs):
    return dict(id="bt_1",date="2026-12-10",start_time_utc=None,kind="professional",
                status="completed",disputed=False,outcome="win",women=False,
                a={"id":"fi_a","name":"Joe Cordina"},b={"id":"fi_b","name":"Mauricio Lara"},
                winner={"id":"fi_a","name":"Joe Cordina"},method="UD",round="12",rounds_scheduled="12",weight="super featherweight",**kwargs)

class BoxingFreeTests(unittest.TestCase):
    def test_identity(self):
        self.assertEqual(display_name("Cordina, Joe"),"Joe Cordina")
        self.assertEqual(identity("Cordina, Joe"),identity("Joe Cordina"))
        self.assertTrue(identity("山田 太郎"))
        self.assertFalse(eligible({"league":{"name":"Power Slap 20"}}))
        self.assertFalse(eligible({"league":{"name":"La Velada del Año"}}))
        self.assertTrue(eligible({"league":{"name":"Boxing Matches"}}))

    def test_result(self):
        f=parse_result(bout())
        self.assertEqual(f["winner"],"a")
        self.assertEqual(f["method"],"Decision")
        self.assertEqual(f["duration_rounds"],12)
        self.assertEqual(f["date"],"2026-12-10")
        self.assertEqual(f["time_precision"],"date")
        self.assertIsNone(parse_result(dict(bout(),disputed=True)))
        self.assertIsNone(parse_result(dict(bout(),kind="amateur")))
        self.assertIsNone(parse_result(dict(bout(),outcome="nc")))
        f=parse_result(dict(bout(),method="TKO",round="3"))
        self.assertEqual(f["finish_round"],3)
        self.assertNotIn("duration_rounds",f)

    def test_ranked_directory_without_fake_record(self):
        r=parse_rankings([dict(body="wbc",women=False,division="super-featherweight",month="2026-12",
          champion=None,entries=[dict(id="fi_a",name="Joe Cordina",rank=1)])],"wbc",False)
        self.assertEqual(len(r),1)
        fighters={}
        add_ranked_fighters(fighters,r)
        f=fighters[identity("Cordina, Joe")]
        self.assertEqual(f["gender"],"men")
        self.assertIsNone(f["wins"])
        self.assertIsNone(f["rating"])

    def test_unique_cross_feed_dedup(self):
        f=parse_result(bout())
        old=dict(f,id="odds_1",source="Odds API",fighter_a="Cordina, Joe",fighter_b="Lara, Mauricio")
        h=normalize_history({f["id"]:f,old["id"]:old})
        self.assertEqual(list(h),[f["id"]])

    def test_free_refresh_and_persistence(self):
        files={}
        history={}
        now=datetime(2026,12,11,12,tzinfo=timezone.utc)
        def pages(path,**params):
            if path=="/results/yesterday":return [bout()]
            return []
        with patch.dict("os.environ",{"BOXING_DATA_API_KEY":"test-key"}),patch("providers.boxing_free.FreeClient.pages",side_effect=pages) as call:
            _,report=refresh_free(lambda n,d:files.get(n,d),lambda n,v:files.update({n:v}),history,now)
            self.assertEqual(report["results_added"],1)
            self.assertEqual(len(history),1)
            self.assertEqual(call.call_count,10)
            self.assertFalse(any("/fighters" in c.args[0] for c in call.call_args_list))
            _,report=refresh_free(lambda n,d:files.get(n,d),lambda n,v:files.update({n:v}),history,now)
            self.assertEqual(report["results_added"],0)
            self.assertEqual(len(history),1)

    def test_market_consensus_is_not_alpha(self):
        f={"fighter_a":"Joe Cordina","fighter_b":"Mauricio Lara"}
        def q(name,odds,book="B"):
            return {"type":"moneyline","pick":name,"odds":odds,"bookmaker":book}
        a=q("Joe Cordina ML (2-way)",-303)
        b=q("Mauricio Lara ML (2-way)",225)
        p=market_consensus(f,[a,b])
        self.assertAlmostEqual(p["a"]+p["b"],1)
        self.assertEqual(p["kind"],"two_way")
        self.assertIn("not Alpha",p["source"])
        self.assertIsNone(market_consensus(f,[a,dict(b,bookmaker="Other")]))
        self.assertNotIn("probability",a)

    def test_market_recovery_preserves_initial(self):
        item={"id":"1","bookmakers":{"B":[{"name":"ML","odds":[{"home":-120,"away":110}]}]}}
        partial={"id":"1","bookmakers":{"B":[{"name":"Method of Victory","odds":[{"label":"Joe Cordina by KO/TKO","price":300}]}]}}
        full={"id":"1","bookmakers":{"B":item["bookmakers"]["B"]+partial["bookmakers"]["B"]}}
        args=({"1":{"scheduled_time":"2026-12-11T22:00:00Z"}},{"1":item},["B"])
        def items(p,books):return p.get("bookmakers",{}).items()
        def name(m):return m["name"]
        def rows(m):return m["odds"]
        norm=lambda v:"".join(c for c in v.lower() if c.isalnum())
        snapshots,status=recover_boxing_markets(*args,lambda *a,**k:[partial],items,name,rows,norm)
        self.assertEqual(snapshots["1"],item)
        snapshots,status=recover_boxing_markets(*args,lambda *a,**k:[full],items,name,rows,norm)
        self.assertEqual(status["improved"],1)
        self.assertEqual(snapshots["1"],full)

if __name__=="__main__":unittest.main()
