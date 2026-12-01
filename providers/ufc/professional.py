"""Professional MMA histories and a separately validated career-aware model.

Regional bout results are not UFC technical measurements. Current career totals
never enter historical training features: only dated bouts before the target do.
"""
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from bisect import bisect_left
from urllib.parse import urljoin, urlparse
import math
import re
import unicodedata
import requests
import numpy as np
from scipy.special import expit
from scipy.optimize import minimize_scalar
from providers.ufc.collect import CACHE, read, write
from providers.ufc.model import name_key, method_group, fit_win_cohort
from providers.ufc.methods import METHODS, distribution, temper, base_rate
from providers.ufc.career_profiles import height
from bs4 import BeautifulSoup

BASE = "https://www.sherdog.com"
# Publicly confirmed identity links; the generic Fight Finder resolves others.
KNOWN = {"anvarbekdaniyalbekov": BASE+"/fighter/Anvarbek-Daniyalbekov-274397",
         "robertbryczek": BASE+"/fighter/Robert-Bryczek-85060"}
FIELDS = ("strikes", "takedowns", "knockdowns", "submission_attempts")

def get_page(url, params=None):
    r = requests.get(url, params=params, timeout=(3,6), headers={"User-Agent":"AlphaWagerz/1.0"})
    r.raise_for_status()
    return BeautifulSoup(r.text,"html.parser")

def fighter_url(href):
    url = urljoin(BASE, href or "")
    p = urlparse(url)
    return url if p.hostname in ("www.sherdog.com","sherdog.com") and re.fullmatch(r"/fighter/[^/]+-\d+/?",p.path) else None

def parse_history(page, name, source):
    headings = page.select("span.fn, h1")
    if not any(name_key(h.get_text(" ",strip=True))==name_key(name) for h in headings):
        return None
    section = next((m for m in page.select(".fight_history") if any(
        "fight history - pro" == re.sub(r"\s+"," ",h.get_text(" ",strip=True).lower())
        for h in m.select("h2,h3,.slanted_title"))),None)
    if section is None:return None
    bouts = []
    for tr in section.select("tr"):
        td = tr.find_all("td",recursive=False)
        if len(td)!=6:continue
        opponent = td[1].select_one("a[href*='/fighter/']")
        event = td[2].select_one("a[href*='/events/']")
        stamp = td[2].select_one(".sub_line")
        result_tag = td[0].select_one(".final_result") or td[0]
        outcome = result_tag.get_text(" ",strip=True).lower()
        result = {"win":"W","loss":"L","draw":"D","nc":"NC","no contest":"NC"}.get(outcome)
        if not opponent or not event or not stamp or not result:continue
        try:
            day = datetime.strptime(re.sub(r"\s*/\s*"," ",stamp.get_text(" ",strip=True)), "%b %d %Y").date().isoformat()
        except ValueError:continue
        if day>=date.today().isoformat():continue
        method = next(td[3].stripped_strings,"")
        minutes = None
        try:
            round_number=int(td[4].get_text(strip=True))
            m,s=map(int,td[5].get_text(strip=True).split(":"))
            if 1<=round_number<=5 and 0<=m<=5 and 0<=s<60 and m+s/60<=5:
                minutes=(round_number-1)*5+m+s/60
        except (ValueError,TypeError):pass
        bouts.append({"date":day,"opponent":opponent.get_text(" ",strip=True),
                      "opponent_url":fighter_url(opponent.get("href")),
                      "event":event.get_text(" ",strip=True),"event_id":event.get("href"),
                      "result":result,"method":method,"minutes":minutes})
    unique={(b["date"],b["opponent_url"] or name_key(b["opponent"]),b["event_id"]):b for b in bouts}
    bouts=sorted(unique.values(),key=lambda b:b["date"])
    if not bouts:return None
    # Verify published wins/losses against parsed rows when the source provides them.
    counts=Counter(b["result"] for b in bouts)
    for selector,key in ((".winloses.win","W"),(".winloses.lose","L"),(".winloses.draw","D")):
        item=page.select_one(selector)
        if item:
            match=re.search(r"\d+",item.get_text(" ",strip=True))
            if match and counts[key]!=int(match[0]):return None
    physical={}
    h=page.select_one('[itemprop="height"]')
    if h:
        physical["height_in"]=height(h.get_text(" ",strip=True))
    dob=page.select_one('[itemprop="birthDate"]')
    if dob:
        try:physical["dob"]=datetime.strptime(dob.get_text(" ",strip=True),"%b %d, %Y").date().isoformat()
        except ValueError:pass
    return {"name":name,"source":source,"bouts":bouts,"physical":physical}

