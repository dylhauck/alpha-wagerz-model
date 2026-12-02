import unittest
from datetime import date, datetime, timezone

from providers.nba.schedule_reconcile import reconcile, parse_scoreboard

TODAY = date(2026, 12, 2)
D1, D2 = "2026-12-02", "2026-12-03"


def game(ident, away, home, day=D2, status=1):
    return {"game_id": ident, "away_team": away, "home_team": home,
            "game_date": day, "status_code": status}


def event(ident, away, home, day=D1):
    return {"espn_event_id": ident, "away": away, "home": home,
            "date": day, "start": datetime.fromisoformat(day+"T20:00:00-05:00").astimezone(timezone.utc),
            "status": {"state": "pre"}, "venue": {}}


class ScheduleReconcileTests(unittest.TestCase):
    def test_two_rescheduled_games_keep_original_ids(self):
        games = [game("0022600336", "IND", "ATL"), game("0022600339", "TOR", "SAS"),
                 game("0022600337", "WAS", "MIA")]
        report = reconcile(games, {D1: [event("a", "IND", "ATL"), event("b", "TOR", "SAS")],
                                   D2: [event("c", "WAS", "MIA", D2)]}, TODAY)
        self.assertEqual(len(report["moved"]), 2)
        self.assertEqual({g["game_id"] for g in games if g["game_date"] == D1},
                         {"0022600336", "0022600339"})
        self.assertEqual(sum(g["game_date"] == D2 for g in games), 1)
        self.assertEqual(games[0]["game_datetime_utc"], "2026-12-03T01:00:00Z")

    def test_failed_old_date_is_not_evidence(self):
        games = [game("1", "IND", "ATL")]
        report = reconcile(games, {D1: [event("a", "IND", "ATL")], D2: None}, TODAY)
        self.assertEqual(games[0]["game_date"], D2)
        self.assertEqual(len(report["unresolved"]), 1)

    def test_repeated_matchup_reserves_exact_date(self):
        games = [game("1", "IND", "ATL", D1), game("2", "IND", "ATL")]
        report = reconcile(games, {D1: [event("a", "IND", "ATL")],
                                   D2: [event("b", "IND", "ATL", D2)]}, TODAY)
        self.assertEqual(report["moved"], [])
        self.assertEqual(len(games), 2)

    def test_completed_game_is_never_moved(self):
        games = [game("1", "IND", "ATL", D2, 3)]
        report = reconcile(games, {D1: [event("a", "IND", "ATL")], D2: []}, TODAY)
        self.assertEqual(report["moved"], [])
        self.assertEqual(games[0]["game_date"], D2)

    def test_ambiguous_games_do_not_move(self):
        games = [game("1", "IND", "ATL"), game("2", "IND", "ATL", "2026-12-04")]
        report = reconcile(games, {D1: [event("a", "IND", "ATL")], D2: [], "2026-12-04": []}, TODAY)
        self.assertEqual(report["moved"], [])
        self.assertEqual(len(report["unresolved"]), 1)

    def test_new_fixture_uses_official_id(self):
        games = []
        report = reconcile(games, {D1: [event("a", "IND", "ATL")]}, TODAY,
                           lambda wanted: {(D1, "IND", "ATL"): game("0022600999", "IND", "ATL", D1)})
        self.assertEqual(report["added"], ["0022600999"])
        self.assertEqual(len(games), 1)

    def test_invalid_feed_and_espn_aliases(self):
        self.assertIsNone(parse_scoreboard({}, TODAY))
        self.assertEqual(parse_scoreboard({"events": []}, TODAY), [])
        payload = {"events": [{"id": "123", "season": {"type": 2}, "competitions": [{
            "date": "2026-12-03T01:00Z", "status": {"type": {"state": "pre"}},
            "competitors": [{"homeAway": "away", "team": {"abbreviation": "TOR"}},
                            {"homeAway": "home", "team": {"abbreviation": "SA"}}]}]}]}
        rows = parse_scoreboard(payload, TODAY)
        self.assertEqual(rows[0]["home"], "SAS")
        self.assertEqual(rows[0]["date"], D1)


if __name__ == "__main__":
    unittest.main()
