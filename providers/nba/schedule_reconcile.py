"""Cross-check the near-term NBA schedule without changing existing NBA game IDs."""
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests

CENTRAL = ZoneInfo("America/Chicago")
EASTERN = ZoneInfo("America/New_York")
ESPN = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard"
NBA_CDN = "https://cdn.nba.com/static/json/staticData/scheduleLeagueV2.json"
ALIASES = {"GS": "GSW", "NY": "NYK", "NO": "NOP", "SA": "SAS",
           "UTAH": "UTA", "WSH": "WAS", "BRK": "BKN", "PHO": "PHX"}
TEAMS = set("ATL BOS BKN CHA CHI CLE DAL DEN DET GSW HOU IND LAC LAL MEM MIA MIL MIN NOP NYK OKC ORL PHI PHX POR SAC SAS TOR UTA WAS".split())


def code(value):
    name = str(value or "").strip().upper()
    return ALIASES.get(name, name)


def pair(game):
    return (code(game.get("away_abbr") or game.get("away_team")),
            code(game.get("home_abbr") or game.get("home_team")))


def valid_matchup(game):
    away, home = pair(game)
    return away in TEAMS and home in TEAMS and away != home


def parse_time(value):
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return stamp.astimezone(timezone.utc) if stamp.tzinfo else None
    except (ValueError, TypeError, OverflowError):
        return None


def parse_scoreboard(payload, day):
    """Return None for an unusable response; [] for a verified empty date."""
    if not isinstance(payload, dict) or not isinstance(payload.get("events"), list):
        return None
    result = []
    for event in payload["events"]:
        try:
            comp = event["competitions"][0]
            status = (comp.get("status") or event.get("status") or {}).get("type", {})
            season_type = event.get("season", {}).get("type")
            if season_type is not None and str(season_type) != "2":
                continue
            name = str(status.get("name", "")).upper()
            # Only actual scheduled/live/final events can verify a move.
            if any(x in name for x in ("POSTPON", "CANCEL", "SUSPEND", "DELAY")):
                continue
            if status.get("state") not in ("pre", "in", "post"):
                return None
            teams = {c["homeAway"]: code(c["team"]["abbreviation"]) for c in comp["competitors"]}
            away, home = teams["away"], teams["home"]
            if away not in TEAMS or home not in TEAMS or away == home:
                return None
            stamp = parse_time(comp.get("date") or event.get("date"))
            if stamp is None or stamp.year < 2000:
                return None
            if comp.get("timeValid") is False or event.get("timeValid") is False:
                return None
            if stamp.astimezone(CENTRAL).date() != day:
                # ESPN queries group by their schedule date; do not use an
                # out-of-date response as proof that a cached game disappeared.
                return None
            ident = str(event["id"])
            if not ident:
                return None
            result.append({"espn_event_id": ident, "away": away, "home": home,
                           "date": day.isoformat(), "start": stamp,
                           "status": status, "venue": comp.get("venue") or {},
                           "is_neutral": comp.get("neutralSite") is True})
        except (KeyError, IndexError, TypeError, AttributeError):
            return None
    if len({r["espn_event_id"] for r in result}) != len(result):
        return None
    return result


def fetch_day(day):
    try:
        response = requests.get(ESPN, params={"dates": day.strftime("%Y%m%d"), "limit": 100},
                                timeout=(3, 6))
        response.raise_for_status()
        rows = parse_scoreboard(response.json(), day)
        if rows is None:
            print(f"   NBA ESPN schedule invalid for {day}")
        return day.isoformat(), rows
    except (requests.RequestException, ValueError) as exc:
        print(f"   NBA ESPN schedule unavailable for {day}: {exc}")
        return day.isoformat(), None


