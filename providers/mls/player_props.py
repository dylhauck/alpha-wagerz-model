"""Shared soccer player market normalization and historical projections.

All samples are observed regulation appearances. Never infer missing statistics,
rosters or prices from other players, other fixtures or market probabilities.
"""
from collections import defaultdict
import math

PROP_STATS={"playershots":"shots","playershotsontarget":"shots_on_target",
            "playertoassist":"assists","playerassists":"assists",
            "goalkeepersaves":"saves","playertobebooked":"yellow_cards",
            "playersaves":"saves"}
FIELDS=("goals","assists","shots","shots_on_target","minutes","saves","yellow_cards","red_cards")
LABELS={"goals":"Goals","assists":"Assists","shots":"Shots","shots_on_target":"Shots on Target",
        "saves":"Saves","yellow_cards":"Yellow Cards"}

def parse_player_market(name,market,row,book,norm,number,american):
    # Only explicitly named full-match props. Booked includes red cards and
    # cannot be modeled from yellow cards alone, so do not map it.
    stat=PROP_STATS.get(name)
    if not stat or name=="playertobebooked":return None
    player=market.get("label") or row.get("label") or row.get("player") or row.get("name")
    if not isinstance(player,str) or not player.strip():return None
    line=number(row.get("hdp",row.get("line")))
    if line is None and name=="playertoassist":line=.5
    if line is None or line<0 or line>100:return None
    over=american(row.get("over"));under=american(row.get("under"))
    if name=="playertoassist" and line==.5:
        if over is None:over=american(row.get("yes",row.get("odds",row.get("price"))))
        if under is None:under=american(row.get("no"))
    if over is None and under is None:return None
    return {"player":player.strip(),"stat":stat,"line":line,"over":over,"under":under,"bookmaker":book}

def unique_quotes(quotes,norm):
    groups=defaultdict(list)
    for q in quotes:
        groups[norm(q["player"]),q["stat"],q["line"],norm(q["bookmaker"])].append(q)
    return [v[0] for v in groups.values() if len({(q["over"],q["under"]) for q in v})==1]

def regulation_rows(history,rows):
    valid={g["game_id"] for g in history if "Full Game" in g.get("scores",{})
           and g.get("status") in ("STATUS_FULL_TIME","STATUS_FINAL","STATUS_FINAL_FT")}
    # Dedupe without combining conflicting provider rows.
    grouped=defaultdict(list)
    for r in rows:
        if r.get("game_id") in valid and r.get("player_id") and r.get("team_id"):
            grouped[r["game_id"],r["team_id"],r["player_id"]].append(r)
    return [group[0] for group in grouped.values() if all(r==group[0] for r in group)]

def averages(rows):
    result={"games":len(rows)}
    for stat in FIELDS:
        vals=[r[stat] for r in rows if isinstance(r.get(stat),(int,float)) and math.isfinite(r[stat])]
        result[stat]=round(sum(vals)/len(vals),3) if vals else None
        result[stat+"_samples"]=len(vals)
    return result

def recent_profiles(rows):
    groups=defaultdict(list)
    for r in rows:groups[r["player_id"],r["team_id"]].append(r)
    return [{"player_id":pid,"team_id":tid,"recent":recent_rows(rs)}
            for (pid,tid),rs in groups.items()]

def recent_rows(rows):
    return [{k:r.get(k) for k in ("game_id","game_date","opponent_id",*FIELDS)}
            for r in sorted(rows,key=lambda r:(r["game_date"],r["game_id"]),reverse=True)[:10]]

def head_to_head(g,history):
    tids={g["away_team_id"],g["home_team_id"]}
    return sorted((x for x in history if x["game_date"]<g["game_date"] and
                   {x["away_team_id"],x["home_team_id"]}==tids and "Full Game" in x.get("scores",{})),
                  key=lambda x:(x["game_date"],x["game_id"]),reverse=True)[:10]

