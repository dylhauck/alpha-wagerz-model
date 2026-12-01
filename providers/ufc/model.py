"""Chronological UFC ratings and out-of-sample probability calibration."""
from __future__ import annotations

from collections import defaultdict
from datetime import date
import math
import re

import numpy as np
from scipy.optimize import minimize
from scipy.special import expit


def method_group(value):
    text = str(value).lower()
    if "ko" in text:
        return "KO/TKO"
    if "sub" in text:
        return "Submission"
    if "dec" in text:
        return "Decision"
    return None


def bout_gender(weight_class):
    """UFCStats labels women's bouts explicitly; standard unprefixed classes
    are men's competition. Catch/open weight is resolved from career evidence
    first, then the source's unprefixed historical division convention.
    """
    text = str(weight_class or "").lower().replace("’", "'")
    if re.search(r"\bwomen(?:'s|s)?\b", text):
        return "women"
    if re.search(r"\bmen(?:'s|s)?\b", text):
        return "men"
    if re.search(r"\b(?:flyweight|bantamweight|featherweight|lightweight|welterweight|middleweight|heavyweight)\b", text):
        return "men"
    return None


def career_gender(profile):
    evidence = {h.get("gender") for h in profile["history"]} - {None}
    if len(evidence) == 1:
        return next(iter(evidence))
    if not evidence and any(re.search(r"\b(?:catch\s*weight|open\s*weight)\b", str(h.get("weight_class") or ""), re.I) for h in profile["history"]):
        return "men"
    # Conflicting or missing classification is not a license to guess.
    return None


def new_fighter():
    return {"rating": 1500., "wins": 0, "losses": 0, "other": 0,
            "history": [], "stats": defaultdict(list), "methods": defaultdict(int)}


def duration(f):
    try:
        m, s = map(int, f["time"].split(":"))
        return (int(f["round"]) - 1) * 5 + m + s / 60
    except (ValueError, KeyError, TypeError):
        return None


def mean(values):
    return sum(values) / len(values) if values else None


def features(a, b, when):
    def profile(p):
        history = p["history"]
        recent = history[-5:]
        form = (sum(x["result"] == "W" for x in recent) + 2) / (len(recent) + 4)
        inactive = min(1000, (date.fromisoformat(when) - date.fromisoformat(history[-1]["date"])).days) if history else 365
        vals = [p["rating"] / 400, form, math.log1p(max(0, inactive)) / 5]
        for field in ("strikes", "takedowns", "knockdowns", "submission_attempts"):
            stats = p["stats"][field][-8:]
            vals.append(sum(stats) / (len(stats) + 3))
        return np.asarray(vals)
    diff = profile(a) - profile(b)
    pa, pb = a.get("physical", {}), b.get("physical", {})
    physical = []
    for key, scale in (("height_in", 6), ("reach_in", 6)):
        av, bv = pa.get(key), pb.get(key)
        physical.append((av-bv)/scale if av is not None and bv is not None else 0.)
    try:
        age_a = (date.fromisoformat(when)-date.fromisoformat(pa["dob"])).days/365.25
        age_b = (date.fromisoformat(when)-date.fromisoformat(pb["dob"])).days/365.25
        physical.extend([(age_a-age_b)/10, (abs(age_a-30)-abs(age_b-30))/10])
    except (ValueError, KeyError, TypeError):
        physical.extend([0.,0.])
    return np.concatenate((diff, physical))


