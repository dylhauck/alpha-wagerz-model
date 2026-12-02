from __future__ import annotations

import json
import os
import math
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd
from nba_api.stats.endpoints import playergamelogs


# ============================================================
# PATHS
# ============================================================

MODEL_ROOT = Path(__file__).resolve().parents[2]

NBA_DIR = MODEL_ROOT / "data" / "processed" / "nba"
NBA_NEXT_DIR = NBA_DIR / "next"

WEB_NBA_DIR = (
    MODEL_ROOT.parent
    / "alpha-wagerz-web"
    / "public"
    / "data"
    / "nba"
)
WEB_NBA_NEXT_DIR = WEB_NBA_DIR / "next"

PLAYERS_FILE = NBA_DIR / "players.json"
CURRENT_SLATE_FILE = NBA_DIR / "slate.json"
NEXT_SLATE_FILE = NBA_NEXT_DIR / "slate.json"

OUTPUT_FILE = NBA_DIR / "player_matchups.json"
NEXT_OUTPUT_FILE = NBA_NEXT_DIR / "player_matchups.json"

WEB_OUTPUT_FILE = WEB_NBA_DIR / "player_matchups.json"
WEB_NEXT_OUTPUT_FILE = WEB_NBA_NEXT_DIR / "player_matchups.json"
MATCHUP_CACHE_FILE = NBA_DIR / "player_matchup_cache.json"
WEB_MATCHUP_CACHE_FILE = WEB_NBA_DIR / "player_matchup_cache.json"


# ============================================================
# SEASONS
# ============================================================

CURRENT_SEASON = "2026-27"
LAST_SEASON = "2025-26"

LAST_3_SEASONS = [
    "2023-24",
    "2024-25",
    "2025-26",
]

ALL_SEASONS = [
    "2023-24",
    "2024-25",
    "2025-26",
    "2026-27",
]

SEASON_TYPE = "Regular Season"

REQUEST_TIMEOUT = int(os.getenv('NBA_STATS_TIMEOUT', '30'))
REQUEST_DELAY_SECONDS = 1.0
MAX_RETRIES = int(os.getenv('NBA_STATS_MAX_RETRIES', '3'))


# ============================================================
# TEAM ABBREVIATION NORMALIZATION
# ============================================================

TEAM_ABBREVIATION_MAP = {
    "ATL": "ATL",
    "BKN": "BKN",
    "BOS": "BOS",
    "CHA": "CHA",
    "CHI": "CHI",
    "CLE": "CLE",
    "DAL": "DAL",
    "DEN": "DEN",
    "DET": "DET",
    "GSW": "GSW",
    "GS": "GSW",  # ESPN game logs abbreviate Golden State as GS
    "HOU": "HOU",
    "IND": "IND",
    "LAC": "LAC",
    "LAL": "LAL",
    "MEM": "MEM",
    "MIA": "MIA",
    "MIL": "MIL",
    "MIN": "MIN",
    "NOP": "NOP",
    "NO": "NOP",
    "NYK": "NYK",
    "NY": "NYK",
    "OKC": "OKC",
    "ORL": "ORL",
    "PHI": "PHI",
    "PHX": "PHX",
    "POR": "POR",
    "SAC": "SAC",
    "SAS": "SAS",
    "SA": "SAS",
    "TOR": "TOR",
    "UTA": "UTA",
    "WAS": "WAS",
    "WSH": "WAS",
}


# ============================================================
# HELPERS
# ============================================================

def load_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"Required file not found: {path}")

    with path.open("r", encoding="utf-8") as f:
        data = json.load(f)

    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {path}")

    return data


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)

    with path.open("w", encoding="utf-8") as f:
        json.dump(
            payload,
            f,
            indent=2,
            ensure_ascii=False,
            allow_nan=False,
        )


def clean_text(value: Any) -> str:
    if value is None:
        return ""

    try:
        if pd.isna(value):
            return ""
    except Exception:
        pass

    return str(value).strip()


def safe_float(value: Any) -> float:
    try:
        if value is None or pd.isna(value):
            return 0.0

        number = float(value)

        if not math.isfinite(number):
            return 0.0

        return number

    except (TypeError, ValueError):
        return 0.0


def safe_int(value: Any) -> int:
    try:
        if value is None or pd.isna(value):
            return 0

        return int(float(value))

    except (TypeError, ValueError):
        return 0


def round_stat(value: float, digits: int = 1) -> float:
    return round(float(value), digits)


def pct(made: float, attempted: float) -> float:
    if attempted <= 0:
        return 0.0

    return round(made / attempted, 3)


def normalize_team_abbreviation(value: Any) -> str:
    abbr = clean_text(value).upper()

    return TEAM_ABBREVIATION_MAP.get(abbr, abbr)


def extract_opponent(matchup: Any) -> str:
    """
    NBA MATCHUP examples:

        LAL vs. BOS
        LAL @ BOS

    The opponent is always the final team abbreviation.
    """

    text = clean_text(matchup).upper()

    if not text:
        return ""

    if " VS. " in text:
        opponent = text.split(" VS. ", 1)[1]
        return normalize_team_abbreviation(opponent)

    if " VS " in text:
        opponent = text.split(" VS ", 1)[1]
        return normalize_team_abbreviation(opponent)

    if " @ " in text:
        opponent = text.split(" @ ", 1)[1]
        return normalize_team_abbreviation(opponent)

    parts = text.split()

    if parts:
        return normalize_team_abbreviation(parts[-1])

    return ""


def extract_game_date(value: Any) -> str:
    text = clean_text(value)

    if not text:
        return ""

    parsed = pd.to_datetime(text, errors="coerce")

    if pd.isna(parsed):
        return text

    return parsed.strftime("%Y-%m-%d")


# ============================================================
# PLAYERS
# ============================================================

def build_player_reference(
    payload: dict[str, Any],
) -> tuple[
    dict[int, dict[str, Any]],
    dict[str, list[dict[str, Any]]],
]:
    players = payload.get("players", [])

    if not isinstance(players, list) or not players:
        raise ValueError(
            f"No players found in {PLAYERS_FILE}"
        )

    by_id: dict[int, dict[str, Any]] = {}
    by_team: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for player in players:
        if not isinstance(player, dict):
            continue

        player_id = safe_int(player.get("player_id"))

        if player_id <= 0:
            continue

        team = normalize_team_abbreviation(
            player.get("team")
        )

        record = {
            "player_id": player_id,
            "player_name": clean_text(
                player.get("player_name")
            ),
            "team": team,
            "team_id": safe_int(
                player.get("team_id")
            ),
            "position": (
                clean_text(player.get("position"))
                or "N/A"
            ),
            "position_group": (
                clean_text(
                    player.get("position_group")
                )
                or "N/A"
            ),
            "number": clean_text(
                player.get("number")
            ),
        }

        by_id[player_id] = record

        if team:
            by_team[team].append(record)

    for team in by_team:
        by_team[team].sort(
            key=lambda item: (
                item["position"],
                item["player_name"],
            )
        )

    return by_id, dict(by_team)


