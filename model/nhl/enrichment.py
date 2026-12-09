"""Additional NHL feeds with bounded calls and conservative publishing.

Injury status is only published from explicitly labeled provider records.
Career totals are cached incrementally; incomplete sets are not published.
Matchup history uses final games from club schedules, not inferred scores.
"""
from __future__ import annotations
import json
import os
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from zoneinfo import ZoneInfo
import requests
from .build_nhl import DATA, fetch, save

ESPN="https://site.api.espn.com/apis/site/v2/sports/hockey/nhl/injuries"
HEADERS={"User-Agent":"AlphaWagerz/1.0"}

def _fetch_espn():
    response=requests.get(ESPN,headers=HEADERS,timeout=10)
    response.raise_for_status()
    return response.json()

def build_nhl_injuries():
    """Publish only explicitly reported NHL injuries from ESPN."""
    payload=_fetch_espn()
    if not isinstance(payload,dict) or not isinstance(payload.get("injuries"),list):
        raise ValueError("ESPN NHL injury response missing injuries list")
    rows=[]
    for group in payload["injuries"]:
        team=group.get("team") or {}
        if isinstance(team, str):
            team={"displayName":team}
        from providers.nhl.live_markets import team as normalize_nhl_team
        code=(normalize_nhl_team(team.get("abbreviation"))
              or normalize_nhl_team(team.get("displayName"))
              or normalize_nhl_team(team.get("name"))
              or normalize_nhl_team(group.get("teamName"))
              or normalize_nhl_team(group.get("displayName"))
              or "")
        for item in group.get("injuries") or []:
            athlete=item.get("athlete") or {}
            raw_status=item.get("status") or item.get("type") or ""
            status=(raw_status.get("description") or raw_status.get("name") or raw_status.get("displayName") or "") if isinstance(raw_status,dict) else str(raw_status)
            name=athlete.get("displayName") or athlete.get("fullName")
            player_team=athlete.get("team") or {}
            if isinstance(player_team, str):
                player_team={"displayName":player_team}
            player_code=(code or normalize_nhl_team(player_team.get("abbreviation"))
                         or normalize_nhl_team(player_team.get("displayName"))
                         or normalize_nhl_team(item.get("team")) or "")
            if not name or not status or not player_code:continue
            details=item.get("details") or {}
            if not isinstance(details,dict):details={"detail":str(details)}
            injury=details.get("type") or details.get("injury") or item.get("description") or ""
            if isinstance(injury,dict):injury=injury.get("description") or injury.get("name") or ""
            description=details.get("detail") or details.get("description") or item.get("longComment") or ""
            if isinstance(description,dict):description=description.get("description") or ""
            position=athlete.get("position") or {}
            if isinstance(position,dict):position=position.get("abbreviation") or position.get("name") or ""
            return_date=details.get("returnDate") or details.get("estimatedReturn") or ""
            rows.append({"player":name,"name":name,"player_id":str(athlete.get("id") or ""),
                         "team":player_code,"position":str(position),"status":str(status),
                         "injury":str(injury),"detail":str(description),
                         "estimated_return_date":str(return_date),
                         "source":"ESPN"})
    if not rows:raise ValueError("No verified injuries returned; existing output retained")
    for subdir in ("","next"):
        save(subdir,"injuries.json",{"status":"verified","source":"ESPN","injuries":rows})
    print(f"NHL injuries: {len(rows)} verified reports",flush=True)

def _name(value):
    return value.get("default","") if isinstance(value,dict) else str(value or "")