def fetch_sherdog(name, old=None):
    candidates=[]
    if old and fighter_url(old.get("source")):candidates.append(old["source"])
    if name_key(name) in KNOWN:candidates.append(KNOWN[name_key(name)])
    try:
        if not candidates:
            page=get_page(BASE+"/stats/fightfinder",{"SearchTxt":name})
            candidates=list(dict.fromkeys(u for a in page.select("a[href*='/fighter/']")
                if name_key(a.get_text(" ",strip=True))==name_key(name)
                and (u:=fighter_url(a.get("href")))))
        if len(set(candidates))!=1:return None
        url=candidates[0]
        return parse_history(get_page(url),name,url)
    except (requests.RequestException,ValueError,TypeError):return None

def fightrec_history(name):
    # Independent public fallback with a professional-only history table.
    slug=re.sub(r"[^a-z0-9]+","-",unicodedata.normalize("NFKD",name).encode("ascii","ignore").decode().lower()).strip("-")
    if len(slug)<2:return None
    source="https://fightrec.com/fighters/"+slug[:2]+"/"+slug+".html"
    try:
        page=get_page(source)
        if not any(name_key(h.get_text(" ",strip=True))==name_key(name) for h in page.select("h1")):return None
        text=page.get_text(" ",strip=True)
        total=re.search(r"(\d+)\s+professional fights on file",text,re.I)
        if not total:return None
        bouts=[]
        for table in page.select("table"):
            headers=[x.get_text(" ",strip=True).lower() for x in table.select("th")]
            if headers[:7]!=["result","opponent","method","round","time","event","date"]:continue
            for tr in table.select("tr"):
                td=tr.find_all("td",recursive=False)
                if len(td)!=7:continue
                result={"win":"W","loss":"L","draw":"D","no contest":"NC","nc":"NC"}.get(td[0].get_text(" ",strip=True).lower())
                if not result:continue
                try:day=datetime.strptime(td[6].get_text(" ",strip=True),"%d %b %Y").date().isoformat()
                except ValueError:continue
                if day>=date.today().isoformat():continue
                minutes=None
                try:
                    rnd=int(td[3].get_text(strip=True));m,sec=map(int,td[4].get_text(strip=True).split(":"))
                    if 1<=rnd<=5 and 0<=sec<60 and 0<=m+sec/60<=5:minutes=(rnd-1)*5+m+sec/60
                except (ValueError,TypeError):pass
                event=td[5].get_text(" ",strip=True)
                bouts.append({"date":day,"opponent":td[1].get_text(" ",strip=True),"event":event,"event_id":event,
                              "result":result,"method":next(td[2].stripped_strings,""),"minutes":minutes})
        if not bouts or len(bouts)!=int(total[1]):return None
        return {"name":name,"source":source,"bouts":sorted(bouts,key=lambda b:b["date"])}
    except (requests.RequestException,ValueError,TypeError):return None

def fetch_history(name,old=None):
    return fetch_sherdog(name,old) or fightrec_history(name)

def before(profile, when):
    return [b for b in profile.get("bouts",[]) if b["date"]<when]

def career_summary(bouts):
    if not bouts:return {}
    counts=Counter(b["result"] for b in bouts)
    wins=counts["W"]
    methods=Counter(method_group(b.get("method")) for b in bouts if b["result"]=="W")
    streak=0
    for b in reversed(bouts):
        if b["result"]!="W":break
        streak+=1
    durations=[b["minutes"] for b in bouts if b.get("minutes") is not None]
    return {"bouts":len(bouts),"wins":wins,"losses":counts["L"],"draws":counts["D"],
            "no_contests":counts["NC"],"ko_wins":methods["KO/TKO"],"submission_wins":methods["Submission"],
            "decision_wins":methods["Decision"],"finish_rate":(methods["KO/TKO"]+methods["Submission"])/wins if wins and sum(methods[m] for m in ("KO/TKO","Submission","Decision"))==wins else None,
            "win_rate":wins/(wins+counts["L"]+counts["D"]) if wins+counts["L"]+counts["D"] else None,
            "win_streak":streak,"average_minutes":sum(durations)/len(durations) if durations else None,
            "duration_samples":len(durations),"last_fight":bouts[-1]["date"]}