# ============================================================
# NBA API
# ============================================================

def fetch_season_game_logs(
    season: str,
) -> pd.DataFrame:
    """
    Fetch every NBA player game log for one regular season.

    This is intentionally one bulk request per season rather
    than hundreds of player-specific requests.
    """

    last_error: Exception | None = None

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            print(
                f"  Fetching {season} player game logs "
                f"(attempt {attempt}/{MAX_RETRIES})..."
            )

            response = playergamelogs.PlayerGameLogs(
                season_nullable=season,
                season_type_nullable=SEASON_TYPE,
                league_id_nullable="00",
                timeout=REQUEST_TIMEOUT,
            )

            frames = response.get_data_frames()

            if not frames:
                print(
                    f"    {season}: no data frame returned"
                )
                return pd.DataFrame()

            frame = frames[0].copy()

            print(
                f"    {season}: "
                f"{len(frame):,} player-game rows"
            )

            return frame

        except Exception as exc:
            last_error = exc

            print(
                f"    ERROR: {type(exc).__name__}: {exc}"
            )

            if attempt < MAX_RETRIES:
                wait_seconds = attempt * 3

                print(
                    f"    Retrying in "
                    f"{wait_seconds} seconds..."
                )

                time.sleep(wait_seconds)

    if season == CURRENT_SEASON:
        print()
        print(
            f"  WARNING: Current season {season} "
            f"could not be loaded."
        )
        print(
            "  This is allowed before current-season "
            "regular-season games exist."
        )
        print()

        return pd.DataFrame()

    raise RuntimeError(
        f"Unable to fetch NBA player game logs "
        f"for {season}"
    ) from last_error