def build_nhl_career_stats():
    """Incremental bounded cache, with full coverage required before publication."""
    path=DATA/"career_player_cache.json"
    try:cache=json.loads(path.read_text())
    except (OSError,ValueError):cache={}
    try:current=json.loads((DATA/"players.json").read_text())
    except (OSError,ValueError):return
    skaters=current.get("players") or []
    goalies=current.get("goalies") or []
    all_players={str(p["player_id"]):p for p in skaters+goalies if p.get("player_id")}
    missing=[pid for pid in all_players if pid not in cache]
    limit=max(0,int(os.getenv("NHL_CAREER_FETCH_LIMIT","45")))
    with ThreadPoolExecutor(max_workers=8) as pool:
        jobs={pool.submit(fetch,f"player/{pid}/landing"):pid for pid in missing[:limit]}
        for job in as_completed(jobs):
            pid=jobs[job]
            try:
                payload=job.result()
                seasons=(payload.get("seasonTotals") or [])
                nhl=[s for s in seasons if s.get("leagueAbbrev")=="NHL" and s.get("gameTypeId")==2]
                if not nhl:continue
                # Prefer explicit career totals if the endpoint supplies them.
                def total(key):return sum(float(s.get(key) or 0) for s in nhl)
                games=int(total("gamesPlayed"))
                if not games:continue
                base=all_players[pid]
                if base.get("position")=="G" or pid in {str(g.get("player_id")) for g in goalies}:
                    saves=int(total("saves"));shots=int(total("shotsAgainst"));ga=int(total("goalsAgainst"))
                    cache[pid]={"player_id":pid,"name":base.get("name"),"team":base.get("team"),"position":"G","games":games,
                                "saves":saves,"shots_against":shots,"goals_against":ga,
                                "save_percentage":round(saves/shots,3) if shots else None,
                                "goals_against_per_appearance":round(ga/games,2)}
                else:
                    goals=int(total("goals"));shots=int(total("shots"))
                    cache[pid]={"player_id":pid,"name":base.get("name"),"team":base.get("team"),"position":base.get("position"),
                                "games":games,"goals":goals,"assists":int(total("assists")),
                                "points":int(total("points")),"shots":shots,
                                "goals_per_game":round(goals/games,3),"shots_per_game":round(shots/games,3)}
            except Exception as exc:print(f"NHL career {pid}: {exc}",flush=True)
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(cache,ensure_ascii=False),encoding="utf-8")
    covered=[pid for pid in all_players if pid in cache]
    if len(covered)<len(all_players):
        print(f"NHL career cache: {len(covered)}/{len(all_players)} players; awaiting complete coverage",flush=True)
        return
    save("","players_career.json",{"players":[cache[pid] for pid in all_players if cache[pid].get("position")!="G"],
                                    "goalies":[cache[pid] for pid in all_players if cache[pid].get("position")=="G"]})
    print(f"NHL career totals published for {len(covered)} players",flush=True)

