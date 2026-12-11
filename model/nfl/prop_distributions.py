"""Observed NFL weekly dispersion, independent of bookmaker prices."""
import math
import re
from statistics import stdev

# Canonical market -> nested model projection and nflreadpy weekly fields.
FIELDS = {
    "passing_yards": ("passing", "yards", ("passing_yards",)),
    "passing_touchdowns": ("passing", "touchdowns", ("passing_tds",)),
    "passing_attempts": ("passing", "attempts", ("attempts", "passing_attempts")),
    "passing_completions": ("passing", "completions", ("completions", "passing_completions")),
    "interceptions": ("passing", "interceptions", ("interceptions",)),
    "rushing_yards": ("rushing", "yards", ("rushing_yards",)),
    "rushing_attempts": ("rushing", "carries", ("carries", "rushing_attempts")),
    "receiving_yards": ("receiving", "yards", ("receiving_yards",)),
    "receptions": ("receiving", "receptions", ("receptions",)),
    "receiving_targets": ("receiving", "targets", ("targets",)),
    "longest_reception": ("receiving", "longest", ("receiving_longest",)),
    "longest_rush": ("rushing", "longest", ("rushing_longest",)),
}

def finite(value):
    if isinstance(value, bool) or value in (None, ""):
        return None
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (ValueError, TypeError, OverflowError):
        return None

def weekly_sample(row, season):
    week = finite(row.get("week"))
    actual_season = finite(row.get("season", season))
    if week is None or actual_season is None or not week.is_integer() or not actual_season.is_integer() or not 1 <= week <= 18:
        return None
    if str(row.get("season_type", "REG")).upper() not in ("REG", ""):
        return None
    stats = {}
    for metric, (_, _, keys) in FIELDS.items():
        for key in keys:
            value = finite(row.get(key))
            if value is not None:
                stats[metric] = value
                break
    return {"season": int(actual_season), "week": int(week), "stats": stats} if stats else None

def projected_stat(player, metric):
    path = FIELDS.get(metric)
    if not path:
        return None
    return finite(player.get("projection", {}).get(path[0], {}).get(path[1]))

def historical_distributions(samples, game_id, projection):
    match = re.match(r"^(\d{4})_(\d{1,2})_", str(game_id or ""))
    if not match or not isinstance(samples, list):
        return {}
    cutoff = tuple(map(int, match.groups()))
    # Never include the target week or subsequent weeks. Duplicate weekly
    # records are excluded rather than counted twice.
    by_week = {}
    duplicates = set()
    for row in samples:
        if not isinstance(row, dict):
            continue
        season, week = row.get("season"), row.get("week")
        if type(season) is not int or type(week) is not int:
            continue
        key = (season, week)
        if key >= cutoff or season < cutoff[0] - 1 or not 1 <= week <= 18:
            continue
        if key in by_week:
            duplicates.add(key)
        by_week[key] = row.get("stats", {})
    out = {}
    for metric in FIELDS:
        mean = projected_stat({"projection": projection}, metric)
        if mean is None or mean <= 0:
            continue
        values = []
        for key, stats in sorted(by_week.items()):
            if key in duplicates or not isinstance(stats, dict):
                continue
            n = finite(stats.get(metric))
            if n is not None:
                values.append(n)
        # Real dispersion only; insufficient or constant samples do not
        # get a guessed variance. This is an uncalibrated normal baseline.
        if len(values) < 5:
            continue
        sd = stdev(values)
        if sd > 0 and math.isfinite(sd):
            out[metric] = {"sd": round(sd, 6), "games": len(values),
                           "source": "nflreadpy weekly game stats",
                           "method": "observed sample standard deviation",
                           "calibrated": False}
    return out
