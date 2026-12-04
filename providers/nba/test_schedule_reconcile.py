import unittest
from datetime import date, datetime, timezone

from providers.nba.schedule_reconcile import reconcile, parse_scoreboard, valid_matchup, official_rows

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

    def test_cup_placeholder_repaired_by_exact_official_id(self):
        games = [dict(game("0022601201", "NAN", "NAN", D1), game_label="Emirates NBA Cup"),
                 game("0022601202", "NAN", "NAN", D1)]
        official = {(D1, "PHI", "ATL"): game("0022601202", "PHI", "ATL", D1),
                    (D1, "SAS", "DAL"): game("0022601201", "SAS", "DAL", D1)}
        report = reconcile(games, {D1: [event("a", "PHI", "ATL"), event("b", "SAS", "DAL")]},
                           TODAY, lambda wanted: official)
        self.assertEqual(set(report["repaired"]), {"0022601201", "0022601202"})
        self.assertEqual(report["added"], [])
        self.assertEqual(len(games), 2)
        self.assertTrue(all(valid_matchup(g) for g in games))
        self.assertEqual(next(g for g in games if g["game_id"] == "0022601202")["away_team"], "PHI")
        self.assertEqual(next(g for g in games if g["game_id"] == "0022601201")["game_label"], "Emirates NBA Cup")
        self.assertTrue(all(g["game_datetime_utc"] == "2026-12-03T01:00:00Z" for g in games))

    def test_unknown_cup_slots_are_not_assigned_by_order(self):
        games = [game("0022601201", "NAN", "NAN", D1)]
        report = reconcile(games, {D1: [event("a", "PHI", "ATL")]}, TODAY, lambda wanted: {})
        self.assertEqual(report["repaired"], [])
        self.assertEqual(len(report["unresolved"]), 1)
        self.assertFalse(valid_matchup(games[0]))

    def test_official_id_cannot_replace_a_real_fixture(self):
        games = [game("0022601201", "BOS", "NYK", D1)]
        report = reconcile(games, {D1: [event("a", "PHI", "ATL")]}, TODAY,
                           lambda wanted: {(D1, "PHI", "ATL"): game("0022601201", "PHI", "ATL", D1)})
        self.assertEqual(report["repaired"], [])
        self.assertEqual(games[0]["away_team"], "BOS")

    def test_official_rows_validate_season_identity_and_date(self):
        wanted = {(D1, "PHI", "ATL")}
        fixture = {"gameId": "0022601201", "gameTimeUTC": "2026-12-03T01:00:00Z",
                   "awayTeam": {"teamTricode": "PHI"}, "homeTeam": {"teamTricode": "ATL"}}
        result = official_rows([fixture, dict(fixture, gameId="0022501201")], "2026-27", wanted)
        self.assertEqual([r["game_id"] for r in result[(D1, "PHI", "ATL")]], ["0022601201"])
        self.assertEqual(official_rows([dict(fixture, awayTeam={"teamTricode": "NAN"})], "2026-27", wanted), {})
        self.assertEqual(official_rows([fixture], "2026-27", {(D2, "PHI", "ATL")}), {})
        self.assertEqual(len(official_rows([fixture, dict(fixture, gameId="0022601202")], "2026-27", wanted)[(D1, "PHI", "ATL")]), 2)

    def test_provider_outage_keeps_actual_cup_slates(self):
        today = date(2026, 12, 4)
        current, following = "2026-12-04", "2026-12-05"
        games = [game("0022601201", "NAN", "NAN", current),
                 game("0022601202", "NAN", "NAN", current),
                 game("0022601203", "NAN", "NAN", following),
                 game("0022601204", "NAN", "NAN", following),
                 game("0022600341", "MIL", "MEM", "2026-12-12")]
        first = event("401000001", "PHI", "ATL", current)
        first["start"] = datetime.fromisoformat("2026-12-05T00:00:00+00:00")
        second = event("401000002", "SAS", "DAL", current)
        second["start"] = datetime.fromisoformat("2026-12-05T02:30:00+00:00")
        verified = {current: [first, second],
                    following: [event("401000003", "BOS", "DET", following),
                                event("401000004", "MEM", "POR", following)]}
        report = reconcile(games, verified, today, lambda wanted: {}, fallback_season="2026-27")
        self.assertEqual(len(report["espn_added"]), 4)
        self.assertEqual(report["unresolved"], [])
        published = [g for g in games if valid_matchup(g)]
        self.assertEqual(sorted({g["game_date"] for g in published})[:2], [current, following])
        actual = {g["game_id"]: g for g in published}
        self.assertEqual(actual["espn:401000001"]["game_datetime_utc"], "2026-12-05T00:00:00Z")
        self.assertEqual(actual["espn:401000002"]["game_datetime_utc"], "2026-12-05T02:30:00Z")
        self.assertIsNone(actual["espn:401000001"]["nba_game_id"])
        self.assertEqual(actual["espn:401000001"]["game_id_source"], "ESPN")
        again = reconcile(published, verified, today, lambda wanted: {}, fallback_season="2026-27")
        self.assertEqual(again["espn_added"], [])
        self.assertEqual(len(published), 5)

    def test_cup_slate_with_same_opponents_later_in_season(self):
        # Reproduce the Dec 4 workflow failure using the real cached regular
        # season fixture dates. The event IDs below are synthetic test IDs.
        today = date(2026, 12, 4)
        current, following = "2026-12-04", "2026-12-05"
        games = [game("0022600078", "PHI", "ATL", "2027-01-18"),
                 game("0022600782", "SAS", "DAL", "2027-02-09"),
                 game("0022600911", "BOS", "DET", "2027-03-05")]
        first = event("401000001", "PHI", "ATL", current)
        first["start"] = datetime.fromisoformat("2026-12-05T00:00:00+00:00")
        second = event("401000002", "SAS", "DAL", current)
        second["start"] = datetime.fromisoformat("2026-12-05T02:30:00+00:00")
        third = event("401000003", "BOS", "DET", following)
        third["start"] = datetime.fromisoformat("2026-12-06T00:30:00+00:00")
        fourth = event("401000004", "MEM", "POR", following)
        fourth["start"] = datetime.fromisoformat("2026-12-06T03:00:00+00:00")
        verified = {current: [first, second], following: [third, fourth]}
        report = reconcile(games, verified, today, lambda wanted: {}, fallback_season="2026-27")
        self.assertEqual(len(report["espn_added"]), 4)
        self.assertEqual(report["unresolved"], [])
        self.assertEqual([(g["away_team"], g["home_team"]) for g in games if g["game_date"] == current],
                         [("PHI", "ATL"), ("SAS", "DAL")])
        self.assertEqual([(g["away_team"], g["home_team"]) for g in games if g["game_date"] == following],
                         [("BOS", "DET"), ("MEM", "POR")])
        dates = {g["game_id"]: g["game_date"] for g in games}
        self.assertEqual(dates["0022600078"], "2027-01-18")
        self.assertEqual(dates["0022600782"], "2027-02-09")
        self.assertEqual(dates["0022600911"], "2027-03-05")

    def test_same_espn_event_id_on_distant_date_is_not_duplicated(self):
        games = [dict(game("espn:401000001", "PHI", "ATL", "2027-01-18"),
                      espn_event_id="401000001")]
        report = reconcile(games, {D1: [event("401000001", "PHI", "ATL")]}, TODAY,
                           lambda wanted: {}, fallback_season="2026-27")
        self.assertEqual(report["espn_added"], [])
        self.assertEqual(len(games), 1)

    def test_espn_fallback_does_not_duplicate_conflicts(self):
        games = [game("0022601201", "PHI", "ATL", D2)]
        report = reconcile(games, {D1: [event("401000001", "PHI", "ATL")], D2: None},
                           TODAY, lambda wanted: {}, fallback_season="2026-27")
        self.assertEqual(report["espn_added"], [])
        self.assertEqual(len(games), 1)

    def test_espn_fallback_does_not_add_unconfirmed_teams_or_times(self):
        payload = {"events": [{"id": "401000001", "season": {"type": 2}, "competitions": [{
            "date": "2026-12-03T01:00Z", "timeValid": False, "status": {"type": {"state": "pre"}},
            "competitors": [{"homeAway": "away", "team": {"abbreviation": "PHI"}},
                            {"homeAway": "home", "team": {"abbreviation": "ATL"}}]}]}]}
        self.assertIsNone(parse_scoreboard(payload, TODAY))
        payload["events"][0]["competitions"][0]["timeValid"] = True
        payload["events"][0]["competitions"][0]["competitors"][0]["team"]["abbreviation"] = "NAN"
        self.assertIsNone(parse_scoreboard(payload, TODAY))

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
