"""Bulk historical bootstrap from UFCStats-derived CSV snapshots.

Exact unique names link to UFCStats IDs; ambiguous names are excluded.
Incremental live collection remains the authoritative source for current cards.
"""
import csv
import io
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import requests
from providers.ufc.collect import CACHE, read, write, identifier

BASE="https://raw.githubusercontent.com/Greco1899/scrape_ufc_stats/main/"

def download(name):
    r=requests.get(BASE+name,timeout=(5,20))
    r.raise_for_status()
    return list(csv.DictReader(io.StringIO(r.text)))

DIVISION_LIMITS = {"strawweight":115,"flyweight":125,"bantamweight":135,"featherweight":145,
                   "lightweight":155,"welterweight":170,"middleweight":185,"light heavyweight":205,"heavyweight":265}

def division_limit(value):
    match=re.search(r"\b(light heavyweight|strawweight|flyweight|bantamweight|featherweight|lightweight|welterweight|middleweight|heavyweight)\b",str(value or "").lower())
    return DIVISION_LIMITS.get(match.group(0)) if match else None

def unique_fighter_id(candidates, weights, division):
    if len(candidates)==1:return next(iter(candidates))
    # Same-name fighters are disambiguated only when the source's listed
    # weight uniquely matches the bout's named division.
    limit=division_limit(division)
    matches=[fid for fid in candidates if limit is not None and weights.get(fid)==limit]
    return matches[0] if len(matches)==1 else None

def parse_count(value):
    """Accept integer-valued CSV floats (e.g. 0.0), not missing or fractional counts."""
    token = str(value).strip().split()
    if not token or not re.fullmatch(r"\d+(?:\.0+)?", token[0]):
        raise ValueError("Invalid fight statistic")
    return int(token[0].split(".")[0])

def bulk_history():
    cache=CACHE/"bulk_history_v4.json"
    old=read(cache,{})
    fallback=old or read(CACHE/"bulk_history_v3.json",{}) or read(CACHE/"bulk_history_v2.json",{})
    try:
        if (datetime.now(timezone.utc)-datetime.fromisoformat(old["updated_at"])).days<3:
            return old["events"]
    except (KeyError,ValueError,TypeError):pass
    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            events,results,stats,people=pool.map(download,["ufc_event_details.csv","ufc_fight_results.csv","ufc_fight_stats.csv","ufc_fighter_tott.csv"])
        names=defaultdict(set)
        weights={}
        for row in people:
            if row.get("FIGHTER") and row.get("URL"):
                fid=identifier(row["URL"])
                names[row["FIGHTER"].strip().casefold()].add(fid)
                weight=re.match(r"^\s*(\d+)\s*lbs",row.get("WEIGHT",""),re.I)
                if weight:weights[fid]=int(weight[1])
        event_map={}
        for row in events:
            try:
                day=datetime.strptime(row["DATE"].strip(),"%B %d, %Y").date().isoformat()
                if row.get("URL") and row.get("EVENT"):event_map[row["EVENT"].strip()]=(identifier(row["URL"]),day)
            except (ValueError,KeyError,AttributeError):continue
        stat_map=defaultdict(dict)
        for row in stats:
            if row.get("ROUND","").strip().lower() not in ("round 1","round 2","round 3","round 4","round 5","1","2","3","4","5"):continue
            key=(row["EVENT"].strip(),tuple(sorted(n.strip().casefold() for n in re.split(r"\s+vs\.?\s+",row["BOUT"].strip(),flags=re.I))),row["FIGHTER"].strip().casefold())
            stat_map[key][row["ROUND"].strip().lower().replace("round ","")]=row
        out=defaultdict(list)
        seen=set()
        today=datetime.now(timezone.utc).date().isoformat()
        for row in results:
            pair=re.split(r"\s+vs\.?\s+",row.get("BOUT","").strip(),flags=re.I)
            event_name=row.get("EVENT","").strip()
            if len(pair)!=2 or event_name not in event_map or not row.get("URL"):continue
            a,b=[unique_fighter_id(names[n.strip().casefold()],weights,row.get("WEIGHTCLASS")) for n in pair]
            if not a or not b:continue
            if a==b:continue
            eid,day=event_map[event_name]
            fid=identifier(row["URL"])
            if fid in seen or day>=today:continue
            seen.add(fid)
            outcome=re.sub(r"\s+","",row.get("OUTCOME","").lower())
            fmt=re.match(r"^([35])\s*Rnd\s*\((5-5-5(?:-5-5)?)\)",row.get("TIME FORMAT",""))
            f={"id":fid,"event_id":eid,"date":day,"status":"completed","fighter_a":pair[0],"fighter_b":pair[1],
               "fighter_a_id":a,"fighter_b_id":b,"weight_class":row.get("WEIGHTCLASS"),"method":row.get("METHOD"),
               "round":row.get("ROUND"),"time":row.get("TIME"),"outcome":outcome,"winner_id":a if outcome=="w/l" else b if outcome=="l/w" else None}
            if fmt and len(fmt[2].split("-"))==int(fmt[1]):f["scheduled_rounds"]=int(fmt[1])
            # Orient aggregate points by the majority of judges, not corner order.
            # A split-decision winner may have fewer aggregate points.
            if "dec" in str(f["method"]).lower():
                scores=re.findall(r"\b(\d{2})\s*-\s*(\d{2})\b",row.get("DETAILS",""))
                if len(scores)==3:
                    deltas=[int(x)-int(y) for x,y in scores]
                    positive=sum(d>0 for d in deltas)
                    negative=sum(d<0 for d in deltas)
                    if max(positive,negative)>=2:
                        f["decision_margin"]=sum(deltas)*(1 if positive>=2 else -1)
            for col,field in (("KD","knockdowns"),("SIG.STR.","strikes"),("TD","takedowns"),("SUB.ATT","submission_attempts")):
                values=[]
                for name in pair:
                    rows=stat_map[(event_name,tuple(sorted(n.strip().casefold() for n in pair)),name.strip().casefold())]
                    try:
                        expected=int(row["ROUND"])
                        if set(rows)!={str(i) for i in range(1,expected+1)}:raise ValueError()
                        values.append(sum(parse_count(v[col]) for v in rows.values()))
                    except (ValueError,KeyError,IndexError,TypeError):break
                if len(values)==2:f[field]=values
            out[eid].append(f)
        count=sum(map(len,out.values()))
        print(f"UFC historical CSV parse: {len(events)} source events, {len(results)} results, {len(out)} matched events, {count} matched fights",flush=True)
        coverage=sum("strikes" in f and "takedowns" in f for fights in out.values() for f in fights)
        print(f"UFC historical statistics coverage: {coverage}/{count} fights",flush=True)
        print("UFC per-stat coverage:", {k:sum(k in f for fights in out.values() for f in fights) for k in ("strikes","takedowns","knockdowns","submission_attempts")}, flush=True)
        if not count or not coverage:raise ValueError("No historical fight results/statistics matched")
        if len(out)<len(fallback.get("events",{})):
            print("UFC retaining larger previous history snapshot",flush=True)
            return fallback["events"]
        write(cache,{"updated_at":datetime.now(timezone.utc).isoformat(),"events":dict(out),"source":BASE})
        return dict(out)
    except (requests.RequestException,ValueError,KeyError,TypeError) as exc:
        print(f"UFC bulk history unavailable: {type(exc).__name__}: {exc}",flush=True)
        return fallback.get("events",{})
