"""Synthetic regression cases for five-book and period market ingestion."""
import unittest
from unittest.mock import patch
from providers.bookmakers import configured_books, DEFAULT_BOOKS
from providers.nba.nba_live_markets import parse_team, parse_first_basket, bookmaker_items, merge_market
from providers.nfl.nfl_period_markets import normalize_period_markets
from providers.nhl.live_markets import hockey_markets, validate_nhl_market, parse_shots_props

class FiveBooks(unittest.TestCase):
    @patch.dict("os.environ",{},clear=True)
    def test_default_books(self):
        self.assertEqual(configured_books(),list(DEFAULT_BOOKS))
        self.assertEqual(configured_books("NHL_ODDS_BOOKMAKERS"),list(DEFAULT_BOOKS))

    def test_all_five_books_and_period_aliases(self):
        raw={"bookmakers":{b:[{"name":"ML 1Q","odds":[{"home":"1.9","away":"1.9"}]}] for b in DEFAULT_BOOKS}}
        self.assertEqual(len(bookmaker_items(raw,DEFAULT_BOOKS)),5)
        for b,markets in bookmaker_items(raw,DEFAULT_BOOKS):
            _,p=parse_team(b,markets)
            self.assertEqual(p["Q1"]["moneyline"]["home"],-111)
        _,p=parse_team("Fanatics",normalize_period_markets([
            {"name":"ML 2Q","odds":[{"home":"2.1","away":"1.8"}]},
            {"name":"Spread 3Q","odds":[{"hdp":-1.5,"home":"1.9","away":"1.9"}]},
            {"name":"Totals 4Q","odds":[{"hdp":10.5,"over":"1.9","under":"1.9"}]},
            {"name":"ML HT","odds":[{"home":"1.9","away":"1.9"}]},
            {"name":"Totals 2H","odds":[{"hdp":21.5,"over":"1.9","under":"1.9"}]}
        ]))
        self.assertEqual(set(p),{"Q2","Q3","Q4","1H","2H"})
        self.assertEqual(p["Q4"]["total"]["line"],10.5)

    def test_nhl_periods_and_three_way_rejection(self):
        _,p=parse_team("BetRivers",hockey_markets([
            {"name":"Totals 1P","odds":[{"hdp":1.5,"over":"1.9","under":"1.9"}]},
            {"name":"Spread 2nd Period","odds":[{"hdp":-0.5,"home":"1.9","away":"1.9"}]},
            {"name":"3-Way Result 3rd Period","odds":[{"home":"3.0","away":"3.0","draw":"2.0"}]}
        ]))
        self.assertEqual(p["Q1"]["total"]["line"],1.5)
        self.assertEqual(validate_nhl_market(p["Q2"],period=True)["spread"]["home_line"],-.5)
        self.assertNotIn("Q3",p)
        f,_=parse_team("BetRivers",[{"name":"ML","odds":[{"home":"3","away":"3","draw":"2"}]}])
        self.assertIsNone(f["moneyline"])

    def test_special_player_quotes(self):
        p=parse_first_basket("bet365 NJ",[{"name":"Player Props","odds":[{"label":"Test Player (First Basket)","hdp":0.5,"over":"6.5"}]}],1,2)
        self.assertEqual(p[0]["odds"],550)
        p=parse_shots_props([{"name":"Player Props","odds":[{"label":"Test Skater (Shots on Goal)","hdp":2.5,"over":"1.9","under":"1.9"}]}],1,"BetRivers")
        self.assertEqual(p[0]["line"],2.5)

if __name__=="__main__":unittest.main()