# ESPN provides a separate game-log service that does not use stats.nba.com.
# Resolve ESPN IDs by team roster/name; NBA and ESPN player IDs differ.
def fetch_espn_game_logs(players_by_team):
    import requests
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from difflib import SequenceMatcher

    session = requests.Session()
    session.headers.update({"User-Agent": "Mozilla/5.0 (compatible; AlphaWagerz/1.0)"})
    espn_ids = {}
    # ESPN uses its own team identifiers. Abbreviations are not reliable
    # roster URL identifiers (notably MIL, MIA and UTA).
    espn_team_ids = {
        "ATL": 1, "BOS": 2, "BKN": 17, "CHA": 30, "CHI": 4,
        "CLE": 5, "DAL": 6, "DEN": 7, "DET": 8, "GSW": 9,
        "HOU": 10, "IND": 11, "LAC": 12, "LAL": 13, "MEM": 29,
        "MIA": 14, "MIL": 15, "MIN": 16, "NOP": 3, "NYK": 18,
        "OKC": 25, "ORL": 19, "PHI": 20, "PHX": 21, "POR": 22,
        "SAC": 23, "SAS": 24, "TOR": 28, "UTA": 26, "WAS": 27,
    }
    def name_key(name):
        import unicodedata
        value = unicodedata.normalize("NFKD", str(name).casefold())
        return "".join(c for c in value if c.isalnum() and not unicodedata.combining(c))

    for team, players in players_by_team.items():
        matched = 0
        team_id = espn_team_ids.get(team)
        if team_id is None:
            print(f"  ESPN unknown team identifier: {team}", flush=True)
            continue
        try:
            response = session.get(
                f"https://site.api.espn.com/apis/site/v2/sports/basketball/nba/teams/{team_id}/roster",
                timeout=18,
            )
            response.raise_for_status()
            payload = response.json()
            athletes = payload.get("athletes", [])
            roster = []
            for group in athletes:
                if isinstance(group, dict) and isinstance(group.get("items"), list):
                    roster.extend(group["items"])
                elif isinstance(group, dict) and isinstance(group.get("athletes"), list):
                    roster.extend(group["athletes"])
                elif isinstance(group, dict):
                    roster.append(group)
            by_name = {}
            for athlete in roster:
                if not isinstance(athlete, dict):
                    continue
                athlete = athlete.get("athlete", athlete)
                if not isinstance(athlete, dict) or not athlete.get("id"):
                    continue
                for field in ("displayName", "fullName", "shortName"):
                    key = name_key(athlete.get(field, ""))
                    if key:
                        by_name[key] = athlete
            for player in players:
                athlete = by_name.get(name_key(player["player_name"]))
                if athlete:
                    espn_ids[player["player_id"]] = (str(athlete["id"]), player)
                    matched += 1
            print(f"  ESPN {team}: matched {matched}/{len(players)} roster players", flush=True)
        except (requests.RequestException, ValueError) as exc:
            print(f"  ESPN roster {team} unavailable: {exc}", flush=True)
    print(f"  ESPN matched {len(espn_ids)} player IDs", flush=True)

    # ESPN sometimes returns a nickname, full team name, or numeric team ID
    # instead of a canonical three-letter abbreviation. Normalize all forms.
    espn_id_to_team = {str(v): k for k, v in espn_team_ids.items()}
    espn_aliases = {
        "UTAH": "UTA", "JAZZ": "UTA", "UTAH JAZZ": "UTA",
        "LOS ANGELES LAKERS": "LAL", "LA LAKERS": "LAL", "LAKERS": "LAL",
        "LOS ANGELES CLIPPERS": "LAC", "LA CLIPPERS": "LAC",
        "NEW ORLEANS PELICANS": "NOP", "PELICANS": "NOP",
        "SAN ANTONIO SPURS": "SAS", "SPURS": "SAS",
        "HOUSTON ROCKETS": "HOU", "ROCKETS": "HOU",
        "NEW YORK KNICKS": "NYK", "KNICKS": "NYK",
    }
    def espn_opponent(value):
        if isinstance(value, dict):
            team = value.get("team", value)
            if isinstance(team, dict):
                for field in ("id", "abbreviation", "shortDisplayName", "displayName", "name", "nickname"):
                    resolved = espn_opponent(team.get(field))
                    if resolved:
                        return resolved
            return ""
        raw = str(value or "").strip().upper()
        canonical = espn_id_to_team.get(raw) or espn_aliases.get(raw) or normalize_team_abbreviation(raw)
        return canonical if canonical in espn_team_ids else ""

    def get_logs(item):
        player_id, (espn_id, player) = item
        result = []
        for season in ALL_SEASONS:
            try:
                year = int(season.split("-")[0]) + 1
                response = requests.get(
                    f"https://site.web.api.espn.com/apis/common/v3/sports/basketball/nba/athletes/{espn_id}/gamelog",
                    params={"season": year, "seasontype": 2},
                    headers={"User-Agent": "Mozilla/5.0"},
                    timeout=18,
                )
                response.raise_for_status()
                data = response.json()
                # ESPN provides per-event stat arrays and labels in the
                # response; never assume an unlabeled column order.
                events = data.get("events", {})
                for category in data.get("seasonTypes", []):
                    for grouping in category.get("categories", []):
                        # ESPN sometimes places stat labels on the category,
                        # not at the response root. Empty root labels caused
                        # every event in the fallback to be silently skipped.
                        labels = grouping.get("labels") or category.get("labels") or data.get("labels") or []
                        for event in grouping.get("events", []):
                            event_id = str(event.get("eventId") or event.get("id") or "")
                            detail = events.get(event_id, {})
                            if not isinstance(detail, dict):
                                detail = {}
                            # ESPN's opponent may be a team object, a
                            # nested team, or an ID. Never accept an unknown
                            # opponent code as a legitimate matchup.
                            opponent = (
                                espn_opponent(detail.get("opponent"))
                                or espn_opponent(event.get("opponent"))
                                or espn_opponent(detail.get("opponentId"))
                                or espn_opponent(event.get("opponentId"))
                            )
                            stats = event.get("stats", [])
                            if isinstance(stats, dict):
                                values = stats
                            elif isinstance(stats, list) and labels and len(stats) == len(labels):
                                values = dict(zip(labels, stats))
                            else:
                                continue
                            if opponent not in TEAM_ABBREVIATION_MAP.values():
                                continue
                            # Skip DNP/empty events, not just missing labels.
                            if not any(str(values.get(k, "")).strip() for k in ("MIN", "PTS")):
                                continue
                            def num(*names):
                                for name in names:
                                    if name in values:
                                        return safe_float(values[name])
                                return 0.0
                            def shooting(*names):
                                for name in names:
                                    raw = str(values.get(name, ""))
                                    if "-" in raw:
                                        parts = raw.split("-", 1)
                                        try:
                                            return float(parts[0]), float(parts[1])
                                        except ValueError:
                                            pass
                                return 0.0, 0.0
                            fgm, fga = shooting("FG", "FGM-FGA")
                            fg3m, fg3a = shooting("3PT", "3PM-3PA")
                            ftm, fta = shooting("FT", "FTM-FTA")
                            result.append({
                                "season": season, "player_id": player_id,
                                "player_name": player["player_name"], "team": player["team"],
                                "opponent": opponent, "game_id": event_id,
                                "game_date": extract_game_date(detail.get("gameDate") or detail.get("date")),
                                "min": num("MIN"), "pts": num("PTS"), "reb": num("REB"),
                                "ast": num("AST"), "stl": num("STL"), "blk": num("BLK"),
                                "tov": num("TO", "TOV"), "fg3m": num("3PM") or fg3m,
                                "fgm": num("FGM") or fgm, "fga": num("FGA") or fga,
                                "fg3a": num("3PA") or fg3a, "ftm": num("FTM") or ftm,
                                "fta": num("FTA") or fta, "fantasy_points": 0.0,
                            })
            except (requests.RequestException, ValueError, TypeError):
                continue
        return result

    all_rows = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(get_logs, item) for item in espn_ids.items()]
        for future in as_completed(futures):
            all_rows.extend(future.result())
    for team in players_by_team:
        counts = {}
        for row in all_rows:
            if row["team"] == team and row["min"] > 0:
                counts[row["opponent"]] = counts.get(row["opponent"], 0) + 1
        print(f"  ESPN {team} verified opponents: {dict(sorted(counts.items()))}", flush=True)
    # A response containing rows is not sufficient if the data cannot
    # produce meaningful historical matchup statistics.
    usable = sum(row["min"] > 0 for row in all_rows)
    print(f"  ESPN alternate game logs: {len(all_rows)} rows; {usable} with minutes", flush=True)
    if not usable:
        return []
    return all_rows


# ============================================================
# NORMALIZE GAME LOGS
# ============================================================

def normalize_game_logs(
    frame: pd.DataFrame,
    season: str,
) -> list[dict[str, Any]]:
    if frame.empty:
        return []

    records: list[dict[str, Any]] = []

    for _, row in frame.iterrows():
        player_id = safe_int(row.get("PLAYER_ID"))

        if player_id <= 0:
            continue

        matchup = clean_text(row.get("MATCHUP"))
        opponent = extract_opponent(matchup)

        if not opponent:
            continue

        records.append(
            {
                "season": season,
                "player_id": player_id,
                "player_name": clean_text(
                    row.get("PLAYER_NAME")
                ),
                "team": normalize_team_abbreviation(
                    row.get("TEAM_ABBREVIATION")
                ),
                "opponent": opponent,
                "game_id": clean_text(
                    row.get("GAME_ID")
                ),
                "game_date": extract_game_date(
                    row.get("GAME_DATE")
                ),
                "matchup": matchup,
                "min": safe_float(row.get("MIN")),
                "pts": safe_float(row.get("PTS")),
                "reb": safe_float(row.get("REB")),
                "ast": safe_float(row.get("AST")),
                "stl": safe_float(row.get("STL")),
                "blk": safe_float(row.get("BLK")),
                "tov": safe_float(row.get("TOV")),
                "fgm": safe_float(row.get("FGM")),
                "fga": safe_float(row.get("FGA")),
                "fg3m": safe_float(row.get("FG3M")),
                "fg3a": safe_float(row.get("FG3A")),
                "ftm": safe_float(row.get("FTM")),
                "fta": safe_float(row.get("FTA")),
                "fantasy_points": safe_float(
                    row.get("NBA_FANTASY_PTS")
                ),
            }
        )

    return records


# ============================================================
# AGGREGATION
# ============================================================