def official_rows(rows, season, wanted):
    """Match an official NBA fixture by its actual teams and Central date."""
    matches = defaultdict(dict)
    for g in rows:
        ident = str(g.get("gameId") or "")
        stamp = parse_time(g.get("gameDateTimeUTC") or g.get("gameTimeUTC"))
        away = code((g.get("awayTeam") or {}).get("teamTricode"))
        home = code((g.get("homeTeam") or {}).get("teamTricode"))
        if not (len(ident) == 10 and ident.isdigit()
                and ident.startswith("002" + season[2:4]) and stamp
                and away in TEAMS and home in TEAMS and away != home):
            continue
        k = (stamp.astimezone(CENTRAL).date().isoformat(), away, home)
        if k not in wanted:
            continue
        matches[k][ident] = {"game_id": ident, "season": season, "game_type": "REG",
                             "away_team": away, "home_team": home,
                             "away_abbr": away, "home_abbr": home,
                             "away_score": None, "home_score": None,
                             "status_code": 1, "status": "Scheduled",
                             "venue": g.get("arenaName"), "arena": g.get("arenaName"),
                             "arena_city": g.get("arenaCity"), "arena_state": g.get("arenaState"),
                             "game_label": g.get("gameLabel"), "game_sub_label": g.get("gameSubLabel"),
                             "game_subtype": g.get("gameSubtype"), "week_number": g.get("weekNumber"),
                             "week_name": g.get("weekName"), "is_neutral": g.get("isNeutral")}
    return {k: list(rows.values()) for k, rows in matches.items()}


def official_scoreboard(day, season, wanted):
    """Date-specific official fallback when the season schedule still has TBD slots."""
    from nba_api.stats.endpoints import scoreboardv3
    response = scoreboardv3.ScoreboardV3(game_date=day, league_id="00", timeout=8)
    board = response.get_dict()["scoreboard"]
    if str(board.get("leagueId")) != "00" or str(board.get("gameDate"))[:10] != day:
        return {}
    return official_rows(board["games"], season, wanted)


def official_new_games(season, wanted):
    """Find authentic NBA IDs; never assign placeholder IDs by game order."""
    if not wanted:
        return {}
    matches = {}
    try:
        response = requests.get(NBA_CDN, timeout=(3, 6))
        response.raise_for_status()
        league = response.json()["leagueSchedule"]
        if str(league.get("seasonYear")) == season:
            matches = official_rows(
                [g for day in league["gameDates"] for g in day.get("games", [])],
                season, wanted)
        else:
            print("   NBA CDN schedule season mismatch; trying dated scoreboard")
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError) as exc:
        print(f"   NBA CDN schedule unavailable: {exc}")

    # Only request dates still missing an official matchup; do not guess
    # between conflicting IDs. These calls are bounded and parallel.
    missing = wanted - set(matches)
    dates = sorted({k[0] for k in missing})
    def lookup(day):
        try:
            return official_scoreboard(day, season, {k for k in missing if k[0] == day})
        except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError, ImportError) as exc:
            print(f"   NBA official scoreboard unavailable for {day}: {exc}")
            return {}
    if dates:
        with ThreadPoolExecutor(max_workers=3) as pool:
            for rows in pool.map(lookup, dates):
                matches.update(rows)
    return {k: rows[0] for k, rows in matches.items() if len(rows) == 1}


def apply_fixture(game, event):
    """Preserve the original data contract (UTC timestamp plus Eastern display fields)."""
    stamp = event["start"]
    eastern = stamp.astimezone(EASTERN)
    game["game_date"] = event["date"]
    game["game_datetime_utc"] = stamp.strftime("%Y-%m-%dT%H:%M:%SZ")
    game["game_datetime"] = eastern.strftime("%Y-%m-%dT%H:%M:%SZ")
    game["game_time"] = eastern.strftime("1900-01-01T%H:%M:%SZ")
    game["espn_event_id"] = event["espn_event_id"]
    if game.get("status_code") != 3 and event["status"].get("state") == "pre":
        game["status_code"] = 1
        game["status"] = eastern.strftime("%I:%M %p ET").lstrip("0").lower().replace(" et", " ET")
    venue = event["venue"]
    if venue.get("fullName"):
        game["venue"] = game["arena"] = venue["fullName"]
    address = venue.get("address") or {}
    if address.get("city"):
        game["arena_city"] = address["city"]
    if address.get("state"):
        game["arena_state"] = address["state"]


