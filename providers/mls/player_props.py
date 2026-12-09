"""Shared soccer player market normalization and historical projections.

All samples are observed regulation appearances. Never infer missing statistics,
rosters or prices from other players, other fixtures or market probabilities.
"""
from collections import defaultdict
import math

PROP_STATS={"playershots":"shots","playershotsontarget":"shots_on_target",
            "playertoassist":"assists","playerassists":"assists",
            "playertoscoreorassist":"score_or_assist","playertoscoreandassist":"score_and_assist",
            "goalkeepersaves":"saves","playertobebooked":"yellow_cards",
            "playersaves":"saves"}
BINARY_MARKETS={"playertoassist","playertoscoreorassist","playertoscoreandassist"}
FIELDS=("goals","assists","shots","shots_on_target","minutes","saves","yellow_cards","red_cards")
LABELS={"goals":"Goals","assists":"Assists","shots":"Shots","shots_on_target":"Shots on Target",
        "saves":"Saves","yellow_cards":"Yellow Cards","score_or_assist":"To Score or Assist","score_and_assist":"To Score and Assist"}

def parse_player_market(name,market,row,book,norm,number,american):
    # Only explicitly named full-match props. Booked includes red cards and
    # cannot be modeled from yellow cards alone, so do not map it.
    stat=PROP_STATS.get(name)
    if not stat or name=="playertobebooked":return None
    player=market.get("label") or market.get("player") or row.get("label") or row.get("player") or row.get("name")
    if not isinstance(player,str) or not player.strip():return None
    line=number(row.get("hdp",row.get("line")))
    if line is None and name in BINARY_MARKETS:line=.5
    if name in BINARY_MARKETS and line!=.5:return None
    if line is None or line<0 or line>100:return None
    over=american(row.get("over"));under=american(row.get("under"))
    if name in BINARY_MARKETS and line==.5:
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
                vals=observed_values(recent,stat)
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
            if q["stat"]=="goals" or q["stat"] not in LABELS:continue
            if abs(q["line"]%1-.5)>1e-8:continue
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
    observed=observed_values(match,stat)
    if len(observed)!=1:return "pending"
    n=observed[0]
    delta=(n-line)*(1 if side=="over" else -1)
    return "win" if delta>0 else "loss" if delta<0 else "push"


# Required player-dialog markets are informational even when no book posts a line.
# Score OR assist and score AND assist are different events; use observed paired
# outcomes, never a sum/product of separate marginal probabilities.
DISPLAY_LINES={"goals":(.5,),"assists":(.5,),"score_or_assist":(.5,),"score_and_assist":(.5,),
               "shots_on_target":(.5,1.5,2.5),"shots":(.5,1.5,2.5)}
def observed_values(rows,stat):
    def valid(n):return isinstance(n,(int,float)) and not isinstance(n,bool) and math.isfinite(n) and n>=0
    if stat in ("score_or_assist","score_and_assist"):
        both=stat=="score_and_assist"
        return [int((r["goals"]>0 and r["assists"]>0) if both else (r["goals"]>0 or r["assists"]>0))
                for r in rows if valid(r.get("goals")) and valid(r.get("assists"))]
    return [r[stat] for r in rows if valid(r.get(stat))]

def display_player_props(g,details,rows,market,scorers,norm):
    """Attach separate, roster-verified player dialog lines; never generate picks."""
    grouped=defaultdict(dict)
    for r in rows:
        if r["game_date"]<g["game_date"]:
            grouped[r["player_id"],r["team_id"]].setdefault(r["game_id"],r)
    counts=defaultdict(int)
    for p in details:counts[norm(p["player"])]+=1
    full=market.get("Full Game",{})
    raw=unique_quotes(full.get("player_props",[])+[
        {"player":q["player"],"stat":"goals","line":.5,"over":q["odds"],"under":None,"bookmaker":q["bookmaker"]}
        for q in full.get("scorers",[])],norm)
    graph={(s["player_id"],s["team_id"]):s for s in scorers}
    out=[]
    for p in details:
        p=dict(p)
        key=(p["player_id"],p["team_id"])
        recent=sorted(grouped[key].values(),key=lambda r:(r["game_date"],r["game_id"]),reverse=True)[:24]
        quotes=defaultdict(list)
        if counts[norm(p["player"])]==1:
            for q in raw:
                if norm(q["player"])==norm(p["player"]):quotes[q["stat"],q["line"]].append(q)
        lines=dict.fromkeys((stat,line) for stat,values in DISPLAY_LINES.items() for line in values)
        lines.update(dict.fromkeys(quotes))
        display=[]
        for stat,line in lines:
            vals=observed_values(recent,stat)
            enough=len(vals)>=10 and not p.get("unavailable")
            binary=abs(line%1-.5)<1e-8
            probability=(sum(v>line for v in vals)+.5)/(len(vals)+1) if enough and binary else None
            projection=round(sum(vals)/len(vals),3) if enough else None
            samples=len(vals);model="recent observed appearance baseline"
            scorer=graph.get(key,{})
            if stat=="goals" and line==.5 and not p.get("unavailable"):
                goal_prob=scorer.get("graph_probability",p.get("scoring_probability"))
                if isinstance(goal_prob,(int,float)) and 0<=goal_prob<=1:
                    probability=goal_prob
                    samples=scorer.get("graph_samples",scorer.get("goals_samples",samples))
                    model="historical appearance estimate" if scorer.get("graph_basis")=="historical" else "matchup-adjusted scoring baseline"
            for q in quotes.get((stat,line)) or [{"bookmaker":"","over":None,"under":None}]:
                display.append({"stat":stat,"line":line,"bookmaker":q["bookmaker"],"over":q.get("over"),"under":q.get("under"),
                                "projection":projection,"over_probability":probability,"under_probability":1-probability if probability is not None else None,
                                "samples":samples,"model":model})
        p["display_props"]=display
        out.append(p)
    return out