def empty_stats() -> dict[str, Any]:
    return {
        "games": 0,
        "min_per_game": 0.0,
        "pts_per_game": 0.0,
        "fg3m_per_game": 0.0,
        "reb_per_game": 0.0,
        "ast_per_game": 0.0,
        "stl_per_game": 0.0,
        "blk_per_game": 0.0,
        "tov_per_game": 0.0,
        "fg_pct": 0.0,
        "fg3_pct": 0.0,
        "ft_pct": 0.0,
        "fantasy_per_game": 0.0,
    }


def aggregate_rows(
    rows: list[dict[str, Any]],
) -> dict[str, Any]:
    if not rows:
        return empty_stats()

    games = len(rows)

    total_min = sum(row["min"] for row in rows)
    total_pts = sum(row["pts"] for row in rows)
    total_reb = sum(row["reb"] for row in rows)
    total_ast = sum(row["ast"] for row in rows)
    total_stl = sum(row["stl"] for row in rows)
    total_blk = sum(row["blk"] for row in rows)
    total_tov = sum(row["tov"] for row in rows)

    total_fgm = sum(row["fgm"] for row in rows)
    total_fga = sum(row["fga"] for row in rows)

    total_fg3m = sum(row["fg3m"] for row in rows)
    total_fg3a = sum(row["fg3a"] for row in rows)

    total_ftm = sum(row["ftm"] for row in rows)
    total_fta = sum(row["fta"] for row in rows)

    total_fantasy = sum(
        row["fantasy_points"]
        for row in rows
    )

    return {
        "games": games,
        "min_per_game": round_stat(
            total_min / games
        ),
        "pts_per_game": round_stat(
            total_pts / games
        ),
        "reb_per_game": round_stat(
            total_reb / games
        ),
        "ast_per_game": round_stat(
            total_ast / games
        ),
        "stl_per_game": round_stat(
            total_stl / games
        ),
        "blk_per_game": round_stat(
            total_blk / games
        ),
        "tov_per_game": round_stat(
            total_tov / games
        ),
        "fg3m_per_game": round_stat(
            total_fg3m / games
        ),
        "fg_pct": pct(
            total_fgm,
            total_fga,
        ),
        "fg3_pct": pct(
            total_fg3m,
            total_fg3a,
        ),
        "ft_pct": pct(
            total_ftm,
            total_fta,
        ),
        "fantasy_per_game": round_stat(
            total_fantasy / games
        ),
    }


def build_matchup_database(
    all_logs: list[dict[str, Any]],
    players_by_id: dict[int, dict[str, Any]],
) -> dict[int, dict[str, Any]]:
    """
    Organize all historical game logs by:

        player_id
            -> opponent
                -> season
                    -> rows
    """

    grouped: dict[
        int,
        dict[
            str,
            dict[
                str,
                list[dict[str, Any]]
            ]
        ]
    ] = defaultdict(
        lambda: defaultdict(
            lambda: defaultdict(list)
        )
    )

    for row in all_logs:
        player_id = row["player_id"]

        # Only retain players on the CURRENT roster reference.
        # This prevents hundreds of former NBA players from
        # bloating the frontend matchup file.
        if player_id not in players_by_id:
            continue

        opponent = row["opponent"]
        season = row["season"]

        grouped[player_id][opponent][season].append(
            row
        )

    database: dict[int, dict[str, Any]] = {}

    for player_id, opponents in grouped.items():
        player = players_by_id[player_id]

        opponent_payload: dict[str, Any] = {}

        for opponent, seasons in opponents.items():
            season_payload: dict[str, Any] = {}

            for season in ALL_SEASONS:
                season_rows = seasons.get(
                    season,
                    [],
                )

                season_payload[season] = {
                    **aggregate_rows(season_rows),
                    "game_dates": [
                        row["game_date"]
                        for row in season_rows
                        if row["game_date"]
                    ],
                }

            current_rows = seasons.get(
                CURRENT_SEASON,
                [],
            )

            last_season_rows = seasons.get(
                LAST_SEASON,
                [],
            )

            last_3_rows: list[dict[str, Any]] = []

            for season in LAST_3_SEASONS:
                last_3_rows.extend(
                    seasons.get(season, [])
                )

            opponent_payload[opponent] = {
                "current_season": {
                    "season": CURRENT_SEASON,
                    **aggregate_rows(
                        current_rows
                    ),
                },
                "last_season": {
                    "season": LAST_SEASON,
                    **aggregate_rows(
                        last_season_rows
                    ),
                },
                "last_3_seasons": {
                    "seasons": LAST_3_SEASONS,
                    **aggregate_rows(
                        last_3_rows
                    ),
                },
                "by_season": season_payload,
            }

        database[player_id] = {
            **player,
            "opponents": opponent_payload,
        }

    return database


# ============================================================
# SLATE HELPERS
# ============================================================

def get_games_from_slate(
    payload: dict[str, Any],
) -> list[dict[str, Any]]:
    """
    Supports the NBA slate payload produced by our existing
    providers/nba/nba_data.py while being tolerant of a couple of
    common wrapper names.
    """

    candidates = [
        payload.get("games"),
        payload.get("slate"),
        payload.get("matchups"),
    ]

    for candidate in candidates:
        if isinstance(candidate, list):
            return [
                game
                for game in candidate
                if isinstance(game, dict)
            ]

    return []


def get_team_from_game(
    game: dict[str, Any],
    side: str,
) -> str:
    keys = [
        f"{side}_team",
        f"{side}_team_abbr",
        f"{side}_abbr",
        side,
    ]

    for key in keys:
        value = game.get(key)

        if isinstance(value, dict):
            for nested_key in (
                "abbr",
                "abbreviation",
                "team",
            ):
                nested_value = value.get(nested_key)

                if nested_value:
                    return normalize_team_abbreviation(
                        nested_value
                    )

        elif value:
            return normalize_team_abbreviation(value)

    return ""


def get_game_id(
    game: dict[str, Any],
) -> str:
    for key in (
        "game_id",
        "gameId",
        "id",
    ):
        value = game.get(key)

        if value is not None:
            return clean_text(value)

    return ""


def get_game_date(
    game: dict[str, Any],
) -> str:
    for key in (
        "game_date",
        "date",
        "gameDate",
        "game_date_est",
    ):
        value = game.get(key)

        if value:
            return extract_game_date(value)

    return ""


# ============================================================
# BUILD SLATE MATCHUPS
# ============================================================

