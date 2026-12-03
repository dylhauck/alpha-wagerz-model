"""Actual opponent history for current college football roster members."""
from collections import defaultdict
from statistics import mean

def matchup_players(game,game_logs,historical,rosters,teams):
    result={"away":[],"home":[]}
    owners=defaultdict(set)
    for tid,roster in rosters.items():
        for pid in roster:owners[pid].add(tid)
    metrics={"pass_yards":"pass_yards_per_game","pass_tds":"pass_tds_per_game",
             "interceptions":"interceptions_per_game","carries":"carries_per_game",
             "rush_yards":"rush_yards_per_game","rush_tds":"rush_tds_per_game",
             "targets":"targets_per_game","receptions":"receptions_per_game",
             "receiving_yards":"receiving_yards_per_game","receiving_tds":"receiving_tds_per_game"}
    for side,other in (("away","home"),("home","away")):
        tid,opp=game[side+"_team_id"],game[other+"_team_id"]
        for pid,r in rosters.get(tid,{}).items():
            if owners[pid]!={tid} or r["position"] not in ("QB","RB","WR","TE"):continue
            # Include past meetings with the opponent even if player transferred.
            rows=[]
            for gid,appearance in game_logs.get(pid,{}).items():
                h=historical.get(gid)
                if not h or h["date"]>=game["game_date"]:continue
                if appearance["team_id"]==opp or {appearance["team_id"],opp}!={h["away"],h["home"]}:continue
                rows.append(appearance["stats"])
            out={"player_id":pid,"player":r["name"],"team":teams[tid]["abbr"],
                 "position":r["position"],"games_vs_opponent":len(rows)}
            for key,label in metrics.items():
                vals=[x[key] for x in rows if key in x]
                if vals:out[label]=round(mean(vals),3)
            result[side].append(out)
        result[side].sort(key=lambda r:(-r["games_vs_opponent"],r["player"]))
    return result
