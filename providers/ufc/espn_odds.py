"""Keyless ESPN core odds fallback. Never infer corner order or fabricate lines."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import math
import json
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
        if a_home is not None and hp is not None and ap is not None and not (isinstance(draw,dict) and price(draw.get("moneyLine")) is not None):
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

def find_identity(fight,card,events):
    """A verified pair does not require a home/away label (MMA has corners)."""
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
            if not (status.get("state")=="pre" or status.get("name")=="STATUS_SCHEDULED") or status.get("name") in ("STATUS_CANCELED","STATUS_CANCELLED","STATUS_POSTPONED","STATUS_SUSPENDED"):continue
            competitors=b.get("competitors",[])
            if len(competitors)!=2:continue
            names=[]
            for c in competitors:
                athlete=c.get("athlete") or {}
                names.append(athlete.get("fullName") or athlete.get("displayName") or c.get("displayName") or "")
            direct=same_name(fight["fighter_a"],names[0]) and same_name(fight["fighter_b"],names[1])
            reverse=same_name(fight["fighter_b"],names[0]) and same_name(fight["fighter_a"],names[1])
            if direct==reverse:continue
            eid,bid=str(e.get("id","")),str(b.get("id",""))
            if not eid.isdigit() or not bid.isdigit():continue
            sides=[c.get("homeAway") for c in competitors]
            a_home=(sides[0 if direct else 1]=="home") if set(sides)=={"home","away"} else None
            matches.append((eid,bid,a_home))
    return matches[0] if len(matches)==1 else None


def find_bout(fight,card,events):
    """Legacy oriented match; never assume list order for directional quotes."""
    match=find_identity(fight,card,events)
    return match if match and match[2] is not None else None


def supplement(cards,events,quotes,diagnostics):
    tasks=[]
    for card in cards[:2]:
        for f in card["fights"]:
            if f.get("status")!="scheduled":continue
            existing={q["type"] for q in quotes.get(f["id"],[])}
            if {"moneyline","total"}<=existing:continue
            match=find_identity(f,card,events)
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
    diagnostics["espn_fallback"]={"requested":len(tasks),"explicitly_oriented":sum(m[2] is not None for _,_,m in tasks),"quoted_fights":count,"errors":errors}
    print("UFC ESPN odds fallback:",diagnostics["espn_fallback"],flush=True)
    return quotes

def parse_fightcenter(fight,match,source):
    """Read the published card's named fighter prices, not the model values."""
    people=[match.get("hme") or {},match.get("awy") or {}]
    def name(p):
        return p.get("dspNm") or " ".join(str(p.get(k) or "") for k in ("frstNm","lstNm")).strip()
    direct=same_name(fight["fighter_a"],name(people[0])) and same_name(fight["fighter_b"],name(people[1]))
    reverse=same_name(fight["fighter_b"],name(people[0])) and same_name(fight["fighter_a"],name(people[1]))
    if direct==reverse:return []
    if not direct:people.reverse()
    out=[]
    for side,p in zip(("a","b"),people):
        bets=p.get("bets") or {}
        book=(bets.get("provider") or {}).get("name")
        if not book:continue
        for entry in bets.get("odds",[]):
            if not isinstance(entry,dict):continue
            values=entry.get("values") or []
            if len(values)!=1 or not isinstance(values[0],dict):continue
            odds=price(values[0].get("odds"))
            if odds is None:continue
            kind=norm(entry.get("abbreviation") or entry.get("displayName"))
            name_=fight["fighter_"+side]
            if kind=="ml":
                market,pick,prob="moneyline",name_+" ML",fight.get("win_probability_"+side)
            elif kind in ("ko","kotko","kotkodq","sub","pts"):
                method={"ko":"KO/TKO","kotko":"KO/TKO","kotkodq":"KO/TKO/DQ","sub":"Submission","pts":"Decision"}[kind]
                market={"KO/TKO":"ko","KO/TKO/DQ":"ko","Submission":"submission","Decision":"decision"}[method]
                pick=name_+" by "+method
                # DQ-inclusive settlement differs from our KO/TKO model.
                prob=(fight.get("method_probabilities") or {}).get(pick)
            else:continue
            out.append({"type":market,"pick":pick,"odds":odds,"probability":prob,"bookmaker":book,"source":source})
    return out

def supplement_methods(cards,events,quotes,diagnostics):
    """One public card-page request per slate; missing prices stay missing."""
    count=0
    requested=0
    errors={}
    for card in cards[:2]:
        pending=[]
        for f in card["fights"]:
            if f.get("status")!="scheduled":continue
            existing={q["type"] for q in quotes.get(f["id"],[])}
            if {"moneyline","ko","submission","decision"}<=existing:continue
            match=find_identity(f,card,events)
            if match:pending.append((f,existing,match))
        requested+=len(pending)
        for eid in sorted({m[0] for _,_,m in pending}):
            url="https://www.espn.com/mma/fightcenter/_/id/"+eid+"/league/ufc"
            try:
                response=requests.get(url,timeout=(3,7))
                response.raise_for_status()
                import re
                marker=re.search(r"window\[\s*[\'\"]__espnfitt__[\'\"]\s*\]\s*=\s*",response.text)
                if not marker:
                    errors[eid]="card_payload_unavailable"
                    continue
                data,_=json.JSONDecoder().raw_decode(response.text[marker.end():].lstrip())
                segments=data.get("page",{}).get("content",{}).get("gamepackage",{}).get("cardSegs",[])
                matches=[m for seg in segments for m in seg.get("mtchs",[])]
                for f,existing,(event_id,bid,_) in pending:
                    if event_id!=eid:continue
                    # The scoreboard already established that this bout is scheduled.
                    # The card page can omit status or encode it differently; reject
                    # explicit live/final/cancelled states and re-check both names.
                    def active_match(m):
                        status=m.get("status") or {}
                        if not isinstance(status,dict):return False
                        state=status.get("state") or (status.get("type") or {}).get("state")
                        name=str(status.get("name") or (status.get("type") or {}).get("name") or "").upper()
                        return str(m.get("id"))==bid and state not in ("in","post") and not any(x in name for x in ("CANCEL","POSTPON","SUSPEND"))
                    exact=[m for m in matches if active_match(m)]
                    if len(exact)!=1:continue
                    new=[q for q in parse_fightcenter(f,exact[0],url) if q["type"] not in existing]
                    if new:
                        quotes.setdefault(f["id"],[]).extend(new)
                        count+=1
            except (requests.RequestException,ValueError,TypeError,AttributeError) as exc:
                errors[eid]=type(exc).__name__
    diagnostics["espn_card_fallback"]={"requested_fights":requested,"quoted_fights":count,"errors":errors}
    print("UFC ESPN card odds fallback:",diagnostics["espn_card_fallback"],flush=True)
    return quotes
