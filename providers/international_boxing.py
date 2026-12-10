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
DEST=Path(__file__).resolve().parents[2]/"alpha-wagerz-web/public/data/international/boxing"
CT=ZoneInfo("America/Chicago")
def eligible(e):
    league=e.get("league") or {}
    name=str(league.get("name",""))+" "+str(league.get("slug","")) if isinstance(league,dict) else str(league)
    return bool(name.strip()) and not excluded_age_or_amateur(name) and not re.search(r"virtual|esport|simulat|bare.knuckle|kickbox|muay.thai|exhibition|celebrity|amateur",name,re.I)
def parse(e):
    if not eligible(e):return None
    a,b=event_participants(e);stamp=event_stamp(e);eid=e.get("id")
    if not eid or not stamp or not a or not b or norm(a)==norm(b):return None
    if any(norm(n) in ("tbd","tba","unknown","winner","loser") for n in (a,b)):return None
    f={"id":str(eid),"event_id":stamp.astimezone(CT).date().isoformat(),"date":stamp.astimezone(CT).date().isoformat(),"fighter_a":a,"fighter_b":b,"fighter_a_id":norm(a),"fighter_b_id":norm(b),"status":"scheduled","scheduled_time":stamp.isoformat()}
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
    elif k==f["fighter_a_id"] or k=="home":side="a"
    elif k==f["fighter_b_id"] or k=="away":side="b"
    else:return None
    method=norm(e.get("method") or e.get("resultMethod"))
    m="KO/TKO" if method in ("ko","tko","kotko","knockout","technicalknockout") else "Decision" if method in ("decision","points","unanimousdecision","splitdecision","majoritydecision") else None
    return {**f,"status":"final","winner":side,"method":m}
def fresh(name):return {"id":norm(name),"name":name,"rating":1500.,"wins":0,"losses":0,"other":0,"history":[],"stats":{},"physical":{}}
def train(history):
    fighters={};xs=[];ys=[]
    for f in sorted(history,key=lambda x:(x["scheduled_time"],x["id"])):
        a,b=[fighters.setdefault(f["fighter_"+s+"_id"],fresh(f["fighter_"+s])) for s in ("a","b")]
        for p in (a,b):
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
    return fighters,weights,status
def quotes(f,item,books):
    out=[]
    if str(item.get("id",item.get("eventId","")))!=f["id"]:return out
    for book,markets in bookmaker_items(item,books):
        for market in markets:
            k=norm(market_name(market))
            for row in market_rows(market):
                def add(kind,pick,v,p=None):
                    price=american(v)
                    if price is not None and abs(price)>=100:out.append({"type":kind,"pick":pick,"odds":price,"probability":p,"bookmaker":book})
                if k in ("ml","moneyline","fightwinner","matchwinner"):
                    # Draw settlement is not interchangeable with two-way win odds.
                    draw=american(row.get("draw"))
                    add("moneyline",f["fighter_a"],row.get("home"),None)
                    add("moneyline",f["fighter_b"],row.get("away"),None)
                    if draw is not None:add("moneyline","Draw",row.get("draw"))
                elif k in ("totalrounds","roundtotal","total","totals"):
                    try:line=float(row.get("hdp",row.get("line")))
                    except (TypeError,ValueError):continue
                    if not math.isfinite(line) or not 0<line<=12:continue
                    add("total","Over "+str(line)+" rounds",row.get("over"));add("total","Under "+str(line)+" rounds",row.get("under"))
    return out
def read(name,default):
    p=DEST/name
    return json.loads(p.read_text()) if p.exists() else default
def run():
    now=datetime.now(timezone.utc);day=now.astimezone(CT).date().isoformat()
    hist=read("history.json",{})
    catalog=rows(get("leagues",sport="boxing",all="true"))
    leagues={x["slug"] for x in catalog if isinstance(x,dict) and x.get("slug") and eligible({"league":x})}
    if not leagues:raise RuntimeError("No eligible boxing leagues in provider catalog")
    print("Boxing league slugs:",sorted(leagues),flush=True)
    coverage={}
    for slug in sorted(leagues):
        start=max(datetime(2025,12,1,tzinfo=timezone.utc),now-timedelta(days=14 if any(f.get("league_slug")==slug for f in hist.values()) else 365))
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
    fighters,weights,status=train(hist.values())
    books=configured_books()
    snapshots=fetch_many(upcoming,lambda eid:get("odds",eventId=eid,bookmakers=",".join(books)),lambda ids:get("odds/multi",eventIds=",".join(ids),bookmakers=",".join(books)),workers=2) if upcoming else {}
    cards=defaultdict(list)
    archive=read("archive.json",{})
    for f in upcoming.values():
        p=[fighters.get(f["fighter_"+s+"_id"]) for s in ("a","b")]
        f["comparison"]=p
        if weights is not None and all(x and x["rating"] is not None for x in p):
            from scipy.special import expit
            win=float(expit(np.asarray([(p[0]["rating"]-p[1]["rating"])/400])@weights))
            f.update(win_probability_a=win,win_probability_b=1-win,win_model_status="Conditional on decisive result")
        f["markets"]=quotes(f,snapshots.get(f["id"],{}),books)
        cards[f["date"]].append(f);archive[f["id"]]=f
    previous=defaultdict(list)
    for gid,f in archive.items():
        if gid in hist:previous[f["date"]].append({**f,"status":"final","winner":hist[gid]["winner"]})
    def events(groups):return [{"id":d,"name":"International Boxing · "+d,"date":d,"fights":sorted(fs,key=lambda f:f["scheduled_time"])} for d,fs in sorted(groups.items())]
    stamp=now.isoformat()
    for name,payload in (("history.json",hist),("archive.json",archive),("events.json",{"updated_at":stamp,"events":events(cards),"model":status,"history_coverage":coverage}),("previous.json",{"events":events(previous)}),("fighters.json",{"fighters":list(fighters.values())}),("rankings.json",{"rankings":[p for p in fighters.values() if p["rating"] is not None]})):
        save(DEST/name,payload)
    print("Boxing verified history",len(hist),"upcoming",len(upcoming),"model",status,flush=True)
if __name__=="__main__":run()