def player_game_data(g,players,rosters,reports,latest_reports,market,rows,scorers,scorer_models,norm):
    tids=(g["away_team_id"],g["home_team_id"])
    pool=[p for p in players if p["team_id"] in tids and p["player_id"] in rosters.get(p["team_id"],set())]
    name_counts=defaultdict(int)
    for p in pool:name_counts[norm(p["player"])]+=1
    by_player=defaultdict(list)
    for r in rows:
        if r["game_date"]<g["game_date"]:by_player[r["player_id"],r["team_id"]].append(r)
    scorer_by={(r["player_id"],r["team_id"]):r for r in scorers}
    model_by={(r["player_id"],r["team_id"]):r for r in scorer_models}
    full=market.get("Full Game",{})
    quotes=unique_quotes(full.get("player_props",[]),norm)
    out=[]
    for p in pool:
        pid,tid=p["player_id"],p["team_id"]
        name=norm(p["player"]);opponent=tids[1] if tid==tids[0] else tids[0]
        match=lambda r: str(r.get("player_id"))==pid if r.get("player_id") else norm(r.get("player"))==name
        current=[r for r in (reports.get(tid) or []) if match(r)]
        prior=[r for r in (latest_reports.get(tid) or []) if match(r)]
        injury=current or prior
        unavailable=any(norm(r.get("status")) not in ("available","active","probable") for r in injury)
        rs=by_player[pid,tid]
        recent=sorted(rs,key=lambda r:(r["game_date"],r["game_id"]),reverse=True)[:24]
        opp=[r for r in rs if r.get("opponent_id")==opponent]
        scorer=scorer_by.get((pid,tid),{});model=model_by.get((pid,tid),{})
        props=[]
        # A roster-matched name is required; no guessed name joins.
        if name_counts[name]==1:
            for q in quotes:
                if norm(q["player"])!=name:continue
                stat=q["stat"];line=q["line"]
                vals=[r[stat] for r in recent if isinstance(r.get(stat),(int,float)) and math.isfinite(r[stat])]
                # Half lines have binary settlement. Whole lines are displayed
                # as quotes only; no implicit push or substitute rule.
                valid=len(vals)>=10 and not unavailable and abs(line%1-.5)<1e-8
                prob=(sum(x>line for x in vals)+.5)/(len(vals)+1) if valid else None
                props.append({**q,"projection":round(sum(vals)/len(vals),3) if len(vals)>=10 and not unavailable else None,
                              "over_probability":prob,"under_probability":1-prob if prob is not None else None,
                              "samples":len(vals),"model":"recent observed appearance baseline"})
            # Keep individual book prices distinct from projected probabilities.
            for q in full.get("scorers",[]):
                if norm(q["player"])!=name:continue
                prob=model.get("probability") if not unavailable else None
                props.append({"stat":"goals","line":.5,"bookmaker":q["bookmaker"],"over":q["odds"],"under":None,
                              "projection":None,"over_probability":prob,"under_probability":None,
                              "samples":model.get("model_samples",0),"model":"matchup-adjusted scoring baseline"})
        out.append({"player_id":pid,"team_id":tid,"player":p["player"],"availability":injury[0].get("status") if injury else "Unconfirmed",
                    "unavailable":unavailable,"opponent_id":opponent,"opponent_stats":averages(opp),
                    "recent":recent_rows(rs),"props":props,"scoring_probability":model.get("probability"),
                    "historical_scoring_probability":scorer.get("probability")})
    return out

def prop_candidates(g,profiles):
    # Use only fully modeled, quoted half-lines, one best quote per player/line/side.
    best={}
    for p in profiles:
        for q in p["props"]:
            if q["stat"]=="goals":continue
            for side in ("over","under"):
                price=q.get(side);prob=q.get(side+"_probability")
                if not isinstance(price,int) or not isinstance(prob,(int,float)) or not 0<prob<1:continue
                k=(p["player_id"],p["team_id"],q["stat"],q["line"],side)
                if k in best and best[k]["odds"]>=price:continue
                best[k]={"game_id":g["game_id"],"matchup":g["away_team"]+" @ "+g["home_team"],
                         "category":"Player Props","label":f'{p["player"]} {side.title()} {q["line"]:g} {LABELS[q["stat"]]}',
                         "odds":price,"probability":prob,"player_id":p["player_id"],"team_id":p["team_id"],
                         "stat":q["stat"],"line":q["line"],"side":side}
    return list(best.values())

def settle_prop(p,g,rows):
    if g.get("status") not in ("STATUS_FULL_TIME","STATUS_FINAL","STATUS_FINAL_FT"):return "pending"
    match=[r for r in rows if r.get("game_id")==g["game_id"] and r.get("player_id")==p.get("player_id")
           and r.get("team_id")==p.get("team_id")]
    stat=p.get("stat");line=p.get("line");side=p.get("side")
    if len(match)!=1 or stat not in LABELS or not isinstance(line,(int,float)) or side not in ("over","under"):return "pending"
    n=match[0].get(stat)
    if not isinstance(n,(int,float)):return "pending"
    delta=(n-line)*(1 if side=="over" else -1)
    return "win" if delta>0 else "loss" if delta<0 else "push"
