"""Observed college box-score statistics; no roster or prop inference."""
from collections import defaultdict
import statistics
import math
import pandas as pd
import requests

def load_player_stats(sport, year, cache, historical, teams, game_logs=None):
    from providers.ncaa.update import ARCHIVE, now, uid, number
    tag = ("espn_mens_college_basketball_player_boxscores" if sport == "basketball"
           else "espn_cfb_player_box")
    basketball = {"min":"minutes","pts":"points","reb":"rebounds","ast":"assists",
                  "stl":"steals","blk":"blocks","tov":"turnovers","fg3m":"three_point_field_goals_made",
                  "fgm":"field_goals_made","fga":"field_goals_attempted","fg3a":"three_point_field_goals_attempted",
                  "ftm":"free_throws_made","fta":"free_throws_attempted"}
    football = {"passing":{"pass_yards":"passing_yards","pass_tds":"passing_touchdowns","interceptions":"interceptions"},
                "rushing":{"rush_yards":"rushing_yards","rush_tds":"rushing_touchdowns","carries":"rushing_attempts"},
                "receiving":{"receptions":"receptions","receiving_yards":"receiving_yards","receiving_tds":"receiving_touchdowns","targets":"receiving_targets"}}
    camel = {"passing_yards":"passingYards","passing_touchdowns":"passingTouchdowns",
             "rushing_yards":"rushingYards","rushing_touchdowns":"rushingTouchdowns","rushing_attempts":"rushingAttempts",
             "receiving_yards":"receivingYards","receiving_touchdowns":"receivingTouchdowns","receiving_targets":"receivingTargets"}
    appearances=defaultdict(dict); errors={}; seasons=[]
    for season in (year-1,year):
        path=cache/f"player_box_{season}.parquet"
        try:
            if not path.exists() or (season==year and now().timestamp()-path.stat().st_mtime>18*3600):
                tmp=path.with_suffix(".tmp")
                try:
                    with requests.get(f"{ARCHIVE}{tag}/player_box_{season}.parquet",stream=True,timeout=(5,45)) as r:
                        r.raise_for_status()
                        with tmp.open("wb") as f:
                            for chunk in r.iter_content(1024*1024):f.write(chunk)
                    frame=pd.read_parquet(tmp)
                    if frame.empty or not {"game_id","athlete_id","team_id"}.issubset(frame.columns):
                        raise ValueError("Invalid player archive")
                    tmp.replace(path)
                except Exception:
                    tmp.unlink(missing_ok=True)
                    if not path.exists():raise
            frame=pd.read_parquet(path)
            namecol="athlete_display_name" if sport=="basketball" else "athlete_name"
            if not {"game_id","athlete_id","team_id",namecol}.issubset(frame.columns):
                raise ValueError("Missing player identity columns")
            wanted={"game_id","athlete_id","team_id",namecol,"athlete_position_abbreviation","did_not_play","category","starter","athlete_jersey"}
            wanted.update(basketball.values())
            for m in football.values():wanted.update(m.values())
            wanted.update(camel.values())
            for r in frame[[c for c in frame.columns if c in wanted]].to_dict("records"):
                gid,pid,tid=map(uid,(r.get("game_id"),r.get("athlete_id"),r.get("team_id")))
                g=historical.get(gid);name=r.get(namecol)
                if not g or g["season"]!=season or not pid or tid not in (g["away"],g["home"]) or tid not in teams or not isinstance(name,str) or not name.strip():continue
                if sport=="basketball":
                    if str(r.get("did_not_play")).lower() in ("true","1"):continue
                    minutes=number(r.get("minutes"))
                    if minutes is None or minutes<=0:continue
                    metrics=basketball
                else:
                    metrics=football.get(str(r.get("category")), {})
                    if not metrics:continue
                vals={k:number(r.get(v,r.get(camel.get(v,"")))) for k,v in metrics.items()}
                vals={k:v for k,v in vals.items() if v is not None}
                if not vals:continue
                pos=r.get("athlete_position_abbreviation")
                rec=appearances[pid].setdefault(gid,{"date":g["date"],"season":season,"team":teams[tid]["abbr"],"team_id":tid,"name":name,
                    "position":pos if isinstance(pos,str) and pos.strip() else None,"stats":{}})
                rec["stats"].update(vals)
                if sport=="basketball":
                    rec["starter"]=str(r.get("starter")).lower() in ("true","1","1.0")
                    jersey=r.get("athlete_jersey")
                    rec["number"]=str(jersey) if jersey is not None and pd.notna(jersey) else None
            seasons.append(season)
        except Exception as exc:errors[str(season)]=type(exc).__name__
    def block(rows):
        metrics=defaultdict(list)
        for r in rows:
            for k,v in r["stats"].items():metrics[k].append(v)
        return {"games":len(rows),"per_game":{k:round(statistics.mean(v),3) for k,v in metrics.items()},
                "metric_games":{k:len(v) for k,v in metrics.items()}}
    players=[]
    for pid,games in appearances.items():
        rows=list(games.values());last=max(rows,key=lambda r:r["date"])
        if game_logs is not None:game_logs[pid]=games
        current=[r for r in rows if r["season"]==year];prior=[r for r in rows if r["season"]==year-1]
        td={}
        if sport=="football":
            from providers.touchdown_markets import college_td_baseline
            td={"team_id":last["team_id"],"td_baseline":college_td_baseline(current,year,last["team_id"])}
        players.append({"player_id":pid,"player_name":last["name"],"team":last["team"],"position":last["position"],**td,
            "last_appearance_date":last["date"],"current_season":block(current),"last_season":block(prior),"career":block(rows)})
    players.sort(key=lambda r:(-r["current_season"]["games"],r["player_name"]))
    return {"players":players,"source":"ESPN historical player box scores via SportsDataverse",
        "status":"ok" if len(seasons)==2 and players else "partial" if players else "unavailable",
        "available_seasons":seasons,"archive_errors":errors,"team_assignment":"last recorded appearance; not current roster",
        "average_basis":"games with recorded metric"}