def consistent(profile, row, when):
    s=career_summary(before(profile,when))
    r=row.get("career_record")
    source=row.get("career_record_source") or ""
    return bool(s and (not r or all(s[k]==r[k] for k in ("wins","losses","draws"))
        or ("espn.com" in source and all(s[k]>=r[k] for k in ("wins","losses","draws")))))

def ufc_rating_index(history):
    ratings=defaultdict(lambda:1500.)
    points=defaultdict(list)
    names=defaultdict(set)
    for f in sorted(history,key=lambda x:(x["date"],x["id"])):
        a,b=f["fighter_a_id"],f["fighter_b_id"]
        names[name_key(f["fighter_a"])].add(a);names[name_key(f["fighter_b"])].add(b)
        w=f.get("winner_id")
        if w not in (a,b):continue
        delta=32*((w==a)-float(expit((ratings[a]-ratings[b])*math.log(10)/400)))
        ratings[a]+=delta;ratings[b]-=delta
        points[a].append((f["date"],ratings[a]));points[b].append((f["date"],ratings[b]))
    return points,names

def past_rating(fid, when, points):
    values=points.get(fid,[])
    i=bisect_left(values,(when,-math.inf))
    return values[i-1][1] if i else None

def promotion(b):
    event=b.get("event","").lower()
    return bool(re.match(r"^(ufc\b|ultimate fighting championship\b|bellator\b|pfl\b|pride\b|strikeforce\b|one championship\b|ksw\b|rizin\b|aca\b|cage warriors\b|lfa\b)",event))

def career_features(profile, when, points, names):
    bouts=before(profile,when)
    if not bouts:return None
    s=career_summary(bouts)
    decisive=[b for b in bouts if b["result"] in ("W","L")]
    if not decisive:return None
    weights=[math.exp(-max(0,(date.fromisoformat(when)-date.fromisoformat(b["date"])).days)/730) for b in decisive]
    recent=sum(w*(b["result"]=="W") for b,w in zip(decisive,weights))
    recent=(recent+2)/(sum(weights)+4)
    opposition=[]
    for b in decisive:
        ids=names.get(name_key(b["opponent"]),set())
        r=past_rating(next(iter(ids)),b["date"],points) if len(ids)==1 else None
        if r is not None:opposition.append((r,b["result"]=="W"))
    # Opponent quality is used only when a dated, uniquely matched UFC rating
    # exists; missing opponent data gets a separate coverage feature.
    quality=sum((r-1500)/400 for r,_ in opposition)/(len(opposition)+3)
    quality_wins=sum((r-1500)/400 for r,w in opposition if w)/(len(opposition)+3)
    layoff=(date.fromisoformat(when)-date.fromisoformat(s["last_fight"])).days
    return np.array([(s["wins"]+2)/(len(decisive)+4), recent, math.log1p(len(bouts))/4,
        (s["ko_wins"]+1)/(s["wins"]+3),(s["submission_wins"]+1)/(s["wins"]+3),
        math.log1p(max(0,layoff))/8, sum(promotion(b) for b in bouts)/len(bouts),
        quality,quality_wins,len(opposition)/len(decisive),min(s["win_streak"],10)/10,
        (s["average_minutes"] or 0)/25 if s["duration_samples"] else 0,
        s["duration_samples"]/len(bouts)])

def rating_estimate(profile, when, points, names):
    """Conservative descriptive career performance index, not calibrated UFC Elo."""
    x=career_features(profile,when,points,names)
    if x is None:return None
    p=float(np.clip((x[0]+x[1])/2,.1,.9))
    # Shrink win-rate evidence toward neutral; add only observed opponent quality.
    return round(1500+100*math.log(p/(1-p))+100*float(x[7]),1)

