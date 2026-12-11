"""Free-plan Boxing Data API: daily results, current rankings and fighter identity.
No paid fighter endpoint is called. Historical records accumulate in the R2 feed.
"""
from datetime import datetime, timedelta, timezone
from collections import defaultdict
from zoneinfo import ZoneInfo
import os
import re
import time
import unicodedata
import requests

BASE = "https://api.boxingapi.net/v1"
CT = ZoneInfo("America/Chicago")
BODIES = ("wbc", "wba", "ibf", "wbo")
METHODS = {"KO":"KO/TKO","TKO":"KO/TKO","UD":"Decision","SD":"Decision","MD":"Decision","PTS":"Decision"}

def display_name(value):
    value = str(value or "").strip()
    if value.count(",") == 1:
        last, first = (x.strip() for x in value.split(","))
        if last and first:
            return first + " " + last
    return value

def identity(value):
    value = unicodedata.normalize("NFKD", display_name(value).casefold())
    return "".join(c for c in value if c.isalnum() and not unicodedata.combining(c))

def number(value):
    if isinstance(value,bool):return None
    try:
        n = int(str(value))
        return n if 1 <= n <= 12 else None
    except (ValueError,TypeError):
        return None

def parse_result(row):
    if not isinstance(row,dict) or row.get("kind")!="professional" or row.get("status")!="completed" or row.get("disputed") is not False:
        return None
    if row.get("outcome") not in ("win","draw") or not isinstance(row.get("id"),str):
        return None
    a,b = row.get("a"),row.get("b")
    if not all(isinstance(p,dict) and isinstance(p.get("id"),str) and identity(p.get("name")) for p in (a,b)):
        return None
    if a["id"]==b["id"] or identity(a["name"])==identity(b["name"]):return None
    winner = row.get("winner")
    if row["outcome"]=="draw":
        if winner is not None:return None
        side="draw"
    elif isinstance(winner,dict) and winner.get("id") in (a["id"],b["id"]):
        side="a" if winner["id"]==a["id"] else "b"
    else:return None
    try:
        date=datetime.strptime(row["date"],"%Y-%m-%d").replace(tzinfo=timezone.utc)
    except (KeyError,TypeError,ValueError):
        return None
    stamp=date
    clock=row.get("start_time_utc")
    precision="date"
    if isinstance(clock,str) and re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d",clock):
        h,m=map(int,clock.split(":"))
        stamp=date.replace(hour=h,minute=m)
        precision="minute"
    day=stamp.astimezone(CT).date().isoformat() if precision=="minute" else date.date().isoformat()
    out={"id":"boxingapi:"+row["id"],"date":day,"event_id":day,"scheduled_time":stamp.isoformat(),
         "time_precision":precision,"source_date":row["date"],"source":"Boxing Data API",
         "status":"final","winner":side,"method":METHODS.get(row.get("method")),
         "fighter_a":display_name(a["name"]),"fighter_b":display_name(b["name"]),
         "fighter_a_id":identity(a["name"]),"fighter_b_id":identity(b["name"]),
         "provider_a_id":a["id"],"provider_b_id":b["id"]}
    if type(row.get("women")) is bool:out["gender"]="women" if row["women"] else "men"
    if isinstance(row.get("weight"),str) and row["weight"]:out["weight_class"]=row["weight"]
    n,r=number(row.get("rounds_scheduled")),number(row.get("round"))
    if n:
        out["scheduled_rounds"]=n
        if r and r<=n:out["finish_round"]=r
        # Explicit final-round decisions only. No inferred KO clock or round length.
        if r==n and out["method"]=="Decision" and row.get("method") in ("UD","SD","MD","PTS"):out["duration_rounds"]=float(n)
    return out

class FreeClient:
    def __init__(self,key,budget=40):
        self.key=key
        self.remaining=budget
        self.last=None
    def pages(self,path,**params):
        out=[]
        for page in range(1,41):
            if self.remaining<=0:raise RuntimeError("free call budget exhausted")
            if self.last is not None:time.sleep(max(0,6.2-(time.monotonic()-self.last)))
            self.last=time.monotonic()
            self.remaining-=1
            r=requests.get(BASE+path,headers={"Authorization":"Bearer "+self.key},
                           params={**params,"page":page,"per_page":50},timeout=(5,20))
            r.raise_for_status()
            data=r.json()
            if not isinstance(data.get("data"),list):raise ValueError("invalid boxing list")
            out.extend(data["data"])
            if not data.get("meta",{}).get("next_page"):return out
        raise RuntimeError("boxing pagination incomplete")

def parse_rankings(groups,body,women):
    rows=[]
    for group in groups:
        if not isinstance(group,dict) or group.get("body")!=body or group.get("women") is not women:continue
        division,month=group.get("division"),group.get("month")
        if not isinstance(division,str) or not isinstance(month,str):continue
        entries=group.get("entries") or []
        if not isinstance(entries,list):continue
        champion=group.get("champion")
        if isinstance(champion,dict):entries=[dict(champion,rank=0)]+entries
        for e in entries:
            if not isinstance(e,dict) or not identity(e.get("name")) or not isinstance(e.get("id"),str) or type(e.get("rank")) is not int or e["rank"]<0:continue
            rows.append({"body":body.upper(),"gender":"women" if women else "men",
                         "division":("Women's " if women else "Men's ")+division.replace("-"," ").title(),
                         "rank":e["rank"],"name":display_name(e["name"]),"provider_id":e["id"],"month":month,
                         "url":"https://boxingapi.net/rankings","source":"Boxing Data API sanctioning-body list"})
    return rows

