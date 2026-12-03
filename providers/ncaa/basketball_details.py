"""Men's college basketball opening-field-goal estimates and opponent history.

Opening events come from ESPN play-by-play, not sportsbook prices. Only
actual historical starters and current roster members are eligible.
"""
from collections import defaultdict, Counter
from concurrent.futures import ThreadPoolExecutor
from statistics import mean
import json
import time
import pandas as pd
import requests

def truth(v):
    return str(v).lower() in ("true","1","1.0")

def opening_events(frame):
    """Select the first field goal attempt and first made field goal in feed order.

    Free throws are excluded. Never skip an unidentified first shooter to
    substitute a later player. Reject ambiguous ordering.
    """
    from providers.ncaa.update import uid,number
    result={}
    for gid,group in frame.groupby("game_id",sort=False):
        shots=group[(group["period_number"]==1)&group["shooting_play"].map(truth)&
                    group["points_attempted"].isin([2,3])]
        if shots.empty or shots["game_play_number"].isna().any() or shots["game_play_number"].duplicated().any():continue
        shots=shots.sort_values("game_play_number")
        made=shots[shots["scoring_play"].map(truth)&shots["score_value"].isin([2,3])]
        if made.empty:continue
        s,b=shots.iloc[0],made.iloc[0]
        row={"shot_player":uid(s["athlete_id_1"]),"shot_team":uid(s["team_id"]),
             "basket_player":uid(b["athlete_id_1"]),"basket_team":uid(b["team_id"])}
        if uid(gid) and all(row.values()):result[uid(gid)]=row
    return result

def load_openings(year,cache):
    """Cache compact extracts; never retain full PBP archives in Actions cache."""
    from providers.ncaa.update import ARCHIVE,now,save
    columns=["game_id","game_play_number","period_number","shooting_play","points_attempted",
             "scoring_play","score_value","athlete_id_1","team_id"]
    def one(season):
        path=cache/f"opening-field-goals-v1-{season}.json";tmp=cache/f"opening-pbp-{season}.tmp"
        cached=None
        try:
            cached=json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(cached,dict) or not cached:cached=None
        except (OSError,ValueError):pass
        if cached and (season<year or now().timestamp()-path.stat().st_mtime<6*3600):
            return season,cached,{"status":"cached","games":len(cached)}
        try:
            url=f"{ARCHIVE}espn_mens_college_basketball_pbp/play_by_play_{season}.parquet"
            deadline=time.monotonic()+100;size=0
            with requests.get(url,stream=True,timeout=(5,20)) as response:
                response.raise_for_status()
                with tmp.open("wb") as output:
                    for chunk in response.iter_content(1024*1024):
                        size+=len(chunk)
                        if time.monotonic()>deadline or size>220*1024*1024:
                            raise TimeoutError("PBP download budget exceeded")
                        output.write(chunk)
            frame=pd.read_parquet(tmp,columns=columns,filters=[("period_number","=",1),("shooting_play","=",True),("points_attempted","in",[2,3])])
            rows=opening_events(frame)
            if not rows:raise ValueError("No identified opening field goals")
            if cached and len(rows)<len(cached)*.9:raise ValueError("Opening archive shrank unexpectedly")
            save(path,rows)
            return season,rows,{"status":"ok","games":len(rows)}
        except Exception as exc:
            return season,cached or {},{"status":"stale" if cached else "unavailable","games":len(cached or {}),"error":type(exc).__name__}
        finally:tmp.unlink(missing_ok=True)
    with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(one,(year-1,year)))
    return {gid:r for _,rows,_ in results for gid,r in rows.items()},{str(y):d for y,_,d in results}