def build_team_players_vs_opponent(
    team: str,
    opponent: str,
    players_by_team: dict[
        str,
        list[dict[str, Any]]
    ],
    matchup_database: dict[
        int,
        dict[str, Any]
    ],
) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []

    for player in players_by_team.get(team, []):
        player_id = player["player_id"]

        historical = matchup_database.get(
            player_id,
            {},
        )

        opponent_data = (
            historical
            .get("opponents", {})
            .get(opponent)
        )

        if opponent_data is None:
            opponent_data = {
                "current_season": {
                    "season": CURRENT_SEASON,
                    **empty_stats(),
                },
                "last_season": {
                    "season": LAST_SEASON,
                    **empty_stats(),
                },
                "last_3_seasons": {
                    "seasons": LAST_3_SEASONS,
                    **empty_stats(),
                },
                "by_season": {
                    season: {
                        **empty_stats(),
                        "game_dates": [],
                    }
                    for season in ALL_SEASONS
                },
            }

        output.append(
            {
                "player_id": player_id,
                "player_name": player[
                    "player_name"
                ],
                "team": team,
                "opponent": opponent,
                "position": player[
                    "position"
                ],
                "position_group": player[
                    "position_group"
                ],
                "number": player["number"],
                "splits": opponent_data,
                "matchup_history_unavailable": not any(
                    isinstance(opponent_data.get(period), dict)
                    and opponent_data[period].get("games", 0) > 0
                    and opponent_data[period].get("min_per_game", 0) > 0
                    for period in ("current_season", "last_season", "last_3_seasons")
                ),
            }
        )

    return output


def build_slate_payload(
    slate_payload: dict[str, Any],
    slate_type: str,
    players_by_team: dict[
        str,
        list[dict[str, Any]]
    ],
    matchup_database: dict[
        int,
        dict[str, Any]
    ],
) -> dict[str, Any]:
    games = get_games_from_slate(slate_payload)

    matchup_games: list[dict[str, Any]] = []

    for game in games:
        away_team = get_team_from_game(
            game,
            "away",
        )
        home_team = get_team_from_game(
            game,
            "home",
        )

        if not away_team or not home_team:
            print(
                "  WARNING: skipping slate game "
                "because team abbreviations "
                "could not be identified:"
            )
            print(f"    {game}")
            continue

        away_players = (
            build_team_players_vs_opponent(
                team=away_team,
                opponent=home_team,
                players_by_team=players_by_team,
                matchup_database=matchup_database,
            )
        )

        home_players = (
            build_team_players_vs_opponent(
                team=home_team,
                opponent=away_team,
                players_by_team=players_by_team,
                matchup_database=matchup_database,
            )
        )

        matchup_games.append(
            {
                "game_id": get_game_id(game),
                "game_date": get_game_date(game),
                "away_team": away_team,
                "home_team": home_team,
                "away_players": away_players,
                "home_players": home_players,
            }
        )

    slate_date = clean_text(
        slate_payload.get("slate_date")
    )

    if not slate_date and matchup_games:
        slate_date = matchup_games[0][
            "game_date"
        ]

    return {
        "generated_at": datetime.now(
            timezone.utc
        ).isoformat(),
        "league": "NBA",
        "slate_type": slate_type,
        "slate_date": slate_date,
        "current_season": CURRENT_SEASON,
        "last_season": LAST_SEASON,
        "last_3_seasons": LAST_3_SEASONS,
        "filters": [
            {
                "key": "current_season",
                "label": "Current Season",
                "seasons": [
                    CURRENT_SEASON
                ],
            },
            {
                "key": "last_season",
                "label": "Last Season",
                "seasons": [
                    LAST_SEASON
                ],
            },
            {
                "key": "last_3_seasons",
                "label": "Last 3 Seasons",
                "seasons": (
                    LAST_3_SEASONS
                ),
            },
        ],
        "game_count": len(matchup_games),
        "games": matchup_games,
    }