def refresh(cards, history, lookup, training_limit=20):
    cache_path=CACHE/"professional_histories_v1.json"
    cached=read(cache_path,{})
    seed=read(CACHE/"professional_verified_seed.json",{})
    now=datetime.now(timezone.utc)
    today=now.date().isoformat()
    scheduled={}
    historical={}
    for c in cards:
        for f in c["fights"]:
            if f.get("status")!="scheduled":continue
            for side in ("a","b"):scheduled[f["fighter_"+side+"_id"]]=f["fighter_"+side]
    for f in sorted(history,key=lambda b:b["date"],reverse=True):
        for side in ("a","b"):historical.setdefault(f["fighter_"+side+"_id"],f["fighter_"+side])
    failures=read(CACHE/"professional_retry_v1.json",{})
    def fresh(fid,name,days):
        p=cached.get(fid,{})
        try:return name_key(p["name"])==name_key(name) and (now-datetime.fromisoformat(p["updated_at"])).days<days
        except (KeyError,TypeError,ValueError):return False
    pending=[(fid,n) for fid,n in scheduled.items() if not fresh(fid,n,2)]
    # Incremental historical sample: never block the daily update on a full crawl.
    def retry_due(fid):
        try:return (now-datetime.fromisoformat(failures[fid])).days>=7
        except (KeyError,TypeError,ValueError):return True
    pending += [(fid,n) for fid,n in historical.items() if fid not in scheduled and not fresh(fid,n,180) and retry_due(fid)][:training_limit]
    def task(pair):
        fid,n=pair
        old=cached.get(fid,{})
        if name_key(old.get("name",""))!=name_key(n):old={}
        return fetch_history(n,old)
    with ThreadPoolExecutor(max_workers=8) as pool:
        for (fid,n),p in zip(pending,pool.map(task,pending)):
            if p:
                failures.pop(fid,None)
                old=cached.get(fid,{})
                if len(p["bouts"])>=len(old.get("bouts",[])):
                    cached[fid]={**p,"updated_at":now.isoformat()}
            else:
                failures[fid]=now.isoformat()
    write(CACHE/"professional_retry_v1.json",failures)
    for fid,n in scheduled.items():
        p=seed.get(name_key(n))
        if p and name_key(p.get("name",""))==name_key(n) and len(p["bouts"])>len(cached.get(fid,{}).get("bouts",[])):
            cached[fid]=p
    write(cache_path,cached)
    points,names=ufc_rating_index(history)
    profiles={fid:p for fid,p in cached.items() if name_key(p.get("name",""))==name_key(scheduled.get(fid,historical.get(fid,"")))}
    for fid,n in scheduled.items():
        row=lookup.get(fid)
        p=profiles.get(fid)
        if row is None or not p or not consistent(p,row,today):continue
        row["career_history_as_of"]=p.get("updated_at")
        bouts=before(p,today)
        s=career_summary(bouts)
        row["career_stats"]=s
        row["career_stats_source"]=p["source"]
        row["career_history"]=bouts[-20:]
        row["career_history_source"]=p["source"]
        physical=row.setdefault("physical",{})
        sources=row.setdefault("physical_sources",{})
        for key,value in p.get("physical",{}).items():
            if value is not None and physical.get(key) is None:
                physical[key]=value
                sources[key]=p["source"]
        if not row.get("career_record") or "espn.com" in row.get("career_record_source",""):
            row["career_record"]={k:s[k] for k in ("wins","losses","draws","no_contests")}
            row["career_record_source"]=p["source"]
        # Career and UFC ratings are distinct, even for established fighters.
        row["career_rating"]=rating_estimate(p,today,points,names)
        row["career_rating_source"]="Professional fight results, recency and known opponent rating; descriptive estimate"
        if row.get("career_rating") is not None:
            row.pop("initial_rating",None)
    # Require the actual historical target bout to be present on both profiles.
    # This prevents same-name mismatches and training on partial careers.
    samples=defaultdict(list);labels=defaultdict(list)
    method_examples=[]
    overall=Counter()
    for f in sorted(history,key=lambda x:(x["date"],x["id"])):
        a,b=f["fighter_a_id"],f["fighter_b_id"];when=f["date"];w=f.get("winner_id")
        if w not in (a,b):continue
        method=method_group(f.get("method"))
        prior=base_rate(overall)
        if method in METHODS:overall[method]+=1
        if a not in profiles or b not in profiles:continue
        pa,pb=profiles[a],profiles[b]
        if not all(any(x["date"]==when and name_key(x["opponent"])==name_key(other)
                       and x["result"]==result for x in p["bouts"])
                   for p,other,result in ((pa,f["fighter_b"],"W" if w==a else "L"),(pb,f["fighter_a"],"W" if w==b else "L"))):continue
        xa,xb=career_features(pa,when,points,names),career_features(pb,when,points,names)
        if xa is None or xb is None:continue
        ra,rb=past_rating(a,when,points),past_rating(b,when,points)
        group="newcomer" if ra is None or rb is None else "experienced"
        x=np.r_[xa-xb,((ra or 1500)-(rb or 1500))/400]
        samples[group].append(x);labels[group].append(int(w==a))
        if method in METHODS and sum(overall.values())>=100:
            pw,pl=(pa,pb) if w==a else (pb,pa)
            method_examples.append((career_method(pw,pl,when,prior),prior,METHODS.index(method)))
    models={};reports={}
    for group in ("newcomer","experienced"):
        model,status=fit_win_cohort(samples[group],labels[group])
        if model is not None:
            cut=int(len(labels[group])*.8)
            x=np.asarray(samples[group][cut:]);y=np.asarray(labels[group][cut:])
            baseline=float(np.mean((expit(x[:,-1]*math.log(10))-y)**2))
            status["ufc_elo_baseline_brier"]=baseline
            status["validated"]=bool(status["brier"]<baseline)
            if status["validated"]:models[group]=model
        reports[group]=status
    t,method_status=fit_career_methods(method_examples)
    return (profiles,points,names,models,t,base_rate(overall)),{"scheduled":len(scheduled),"complete_career_histories":sum(bool(lookup.get(i,{}).get("career_history_source")) for i in scheduled),
        "missing_career_histories":[n for i,n in scheduled.items() if not lookup.get(i,{}).get("career_history_source")],
        "cached_profiles":len(profiles),"attempted_profiles":len(pending),"cohorts":reports,"method_model":method_status}

