"""Discover senior international ice hockey competitions from the provider."""
import re
from providers.international_baseball import get, rows
from providers.international_competitions import excluded_age_or_amateur, competition_name

def eligible(row):
    if not isinstance(row, dict) or not row.get("slug") or not row.get("name"):
        return False
    for key in ("slug", "name"):
        value = str(row[key]).lower()
        if excluded_age_or_amateur(re.sub(r"[_-]", " ", value)):
            return False
        compact = re.sub(r"[^a-z0-9]", "", value)
        if any(x in compact for x in ("virtual", "esport", "simulated", "ehockey", "fieldhockey", "rollerhockey", "floorball")):
            return False
        if re.search(r"(?:^|[^a-z0-9])(?:nhl|ahl|echl|pwhl|ncaa)(?:$|[^a-z0-9])", value):
            return False
    return True

def discover_leagues():
    catalog = rows(get("leagues", sport="hockey", all="true"))
    leagues = {r["slug"]: {"name": competition_name(r["name"])} for r in catalog if eligible(r)}
    if not leagues:
        raise RuntimeError("No eligible international hockey competitions in provider catalog")
    return leagues



from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
from providers.international_baseball import CT, event, final, save, norm
from providers.international_basketball import pair, attach_metadata

DEST = Path(__file__).resolve().parents[2] / "alpha-wagerz-web/public/data/international/hockey"

def normalize_event(raw, slug, meta):
    if not isinstance(raw, dict) or not isinstance(raw.get("league"), dict) or raw["league"].get("slug") != slug:
        return None
    game = event(raw, meta["name"], slug)
    if game:
        for side in ("away", "home"):
            game[side+"_team_id"] = slug+":"+norm(game[side+"_name"])
        attach_metadata(game, raw)
    return game

def completed(raw, game, now):
    result = final(raw, game, now)
    if result is None:
        return None
    game = dict(game)
    game["scores"] = {"Full Game": [result["away_runs"], result["home_runs"]]}
    parts = raw["scores"].get("periods") or {}
    if isinstance(parts, dict):
        for i in range(1, 4):
            score = pair(parts.get("p"+str(i)))
            if score is not None:
                game["scores"]["P"+str(i)] = score
        if all("P"+str(i) in game["scores"] for i in range(1,4)):
            regulation = [sum(game["scores"]["P"+str(i)][j] for i in range(1,4)) for j in (0,1)]
            if all(regulation[j] <= game["scores"]["Full Game"][j] for j in (0,1)):
                game["scores"]["Regulation"] = regulation
            else:
                game["scores"] = {"Full Game": game["scores"]["Full Game"]}
        for key in ("ot", "so"):
            score = pair(parts.get(key))
            if score is not None:
                game.setdefault("reported_extra_periods", {})[key] = score
    return game

def read(name):
    path = DEST / name
    return json.loads(path.read_text()) if path.exists() else {}

def run():
    now = datetime.now(CT)
    today = now.date()
    leagues = discover_leagues()
    history = read("history.json")
    old_schedule = read("schedule.json")
    pending = {}
    coverage = {}
    for slug, meta in leagues.items():
        state = coverage[slug] = {"history": "ok", "schedule": "ok"}
        start = max(datetime(2025,12,1).date(), today-timedelta(days=14 if any(g["league_slug"] == slug for g in history.values()) else 365))
        try:
            while start <= today:
                end = min(today, start+timedelta(days=29))
                for raw in rows(get("historical/events", sport="hockey", league=slug, **{"from":start.isoformat()+"T00:00:00Z","to":(end+timedelta(days=1)).isoformat()+"T00:00:00Z"})):
                    game = completed(raw, normalize_event(raw, slug, meta), now) if isinstance(raw, dict) else None
                    if game:
                        history[game["game_id"]] = game
                start = end+timedelta(days=1)
        except (RuntimeError, ValueError, TimeoutError, ConnectionError) as exc:
            state["history"] = "unavailable"
            print("Historical refresh failed", slug, type(exc).__name__, flush=True)
        try:
            fresh = {}
            for raw in rows(get("events", sport="hockey", league=slug, status="pending", **{"from":now.astimezone(timezone.utc).isoformat(),"to":(now+timedelta(days=30)).astimezone(timezone.utc).isoformat()})):
                game = normalize_event(raw, slug, meta)
                if game and raw.get("status") == "pending" and datetime.fromisoformat(game["game_datetime_utc"]) > now:
                    fresh[game["game_id"]] = game
            pending.update(fresh)
        except (RuntimeError, ValueError, TimeoutError, ConnectionError) as exc:
            state["schedule"] = "unavailable"
            pending.update({k:g for k,g in old_schedule.items() if g["league_slug"] == slug and datetime.fromisoformat(g["game_datetime_utc"]) > now})
            print("Schedule refresh failed", slug, type(exc).__name__, flush=True)
    if not any(s["schedule"] == "ok" for s in coverage.values()):
        raise RuntimeError("All hockey schedule refreshes failed")
    if not history and not any(s["history"] == "ok" for s in coverage.values()):
        raise RuntimeError("No hockey history available")
    # Retain today's previously discovered fixtures after puck drop.
    pending.update({k:g for k,g in old_schedule.items() if g["league_slug"] in leagues and g["game_date"] == today.isoformat() and datetime.fromisoformat(g["game_datetime_utc"]) <= now and k not in pending})
    save(DEST/"history.json", history)
    save(DEST/"schedule.json", pending)
    save(DEST/"coverage.json", {"generated_at":now.isoformat(),"leagues":leagues,"coverage":coverage})
    print("International hockey:",len(history),"completed games;",len(pending),"scheduled fixtures",flush=True)

if __name__ == "__main__":
    run()
