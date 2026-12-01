"""Conditional win-method probabilities, including limited UFC histories.

These are graph estimates only. Duration/spread/round markets retain the separate
settlement-aware finish model. All training features precede the fight result.
"""
from collections import Counter, defaultdict
import math
import numpy as np
from scipy.optimize import minimize_scalar
from providers.ufc.model import method_group, division_key

METHODS=("KO/TKO","Submission","Decision")

def distribution(wins, losses, prior):
    # Empirical prior equivalent to 12 observations; opponent losses and wins
    # supply additional evidence as their sample sizes grow.
    values=np.array([wins[m]+losses[m]+12*prior[i] for i,m in enumerate(METHODS)],dtype=float)
    return values/values.sum()

def temper(p,t):
    values=np.power(p,t)
    return values/values.sum()

def base_rate(counts):
    values=np.array([counts[m]+1 for m in METHODS],dtype=float)
    return values/values.sum()

def fit_methods(history):
    wins,losses=defaultdict(Counter),defaultdict(Counter)
    overall=Counter()
    divisions=defaultdict(Counter)
    examples=[]
    for f in sorted(history,key=lambda row:(row["date"],row["id"])):
        method=method_group(f.get("method"))
        winner=f.get("winner_id")
        if method not in METHODS or winner not in (f["fighter_a_id"],f["fighter_b_id"]):continue
        loser=f["fighter_b_id"] if winner==f["fighter_a_id"] else f["fighter_a_id"]
        div=division_key(f.get("weight_class"))
        counts=divisions[div]
        prior=base_rate(counts if sum(counts.values())>=100 else overall)
        if sum(overall.values())>=100:
            examples.append((distribution(wins[winner],losses[loser],prior),prior,METHODS.index(method)))
        wins[winner][method]+=1
        losses[loser][method]+=1
        overall[method]+=1
        counts[method]+=1
    status={"samples":len(examples),"validated":False}
    if len(examples)<150:return None,status
    cut=len(examples)//2
    def loss(t,rows):
        return float(np.mean([-math.log(max(1e-12,temper(p,t)[i])) for p,_,i in rows]))
    fitted=minimize_scalar(lambda t:loss(t,examples[:cut]),bounds=(.25,3.),method="bounded")
    test=loss(fitted.x,examples[cut:])
    baseline=float(np.mean([-math.log(max(1e-12,prior[i])) for _,prior,i in examples[cut:]]))
    status.update(test_samples=len(examples)-cut,log_loss=test,baseline_log_loss=baseline,
                  validated=bool(fitted.success and test<baseline))
    return (wins,losses,overall,divisions,float(fitted.x) if status["validated"] else None),status

def project_methods(f,state):
    if state is None or f.get("win_probability_a") is None:return
    wins,losses,overall,divisions,t=state
    counts=divisions.get(division_key(f.get("weight_class")),Counter())
    prior=base_rate(counts if sum(counts.values())>=100 else overall)
    output={}
    for side,other in (("a","b"),("b","a")):
        w,l=f["fighter_"+side+"_id"],f["fighter_"+other+"_id"]
        p=temper(distribution(wins[w],losses[l],prior),t) if t is not None else prior
        for i,m in enumerate(METHODS):
            output[f["fighter_"+side]+" by "+m]=float(p[i]*f["win_probability_"+side])
    f["method_probabilities"]=output
    f["method_model_status"]="Historical conditional method model (holdout tested)" if t is not None else "Historical division method baseline"