def fit(history, physical=None):
    physical = physical or {}
    fighters = defaultdict(new_fighter)
    samples, labels = [], []
    for f in sorted(history, key=lambda x: (x["date"], x["id"])):
        a, b = (fighters[f["fighter_" + s + "_id"]] for s in ("a", "b"))
        a["physical"] = physical.get(f["fighter_a_id"], {})
        b["physical"] = physical.get(f["fighter_b_id"], {})
        winner = f.get("winner_id")
        valid = winner in (f["fighter_a_id"], f["fighter_b_id"])
        if valid and min(len(a["history"]), len(b["history"])) >= 3:
            x = features(a, b, f["date"])
            y = int(winner == f["fighter_a_id"])
            samples.append(x)
            labels.append(y)
        if valid:
            y = int(winner == f["fighter_a_id"])
            expected = float(expit((a["rating"] - b["rating"]) * math.log(10) / 400))
            delta = 32 * (y - expected)
            a["rating"] += delta
            b["rating"] -= delta
        for i, (p, side, opponent) in enumerate(((a, "a", "b"), (b, "b", "a"))):
            p["name"] = f["fighter_" + side]
            p["weight_class"] = f.get("weight_class")
            result = "W" if winner == f["fighter_" + side + "_id"] else "L" if valid else "Other"
            p[{"W":"wins", "L":"losses", "Other":"other"}[result]] += 1
            group = method_group(f.get("method"))
            if group and result == "W":
                p["methods"][group] += 1
            minutes = duration(f)
            for field in ("strikes", "takedowns", "knockdowns", "submission_attempts"):
                values = f.get(field)
                if minutes and minutes > 0 and isinstance(values, list) and len(values) == 2:
                    p["stats"][field].append(15 * (values[i] - values[1-i]) / minutes)
            p["history"].append({"date":f["date"], "opponent":f["fighter_" + opponent],
                "opponent_id":f["fighter_" + opponent + "_id"], "result":result,
                "weight_class":f.get("weight_class"), "gender":bout_gender(f.get("weight_class")),
                "method":f.get("method"), "round":f.get("round"), "time":f.get("time")})
    diagnostics = {"samples":len(samples), "validated":False}
    if len(samples) < 150:
        return fighters, None, diagnostics
    x, y = np.asarray(samples), np.asarray(labels)
    n = len(y)
    train, cal = int(n * .6), int(n * .8)
    def loss(w):
        z = x[:train] @ w
        return np.mean(np.logaddexp(0, z) - y[:train]*z) + .025 * np.sum(w*w)
    fitted = minimize(loss, np.zeros(x.shape[1]), method="BFGS")
    if not fitted.success:
        return fighters, None, diagnostics
    z = x @ fitted.x
    def calibration(t):
        v = z[train:cal] * t[0]
        return np.mean(np.logaddexp(0,v)-y[train:cal]*v)
    scaling = minimize(calibration, [1.], bounds=[(.05, 4.)])
    if not scaling.success:
        return fighters, None, diagnostics
    pred = expit(z[cal:] * scaling.x[0])
    brier = float(np.mean((pred-y[cal:])**2))
    diagnostics.update(test_samples=n-cal, brier=brier, validated=brier < .25,
                       model="Chronological regularized logistic / Elo, holdout tested")
    return fighters, fitted.x * scaling.x[0] if diagnostics["validated"] else None, diagnostics


def fighter_rows(fighters):
    rows = []
    for fid,p in fighters.items():
        rows.append({"id":fid,"name":p.get("name",fid),"weight_class":p.get("weight_class"),
                     "gender":career_gender(p), "rating":round(p["rating"],1),"wins":p["wins"],"losses":p["losses"],
                     "other":p["other"],"last_fight":p["history"][-1]["date"] if p["history"] else None,
                     "stats":{k:mean(v[-8:]) for k,v in p["stats"].items()},
                     "history":p["history"][-10:], "physical":p.get("physical", {})})
    return sorted(rows,key=lambda p:-p["rating"])


def project(f, fighters, weights):
    a,b = (fighters.get(f["fighter_"+s+"_id"]) for s in ("a","b"))
    f["history"] = [p["name"] + ": " + h["date"] + " " + h["result"] + " vs " + h["opponent"] + " (" + str(h.get("method") or "unknown") + ")"
                    for p in (a,b) if p for h in reversed(p["history"][-5:])]
    f["head_to_head"] = [h for h in a["history"] if h["opponent_id"] == f["fighter_b_id"]] if a else []
    f["win_probability_a"] = f["win_probability_b"] = None
    if weights is None or not a or not b or min(len(a["history"]),len(b["history"])) < 3:
        return f
    prob = float(expit(features(a,b,f["date"]) @ weights))
    f["win_probability_a"],f["win_probability_b"] = prob,1-prob
    # Empirical shrinkage of winning methods; explicitly not calibrated.
    methods = ("KO/TKO","Submission","Decision")
    f["method_probabilities"] = {}
    for p,chance in ((a,prob),(b,1-prob)):
        total = sum(p["methods"].values())
        for m in methods:
            f["method_probabilities"][p["name"]+" by "+m] = chance*(p["methods"][m]+1)/(total+3)
    f["method_model_status"] = "Uncalibrated empirical conditional method estimates"
    return f