def build_nhl_matchup_history(slates):
    """Fetch completed head-to-head games from NHL club schedules and reuse boxscores."""
    slates = [(subdir, list(games)) for subdir, games in slates]
    pairs = {tuple(sorted((g["away"], g["home"]))) for _, games in slates for g in games}
    if not pairs:
        for subdir, _ in slates:
            save(subdir, "matchup_history.json", {"games": []})
        return
    today = datetime.now(ZoneInfo("America/Chicago")).date()
    year = today.year if today.month >= 7 else today.year - 1
    seasons = [f"{y}{y+1}" for y in (year, year-1, year-2)]
    # Current-season schedules for both clubs supply recent form; older seasons need only one club per pair.
    clubs = {team for pair in pairs for team in pair}
    head_to_head_clubs = {pair[0] for pair in pairs}
    completed = {}
    recent_results = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        jobs = {pool.submit(fetch, f"club-schedule-season/{club}/{season}"): (club, season)
                for club in clubs for season in seasons if season == seasons[0] or club in head_to_head_clubs}
        for job in as_completed(jobs):
            try:
                for g in job.result().get("games", []):
                    pair = tuple(sorted(((g.get("awayTeam") or {}).get("abbrev", ""),
                                         (g.get("homeTeam") or {}).get("abbrev", ""))))
                    if g.get("gameState") not in ("FINAL", "OFF"):
                        continue
                    if g.get("gameType") not in (2, 3) or not g.get("id") or not g.get("gameDate"):
                        continue
                    if g["gameDate"] >= today.isoformat():
                        continue
                    a,h=g.get("awayTeam") or {},g.get("homeTeam") or {}
                    if a.get("abbrev") and h.get("abbrev") and all(isinstance(t.get("score"),int) and t["score"]>=0 for t in (a,h)):
                        recent_results[str(g["id"])]={"game_id":g["id"],"date":g["gameDate"],"away":a["abbrev"],"home":h["abbrev"],"away_score":a["score"],"home_score":h["score"]}
                    if pair in pairs:
                        completed[str(g["id"])] = (pair, g["gameDate"])
            except Exception as exc:
                print(f"NHL matchup schedule {jobs[job]} unavailable: {exc}", flush=True)
    cache_dir = DATA / "boxscore_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    # Include every completed matchup in the three-season window.
    selected = completed
    boxes = {}
    missing = []
    for gid in selected:
        try:
            box = json.loads((cache_dir / f"{gid}.json").read_text(encoding="utf-8"))
            if not box.get("playerByGameStats"):
                raise ValueError("missing player stats")
            boxes[gid] = box
        except (OSError, ValueError):
            missing.append(gid)
    with ThreadPoolExecutor(max_workers=8) as pool:
        jobs = {pool.submit(fetch, f"gamecenter/{gid}/boxscore"): gid for gid in missing}
        for job in as_completed(jobs):
            gid = jobs[job]
            try:
                box = job.result()
                if not box.get("playerByGameStats"):
                    continue
                boxes[gid] = box
                (cache_dir / f"{gid}.json").write_text(json.dumps(box, ensure_ascii=False), encoding="utf-8")
            except Exception as exc:
                print(f"NHL matchup boxscore {gid} unavailable: {exc}", flush=True)
    # Include previously cached completed head-to-head games even if a schedule call failed.
    for path in cache_dir.glob("*.json"):
        if path.stem in boxes:
            continue
        try:
            box = json.loads(path.read_text(encoding="utf-8"))
            pair = tuple(sorted(((box.get("awayTeam") or {}).get("abbrev", ""),
                                 (box.get("homeTeam") or {}).get("abbrev", ""))))
            if pair in pairs and box.get("gameState") in ("FINAL", "OFF") and box.get("gameDate", "") < today.isoformat():
                boxes[path.stem] = box
        except (OSError, ValueError, TypeError):
            continue
    indexed = defaultdict(list)
    for gid, box in boxes.items():
        away = (box.get("awayTeam") or {}).get("abbrev")
        home = (box.get("homeTeam") or {}).get("abbrev")
        if tuple(sorted((away or "", home or ""))) not in pairs:
            continue
        date = box.get("gameDate") or completed.get(gid, (None, ""))[1]
        if not date or date >= today.isoformat():
            continue
        season_year = int(date[:4]) - (int(date[5:7]) < 7)
        if season_year not in (year, year-1, year-2):
            continue
        for side, team, opponent in (("awayTeam", away, home), ("homeTeam", home, away)):
            roster = (box.get("playerByGameStats") or {}).get(side) or {}
            for group in ("forwards", "defense"):
                for player in roster.get(group) or []:
                    pid = str(player.get("playerId") or "")
                    if not pid or any(player.get(k) is None for k in ("goals", "assists", "points", "sog")):
                        continue
                    indexed[(team, opponent, pid)].append({
                        "date": date, "season_year": season_year, "player": _name(player.get("name")),
                        "position": player.get("position") or "",
                        "goals": int(player["goals"]), "assists": int(player["assists"]),
                        "points": int(player["points"]), "shots": int(player["sog"])})
    for subdir, games in slates:
        output = []
        for game in games:
            away, home = game["away"], game["home"]
            windows = {}
            for key, years in (("current", (year,)), ("last", (year-1,)), ("three", (year, year-1, year-2))):
                rows = []
                for (team, opponent, pid), appearances in indexed.items():
                    if (team, opponent) not in ((away, home), (home, away)):
                        continue
                    appearances = [p for p in appearances if p["season_year"] in years]
                    if not appearances:
                        continue
                    appearances.sort(key=lambda p: p["date"], reverse=True)
                    n = len(appearances)
                    totals = {k: sum(p[k] for p in appearances) for k in ("goals", "assists", "points", "shots")}
                    rows.append({"player_id": pid, "player": appearances[0]["player"],
                                 "team": team, "opponent": opponent, "position": appearances[0]["position"],
                                 "games": n, **totals, "goals_per_game": round(totals["goals"]/n, 2),
                                 "shots_per_game": round(totals["shots"]/n, 2)})
                rows.sort(key=lambda p: (p["points"], p["shots"]), reverse=True)
                windows[key] = rows
            recent_form={team:sorted((r for r in recent_results.values() if team in (r["away"],r["home"]) and r["date"]<game["date"]),key=lambda r:(r["date"],r["game_id"]),reverse=True)[:5] for team in (away,home)}
            output.append({"game_id": game["game_id"], "players": windows["three"], "seasons": windows, "recent_form":recent_form})
        save(subdir, "matchup_history.json", {"games": output})
        print(f"NHL {subdir or 'current'} matchup history: {sum(bool(g['players']) for g in output)}/{len(output)} games populated", flush=True)


