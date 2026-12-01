"""Source-backed career records and tale of the tape for scheduled fighters.

Career records are display data, not substitutes for chronological UFC training
records. No career performance averages are substituted for net fight rates.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import re
import requests
from providers.ufc.collect import CACHE, read, write, soup
from providers.ufc.model import name_key

FIGHTCENTER = "https://site.web.api.espn.com/apis/common/v3/sports/mma/ufc/fightcenter/"
UFCSTATS = "http://ufcstats.com/fighter-details/"

def record(value):
    match = re.fullmatch(r"(?:Record:\s*)?(\d+)\s*-\s*(\d+)\s*-\s*(\d+)(?:\s*\(\s*(\d+)\s*NC\s*\))?", str(value or "").strip(), re.I)
    if not match:
        return None
    result = dict(zip(("wins","losses","draws"), map(int, match.groups()[:3])))
    if match[4] is not None:
        result["no_contests"] = int(match[4])
    return result

def height(value):
    match = re.fullmatch(r"(\d+)\s*'\s*(\d+)\s*[\"”]?", str(value or "").strip())
    if match and 0 <= int(match[2]) < 12:
        inches = int(match[1])*12+int(match[2])
        if 48 <= inches <= 96:
            return inches

def reach(value):
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*[\"”]?", str(value or "").strip())
    if match and 48 <= float(match[1]) <= 100:
        return float(match[1])

def stance(value):
    if isinstance(value, dict):
        value = value.get("text")
    text = str(value or "").strip()
    return text.title() if text.lower() in ("orthodox","southpaw","switch","open stance","sideways") else None

def espn_profile(c, source):
    a = c.get("athlete", {})
    name = a.get("fullName") or a.get("displayName") or c.get("displayName")
    if not name:
        return None
    r = record(c.get("displayRecord") or a.get("displayRecord"))
    return {"name":name, "career_record":r, "career_record_source":source,
            "physical":{"height_in":height(a.get("displayHeight")), "reach_in":reach(a.get("displayReach")),
                        "stance":stance(a.get("stance"))}, "physical_source":source}

def merge(target, incoming):
    if not incoming:
        return
    if incoming.get("career_record") and (not target.get("career_record") or incoming.get("career_record_source","").startswith(UFCSTATS)):
        target["career_record"] = incoming["career_record"]
        target["career_record_source"] = incoming["career_record_source"]
    physical = target.setdefault("physical", {})
    sources = target.setdefault("physical_sources", {})
    for k,v in incoming.get("physical", {}).items():
        if v is not None and physical.get(k) is None:
            physical[k] = v
            sources[k] = incoming.get("physical_source")

def espn_bouts(event):
    if not event.get("id"):
        return []
    source = FIGHTCENTER + str(event["id"])
    bouts = [(b, "https://site.api.espn.com/apis/site/v2/sports/mma/ufc/scoreboard") for b in event.get("competitions", [])]
    try:
        response = requests.get(source, params={"region":"us","lang":"en","contentorigin":"espn"}, timeout=(3,6))
        response.raise_for_status()
        payload = response.json()
        groups = payload.get("cards", {})
        if isinstance(groups, dict):
            groups = groups.values()
        for group in groups:
            if isinstance(group, dict):
                bouts.extend((b,source) for b in group.get("competitions", []))
    except (requests.RequestException, ValueError, TypeError) as exc:
        print("UFC fightcenter profile fallback:", type(exc).__name__, flush=True)
    return bouts

def ufcstats_profile(fid, expected_name):
    if not re.fullmatch(r"[0-9a-f]{16}", str(fid)):
        return None
    source = UFCSTATS + fid
    try:
        page = soup(source)
        name = page.select_one(".b-content__title-highlight")
        if not name or name_key(name.get_text(" ",strip=True)) != name_key(expected_name):
            return None
        rec = page.select_one(".b-content__title-record")
        p = {}
        for item in page.select(".b-list__box-list-item"):
            label, sep, value = item.get_text(" ",strip=True).partition(":")
            if not sep:
                continue
            if label.lower() == "height": p["height_in"] = height(value)
            if label.lower() == "reach": p["reach_in"] = reach(value)
            if label.lower() == "stance": p["stance"] = stance(value)
        return {"career_record":record(rec.get_text(" ",strip=True)) if rec else None,
                "career_record_source":source, "physical":p, "physical_source":source}
    except (requests.RequestException, ValueError) as exc:
        print("UFC fighter profile unavailable:", expected_name, type(exc).__name__, flush=True)
        return None

def enrich_profiles(cards, events, lookup):
    """Only exact fighter-pair matches from the corresponding ESPN event."""
    from datetime import date
    indexed = {}
    selected_events = []
    card_days = [date.fromisoformat(c["date"][:10]) for c in cards]
    for e in events:
        try:
            day = datetime.fromisoformat(e["date"].replace("Z","+00:00")).date()
        except (KeyError,ValueError,TypeError):
            continue
        if str(e.get("name","")).startswith("UFC") and any(abs((day-d).days)<=1 for d in card_days):
            selected_events.append(e)
    with ThreadPoolExecutor(max_workers=4) as pool:
        for e,bouts in zip(selected_events, pool.map(espn_bouts,selected_events)):
            day = datetime.fromisoformat(e["date"].replace("Z","+00:00")).date()
            for b,source in bouts:
                people = [espn_profile(c,source) for c in b.get("competitors",[])]
                if len(people)!=2 or any(p is None for p in people):
                    continue
                names = frozenset(name_key(p["name"]) for p in people)
                if len(names)==2:
                    indexed.setdefault((day,names),[]).extend(people)
    targets = {}
    for card in cards:
        day = date.fromisoformat(card["date"][:10])
        for f in card["fights"]:
            if f.get("status")!="scheduled":
                continue
            names = frozenset(name_key(f["fighter_"+s]) for s in ("a","b"))
            matched = [(d,people) for (d,pair),people in indexed.items() if pair==names and abs((d-day).days)<=1]
            for side in ("a","b"):
                fid = f["fighter_"+side+"_id"]
                name = f["fighter_"+side]
                row = lookup.setdefault(fid, {"id":fid,"name":name,"wins":None,"losses":None,"other":None,"rating":None,"stats":{},"physical":{}})
                targets[fid] = (row,name)
                if len(matched)==1:
                    for person in matched[0][1]:
                        if name_key(person["name"])==name_key(name):
                            merge(row,person)
    # A bounded direct-profile fallback prioritizes absent career records.
    cache_path = CACHE/"career_profiles_v1.json"
    cached = read(cache_path,{})
    now = datetime.now(timezone.utc)
    pending = []
    for fid,(row,name) in targets.items():
        previous = cached.get(fid,{})
        try:
            if (now-datetime.fromisoformat(previous["updated_at"])).days<1 and name_key(previous["name"])==name_key(name):
                merge(row,previous["profile"])
        except (ValueError,KeyError,TypeError):
            pass
        if not row.get("career_record") or any(row.get("physical",{}).get(k) is None for k in ("height_in","reach_in","stance")):
            pending.append((fid,name))
    pending.sort(key=lambda x: bool(targets[x[0]][0].get("career_record")))
    with ThreadPoolExecutor(max_workers=8) as pool:
        for (fid,name),profile in zip(pending[:24],pool.map(lambda p:ufcstats_profile(*p),pending[:32])):
            if profile:
                merge(targets[fid][0],profile)
                cached[fid] = {"name":name,"updated_at":now.isoformat(),"profile":profile}
    write(cache_path,cached)
    return {"scheduled_fighters":len(targets),
            "career_records":sum(bool(row.get("career_record")) for row,_ in targets.values()),
            "missing_records":[name for row,name in targets.values() if not row.get("career_record")],
            "missing_physical":{k:[name for row,name in targets.values() if row.get("physical",{}).get(k) is None] for k in ("height_in","reach_in","stance")},
            "missing_net_stats":{k:[name for row,name in targets.values() if row.get("stats",{}).get(k) is None] for k in ("strikes","takedowns","knockdowns","submission_attempts")}}
