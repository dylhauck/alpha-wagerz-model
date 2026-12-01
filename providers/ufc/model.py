"""Chronological UFC ratings and out-of-sample probability calibration."""
from __future__ import annotations

from collections import defaultdict
from datetime import date
import math
import re
import unicodedata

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


def name_key(name):
    return re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFKD", str(name)).lower())


def division_key(value):
    text = str(value or "").lower()
    match = re.search(r"light heavyweight|strawweight|flyweight|bantamweight|featherweight|lightweight|welterweight|middleweight|heavyweight", text)
    return (bout_gender(value), match.group(0)) if match else None


def paired_physical(a, b):
    pa, pb = a.get("physical", {}), b.get("physical", {})
    return any(pa.get(k) is not None and pb.get(k) is not None for k in ("height_in", "reach_in", "dob"))


def cohort(a, b):
    counts = sorted((len(a["history"]), len(b["history"])))
    if counts[0] >= 3:
        return "established"
    if counts[0] >= 1:
        return "limited"
    if counts[1] >= 1:
        return "newcomer"
    return "debut" if paired_physical(a, b) else None


def fit_win_cohort(samples, labels):
    n = len(labels)
    status = {"samples": n, "validated": False}
    if n < 150:
        return None, status
    x, y = np.asarray(samples), np.asarray(labels)
    train, cal = int(n*.6), int(n*.8)
    def loss(w):
        z = x[:train] @ w
        return np.mean(np.logaddexp(0,z)-y[:train]*z)+.025*np.sum(w*w)
    def gradient(w):
        return x[:train].T @ (expit(x[:train] @ w)-y[:train])/train + .05*w
    fitted = minimize(loss, np.zeros(x.shape[1]), jac=gradient, method="BFGS")
    if not fitted.success:
        status["reason"] = "optimizer_failed"
        return None, status
    z = x @ fitted.x
    def calibration(t):
        v = z[train:cal]*t[0]
        return np.mean(np.logaddexp(0,v)-y[train:cal]*v)
    scaling = minimize(calibration,[1.],bounds=[(.05,4.)])
    if not scaling.success:
        status["reason"] = "calibration_failed"
        return None, status
    pred = expit(z[cal:]*scaling.x[0])
    brier = float(np.mean((pred-y[cal:])**2))
    status.update(test_samples=n-cal,brier=brier,validated=brier<.25,
                  model="Chronological regularized logistic / Elo, holdout tested")
    return fitted.x*scaling.x[0] if status["validated"] else None,status


def resolve_profiles(cards, fighters, physical):
    """Use exact source identities, including verified aliases for renamed athletes."""
    names = defaultdict(set)
    for fid, p in fighters.items():
        if p.get("name"):
            names[name_key(p["name"])].add(fid)
    for fid, p in physical.items():
        if p.get("name"):
            names[name_key(p["name"])].add(fid)
    # UFC official athlete page https://www.ufc.com/athlete/matthieu-letho-duclos
    # uses the short form Matthieu Duclos in its heading.
    aliases = {"matthieulethoduclos": "matthieuduclos"}
    for card in cards:
        for fight in card["fights"]:
            for side in ("a","b"):
                id_key = "fighter_"+side+"_id"
                fid = fight[id_key]
                name = fight["fighter_"+side]
                if fid not in fighters and fid not in physical:
                    k = name_key(name)
                    matches = names.get(aliases.get(k,k),set())
                    if len(matches)>1:
                        target = division_key(fight.get("weight_class"))
                        matches = {i for i in matches if target and division_key(fighters.get(i,{}).get("weight_class"))==target}
                    if len(matches)==1:
                        fid = next(iter(matches))
                        fight[id_key] = fid
                if fid not in fighters and fid in physical:
                    p = new_fighter()
                    p.update(name=name,weight_class=fight.get("weight_class"),physical=physical[fid])
                    fighters[fid] = p


def fit(history, physical=None):
    physical = physical or {}
    fighters = defaultdict(new_fighter)
    samples, labels = defaultdict(list), defaultdict(list)
    for f in sorted(history, key=lambda x: (x["date"], x["id"])):
        a, b = (fighters[f["fighter_" + s + "_id"]] for s in ("a", "b"))
        a["physical"] = physical.get(f["fighter_a_id"], {})
        b["physical"] = physical.get(f["fighter_b_id"], {})
        winner = f.get("winner_id")
        valid = winner in (f["fighter_a_id"], f["fighter_b_id"])
        group = cohort(a,b)
        if valid and group:
            x = features(a,b,f["date"])
            y = int(winner == f["fighter_a_id"])
            samples[group].append(x)
            labels[group].append(y)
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
    models, reports = {}, {}
    for group in ("established","limited","newcomer","debut"):
        model, report = fit_win_cohort(samples[group],labels[group])
        reports[group] = report
        if model is not None:
            models[group] = model
    diagnostics = {**reports["established"], "cohorts": reports}
    return fighters, models, diagnostics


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
    # A missing fighter profile is a zero-observation prior, not an invented record.
    a, b = a or new_fighter(), b or new_fighter()
    group = cohort(a,b)
    model = weights.get(group) if weights is not None else None
    if model is None:
        return f
    prob = float(expit(features(a,b,f["date"]) @ model))
    f["win_model_status"] = {"established":"Historical UFC model","limited":"Limited-history UFC model","newcomer":"Newcomer UFC model","debut":"Physical-attribute debut model"}[group]
    f["win_model_cohort"] = group
    f["win_probability_a"],f["win_probability_b"] = prob,1-prob
    return f
