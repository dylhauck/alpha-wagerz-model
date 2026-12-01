"""Fit and validate a discrete competing-outcome model for UFC finish markets.

Outcome probabilities are conditional on a decisive result, consistent with
moneyline void rules. Duration is represented in half-round intervals.
"""
from collections import Counter, defaultdict
import math
import numpy as np
from scipy.optimize import minimize_scalar
from providers.ufc.model import method_group, duration

METHODS = ("KO/TKO", "Submission", "Decision")
CLASSES = [(m,r,h) for m in METHODS[:2] for r in range(1,6) for h in (0,1)] + [("Decision",r,1) for r in (3,5)]

def label(f):
    method=method_group(f.get("method"))
    minutes=duration(f)
    if not method or minutes is None or not 0<minutes<=25:
        return None
    r=int(f["round"])
    if method=="Decision":
        if r not in (3,5) or abs(minutes-5*r)>.001:return None
        return method,r,1
    h=int(minutes>(r-1)*5+2.5)
    return (method,r,h) if (method,r,h) in CLASSES else None

def raw(wins,losses,prior,rounds):
    values=np.array([wins[c]+losses[c]+12*prior[c]+.1 for c in CLASSES],dtype=float)
    # A scheduled three-round fight cannot have a fifth-round decision.
    values*=np.array([r<=rounds and (m!="Decision" or r==rounds) for m,r,h in CLASSES])
    return values/values.sum()

def temper(p,t):
    v=np.power(p,t)
    return v/v.sum()

def scheduled(f):
    # Only explicit scheduled length is accepted. A full-duration decision
    # also establishes the historical scheduled length for that sample.
    try:
        n=int(f.get("scheduled_rounds") or 0)
    except (TypeError,ValueError):
        n=0
    if n in (3,5):return n
    if method_group(f.get("method"))=="Decision":
        c=label(f)
        if c:return c[1]
    return None

def fit_outcomes(history):
    win,loss=defaultdict(Counter),defaultdict(Counter)
    prior=Counter()
    records=[]
    sparse_records=[]
    margins=defaultdict(Counter)
    for f in sorted(history,key=lambda v:(v["date"],v["id"])):
        c=label(f); w=f.get("winner_id")
        if c is None or w not in (f["fighter_a_id"],f["fighter_b_id"]):continue
        loser=f["fighter_b_id"] if w==f["fighter_a_id"] else f["fighter_a_id"]
        n=scheduled(f)
        if n and prior.total()>=100:
            base=defaultdict(float,{k:v/prior.total() for k,v in prior.items()})
            example=(raw(win[w],loss[loser],base,n),CLASSES.index(c),raw(Counter(),Counter(),base,n))
            if sum(win[w].values())>=2 and sum(loss[loser].values())>=2:
                records.append(example)
            else:
                sparse_records.append(example)
        win[w][c]+=1;loss[loser][c]+=1;prior[c]+=1
        margin=f.get("decision_margin")
        if c[0]=="Decision" and n and isinstance(margin,int) and abs(margin)<=3*n*10:
            margins[n][margin]+=1
    def validate(examples):
        status={"samples":len(examples),"validated":False}
        if len(examples)<150:return None,status
        split=len(examples)//2
        def nll(t,rows):
            return np.mean([-math.log(max(1e-12,temper(p,t)[i])) for p,i,_ in rows])
        fit=minimize_scalar(lambda t:nll(t,examples[:split]),bounds=(.25,3),method="bounded")
        test=nll(fit.x,examples[split:])
        baseline=np.mean([-math.log(max(1e-12,p[i])) for _,i,p in examples[split:]])
        status.update(test_samples=len(examples)-split,log_loss=float(test),baseline_log_loss=float(baseline),
                      validated=bool(fit.success and test<baseline))
        return float(fit.x) if status["validated"] else None,status
    t,status=validate(records)
    sparse_t,sparse_status=validate(sparse_records)
    status["sparse_cohort"]=sparse_status
    if not prior or (t is None and sparse_t is None):return None,status
    base=defaultdict(float,{k:v/prior.total() for k,v in prior.items()})
    return (win,loss,base,t,margins,sparse_t),status

def project_outcomes(f,state):
    n=scheduled(f)
    if state is None or n is None or f.get("win_probability_a") is None:return
    win,loss,prior,t,margins=state[:5]
    sparse_t=state[5] if len(state)>5 else None
    rows=[]
    limited=False
    for side,other in (("a","b"),("b","a")):
        w,l=f["fighter_"+side+"_id"],f["fighter_"+other+"_id"]
        sparse=sum(win[w].values())<2 or sum(loss[l].values())<2
        calibration=sparse_t if sparse else t
        if calibration is None:return
        limited=limited or sparse
        p=temper(raw(win[w],loss[l],prior,n),calibration)
        for (m,r,h),v in zip(CLASSES,p):
            if v:
                rows.append({"side":side,"method":m,"round":r,"half":h,"probability":float(v*f["win_probability_"+side])})
    f["outcomes"]=rows
    if sum(margins[n].values())>=100:
        f["decision_margin_distribution"]={str(k):v/sum(margins[n].values()) for k,v in margins[n].items()}
        f["spread_model_status"]="Historical pooled scorecard-margin baseline; not independently calibrated"
    f["method_probabilities"]={f["fighter_"+s]+" by "+m:sum(x["probability"] for x in rows if x["side"]==s and x["method"]==m) for s in ("a","b") for m in METHODS}
    f["method_model_status"]="Conditional finish model passed held-out log-loss baseline"
    f["outcome_model_cohort"]="limited_history" if limited else "established"
