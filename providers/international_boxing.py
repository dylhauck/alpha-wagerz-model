"""Professional boxing feed. Never import MMA records or fitted weights."""
from datetime import datetime,timedelta,timezone
from collections import defaultdict
from pathlib import Path
from zoneinfo import ZoneInfo
import math,json,re
from providers.international_baseball import get,rows,save
from providers.international_competitions import excluded_age_or_amateur
from providers.ufc.markets import event_participants,event_stamp,norm
from providers.nba.nba_live_markets import american,bookmaker_items,market_name,rows as market_rows
from providers.bookmakers import configured_books
from providers.odds_bulk import fetch_many
from providers.ufc.model import fit_win_cohort
import numpy as np
from providers.boxing_projections import train_methods, project_methods, fit_rounds, fit_durations, project_timing
from providers.boxing_quotes import parse_quotes, market_consensus, recover_boxing_markets
from providers.boxing_free import display_name, identity, refresh_free, normalize_history, add_ranked_fighters
DEST=Path(__file__).resolve().parents[2]/"alpha-wagerz-web/public/data/international/boxing"
CT=ZoneInfo("America/Chicago")
def eligible(e):
    league=e.get("league") or {}
    name=str(league.get("name",""))+" "+str(league.get("slug","")) if isinstance(league,dict) else str(league)
    return bool(name.strip()) and not excluded_age_or_amateur(name) and not re.search(r"virtual|esport|simulat|bare.knuckle|kickbox|muay.thai|exhibition|celebrity|amateur|power[ ._-]*slap|slap[ ._-]*fight|velada|influencer",name,re.I)
def parse(e):
    if not eligible(e):return None
    a,b=event_participants(e);stamp=event_stamp(e);eid=e.get("id")
    if not eid or not stamp or not identity(a) or not identity(b) or identity(a)==identity(b):return None
    if any(norm(n) in ("tbd","tba","unknown","winner","loser") for n in (a,b)):return None
    f={"id":str(eid),"event_id":stamp.astimezone(CT).date().isoformat(),"date":stamp.astimezone(CT).date().isoformat(),"fighter_a":display_name(a),"fighter_b":display_name(b),"fighter_a_id":identity(a),"fighter_b_id":identity(b),"fighter_a_market_name":a,"fighter_b_market_name":b,"status":"scheduled","scheduled_time":stamp.isoformat(),"source_date":stamp.astimezone(timezone.utc).date().isoformat()}
    for side,key in (("a","home"),("b","away")):
        raw=e.get(key)
        if isinstance(raw,dict):
            physical={}
            for source,target in (("heightIn","height_in"),("reachIn","reach_in")):
                v=raw.get(source)
                if isinstance(v,(int,float)) and not isinstance(v,bool) and 40<=v<=100:physical[target]=v
            if raw.get("stance") in ("Orthodox","Southpaw","Switch"):physical["stance"]=raw["stance"]
            if physical:f["physical_"+side]=physical
    rounds=e.get("scheduledRounds")
    if type(rounds)==int and 1<=rounds<=12:f["scheduled_rounds"]=rounds
    if isinstance(e.get("weightClass"),str):f["weight_class"]=e["weightClass"]
    if e.get("gender") in ("men","women"):f["gender"]=e["gender"]
    return f
def result(e,f):
    if not f or e.get("status") not in ("settled","finished"):return None
    # Require explicit winner identity or draw; score totals are not boxing outcomes.
    winner=e.get("winner")
    if isinstance(winner,dict):winner=winner.get("name")
    k=norm(winner)
    if k in ("draw","tie"):side="draw"
    elif identity(winner)==f["fighter_a_id"] or k=="home":side="a"
    elif identity(winner)==f["fighter_b_id"] or k=="away":side="b"
    else:return None
    method=norm(e.get("method") or e.get("resultMethod"))
    m="KO/TKO" if method in ("ko","tko","kotko","knockout","technicalknockout") else "Decision" if method in ("decision","points","pts","ud","sd","md","unanimousdecision","splitdecision","majoritydecision") else None
    out={**f,"status":"final","winner":side,"method":m}
    n=f.get("scheduled_rounds")
    rnd=e.get("resultRound")
    clock=e.get("resultTime")
    if type(n)==int and type(rnd)==int and 1<=rnd<=n:
        out["finish_round"]=rnd
    if type(n)==int and type(rnd)==int and 1<=rnd<=n and isinstance(clock,str) and re.fullmatch(r"[0-3]:[0-5][0-9]",clock):
        minute,second=map(int,clock.split(":"))
        # Only use explicit three-minute-round formats; women's bouts may differ.
        length=e.get("roundDurationSeconds")
        if length in (120,180) and minute*60+second<=length:
            out["duration_rounds"]=rnd-1+(minute*60+second)/length
            out["finish_round"]=rnd
    return out