def box_split(rows):
    keys=("min","pts","reb","ast","stl","blk","tov","fg3m")
    result={"games":len(rows)}
    for key in keys:
        values=[r["stats"][key] for r in rows if key in r["stats"]]
        result[key+"_per_game"]=round(mean(values),3) if values else None
    for label,made,attempts in (("fg_pct","fgm","fga"),("fg3_pct","fg3m","fg3a"),("ft_pct","ftm","fta")):
        pairs=[(r["stats"][made],r["stats"][attempts]) for r in rows if made in r["stats"] and attempts in r["stats"]
               and 0<=r["stats"][made]<=r["stats"][attempts]]
        den=sum(a for _,a in pairs)
        result[label]=round(sum(m for m,_ in pairs)/den,5) if den else None
    return result

def current_position(raw,logs):
    value=str(raw or "").upper()
    if value in ("PG","SG"):return "G"
    if value in ("SF","PF"):return "F"
    if value:return value
    return next((r["position"] for r in sorted(logs,key=lambda r:r["date"],reverse=True) if r.get("position")),"N/A")

def matchup_rows(game,year,logs,historical,rosters,teams,owners,available_seasons):
    out={"game_id":game["game_id"],"game_date":game["game_date"],"away_team":game["away_team"],"home_team":game["home_team"]}
    for side,other in (("away","home"),("home","away")):
        tid,opp=game[side+"_team_id"],game[other+"_team_id"]
        rows=[]
        for pid,r in rosters.get(tid,{}).items():
            if owners[pid]!={tid}:continue
            matches=[]
            all_logs=list(logs.get(pid,{}).values())
            for gid,appearance in logs.get(pid,{}).items():
                g=historical.get(gid)
                if not g or g["date"]>=game["game_date"]:continue
                if appearance["team_id"]!=opp and {appearance["team_id"],opp}=={g["away"],g["home"]}:
                    matches.append(appearance)
            # Season averages include all recorded opponents and follow the player
            # across transfers; exclude games on or after the scheduled game date.
            season_average=box_split([x for x in all_logs if x["season"]==year and x["date"]<game["game_date"]])
            season_average["coverage_complete"]=year in available_seasons
            if not season_average["coverage_complete"] and not season_average["games"]:
                season_average["games"]=None
            current=box_split([x for x in matches if x["season"]==year])
            prior=box_split([x for x in matches if x["season"]==year-1])
            combined=box_split(matches)
            for split,years in ((current,[year]),(prior,[year-1]),(combined,[year-1,year])):
                split["coverage_complete"]=all(y in available_seasons for y in years)
                if not split["coverage_complete"] and not split["games"]:split["games"]=None
            rows.append({"player_id":int(pid),"player_name":r["name"],"team":teams[tid]["abbr"],
                         "opponent":teams[opp]["abbr"],"position":current_position(r.get("position"),all_logs),
                         "splits":{"current_season":current,"last_season":prior,"last_2_seasons":combined,"season_averages":season_average}})
        out[side+"_players"]=sorted(rows,key=lambda r:(-(r["splits"]["last_2_seasons"]["games"] or 0),r["player_name"]))
    return out

