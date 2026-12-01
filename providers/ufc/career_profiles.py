"""Source-backed career records and tale of the tape for scheduled fighters.

Career records are display data, not substitutes for chronological UFC training
records. No career performance averages are substituted for net fight rates.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import re
import unicodedata
import requests
from providers.ufc.collect import CACHE, read, write, soup
from providers.ufc.model import name_key

FIGHTCENTER = "https://site.web.api.espn.com/apis/common/v3/sports/mma/ufc/fightcenter/"
UFCSTATS = "http://ufcstats.com/fighter-details/"
OFFICIAL = "https://www.ufc.com/athlete/"
OFFICIAL_ALT = "https://us.ufcespanol.com/athlete/"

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
    def priority(source):
        source = source or ""
        if source.startswith((OFFICIAL, OFFICIAL_ALT)):
            return 3
        if source.startswith((UFCSTATS, "https://ufcstats.com/fighter-details/")):
            return 2
        return 1
    if incoming.get("career_record") and (not target.get("career_record") or priority(incoming.get("career_record_source")) >= priority(target.get("career_record_source"))):
        target["career_record"] = incoming["career_record"]
        target["career_record_source"] = incoming["career_record_source"]
        if incoming.get("career_record_as_of"):
            target["career_record_as_of"] = incoming["career_record_as_of"]
        else:
            target.pop("career_record_as_of", None)
    # Only attach published career method counts to the exact matching
    # professional record; never substitute them for UFC-only statistics.
    incoming_stats = incoming.get("career_stats")
    if incoming_stats and incoming.get("career_record") == target.get("career_record"):
        target["career_stats"] = dict(incoming_stats)
        target["career_stats_source"] = incoming.get("career_stats_source")
        target["career_stats_record"] = dict(target["career_record"])
    elif target.get("career_stats_record") and target["career_stats_record"] != target.get("career_record"):
        for key in ("career_stats", "career_stats_source", "career_stats_record"):
            target.pop(key,None)
    physical = target.setdefault("physical", {})
    sources = target.setdefault("physical_sources", {})
    for k,v in incoming.get("physical", {}).items():
        if v is not None and physical.get(k) is None:
            physical[k] = v
            sources[k] = incoming.get("physical_sources", {}).get(k) or incoming.get("physical_source")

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
                "career_record_source":source, "physical":p, "physical_source":source,
                "career_record_as_of":datetime.now(timezone.utc).date().isoformat()}
    except (requests.RequestException, ValueError) as exc:
        print("UFC fighter profile unavailable:", expected_name, type(exc).__name__, flush=True)
        return None

def official_career_stats(page, rec):
    if not rec:return {}
    text = page.get_text(" ",strip=True)
    # UFC's "Win by Method" panel publishes professional method counts.
    # Require them to reconcile to the full career record (not UFC wins).
    panel = re.search(r"\bWin by Method\b(.{0,300})",text,re.I)
    stats={}
    if panel:
        section = re.split(r"\bathlete record\b|\bInfo\b|\bFight History\b",panel[1],maxsplit=1,flags=re.I)[0]
        for label, key in ((r"KO/TKO","ko_wins"),(r"SUB","submission_wins"),(r"DEC","decision_wins")):
            m=re.search(r"\b"+label+r"\s+(\d+)\s*\(\s*\d+(?:\.\d+)?\s*%\s*\)",section,re.I)
            if m:stats[key]=int(m[1])
        keys=("ko_wins","submission_wins","decision_wins")
        if stats and sum(stats.values())==rec["wins"]:
            for k in keys:stats.setdefault(k,0)
            stats["finish_rate"]=(stats["ko_wins"]+stats["submission_wins"])/rec["wins"] if rec["wins"] else None
        else:
            stats={}
    streak=re.search(r"\b(\d+)\s+Fight Win Streak\b",text,re.I)
    if streak and int(streak[1])<=rec["wins"]:
        stats["win_streak"]=int(streak[1])
    return stats

def official_profile_page(page, expected_name, source):
    # The official athlete page uses hero-profile__name and
    # hero-profile__division-body; also support the alternate hero layout.
    headings = page.select(".hero-profile__name, h1")
    heading = next((h for h in headings if name_key(h.get_text(" ", strip=True)) == name_key(expected_name)), None)
    if heading is None:
        return None
    hero = heading.find_parent(class_="hero-profile") or heading.find_parent(class_="c-hero") or heading.find_parent(class_="c-hero__content")
    header = (hero or page).select_one(".hero-profile__division-body, .c-hero__headline-suffix")
    text = header.get_text(" ", strip=True) if header else (hero or heading.parent).get_text(" ", strip=True)
    match = re.search(r"\b(\d+\s*-\s*\d+\s*-\s*\d+)\s*\(\s*W\s*-\s*L\s*-\s*D\s*\)", text, re.I)
    p = {}
    for label in page.select(".c-bio__label, .c-bio__field--label"):
        value = label.find_next_sibling()
        if not value:
            continue
        k = label.get_text(" ", strip=True).lower().rstrip(":")
        v = value.get_text(" ", strip=True)
        if k == "height":
            p["height_in"] = height(v) or reach(v)
        elif k == "reach":
            p["reach_in"] = reach(v)
        elif k == "stance":
            p["stance"] = stance(v)
    rec = record(match[1]) if match else None
    return {"career_record":rec, "career_stats":official_career_stats(page,rec),
            "career_stats_source":source,
            "career_record_source":source, "physical":p, "physical_source":source,
            "career_record_as_of":datetime.now(timezone.utc).date().isoformat()}

def official_profile(name):
    normalized = unicodedata.normalize("NFKD", name).encode("ascii","ignore").decode().lower()
    slug = re.sub(r"[^a-z0-9]+","-",normalized).strip("-")
    # The official site publishes the full professional record, including
    # regional promotions. ESPN may carry only a partial fight history.
    for base in (OFFICIAL, OFFICIAL_ALT):
        source = base + slug
        try:
            profile = official_profile_page(soup(source), name, source)
            if profile and profile.get("career_record"):
                return profile
        except (requests.RequestException, ValueError, TypeError):
            continue
    return None

def fetch_profile(fid, name, need_physical):
    result = {}
    official = official_profile(name)
    merge(result, official)
    if not result.get("career_record") or any(k not in result.get("physical", {}) for k in need_physical):
        merge(result, ufcstats_profile(fid, name))
    return result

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
                row = lookup.setdefault(fid, {"id":fid,"name":name,"wins":0,"losses":0,"other":0,"rating":None,"initial_rating":1500.0,"stats":{},"physical":{}})
                targets[fid] = (row,name)
                if len(matched)==1:
                    for person in matched[0][1]:
                        if name_key(person["name"])==name_key(name):
                            merge(row,person)
    # Refresh official career records for every scheduled identity. Do not
    # silently skip late-card fighters or ESPN-only debutants.
    cache_path = CACHE/"career_profiles_v3.json"
    cached = read(cache_path,read(CACHE/"career_profiles_v2.json",{}))
    now = datetime.now(timezone.utc)
    pending = []
    for fid,(row,name) in targets.items():
        previous = cached.get(fid,{})
        fresh = False
        if name_key(previous.get("name",""))==name_key(name):
            try:
                fresh = (now-datetime.fromisoformat(previous["updated_at"])).total_seconds()<86400 and bool(previous["profile"].get("career_record")) and "career_stats" in previous["profile"]
                if fresh:
                    merge(row,previous["profile"])
            except (ValueError,KeyError,TypeError):
                fresh = False
        missing = tuple(k for k in ("height_in","reach_in","stance") if row.get("physical",{}).get(k) is None)
        if not fresh or not row.get("career_record") or missing:
            pending.append((fid,name,missing))
    pending.sort(key=lambda x: bool(targets[x[0]][0].get("career_record")))
    with ThreadPoolExecutor(max_workers=12) as pool:
        for (fid,name,_),profile in zip(pending,pool.map(lambda p:fetch_profile(*p),pending)):
            row = targets[fid][0]
            if profile.get("career_record") or profile.get("physical"):
                merge(row,profile)
                # Retain field-level verified data across transient source failures.
                prior = cached.get(fid,{})
                combined = {}
                if name_key(prior.get("name",""))==name_key(name):
                    merge(combined,prior.get("profile"))
                merge(combined,profile)
                cached[fid] = {"name":name,"updated_at":now.isoformat(),"profile":combined}
                merge(row,combined)
            else:
                prior = cached.get(fid,{})
                if name_key(prior.get("name",""))==name_key(name):
                    # Do not overwrite a newly reported record with stale data.
                    old = prior.get("profile",{})
                    if not row.get("career_record"):
                        merge(row,old)
                    else:
                        merge(row,{"physical":old.get("physical",{}),"physical_sources":old.get("physical_sources",{})})
    write(cache_path,cached)
    return {"scheduled_fighters":len(targets),
            "career_records":sum(bool(row.get("career_record")) for row,_ in targets.values()),
            "missing_records":[name for row,name in targets.values() if not row.get("career_record")],
            "missing_physical":{k:[name for row,name in targets.values() if row.get("physical",{}).get(k) is None] for k in ("height_in","reach_in","stance")},
            "missing_net_stats":{k:[name for row,name in targets.values() if row.get("stats",{}).get(k) is None] for k in ("strikes","takedowns","knockdowns","submission_attempts")}}
