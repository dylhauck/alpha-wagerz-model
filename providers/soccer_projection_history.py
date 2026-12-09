"""Competition-only scoring history for international soccer forecasts."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
import json
import os
import time


def regulation_periods(scores):
    scores = dict(scores)
    full = scores.get("Full Game")
    if full is not None:
        for missing, known in (("2H", "1H"), ("1H", "2H")):
            if missing not in scores and known in scores:
                pair = [a-b for a,b in zip(full, scores[known])]
                if len(pair) == 2 and all(x >= 0 for x in pair):
                    scores[missing] = pair
    return scores


def merge_competition_results(history, source_games, crosswalk):
    from datetime import datetime
    result = {g["game_id"]: {**g, "scores": regulation_periods(g["scores"])} for g in history}
    by_key = {}
    for g in result.values():
        by_key.setdefault((g["game_date"], g["away_team_id"], g["home_team_id"]), []).append(g)
    added = 0
    licensed_start = min((g["game_date"] for g in history), default=None)
    for g in sorted(source_games, key=lambda x: x["game_datetime_utc"]):
        if g.get("state") != "post" or "Full Game" not in g.get("scores", {}):
            continue
        a = crosswalk.get(g["away_team_id"], "espn-"+g["away_team_id"])
        h = crosswalk.get(g["home_team_id"], "espn-"+g["home_team_id"])
        if a == h:
            continue
        key = (g["game_date"], a, h)
        existing = by_key.get(key, [])
        scores = regulation_periods(g["scores"])
        if existing:
            if len(existing) != 1:
                continue
            old = existing[0]
            delta = abs((datetime.fromisoformat(old["game_datetime_utc"].replace("Z", "+00:00")) - datetime.fromisoformat(g["game_datetime_utc"].replace("Z", "+00:00"))).total_seconds())
            if delta > 3600 or old["scores"].get("Full Game") != scores["Full Game"]:
                continue
            if any(p in old["scores"] and old["scores"][p] != v for p,v in scores.items()):
                continue
            old["scores"].update(scores)
            continue
        if licensed_start and g["game_date"] >= licensed_start and not all(g[k] in crosswalk for k in ("away_team_id","home_team_id")):
            continue
        gid = "espn-competition-"+g["game_id"]
        if gid in result:
            continue
        mapped = {**g, "game_id": gid, "away_team_id": a, "home_team_id": h, "scores": scores}
        result[gid] = mapped
        by_key[key] = [mapped]
        added += 1
    return sorted(result.values(), key=lambda g: (g["game_datetime_utc"],g["game_id"])), added


def champions_history(m, history, teams, today):
    """Extend licensed history with UCL-only scoreboards; reuse cache."""
    from providers.soccer_stats import source_team_matches
    import requests
    directory = m.CACHE / "espn-enrichment"
    raw = {}
    for path in sorted(directory.glob("????-??-??.json")):
        try:
            day = date.fromisoformat(path.stem)
            events = json.loads(path.read_text())
            if day < today and isinstance(events, list):
                raw[day] = events
        except (OSError, ValueError):
            continue
    day = max(date(2025,1,1), today-timedelta(days=730))
    end = min(date(2025,11,30), today-timedelta(days=1))
    missing = []
    while day <= end:
        if day.month in (1,2,3,4,5,9,10,11) and (day.weekday() in (1,2,3) or day == date(2025,5,31)) and day not in raw:
            missing.append(day)
        day += timedelta(days=1)
    limit = max(0,min(120,int(os.getenv("SOCCER_UCL_HISTORY_DAYS", "120"))))
    attempted = 0
    errors = []
    old = m.ESPN
    m.ESPN = "https://site.web.api.espn.com/apis/site/v2/sports/soccer/uefa.champions"
    def fetch(day):
        try:
            data = m.get("scoreboard", {"dates": day.strftime("%Y%m%d"), "limit": 100})
            events = data.get("events")
            if not isinstance(events,list) or len(events)>=100:
                raise ValueError("Missing or truncated UCL scoreboard")
            if any(not isinstance(e,dict) or str(e.get("date", ""))[:10] != day.isoformat() for e in events):
                raise ValueError("Unexpected UCL scoreboard date")
            m.write(directory/(day.isoformat()+".json"),events)
            return day,events,None
        except requests.HTTPError as exc:
            return day,None,"HTTP "+str(exc.response.status_code if exc.response is not None else "unknown")
        except Exception as exc:
            return day,None,type(exc).__name__
    deadline = time.monotonic()+150
    missing = sorted(missing,reverse=True)[:limit]
    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            for offset in range(0,len(missing),4):
                if time.monotonic() >= deadline:
                    break
                batch = list(pool.map(fetch,missing[offset:offset+4]))
                attempted += len(batch)
                for day,events,error in batch:
                    if error: errors.append(error)
                    else: raw[day]=events
                if len(batch)==4 and all(e in ("HTTP 401","HTTP 403","HTTP 429") for _,_,e in batch):
                    break
    finally:
        m.ESPN = old
    source_teams = {}
    verified = {}
    for events in raw.values():
        for event in events:
            try: g = m.parse_game(event,source_teams)
            except (KeyError,ValueError,TypeError,AttributeError): continue
            if g and g.get("state")=="post" and g.get("scores",{}).get("Full Game") is not None and g["game_date"]<today.isoformat():
                verified[g["game_id"]]=g
    crosswalk = source_team_matches(teams,source_teams)
    merged,added = merge_competition_results(history,verified.values(),crosswalk)
    return merged,{"source":"verified UEFA Champions League scoreboards and licensed results", "verified_scoreboard_matches":len(verified), "added_matches":added,"training_matches":len(merged),"requests_attempted":attempted,"errors":errors[:10]}


def display_projections(forecast, game, saved, is_pregame, periods):
    if not is_pregame and saved.get("projections"):
        return saved["projections"],"captured_pregame"
    models = {p:v for p in periods if (v:=forecast(game,p)) is not None}
    return models, "pregame" if is_pregame else "historical_reconstruction" if models else "unavailable"