def project_career(f, state, lookup):
    if not state:return
    profiles,points,names,models,_,_=state
    a,b=f["fighter_a_id"],f["fighter_b_id"];when=f["date"]
    if not all(i in profiles and lookup.get(i,{}).get("career_history_source") for i in (a,b)):return
    ra,rb=past_rating(a,when,points),past_rating(b,when,points)
    group="newcomer" if ra is None or rb is None else "experienced"
    # Preserve the established model unless the new cohort has passed its own holdout.
    # Established UFC projections stay on their existing calibrated technical
    # model until a direct out-of-sample comparison against it is available.
    if group=="experienced" and f.get("win_probability_a") is not None:return
    model=models.get(group)
    if model is None:return
    xa,xb=career_features(profiles[a],when,points,names),career_features(profiles[b],when,points,names)
    if xa is None or xb is None:return
    p=float(expit(np.r_[xa-xb,((ra or 1500)-(rb or 1500))/400]@model))
    f.update(win_probability_a=p,win_probability_b=1-p,win_model_cohort="career_"+group,
             win_model_status="Professional MMA career model (chronological holdout tested)")


def career_method(winner,loser,when,prior):
    w=Counter(method_group(b.get("method")) for b in before(winner,when) if b["result"]=="W")
    l=Counter(method_group(b.get("method")) for b in before(loser,when) if b["result"]=="L")
    return distribution(w,l,prior)

def fit_career_methods(examples):
    status={"samples":len(examples),"validated":False}
    if len(examples)<150:return None,status
    split=len(examples)//2
    def loss(t,rows):
        return float(np.mean([-math.log(max(1e-12,temper(p,t)[i])) for p,_,i in rows]))
    fitted=minimize_scalar(lambda t:loss(t,examples[:split]),bounds=(.25,3),method="bounded")
    test=loss(fitted.x,examples[split:])
    base=float(np.mean([-math.log(max(1e-12,prior[i])) for _,prior,i in examples[split:]]))
    status.update(test_samples=len(examples)-split,log_loss=test,baseline_log_loss=base,
                  validated=bool(fitted.success and test<base))
    return float(fitted.x) if status["validated"] else None,status

def project_career_methods(f,state,lookup):
    if not state or f.get("outcomes") or f.get("win_probability_a") is None:return
    profiles,_,_,_,t,prior=state
    a,b=f["fighter_a_id"],f["fighter_b_id"]
    if t is None or not all(i in profiles and lookup.get(i,{}).get("career_history_source") for i in (a,b)):return
    out={}
    for side,w,l in (("a",a,b),("b",b,a)):
        p=temper(career_method(profiles[w],profiles[l],f["date"],prior),t)
        for i,m in enumerate(METHODS):
            out[f["fighter_"+side]+" by "+m]=float(p[i]*f["win_probability_"+side])
    f["method_probabilities"]=out
    f["method_model_status"]="Professional career method model (chronological holdout tested)"