def possible_reschedule_conflict(row, event, today, used, observed):
    """Only nearby dates or an explicit matching provider ID suggest a move.

    NBA opponents meet repeatedly in a season. A January or February game
    between the same teams cannot invalidate a verified December Cup game.
    """
    if row.get("status_code") != 1 or str(row.get("game_id")) in used:
        return False
    if row.get("espn_event_id") and str(row["espn_event_id"]) == str(event["espn_event_id"]):
        return True
    try:
        old = date.fromisoformat(str(row.get("game_date")))
        new = date.fromisoformat(event["date"])
    except (TypeError, ValueError):
        return False
    return (old >= today - timedelta(days=2)
            and abs((old - new).days) <= 2
            and (old.isoformat(), event["away"], event["home"]) not in observed)


def reconcile(games, verified, today, new_game_lookup=None, *, fallback_season=None):
    """Exact date/matchup first, then a unique unplayed fixture in verified dates.

    Never move a final, guess between repeated opponents, or move a fixture
    from an unverified day. Prefer official NBA IDs; when they are not available,
    use an explicitly namespaced, verified ESPN event ID (never a guessed NBA ID).
    """
    events = [e for rows in verified.values() if rows is not None for e in rows]
    event_counts = Counter(e["espn_event_id"] for e in events)
    events = [e for e in events if event_counts[e["espn_event_id"]] == 1]
    by_key = defaultdict(list)
    by_pair = defaultdict(list)
    for game in games:
        k = (str(game.get("game_date")), *pair(game))
        by_key[k].append(game)
        by_pair[pair(game)].append(game)
    used = set()
    unmatched = []
    moves = []
    added = []
    repaired = []
    espn_added = []
    for e in events:
        k = (e["date"], e["away"], e["home"])
        exact = by_key[k]
        if len(exact) == 1 and str(exact[0].get("game_id")) not in used:
            game = exact[0]
            used.add(str(game["game_id"]))
            if game.get("status_code") != 3 and e["date"] >= today.isoformat():
                apply_fixture(game, e)
        else:
            unmatched.append(e)
    remaining_pair_counts = Counter((e["away"], e["home"]) for e in unmatched)
    observed = {(e["date"], e["away"], e["home"]) for e in events}
    unresolved = []
    for e in unmatched:
        p = (e["away"], e["home"])
        k = (e["date"], *p)
        if e["date"] < today.isoformat() or e["status"].get("state") != "pre" or by_key[k]:
            unresolved.append(e)
            continue
        candidates = [g for g in by_pair[p] if str(g.get("game_id")) not in used
                      and g.get("status_code") == 1
                      and g.get("game_date") >= (today - timedelta(days=2)).isoformat()
                      and verified.get(g.get("game_date")) is not None
                      and (g.get("game_date"), *p) not in observed]
        if len(candidates) == 1 and remaining_pair_counts[p] == 1:
            g = candidates[0]
            old = g["game_date"]
            apply_fixture(g, e)
            used.add(str(g["game_id"]))
            moves.append((g["game_id"], old, e["date"], *p))
        else:
            unresolved.append(e)
    # Official ID lookup for missing (not merely ambiguously rescheduled) games.
    wanted = {(e["date"], e["away"], e["home"]) for e in unresolved
              if e["date"] >= today.isoformat() and e["status"].get("state") == "pre"}
    official = new_game_lookup(wanted) if new_game_lookup and wanted else {}
    known = defaultdict(list)
    for row in games:
        known[str(row["game_id"])].append(row)
    still_missing = []
    fixture_counts = Counter((e["date"], e["away"], e["home"]) for e in events)
    team_counts = Counter((e["date"], team) for e in events for team in (e["away"], e["home"]))
    for e in unresolved:
        k = (e["date"], e["away"], e["home"])
        if k not in wanted:
            continue
        g = official.get(k)
        if g and valid_matchup(g) and pair(g) == k[1:] and not by_key[k]:
            ident = str(g["game_id"])
            existing = known[ident]
            # Same-day team conflicts are never resolved by overwriting a real fixture.
            occupied = {team for row in games if row.get("game_date") == e["date"]
                        and valid_matchup(row) for team in pair(row)}
            if not occupied.intersection(k[1:]):
                if (len(existing) == 1 and not valid_matchup(existing[0])
                        and existing[0].get("status_code") == 1
                        and existing[0].get("game_date") == e["date"]
                        and ident not in used):
                    # NBA confirms the actual matchup under this exact existing ID.
                    # Preserve Cup metadata from the cached slot when the dated
                    # scoreboard does not supply it.
                    old = existing[0]
                    old.update({key: value for key, value in g.items() if value is not None})
                    apply_fixture(old, e)
                    used.add(ident)
                    repaired.append(ident)
                    continue
                if not existing:
                    apply_fixture(g, e)
                    games.append(g)
                    known[ident].append(g)
                    used.add(ident)
                    added.append(ident)
                    continue
        # ESPN successfully verified the actual game even if stats.nba.com
        # timed out and the NBA CDN refused access. Do not skip the slate
        # just because the official ID is unavailable. The application uses
        # string game IDs as internal joins; keep the source explicit.
        if fallback_season and not g and not by_key[k] and fixture_counts[k] == 1:
            espn_id = str(e["espn_event_id"])
            ident = "espn:" + espn_id
            occupied = {team for row in games if row.get("game_date") == e["date"]
                        and valid_matchup(row) for team in pair(row)}
            # Only nearby unverified dates or the same ESPN event ID can
            # indicate a possible duplicate, not a later regular-season meeting.
            conflicts = [row for row in by_pair[k[1:]]
                         if possible_reschedule_conflict(row, e, today, used, observed)]
            if (espn_id.isdigit() and not known[ident]
                    and e["away"] in TEAMS and e["home"] in TEAMS and e["away"] != e["home"]
                    and all(team_counts[(e["date"], team)] == 1 for team in k[1:])
                    and not occupied.intersection(k[1:]) and not conflicts):
                row = {"game_id": ident, "nba_game_id": None, "game_id_source": "ESPN",
                       "season": fallback_season, "game_type": "REG",
                       "away_team": e["away"], "home_team": e["home"],
                       "away_abbr": e["away"], "home_abbr": e["home"],
                       "status": "Scheduled", "status_code": 1,
                       "away_score": None, "home_score": None,
                       "venue": None, "arena": None, "arena_city": None, "arena_state": None,
                       "game_label": None, "game_sub_label": None, "game_subtype": None,
                       "is_neutral": e.get("is_neutral", False)}
                apply_fixture(row, e)
                games.append(row)
                known[ident].append(row)
                by_key[k].append(row)
                used.add(ident)
                espn_added.append(ident)
                continue
        still_missing.append(k)
    games.sort(key=lambda g: (g.get("game_date") or "", g.get("game_datetime_utc") or "", str(g.get("game_id") or "")))
    return {"moved": moves, "added": added, "repaired": repaired, "espn_added": espn_added, "unresolved": still_missing}