def fresh(name):return {"id":identity(name),"name":name,"rating":1500.,"wins":0,"losses":0,"other":0,"history":[],"stats":{},"physical":{}}
def train(history):
    fighters={};xs=[];ys=[]
    for f in sorted(history,key=lambda x:(x["scheduled_time"],x["id"])):
        a,b=[fighters.setdefault(f["fighter_"+s+"_id"],dict(fresh(f["fighter_"+s]),id=f["fighter_"+s+"_id"])) for s in ("a","b")]
        for side,p in (("a",a),("b",b)):
            p["physical"].update(f.get("physical_"+side,{}))
            if f.get("provider_"+side+"_id"):p["provider_id"]=f["provider_"+side+"_id"]
            if f.get("gender"):p["gender"]=f["gender"]
            if f.get("weight_class"):p["weight_class"]=f["weight_class"]
        if f["winner"] in ("a","b"):
            y=int(f["winner"]=="a");d=(a["rating"]-b["rating"])/400
            if min(len(a["history"]),len(b["history"]))>=3:xs.append([d]);ys.append(y)
            p=1/(1+10**(-d));a["rating"]+=24*(y-p);b["rating"]-=24*(y-p)
        for side,p in (("a",a),("b",b)):
            outcome="D" if f["winner"]=="draw" else "W" if f["winner"]==side else "L"
            p[{"W":"wins","L":"losses","D":"other"}[outcome]]+=1
            p["history"].append({"date":f["date"],"result":outcome,"method":f["method"]})
    weights,status=fit_win_cohort(xs,ys)
    for p in fighters.values():
        h=p["history"];w=p["wins"];ko=sum(x["result"]=="W" and x["method"]=="KO/TKO" for x in h);dec=sum(x["result"]=="W" and x["method"]=="Decision" for x in h)
        p["last_fight"]=h[-1]["date"];p["career_stats"]={"bouts":len(h),"wins":w,"losses":p["losses"],"draws":p["other"],"win_rate":w/len(h),"ko_wins":ko if ko+dec==w else None,"decision_wins":dec if ko+dec==w else None,"last_fight":p["last_fight"]}
        if len(h)<3:p["rating"]=None
    for p in fighters.values():enrich_observed_profile(p)
    return fighters,weights,status
def observed_rate_model(rows):
    """Chronological holdout check for a binary empirical outcome rate."""
    n=len(rows)
    if n<150:return None,{"samples":n,"validated":False}
    cut=int(n*.8);p=(sum(rows[:cut])+1)/(cut+2)
    brier=sum((p-y)**2 for y in rows[cut:])/(n-cut)
    baseline=sum((.5-y)**2 for y in rows[cut:])/(n-cut)
    valid=brier<baseline
    return (sum(rows)+1)/(n+2) if valid else None,{"samples":n,"test_samples":n-cut,"brier":brier,"validated":valid}

def outcome_rates(history):
    h=sorted(history,key=lambda x:(x["scheduled_time"],x["id"]))
    draws,ds=observed_rate_model([int(f["winner"]=="draw") for f in h])
    decisive=[f for f in h if f["winner"] in ("a","b")]
    # Missing methods must not be treated as decisions.
    methods=[f for f in decisive if f.get("method") in ("KO/TKO","Decision")]
    ko,ks=observed_rate_model([int(f["method"]=="KO/TKO") for f in methods]) if decisive and len(methods)/len(decisive)>=.9 else (None,{"validated":False,"reason":"incomplete method coverage"})
    return draws,ko,{"draw":ds,"method":ks}

def project_outcomes(f,draw,ko):
    a=f.get("win_probability_a")
    if a is None:return
    if draw is not None:
        f["draw_probability"]=draw
        f["win_probability_a"]=a*(1-draw)
        f["win_probability_b"]=(1-a)*(1-draw)
        f["win_model_status"]="Unconditional win probabilities; observed draw rate"
    if ko is not None:
        f["method_probabilities"]={f["fighter_"+s]+" by "+m:f["win_probability_"+s]*p for s in ("a","b") for m,p in (("KO/TKO",ko),("Decision",1-ko))}
        f["method_model_status"]="Historical boxing method frequency; conditional on winner"

