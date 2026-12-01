"""Separate UFC-only and full professional career slate analysis.

The published top-level projection remains the betting-market model.
Scope forecasts are independently computed and never substitute career
observations for UFC technical statistics.
"""
from collections import defaultdict
from providers.ufc.model import duration, method_group, project
from providers.ufc.methods import project_methods
from providers.ufc.outcomes import project_outcomes
from providers.ufc.professional import project_career, project_career_methods, career_summary

def ufc_summaries(history, fighter_ids):
    """Aggregate all tracked completed bouts, not the truncated public history."""
    by_fighter = defaultdict(list)
    for fight in sorted(history, key=lambda f: (f["date"], f["id"])):
        a, b = fight["fighter_a_id"], fight["fighter_b_id"]
        winner = fight.get("winner_id")
        for fid in (a, b):
            if fid not in fighter_ids:
                continue
            result = "W" if winner == fid else "L" if winner in (a,b) else "Other"
            # Only explicitly identified draws / no contests are classified.
            if result == "Other":
                outcome = str(fight.get("outcome") or "").lower()
                method = str(fight.get("method") or "").lower()
                if outcome in ("d/d","draw") or "draw" in method:
                    result = "D"
                elif outcome in ("nc/nc","nc","no contest") or "no contest" in method or method.strip()=="nc":
                    result = "NC"
            by_fighter[fid].append({"date":fight["date"],"result":result,
                "method":fight.get("method"),"minutes":duration(fight)})
    result = {}
    for fid,bouts in by_fighter.items():
        summary=career_summary(bouts)
        summary["other"]=sum(b["result"]=="Other" for b in bouts)
        summary["known_method_wins"]=sum(summary[k] for k in ("ko_wins","submission_wins","decision_wins"))
        if summary["other"]:
            summary["win_rate"]=None
        if summary["known_method_wins"]!=summary["wins"]:
            summary["finish_rate"]=None
        result[fid]=summary
    return result

def attach_ufc_summaries(lookup, history, ids, history_available=True):
    stats=ufc_summaries(history, ids)
    for fid in ids:
        row=lookup.get(fid)
        if row is None:continue
        if fid in stats:
            row["ufc_stats"]=stats[fid]
        elif history_available and row.get("wins")==0 and row.get("losses")==0 and row.get("other")==0:
            row["ufc_stats"]={"bouts":0,"wins":0,"losses":0,"draws":0,"no_contests":0,
                "other":0,"ko_wins":0,"submission_wins":0,"decision_wins":0,"known_method_wins":0,
                "win_rate":None,"finish_rate":None,"win_streak":0,"average_minutes":None,"last_fight":None}

def snapshot(f):
    return {"win_probability_a":f.get("win_probability_a"),
            "win_probability_b":f.get("win_probability_b"),
            "method_probabilities":dict(f.get("method_probabilities") or {})}

def scope_projections(f, fighters, weights, method_state, outcome_state, career_state, lookup):
    # Isolated temporary fights prevent one model's probabilities or settlement
    # distributions from leaking into the other category or the market model.
    keys=("fighter_a","fighter_b","fighter_a_id","fighter_b_id","date","weight_class","scheduled_rounds")
    base={k:f[k] for k in keys if k in f}
    ufc=dict(base)
    project(ufc,fighters,weights)
    project_methods(ufc,method_state)
    project_outcomes(ufc,outcome_state)
    career=dict(base)
    project_career(career,career_state,lookup)
    project_career_methods(career,career_state,lookup)
    return {"ufc":snapshot(ufc),"career":snapshot(career)}