def refresh_upcoming_schedule(games, season, today):
    # Bounded parallel daily requests; no full-season history re-download.
    days = [today + timedelta(days=i) for i in range(-2, 7)]
    with ThreadPoolExecutor(max_workers=5) as pool:
        verified = dict(pool.map(fetch_day, days))
    usable = {d: rows for d, rows in verified.items() if rows is not None}
    report = reconcile(games, verified, today, lambda wanted: official_new_games(season, wanted),
                       fallback_season=season)
    print(f"   NBA schedule cross-check: {len(usable)}/{len(days)} verified dates; "
          f"{len(report['moved'])} rescheduled, {len(report['added'])} added, "
          f"{len(report['repaired'])} placeholders repaired, "
          f"{len(report['espn_added'])} ESPN-verified fixtures added, "
          f"{len(report['unresolved'])} unresolved")
    for ident, old, new, away, home in report["moved"]:
        print(f"   NBA schedule corrected: {away} @ {home} ({ident}) {old} -> {new}")
    if report["unresolved"]:
        print(f"   WARNING: NBA verified fixtures with unresolved schedule conflicts: {report['unresolved']}")
    for d in sorted(usable):
        if d < today.isoformat():
            continue
        actual = {(e["away"], e["home"]) for e in usable[d]}
        cached = {pair(g) for g in games if g.get("game_date") == d and valid_matchup(g)}
        if actual != cached:
            print(f"   WARNING: NBA slate mismatch {d}: missing={sorted(actual-cached)}, "
                  f"schedule_only={sorted(cached-actual)}")
    return report
