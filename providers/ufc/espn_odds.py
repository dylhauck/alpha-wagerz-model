"""Keyless ESPN core odds fallback. Never infer corner order or fabricate lines."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import math
import requests
from providers.ufc.markets import same_name
from providers.ufc.market_outcomes import parse_market
from providers.ufc.markets import norm

BASE="https://sports.core.api.espn.com/v2/sports/mma/leagues/ufc/events"

def price(v):
    if isinstance(v,dict):
        v=v.get("american",v.get("displayValue"))
    if isinstance(v,bool):return None
    try:x=float(v)
    except (TypeError,ValueError):return None
    return int(x) if math.isfinite(x) and abs(x)>=100 and x.is_integer() else None

def parse_espn(fight,payload,a_home,source):
    if not isinstance(payload,dict):return []
    out=[]
    for item in payload.get("items",[]):
        if not isinstance(item,dict):continue
        provider=item.get("provider") or {}
        book=provider.get("name") or provider.get("displayName")
        if not book:continue
        home=item.get("homeTeamOdds") or {}
        away=item.get("awayTeamOdds") or {}
        draw=item.get("drawOdds") or {}
        if not isinstance(home,dict) or not isinstance(away,dict):continue
        hp,ap=price(home.get("moneyLine")),price(away.get("moneyLine"))
        if hp is not None and ap is not None and not (isinstance(draw,dict) and price(draw.get("moneyLine")) is not None):
            for side,p in (("a",hp if a_home else ap),("b",ap if a_home else hp)):
                out.append({"type":"moneyline","pick":fight["fighter_"+side]+" ML","odds":p,
                    "probability":fight.get("win_probability_"+side),"bookmaker":book,"source":source})
        # MMA totals are rounds, not points. Only accept a valid half-round
        # line within the independently confirmed scheduled bout length.
        over,under=price(item.get("overOdds")),price(item.get("underOdds"))
        if over is not None and under is not None:
            quotes=parse_market(fight,"totalrounds",{"hdp":item.get("overUnder"),
                "over":over,"under":under},book,norm,a_home)
            out.extend(dict(q,source=source) for q in quotes)
    return out

def find_bout(fight,card,events):
    matches=[]
    day=datetime.fromisoformat(card["date"]).date()
    for e in events:
        if not str(e.get("name","")).startswith("UFC"):continue
        try:
            stamp=datetime.fromisoformat(e["date"].replace("Z","+00:00"))
            if abs((stamp.date()-day).days)>1:continue
        except (KeyError,TypeError,ValueError):continue
        for b in e.get("competitions",[]):
            status=b.get("status",{}).get("type",{})
            if status.get("state")!="pre" or status.get("name") in ("STATUS_CANCELED","STATUS_CANCELLED","STATUS_POSTPONED","STATUS_SUSPENDED"):continue
            competitors=b.get("competitors",[])
            if len(competitors)!=2:continue
            names={}
            for c in competitors:
                side=c.get("homeAway")
                athlete=c.get("athlete") or {}
                if side in ("home","away"):
                    names[side]=athlete.get("fullName") or athlete.get("displayName") or c.get("displayName") or ""
            if set(names)!={"home","away"}:continue
            direct=same_name(fight["fighter_a"],names["home"]) and same_name(fight["fighter_b"],names["away"])
            reverse=same_name(fight["fighter_b"],names["home"]) and same_name(fight["fighter_a"],names["away"])
            if direct==reverse:continue
            eid,bid=str(e.get("id","")),str(b.get("id",""))
            if eid.isdigit() and bid.isdigit():matches.append((eid,bid,direct))
    return matches[0] if len(matches)==1 else None

def supplement(cards,events,quotes,diagnostics):
    tasks=[]
    for card in cards[:2]:
        for f in card["fights"]:
            if f.get("status")!="scheduled":continue
            existing={q["type"] for q in quotes.get(f["id"],[])}
            if {"moneyline","total"}<=existing:continue
            match=find_bout(f,card,events)
            if match:tasks.append((f,existing,match))
    def fetch(task):
        f,existing,(eid,bid,a_home)=task
        url=f"{BASE}/{eid}/competitions/{bid}/odds"
        try:
            r=requests.get(url,params={"lang":"en","region":"us"},timeout=(3,6))
            r.raise_for_status()
            return f["id"],[q for q in parse_espn(f,r.json(),a_home,url) if q["type"] not in existing],"ok"
        except (requests.RequestException,ValueError,TypeError) as exc:
            return f["id"],[],type(exc).__name__
    errors={}
    count=0
    with ThreadPoolExecutor(max_workers=6) as pool:
        for fid,rows,status in pool.map(fetch,tasks):
            if rows:
                quotes.setdefault(fid,[]).extend(rows)
                count+=1
            if status!="ok":errors[status]=errors.get(status,0)+1
    diagnostics["espn_fallback"]={"requested":len(tasks),"quoted_fights":count,"errors":errors}
    print("UFC ESPN odds fallback:",diagnostics["espn_fallback"],flush=True)
    return quotes