def enrich_observed_profile(p):
    h=p["history"];s=p["career_stats"]
    streak=0
    for bout in reversed(h):
        if bout["result"]!="W":break
        streak+=1
    s["win_streak"]=streak
    if s.get("ko_wins") is not None and p["wins"]:s["finish_rate"]=s["ko_wins"]/p["wins"]
    p["recent_form"]=h[-5:]
    return p

def duration_models(history):
    groups=defaultdict(list)
    for f in sorted(history,key=lambda x:(x["scheduled_time"],x["id"])):
        n=f.get("scheduled_rounds")
        if n:groups[(n,f.get("gender"))].append(f)
    models={}
    for key,fs in groups.items():
        known=[f for f in fs if f.get("duration_rounds") is not None]
        if len(known)<150 or len(known)<.9*len(fs):continue
        n=key[0]
        for i in range(n):
            line=i+.5
            p,status=observed_rate_model([int(f["duration_rounds"]>line) for f in known])
            if p is not None:models[(key,line)]=p
    return models

def quote_probability(f,kind,pick):
    if kind=="moneyline":
        if pick=="Draw":return f.get("draw_probability")
        if f.get("draw_probability") is None:return None
        for side in ("a","b"):
            if pick==f["fighter_"+side]+" ML":return f.get("win_probability_"+side)
    if kind in ("ko","decision"):return f.get("method_probabilities",{}).get(pick) if f.get("draw_probability") is not None else None
    return None

def quotes(f,item,books):
    return parse_quotes(f,item,books,american=american,bookmaker_items=bookmaker_items,
                        market_name=market_name,market_rows=market_rows,norm=norm)
def read(name,default):
    p=DEST/name
    return json.loads(p.read_text()) if p.exists() else default