def build_basketball(slates,year,logs,historical,rosters,teams,injuries,openings,available_seasons):
    from providers.touchdown_markets import name_key
    owners=defaultdict(set);starts=defaultdict(lambda:defaultdict(set));team_games=defaultdict(list)
    for tid,roster in rosters.items():
        for pid in roster:owners[pid].add(tid)
    for pid,entries in logs.items():
        for gid,r in entries.items():
            if r.get("starter"):starts[gid][r["team_id"]].add(pid)
    for gid,g in historical.items():
        for tid in (g["away"],g["home"]):team_games[tid].append(gid)
    for ids in team_games.values():ids.sort(key=lambda gid:(historical[gid]["date"],gid),reverse=True)
    blocked={(str(r.get("team_id")),name_key(r.get("player_name"))) for r in injuries
             if name_key(r.get("status")) not in ("available","healthy","active","probable")}
    valid={}
    for gid,r in openings.items():
        g=historical.get(gid)
        if not g or any(r[key] not in (g["away"],g["home"]) for key in ("shot_team","basket_team")):continue
        if any(logs.get(r[key+"_player"],{}).get(gid,{}).get("team_id")!=r[key+"_team"] for key in ("shot","basket")):continue
        valid[gid]=r
    # Estimate the observed share of opening field goals made by starters,
    # retaining residual probability for bench players.
    starter_sample=[(gid,r) for gid,r in valid.items() if all(len(starts[gid].get(tid,set()))==5 for tid in (historical[gid]["away"],historical[gid]["home"]))]
    histories=[];forecasts=[]
    for slate in slates:
        for g in slate:
            histories.append(matchup_rows(g,year,logs,historical,rosters,teams,owners,available_seasons))
            row={"game_id":g["game_id"],"game_date":g["game_date"],"away_team":g["away_team"],"home_team":g["home_team"],
                 "status":"unavailable","lineup_status":"projected","history_games":0,"players":[],"projected_starters":[],"lineup_sources":{}}
            weights=[];samples=[];lineup_ok=True
            for side in ("away","home"):
                tid=g[side+"_team_id"];roster=rosters.get(tid,{})
                recent=[gid for gid in team_games[tid] if historical[gid]["season"]==year and historical[gid]["date"]<g["game_date"]][:5]
                selected=None
                for gid in recent:
                    five=starts[gid].get(tid,set())
                    if len(five)==5 and all(pid in roster and owners[pid]=={tid} and
                                            (tid,name_key(roster[pid]["name"])) not in blocked for pid in five):
                        selected=gid;break
                if selected is None:lineup_ok=False;continue
                row["lineup_sources"][side]=historical[selected]["date"]
                for pid in sorted(starts[selected][tid]):
                    player={"player_id":int(pid),"player_name":roster[pid]["name"],"team":teams[tid]["abbr"],"side":side}
                    row["projected_starters"].append(player)
                    ids=[gid for gid,r in logs[pid].items() if gid in valid and r["team_id"]==tid and r.get("starter") and r["date"]<g["game_date"]]
                    n=len(ids);shots=sum(valid[gid]["shot_player"]==pid for gid in ids);hits=sum(valid[gid]["basket_player"]==pid for gid in ids)
                    samples.append(n)
                    # Shrink per-start hit rates with a neutral one-in-ten prior;
                    # normalize jointly below, leaving empirical bench mass.
                    weights.append((hits+1)/(n+10))
                    row["players"].append({**player,"first_shot_rate":100*shots/n if n else None,
                                           "first_basket_rate":100*hits/n if n else None,"starts_sample":n,
                                           "lineup_status":"projected","estimate_source":"historical opening field goals"})
            starter_before=[(gid,r) for gid,r in starter_sample if historical[gid]["date"]<g["game_date"]]
            row["history_games"]=len(starter_before)
            if not lineup_ok or len(row["players"])!=10:
                row["reason"]="No complete recent starting lineup could be verified against current rosters and reported injuries."
                row["projected_starters"]=[];row["players"]=[]
            elif min(samples)<3 or len(starter_before)<50:
                row["reason"]="Projected lineups available; insufficient verified opening-field-goal history."
                row["players"]=[]
            else:
                mass=sum(r["basket_player"] in starts[gid][r["basket_team"]] for gid,r in starter_before)/len(starter_before)
                for p,weight in zip(row["players"],weights):
                    p["probability"]=round(100*mass*weight/sum(weights),5)
                row["players"].sort(key=lambda p:-p["probability"])
                row["status"]="estimated";row["other_player_probability"]=round(100*(1-mass),5)
                row["reason"]=None
            forecasts.append(row)
    return histories,forecasts,{"opening_games":len(valid),"verified_starter_games":len(starter_sample),
                              "rosters_requested":len(rosters),"rosters_loaded":sum(bool(r) for r in rosters.values()),
                              "matchup_games":len(histories),"estimated_first_basket_games":sum(r["status"]=="estimated" for r in forecasts)}