# ============================================================
# MAIN
# ============================================================
def use_existing_matchup_fallback(
    reason: Exception,
) -> None:
    print()
    print(
        "NBA Stats player game logs are unavailable."
    )
    print(
        f"Reason: {type(reason).__name__}: {reason}"
    )
    print(
        "Preserving existing NBA player matchup data."
    )

    required_files = [
        OUTPUT_FILE,
        NEXT_OUTPUT_FILE,
    ]

    for path in required_files:
        if not path.exists():
            raise FileNotFoundError(
                f"NBA player matchup fallback not found: {path}"
            ) from reason

        payload = load_json(path)

        games = payload.get("games")

        if not isinstance(games, list) or not games:
            raise ValueError(
                f"NBA player matchup fallback is invalid: {path}"
            ) from reason

    # Rebase preserved historical player data onto today's actual slate.
    # Without this, a timeout republishes an old slate (e.g. Oct 23)
    # and the frontend cannot match today's game IDs.
    old_current = load_json(OUTPUT_FILE)
    old_next = load_json(NEXT_OUTPUT_FILE)
    historical_games = old_current["games"] + old_next["games"]
    # A persistent opponent-level cache survives slate rotation. Slate files
    # alone cannot contain every opponent a player may face tomorrow.
    cached_splits = {}
    for cache_path in (MATCHUP_CACHE_FILE, WEB_MATCHUP_CACHE_FILE):
        if cache_path.exists():
            try:
                cache = load_json(cache_path)
                for player_id, opponents in cache.get("players", {}).items():
                    for opponent, splits in opponents.items():
                        if isinstance(splits, dict):
                            cached_splits[(safe_int(player_id), normalize_team_abbreviation(opponent))] = splits
                break
            except (OSError, ValueError, TypeError) as exc:
                print(f"Invalid NBA matchup cache {cache_path}: {exc}", flush=True)
    # Index historical matchup rows by player AND opponent. A row for
    # CLE vs BKN must never be relabeled as CLE vs OKC.
    saved_splits = {}
    for game in historical_games:
        for side in ("away", "home"):
            opponent = normalize_team_abbreviation(
                game.get("home_team" if side == "away" else "away_team")
            )
            for player in game.get(f"{side}_players", []):
                player_id = safe_int(player.get("player_id"))
                if player_id and opponent:
                    saved_splits[(player_id, opponent)] = player

    # Prefer the complete historical cache; retain legacy slate splits only
    # for pairs not yet present in the cache.
    def has_real_history(splits):
        if not isinstance(splits, dict):
            return False
        return any(
            isinstance(splits.get(period), dict)
            and (splits[period].get("games") or 0) > 0
            and (splits[period].get("min_per_game") or 0) > 0
            for period in ("current_season", "last_season", "last_3_seasons")
        )

    for key, splits in cached_splits.items():
        previous = saved_splits.get(key, {}).get("splits", {})
        if has_real_history(splits) or not has_real_history(previous):
            saved_splits[key] = {"splits": splits}

    cached_valid = sum(has_real_history(p.get("splits", {})) for p in saved_splits.values())
    print(f"NBA matchup fallback: {len(cached_splits)} cached opponent pairs, "
          f"{cached_valid} pairs with verified playing time", flush=True)
    if not cached_valid:
        raise RuntimeError(
            "NBA matchup history cache and prior slates have no usable statistics; "
            "refusing to overwrite website data with zero-only fallback"
        )

    # The roster, not old slate coverage, determines which teams appear.
    roster_payload = load_json(PLAYERS_FILE)
    _, players_by_team = build_player_reference(roster_payload)

    def empty_split(season=None, seasons=None):
        split = {
            "games": 0, "min_per_game": 0, "pts_per_game": 0,
            "fg3m_per_game": 0, "reb_per_game": 0, "ast_per_game": 0,
            "stl_per_game": 0, "blk_per_game": 0, "tov_per_game": 0,
            "fg_pct": 0, "fg3_pct": 0, "ft_pct": 0,
            "fantasy_per_game": 0,
        }
        if season:
            split["season"] = season
        if seasons:
            split["seasons"] = seasons
        return split

    def player_rows(team, opponent):
        rows = []
        for roster_player in players_by_team.get(team, []):
            player_id = roster_player["player_id"]
            historical = saved_splits.get((player_id, opponent))
            if historical and has_real_history(historical.get("splits", {})):
                row = dict(historical)
                row.update(roster_player)
                row["opponent"] = opponent
                row.pop("matchup_history_unavailable", None)
            else:
                by_season = {}
                for season in ALL_SEASONS:
                    by_season[season] = {
                        **empty_split(), "game_dates": [],
                    }
                row = {
                    **roster_player,
                    "opponent": opponent,
                    "splits": {
                        "current_season": empty_split(season=CURRENT_SEASON),
                        "last_season": empty_split(season=LAST_SEASON),
                        "last_3_seasons": empty_split(seasons=LAST_3_SEASONS),
                        "by_season": by_season,
                    },
                    "matchup_history_unavailable": True,
                }
            rows.append(row)
        return rows

    def rebase(slate_path, slate_type):
        slate = load_json(slate_path)
        result = dict(old_current if slate_type == "current" else old_next)
        result["generated_at"] = datetime.now(timezone.utc).isoformat()
        result["slate_type"] = slate_type
        result["slate_date"] = slate.get("slate_date")
        result["games"] = []
        for game in get_games_from_slate(slate):
            away = get_team_from_game(game, "away")
            home = get_team_from_game(game, "home")
            result["games"].append({
                "game_id": get_game_id(game),
                "game_date": get_game_date(game),
                "away_team": away,
                "home_team": home,
                "away_players": player_rows(away, home),
                "home_players": player_rows(home, away),
            })
        result["game_count"] = len(result["games"])
        result.setdefault("metadata", {})["fallback_note"] = (
            "Current roster players shown for every team. Only saved "
            "opponent-specific splits are reused; missing matchup "
            "history is marked unavailable (zero games), never invented."
        )
        return result

    current_payload = rebase(CURRENT_SLATE_FILE, "current")
    next_payload = rebase(NEXT_SLATE_FILE, "next")

    write_json(OUTPUT_FILE, current_payload)
    write_json(NEXT_OUTPUT_FILE, next_payload)
    write_json(WEB_OUTPUT_FILE, current_payload)
    write_json(WEB_NEXT_OUTPUT_FILE, next_payload)

    print(
        f"Fallback current: {OUTPUT_FILE}"
    )
    print(
        f"Fallback future:  {NEXT_OUTPUT_FILE}"
    )
    print(
        "NBA PLAYER MATCHUP HISTORY COMPLETE "
        "(existing fallback)"
    )