def run():
    now=datetime.now(timezone.utc);day=now.astimezone(CT).date().isoformat()
    hist=read("history.json",{})
    if not isinstance(hist,dict):raise ValueError("Invalid restored boxing history")
    catalog=rows(get("leagues",sport="boxing",all="true"))
    leagues={x["slug"] for x in catalog if isinstance(x,dict) and x.get("slug") and eligible({"league":x})}
    if not leagues:raise RuntimeError("No eligible boxing leagues in provider catalog")
    print("Boxing league slugs:",sorted(leagues),flush=True)
    coverage={}
    prior_events=read("events.json",{})
    prior_coverage=prior_events.get("history_coverage",{}) if isinstance(prior_events,dict) else {}
    for slug in sorted(leagues):
        recent=prior_coverage.get(slug)=="ok" or any(f.get("league_slug")==slug for f in hist.values())
        start=max(datetime(2025,12,1,tzinfo=timezone.utc),now-timedelta(days=14 if recent else 365))
        try:
            while start<now:
                end=min(start+timedelta(days=30),now)
                for e in rows(get("historical/events",sport="boxing",league=slug,**{"from":start.isoformat(),"to":end.isoformat()})):
                    if not isinstance(e,dict):continue
                    f=result(e,parse(e))
                    if f and datetime.fromisoformat(f["scheduled_time"])<now:hist[f["id"]]={**f,"league_slug":slug}
                start=end
            coverage[slug]="ok"
        except (RuntimeError,TimeoutError,ValueError) as exc:
            if str(exc).startswith(("HTTP 429:","HTTP 401:","HTTP 403:")):raise
            coverage[slug]="unavailable"
            print("::warning::Boxing history unavailable",slug,type(exc).__name__,flush=True)
    upcoming={}
    for e in rows(get("events",sport="boxing",status="pending",**{"from":now.isoformat(),"to":(now+timedelta(days=60)).isoformat()})):
        f=parse(e)
        if f and e.get("status")=="pending" and datetime.fromisoformat(f["scheduled_time"])>now:upcoming[f["id"]]=f
    # Free-plan results are appended to restored R2 history. The paid
    # /fighters endpoint is not used by this free-plan pipeline.
    ranks,free_status=refresh_free(read,lambda name,payload:save(DEST/name,payload),hist,now)
    hist=normalize_history(hist)
    fighters,weights,status=train(hist.values())
    add_ranked_fighters(fighters,ranks)
    for f in upcoming.values():
        for side in ("a","b"):
            fid=f["fighter_"+side+"_id"]
            profile=fighters.get(fid)
            if profile is None:
                profile={"id":fid,"name":f["fighter_"+side],"rating":None,"wins":None,"losses":None,"other":None,"history":[],"stats":{},"physical":{}}
                fighters[fid]=profile
            if f.get("gender"):profile.setdefault("gender",f["gender"])
            if f.get("weight_class"):profile.setdefault("weight_class",f["weight_class"])
            profile["physical"].update(f.get("physical_"+side,{}))
        a,b=[fighters[f["fighter_"+side+"_id"]] for side in ("a","b")]
        if not f.get("gender") and a.get("gender") and a["gender"]==b.get("gender"):f["gender"]=a["gender"]
    status["free_data"]=free_status
    print("Boxing free data:",free_status,flush=True)
    if not hist:print("::warning::No verified boxing results available; Alpha projections remain untrained",flush=True)
    draw,ko,outcome_status=outcome_rates(hist.values())
    status["outcomes"]=outcome_status
    method_model,method_status=train_methods(hist.values())
    status["outcomes"]["individualized_method"]=method_status
    rounds=fit_rounds(hist.values())
    duration=fit_durations(hist.values(),observed_rate_model)
    status["outcomes"]["round_cohorts"]=len(rounds)
    status["outcomes"]["duration_cohorts"]=len(duration)
    books=configured_books()
    snapshots=fetch_many(upcoming,lambda eid:get("odds",eventId=eid,bookmakers=",".join(books)),lambda ids:get("odds/multi",eventIds=",".join(ids),bookmakers=",".join(books)),workers=2) if upcoming else {}
    snapshots,market_status=recover_boxing_markets(upcoming,snapshots,books,get,bookmaker_items,market_name,market_rows,norm)
    status["market_recovery"]=market_status
    cards=defaultdict(list)
    archive=read("archive.json",{})
    for f in upcoming.values():
        p=[fighters.get(f["fighter_"+s+"_id"]) for s in ("a","b")]
        for side,profile in zip(("a","b"),p):
            if profile:profile["physical"].update(f.get("physical_"+side,{}))
        f["comparison"]=p
        if weights is not None and all(x and x["rating"] is not None for x in p):
            from scipy.special import expit
            win=float(expit(np.asarray([(p[0]["rating"]-p[1]["rating"])/400])@weights))
            f.update(win_probability_a=win,win_probability_b=1-win,win_model_status="Conditional on decisive result")
        project_methods(f,draw,ko,method_model)
        project_timing(f,rounds,duration)
        f["markets"]=quotes(f,snapshots.get(f["id"],{}),books)
        consensus=market_consensus(f,f["markets"])
        if consensus:f["market_win_probabilities"]=consensus
        cards[f["date"]].append(f);archive[f["id"]]=f
    previous=defaultdict(list)
    for gid,f in archive.items():
        if gid in hist:previous[f["date"]].append({**f,"status":"final","winner":hist[gid]["winner"]})
        else:
            pair={identity(f.get("fighter_a")),identity(f.get("fighter_b"))}
            matches=[r for r in hist.values() if gid in r.get("source_event_ids",[]) or (r.get("source_date")==f.get("source_date") and {identity(r["fighter_a"]),identity(r["fighter_b"])}==pair)]
            if len(matches)!=1:continue
            r=matches[0]
            winner=r["winner"]
            if winner in ("a","b"):
                name=identity(r["fighter_"+winner]);winner="a" if name==identity(f["fighter_a"]) else "b" if name==identity(f["fighter_b"]) else None
            if winner in ("a","b","draw"):previous[f["date"]].append({**f,"status":"final","winner":winner})
    def events(groups):return [{"id":d,"name":"International Boxing · "+d,"date":d,"fights":sorted(fs,key=lambda f:f["scheduled_time"])} for d,fs in sorted(groups.items())]
    stamp=now.isoformat()
    for name,payload in (("history.json",hist),("archive.json",archive),("events.json",{"updated_at":stamp,"events":events(cards),"model":status,"history_coverage":coverage}),("previous.json",{"events":events(previous)}),("fighters.json",{"fighters":list(fighters.values())}),("rankings.json",{"rankings":[p for p in fighters.values() if p["rating"] is not None]})):
        save(DEST/name,payload)
    print("Boxing verified history",len(hist),"upcoming",len(upcoming),"model",status,flush=True)
if __name__=="__main__":run()
