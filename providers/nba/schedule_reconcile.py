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
            if stamp is None:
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
                           "status": status, "venue": comp.get("venue") or {}})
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


def official_new_games(season, wanted):
    """Find authentic NBA IDs for genuinely new fixtures, never invent IDs."""
    if not wanted:
        return {}
    try:
        response = requests.get(NBA_CDN, timeout=(3, 6))
        response.raise_for_status()
        league = response.json()["leagueSchedule"]
        if str(league.get("seasonYear")) != season:
            print("   NBA CDN schedule season mismatch; skipping new IDs")
            return {}
        matches = defaultdict(list)
        for day in league["gameDates"]:
            for g in day.get("games", []):
                ident = str(g.get("gameId") or "")
                stamp = parse_time(g.get("gameDateTimeUTC"))
                away = code((g.get("awayTeam") or {}).get("teamTricode"))
                home = code((g.get("homeTeam") or {}).get("teamTricode"))
                if not (len(ident) == 10 and ident.isdigit() and ident.startswith("002") and stamp):
                    continue
                k = (stamp.astimezone(CENTRAL).date().isoformat(), away, home)
                if k in wanted:
                    matches[k].append({"game_id": ident, "season": season, "game_type": "REG",
                                       "away_team": away, "home_team": home,
                                       "away_abbr": away, "home_abbr": home,
                                       "away_score": None, "home_score": None,
                                       "status_code": 1, "status": "Scheduled",
                                       "venue": g.get("arenaName"), "arena": g.get("arenaName"),
                                       "arena_city": g.get("arenaCity"), "arena_state": g.get("arenaState"),
                                       "game_label": g.get("gameLabel"), "game_sub_label": g.get("gameSubLabel"),
                                       "game_subtype": g.get("gameSubtype"), "week_number": g.get("weekNumber"),
                                       "week_name": g.get("weekName"), "is_neutral": g.get("isNeutral")})
        return {k: rows[0] for k, rows in matches.items() if len(rows) == 1}
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError) as exc:
        print(f"   NBA CDN schedule unavailable: {exc}")
        return {}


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


def reconcile(games, verified, today, new_game_lookup=None):
    """Exact date/matchup first, then a unique unplayed fixture in verified dates.

    Never move a final, guess between repeated opponents, or move a fixture
    from an unverified day. Only introduce a new row with a real NBA ID.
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
    known = {str(g["game_id"]) for g in games}
    still_missing = []
    for e in unresolved:
        k = (e["date"], e["away"], e["home"])
        if k not in wanted:
            continue
        g = official.get(k)
        if g and str(g["game_id"]) not in known and not by_key[k]:
            # Do not duplicate a team's same-day fixture when the stale
            # schedule contains an unresolved conflict.
            occupied = {t for row in games if row.get("game_date") == e["date"] for t in pair(row)}
            if not occupied.intersection((e["away"], e["home"])):
                apply_fixture(g, e)
                games.append(g)
                known.add(str(g["game_id"]))
                added.append(g["game_id"])
                continue
        still_missing.append(k)
    games.sort(key=lambda g: (g.get("game_date") or "", g.get("game_datetime_utc") or "", str(g.get("game_id") or "")))
    return {"moved": moves, "added": added, "unresolved": still_missing}


def refresh_upcoming_schedule(games, season, today):
    # Bounded parallel daily requests; no full-season history re-download.
    days = [today + timedelta(days=i) for i in range(-2, 7)]
    with ThreadPoolExecutor(max_workers=5) as pool:
        verified = dict(pool.map(fetch_day, days))
    usable = {d: rows for d, rows in verified.items() if rows is not None}
    report = reconcile(games, verified, today, lambda wanted: official_new_games(season, wanted))
    print(f"   NBA schedule cross-check: {len(usable)}/{len(days)} verified dates; "
          f"{len(report['moved'])} rescheduled, {len(report['added'])} added, "
          f"{len(report['unresolved'])} unresolved")
    for ident, old, new, away, home in report["moved"]:
        print(f"   NBA schedule corrected: {away} @ {home} ({ident}) {old} -> {new}")
    if report["unresolved"]:
        print(f"   WARNING: NBA verified fixtures without a safe NBA ID match: {report['unresolved']}")
    for d in sorted(usable):
        if d < today.isoformat():
            continue
        actual = {(e["away"], e["home"]) for e in usable[d]}
        cached = {pair(g) for g in games if g.get("game_date") == d}
        if actual != cached:
            print(f"   WARNING: NBA slate mismatch {d}: missing={sorted(actual-cached)}, "
                  f"schedule_only={sorted(cached-actual)}")
    return report