def main() -> None:
    # The daily pipeline must not download four historical seasons or
    # thousands of ESPN player logs. A separate backfill refreshes history.
    if os.getenv("NBA_MATCHUPS_FAST_DAILY", "0") == "1" and not os.getenv("NBA_MATCHUPS_TEAM", "").strip():
        use_existing_matchup_fallback(
            RuntimeError("Fast daily mode: historical refresh runs separately")
        )
        return
    print()
    print("=" * 70)
    print("BUILDING NBA PLAYER MATCHUP HISTORY")
    print("=" * 70)

    print()
    print("Seasons:")
    for season in ALL_SEASONS:
        print(f"  - {season}")

    print()
    print("=" * 70)
    print("LOADING NBA PLAYER REFERENCE")
    print("=" * 70)

    players_payload = load_json(
        PLAYERS_FILE
    )

    players_by_id, players_by_team = (
        build_player_reference(
            players_payload
        )
    )

    print(
        f"Current players: "
        f"{len(players_by_id):,}"
    )
    print(
        f"Current teams:   "
        f"{len(players_by_team):,}"
    )

    print()
    print("=" * 70)
    print("FETCHING NBA PLAYER GAME LOGS")
    print("=" * 70)

    all_logs: list[dict[str, Any]] = []

    season_counts: dict[str, int] = {}

    # Accept a comma-separated batch as well as the existing single-team
    # manual backfill. One shared fetch/database/cache pass avoids repeating
    # the near-league-wide slate gap-fill once for every requested team.
    targeted_teams = tuple(dict.fromkeys(
        team.strip().upper()
        for team in os.getenv("NBA_MATCHUPS_TEAM", "").split(",")
        if team.strip()
    ))
    if targeted_teams:
        unknown = [team for team in targeted_teams if team not in players_by_team]
        if unknown:
            raise ValueError(f"Unknown NBA matchup target team: {', '.join(unknown)}")
        print(f"Targeted matchup recovery: {', '.join(targeted_teams)}; bypassing slow NBA Stats bulk calls", flush=True)
        all_logs = fetch_espn_game_logs({
            team: players_by_team[team] for team in targeted_teams
        })
        if not all_logs:
            raise RuntimeError(f"No verified ESPN game logs for {', '.join(targeted_teams)}; refusing empty publication")
        season_counts = {
            name: sum(row["season"] == name for row in all_logs)
            for name in ALL_SEASONS
        }
        for team in targeted_teams:
            count = sum(row["team"] == team for row in all_logs)
            print(f"{team}: recovered {count} game logs", flush=True)

    if not targeted_teams:
        for index, season in enumerate(
            ALL_SEASONS,
            start=1,
        ):
            print()
            print(
                f"[{index}/{len(ALL_SEASONS)}] "
                f"{season}"
            )

            try:
                frame = fetch_season_game_logs(
                    season
                )

            except Exception as exc:
                print(f"NBA Stats unavailable: {exc}. Trying ESPN game logs.", flush=True)
                try:
                    all_logs = fetch_espn_game_logs(players_by_team)
                except Exception as espn_exc:
                    print(f"ESPN game logs unavailable: {espn_exc}", flush=True)
                    all_logs = []
                if not all_logs:
                    use_existing_matchup_fallback(exc)
                    return
                season_counts = {
                    season_name: sum(row["season"] == season_name for row in all_logs)
                    for season_name in ALL_SEASONS
                }
                break

            normalized = normalize_game_logs(
                frame,
                season,
            )
            # A successful but empty NBA Stats response is not historical
            # coverage. Request ESPN rather than silently publishing zeros.
            if not normalized and season != CURRENT_SEASON:
                print(f"  {season}: empty NBA Stats response; switching to ESPN", flush=True)
                try:
                    espn_rows = fetch_espn_game_logs(players_by_team)
                except Exception as espn_exc:
                    print(f"ESPN game logs unavailable: {espn_exc}", flush=True)
                    espn_rows = []
                if not espn_rows:
                    use_existing_matchup_fallback(
                        RuntimeError(f"No verified historical logs for {season}")
                    )
                    return
                all_logs.extend(espn_rows)
                season_counts = {
                    name: sum(row["season"] == name for row in all_logs)
                    for name in ALL_SEASONS
                }
                break

            season_counts[season] = len(
                normalized
            )

            all_logs.extend(normalized)

            print(
                f"    Normalized: "
                f"{len(normalized):,} rows"
            )

            if index < len(ALL_SEASONS):
                time.sleep(
                    REQUEST_DELAY_SECONDS
                )

    print()
    print("=" * 70)
    print("BUILDING MATCHUP DATABASE")
    print("=" * 70)

    matchup_database = (
        build_matchup_database(
            all_logs=all_logs,
            players_by_id=players_by_id,
        )
    )

    # A nonempty NBA Stats response can still omit entire teams or
    # players. Identify missing histories for the actual current/next
    # slate and request ESPN only for those players.
    try:
        needed_pairs = set()
        for slate_path in (CURRENT_SLATE_FILE, NEXT_SLATE_FILE):
            for game in get_games_from_slate(load_json(slate_path)):
                away, home = get_team_from_game(game, "away"), get_team_from_game(game, "home")
                if away and home:
                    needed_pairs.add((away, home))
                    needed_pairs.add((home, away))
        missing_by_team = {}
        for team, opponent in needed_pairs:
            missing = []
            for player in players_by_team.get(team, []):
                splits = matchup_database.get(player["player_id"], {}).get("opponents", {}).get(opponent, {})
                if not (splits.get("last_3_seasons", {}).get("games", 0) > 0):
                    missing.append(player)
            if missing:
                missing_by_team.setdefault(team, {})[opponent] = missing
        targets = {}
        for team, opponents in missing_by_team.items():
            unique = {p["player_id"]: p for group in opponents.values() for p in group}
            targets[team] = list(unique.values())
        if targets:
            print(f"NBA matchup gap-fill: {sum(map(len, targets.values()))} players across {len(targets)} teams", flush=True)
            supplemental = fetch_espn_game_logs(targets)
            if supplemental:
                seen = {(row["player_id"], row["season"], row["game_id"]) for row in all_logs}
                new_rows = []
                for row in supplemental:
                    key = (row["player_id"], row["season"], row["game_id"])
                    if key not in seen:
                        new_rows.append(row)
                        seen.add(key)
                all_logs.extend(new_rows)
                season_counts = {
                    name: sum(row["season"] == name for row in all_logs)
                    for name in ALL_SEASONS
                }
                matchup_database = build_matchup_database(all_logs, players_by_id)
                print(f"NBA matchup gap-fill: merged {len(new_rows)} unique ESPN game logs", flush=True)
            else:
                print("NBA matchup gap-fill: ESPN returned no verified logs", flush=True)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(f"NBA matchup gap-fill skipped: {exc}", flush=True)

    # Every explicitly requested team must have verified source rows even
    # if the other teams in the batch succeeded. Cached rows alone are not
    # evidence that today's targeted recovery succeeded.
    for team in targeted_teams:
        if not any(row["team"] == team and row["min"] > 0 for row in all_logs):
            raise RuntimeError(
                f"No verified ESPN game logs with playing time for {team}; "
                "refusing incomplete targeted recovery"
            )

    # NBA Stats/ESPN can return partial player coverage without raising.
    # Merge previously verified opponent splits BEFORE building either slate.
    # Never replace a populated player/opponent history with an empty result.
    previous_cache = {}
    for cache_path in (MATCHUP_CACHE_FILE, WEB_MATCHUP_CACHE_FILE):
        if not cache_path.exists():
            continue
        try:
            previous_cache = load_json(cache_path).get("players", {})
            if isinstance(previous_cache, dict):
                break
        except (OSError, ValueError, TypeError) as exc:
            print(f"NBA history cache read failed: {exc}", flush=True)
    recovered = 0
    for player_id, player in players_by_id.items():
        previous_opponents = previous_cache.get(str(player_id), {})
        if not isinstance(previous_opponents, dict):
            continue
        record = matchup_database.setdefault(
            player_id, {**player, "opponents": {}}
        )
        for opponent, prior_splits in previous_opponents.items():
            opponent = normalize_team_abbreviation(opponent)
            if not isinstance(prior_splits, dict):
                continue
            existing = record["opponents"].get(opponent)
            def valid_history(splits):
                return isinstance(splits, dict) and any(
                    isinstance(splits.get(period), dict)
                    and (splits[period].get("games") or 0) > 0
                    and (splits[period].get("min_per_game") or 0) > 0
                    for period in ("current_season", "last_season", "last_3_seasons")
                )
            if valid_history(prior_splits) and not valid_history(existing):
                record["opponents"][opponent] = prior_splits
                recovered += 1
    print(f"NBA matchup history: recovered {recovered} missing opponent splits from persistent cache", flush=True)

    players_with_history = len(
        matchup_database
    )

    opponent_pairs = sum(
        len(
            player_data.get(
                "opponents",
                {},
            )
        )
        for player_data
        in matchup_database.values()
    )

    if not matchup_database:
        use_existing_matchup_fallback(
            RuntimeError("NBA Stats returned no usable player matchup history")
        )
        return

    print(
        f"Players with historical data: "
        f"{players_with_history:,}"
    )
    print(
        f"Player/opponent combinations: "
        f"{opponent_pairs:,}"
    )

    print()
    print("=" * 70)
    print("LOADING NBA SLATES")
    print("=" * 70)

    current_slate = load_json(
        CURRENT_SLATE_FILE
    )

    next_slate = load_json(
        NEXT_SLATE_FILE
    )

    current_games = get_games_from_slate(
        current_slate
    )

    next_games = get_games_from_slate(
        next_slate
    )

    print(
        f"Current slate games: "
        f"{len(current_games)}"
    )
    print(
        f"Future slate games:  "
        f"{len(next_games)}"
    )

    print()
    print("=" * 70)
    print("BUILDING CURRENT SLATE MATCHUPS")
    print("=" * 70)

    current_payload = build_slate_payload(
        slate_payload=current_slate,
        slate_type="current",
        players_by_team=players_by_team,
        matchup_database=matchup_database,
    )

    print(
        f"Built "
        f"{current_payload['game_count']} "
        f"current slate games"
    )

    print()
    print("=" * 70)
    print("BUILDING FUTURE SLATE MATCHUPS")
    print("=" * 70)

    next_payload = build_slate_payload(
        slate_payload=next_slate,
        slate_type="next",
        players_by_team=players_by_team,
        matchup_database=matchup_database,
    )

    print(
        f"Built "
        f"{next_payload['game_count']} "
        f"future slate games"
    )

    # A successful API response is not proof of usable statistics. Reject
    # malformed ESPN responses that contain player rows but zero scoring data.
    usable_pairs = sum(
        1 for record in matchup_database.values()
        for splits in record.get("opponents", {}).values()
        if any(
            (splits.get(season, {}).get("games", 0) or 0) > 0
            and (splits.get(season, {}).get("min_per_game", 0) or 0) > 0
            for season in ("current_season", "last_season", "last_3_seasons")
        )
    )
    if usable_pairs == 0:
        print("NBA matchup source returned no usable minutes/history; refusing zero-only publish", flush=True)
        use_existing_matchup_fallback(
            RuntimeError("Historical matchup API data has no usable minutes")
        )
        return
    print(f"NBA historical matchup validation: {usable_pairs} player/opponent pairs with minutes", flush=True)

    # Validate each requested team's actual slate opponents, not just the
    # overall database. A successful fetch for unrelated opponents must not
    # silently publish a fully blank matchup table.
    for targeted_team in targeted_teams:
        target_opponents = set()
        for game in current_games + next_games:
            away = get_team_from_game(game, "away")
            home = get_team_from_game(game, "home")
            if away == targeted_team and home:
                target_opponents.add(home)
            elif home == targeted_team and away:
                target_opponents.add(away)
        for opponent in sorted(target_opponents):
            covered = sum(
                1 for player in players_by_team[targeted_team]
                if (matchup_database.get(player["player_id"], {})
                    .get("opponents", {}).get(opponent, {})
                    .get("last_3_seasons", {}).get("games", 0) or 0) > 0
            )
            print(f"NBA targeted matchup coverage: {targeted_team} vs {opponent}: "
                  f"{covered}/{len(players_by_team[targeted_team])} players", flush=True)
            if covered == 0:
                raise RuntimeError(
                    f"No verified matchup history for {targeted_team} vs {opponent}; "
                    "refusing to publish a blank targeted recovery"
                )

    # Persist all player/opponent splits, not only those on these two slates.
    cache_payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "players": {
            str(player_id): record.get("opponents", {})
            for player_id, record in matchup_database.items()
        },
    }
    write_json(MATCHUP_CACHE_FILE, cache_payload)
    write_json(WEB_MATCHUP_CACHE_FILE, cache_payload)

    # Add source metadata.
    metadata = {
        "source": "ESPN" if targeted_teams else "NBA Stats",
        "season_type": SEASON_TYPE,
        "season_row_counts": season_counts,
        "total_player_game_rows": len(
            all_logs
        ),
        "current_player_count": len(
            players_by_id
        ),
        "players_with_history": (
            players_with_history
        ),
        "player_opponent_combinations": (
            opponent_pairs
        ),
    }

    current_payload["metadata"] = metadata
    next_payload["metadata"] = metadata

    print()
    print("=" * 70)
    print("SAVING NBA PLAYER MATCHUP DATA")
    print("=" * 70)

    write_json(
        OUTPUT_FILE,
        current_payload,
    )

    write_json(
        NEXT_OUTPUT_FILE,
        next_payload,
    )

    write_json(
        WEB_OUTPUT_FILE,
        current_payload,
    )

    write_json(
        WEB_NEXT_OUTPUT_FILE,
        next_payload,
    )

    print()
    print(f"Model current: {OUTPUT_FILE}")
    print(f"Model future:  {NEXT_OUTPUT_FILE}")
    print(f"Web current:   {WEB_OUTPUT_FILE}")
    print(f"Web future:    {WEB_NEXT_OUTPUT_FILE}")

    print()
    print("=" * 70)
    print("NBA PLAYER MATCHUP HISTORY SUMMARY")
    print("=" * 70)

    print()
    print("Player-game rows by season:")

    for season in ALL_SEASONS:
        print(
            f"  {season}: "
            f"{season_counts.get(season, 0):,}"
        )

    print()
    print(
        f"Current roster players: "
        f"{len(players_by_id):,}"
    )
    print(
        f"Players with history:   "
        f"{players_with_history:,}"
    )
    print(
        f"Opponent combinations:  "
        f"{opponent_pairs:,}"
    )
    print(
        f"Current slate games:     "
        f"{current_payload['game_count']}"
    )
    print(
        f"Future slate games:      "
        f"{next_payload['game_count']}"
    )

    print()
    print("=" * 70)
    print(
        "NBA PLAYER MATCHUP HISTORY BUILD COMPLETE"
    )
    print("=" * 70)
    print()


if __name__ == "__main__":
    main()