def refresh_free(read,save,history,now):
    """Collect both accessible days on each run within the daily call budget.
    Never clear a previous nonempty ranking list."""
    state=read("official_rankings.json",{"rankings":[]})
    if not isinstance(state,dict):state={"rankings":[]}
    ranks=state.get("rankings") or []
    checked=state.get("free_checked") or {}
    today=now.date().isoformat()
    key=os.environ.get("BOXING_DATA_API_KEY")
    report={"source":"Boxing Data API free","results_added":0,"ranking_rows":len(ranks)}
    if not key:
        report["status"]="missing_key"
        return ranks,report
    spent=state.get("free_calls",0) if state.get("free_date")==today else 0
    if type(spent) is not int or spent<0:spent=0
    budget=max(0,40-spent)
    client=FreeClient(key,budget)
    for path,day in (("/results/yesterday",(now-timedelta(days=1)).date().isoformat()),("/results/today",today)):
        # Yesterday may be revised or reported late. Refresh both accessible days.
        try:
            raw=client.pages(path,kind="professional")
            accepted=0
            for row in raw:
                f=parse_result(row)
                if not f or f["source_date"]!=day:
                    if isinstance(row,dict) and row.get("date")==day and isinstance(row.get("id"),str) and (row.get("disputed") is True or row.get("outcome")=="nc"):
                        history.pop("boxingapi:"+row["id"],None)
                    continue
                if f["id"] not in history:report["results_added"]+=1
                history[f["id"]]=f
                accepted+=1
            checked[path]=today
            report[path]={"received":len(raw),"accepted":accepted}
        except (requests.RequestException,ValueError,RuntimeError) as exc:
            report[path]=getattr(getattr(exc,"response",None),"status_code",None) or type(exc).__name__
    for body in BODIES:
        for women in (False,True):
            k=body+":"+str(women)
            if checked.get(k)==today:continue
            try:
                fresh=parse_rankings(client.pages("/rankings",body=body,women=str(women).lower()),body,women)
                if fresh:
                    ranks=[r for r in ranks if not (r.get("body")==body.upper() and r.get("gender")==("women" if women else "men"))]+fresh
                # Empty body/gender list can legitimately mean no ranking publication.
                checked[k]=today
            except (requests.RequestException,ValueError,RuntimeError) as exc:
                report[k]=getattr(getattr(exc,"response",None),"status_code",None) or type(exc).__name__
    save("official_rankings.json",{"rankings":ranks,"free_checked":checked,"free_date":today,"free_calls":spent+budget-client.remaining})
    report["ranking_rows"]=len(ranks)
    report["status"]="partial" if any(isinstance(v,(int,str)) for k,v in report.items() if k.startswith("/") or ":" in k) else "ok"
    report["calls_today"]=spent+budget-client.remaining
    return ranks,report

def normalize_history(history):
    """Deduplicate the same pair/day across feeds only when the match is unique.
    Prefer dedicated boxing results, retain ambiguous same-day bouts separately."""
    groups=defaultdict(list)
    known=defaultdict(set)
    for f in history.values():
        if not isinstance(f,dict):continue
        for side in ("a","b"):
            pid=f.get("provider_"+side+"_id")
            if pid:known[identity(f.get("fighter_"+side))].add(pid)
    for f in history.values():
        if not isinstance(f,dict):continue
        for side in ("a","b"):
            name=display_name(f.get("fighter_"+side))
            if not identity(name):break
            f["fighter_"+side]=name
            fid=identity(name)
            # Do not join two different licensed IDs with identical names.
            if len(known[fid])>1:
                pid=f.get("provider_"+side+"_id")
                if not pid:break
                fid="boxingapi:"+pid
            f["fighter_"+side+"_id"]=fid
        else:
            pair=tuple(sorted((f["fighter_a_id"],f["fighter_b_id"])))
            if pair[0]==pair[1]:continue
            groups[(f.get("source_date") or f.get("date"),pair)].append(f)
    out={}
    for fs in groups.values():
        licensed=[f for f in fs if f.get("source")=="Boxing Data API"]
        other=[f for f in fs if f.get("source")!="Boxing Data API"]
        if licensed and other:
            if len(licensed)==len(other)==1:
                licensed[0]["source_event_ids"]=sorted(set(licensed[0].get("source_event_ids",[])+[other[0]["id"]]))
            fs=licensed
        for f in fs:out[f["id"]]=f
    return out

def add_ranked_fighters(fighters,ranks):
    """Rankings establish identity/division, not career record or Alpha rating."""
    groups=defaultdict(list)
    for r in ranks:
        if identity(r.get("name")):groups[identity(r["name"])].append(r)
    for fid,rs in groups.items():
        if len({r.get("provider_id") for r in rs})!=1:continue
        row=fighters.setdefault(fid,{"id":fid,"name":display_name(rs[0]["name"]),"rating":None,
                                     "wins":None,"losses":None,"other":None,"history":[],"stats":{},"physical":{}})
        genders={r.get("gender") for r in rs}
        if len(genders)==1 and next(iter(genders)) in ("men","women"):row.setdefault("gender",next(iter(genders)))
        divisions={r["division"] for r in rs if r.get("division") and "pound" not in r["division"].lower()}
        if len(divisions)==1:row.setdefault("weight_class",next(iter(divisions)))
        if row.get("provider_id") not in (None,rs[0]["provider_id"]):continue
        row["official_rankings"]=[{"body":r["body"],"rank":r["rank"],"division":r["division"],"month":r["month"]} for r in rs]
        row["provider_id"]=rs[0]["provider_id"]