def rebuild_nhl_goal_graphs(slates):
    """Use full-season verified player totals, not a 21-day sparse sample."""
    try:payload=json.loads((DATA/"players.json").read_text(encoding="utf-8"))
    except (OSError,ValueError):return
    players=payload.get("players") or []
    if len(players)<300:
        print(f"NHL goal graph: only {len(players)} players; keeping existing data",flush=True)
        return
    # Use the freshly published injury report. An unmatched report is not
    # grounds to remove a player; only exact team + player matches qualify.
    unavailable = set()
    injury_path = DATA / "injuries.json"
    if injury_path.exists():
        try:
            injury_payload = json.loads(injury_path.read_text(encoding="utf-8"))
            for row in injury_payload.get("injuries", []):
                status = str(row.get("status") or "").upper().replace(" ", "")
                if status in {"OUT", "IR", "IR-LT", "INJUREDRESERVE", "LONGTERMINJUREDRESERVE", "DOUBTFUL", "QUESTIONABLE", "GTD", "SUSPENDED"}:
                    team = str(row.get("team") or "").upper()
                    name = str(row.get("player") or row.get("name") or "").casefold().strip()
                    if team and name:
                        unavailable.add((team, name))
        except (OSError, ValueError, TypeError):
            print("NHL goal graph: injury report unreadable; using verified season stats without injury exclusions", flush=True)
    else:
        print("NHL goal graph: injury report unavailable; using verified season stats without injury exclusions", flush=True)
    for subdir,games in slates:
        output=[]
        for game in games:
            away,home=game["away"],game["home"]
            candidates=[]
            for p in players:
                if p.get("team") not in (away,home):continue
                if (str(p.get("team") or "").upper(), str(p.get("name") or "").casefold().strip()) in unavailable:continue
                n=int(p.get("games") or 0)
                if n<3:continue
                goals=float(p.get("goals") or 0)
                shots=float(p.get("shots") or 0)
                # Empirical Bayes shrinkage to avoid extreme small-sample rates.
                goal_rate=(goals+1.0)/(n+5.0)
                shot_rate=(shots+12.0)/(n+5.0)
                expected=max(0.0,0.75*goal_rate+0.25*shot_rate*0.09)
                probability=100*(1-__import__("math").exp(-expected))
                candidates.append({"player_id":p.get("player_id"),"name":p.get("name"),
                                   "team":p.get("team"),"games":n,
                                   "goals_per_game":round(goals/n,3),
                                   "shots_per_game":round(shots/n,3),
                                   "goal_probability":round(probability,1),
                                   "expected_goals":round(expected,3),
                                   "source":"season_goals_shots_shrunk_poisson_baseline"})
            candidates.sort(key=lambda p:p["goal_probability"],reverse=True)
            output.append({"game_id":game["game_id"],"players":candidates})
        if any(g["players"] for g in output):
            save(subdir,"anytime_goals.json",{"games":output})
            print(f"NHL {subdir or 'current'} goal graph: {sum(len(g['players']) for g in output)} players",flush=True)
