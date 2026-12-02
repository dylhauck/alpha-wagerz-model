"""Match current UFC cards to pending Odds-API.io events by exact fighter pair/date."""
import os
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
from dotenv import load_dotenv
from providers.nba.nba_live_markets import api_get, american, rows, market_name
from providers.odds_bulk import fetch_many
from providers.ufc.market_outcomes import parse_market
from providers.ufc.outcomes import project_outcomes

def norm(value):
    if isinstance(value,dict):
        value=value.get("name") or value.get("team") or ""
    return re.sub(r"[^a-z0-9]","",unicodedata.normalize("NFKD",str(value or "")).lower())

def participant(value):
    if isinstance(value,dict):
        for k in ("name","fullName","displayName","full_name","display_name","team","fighter","athlete"):
            if value.get(k):
                name=participant(value[k])
                if name:return name
        return ""
    return str(value or "").strip()

def event_participants(event):
    def side(s):
        for k in (s,s+"Team",s+"_team",s+"Name",s+"_name",s+"Fighter"):
            name=participant(event.get(k))
            if name:return name
        return ""
    return side("home"),side("away")

def tokens(name):
    cleaned=unicodedata.normalize("NFKD",participant(name).casefold())
    cleaned="".join(c for c in cleaned if not unicodedata.combining(c))
    # Hyphenated and apostrophized names must not become separate identities.
    cleaned=re.sub(r"[-'’]","",cleaned)
    return tuple(re.findall(r"[a-z0-9]+",cleaned))

# Explicitly known public alternate name, not fuzzy surname matching.
ALIASES={"sharamagomedov":"sharabutdinmagomedov",
         "sharaputdinmagomedov":"sharabutdinmagomedov",
         "mehemmedeliosmanli":"mahammadaliosmanli",
         "roqueconceicaomoreirajunior":"roqueconceicao"}

def name_forms(name):
    t=tokens(name)
    forms={norm(name),"".join(t)}
    # Providers use "compound surname, compound given name".
    raw=participant(name)
    if raw.count(",")==1:
        last,first=raw.split(",",1)
        forms.add("".join(tokens(first)+tokens(last)))
    if len(t)>1:
        forms.add("".join(reversed(t)))
        # Last-name-first with multiple given names.
        forms.add("".join(t[1:]+t[:1]))
        forms.add("".join(t[-1:]+t[:-1]))
    forms={ALIASES.get(v,v) for v in forms if v}
    return forms

def same_name(a,b):
    return bool(name_forms(a)&name_forms(b))

def event_stamp(event):
    value=event.get("date") or event.get("startTime") or event.get("commence_time") or event.get("startDate") or event.get("start_time")
    try:
        if isinstance(value,(int,float)) and not isinstance(value,bool):
            return datetime.fromtimestamp(value/1000 if value>1e11 else value,timezone.utc)
        stamp=datetime.fromisoformat(str(value).replace("Z","+00:00"))
        if stamp.tzinfo is not None:return stamp
    except (ValueError,TypeError,OverflowError,OSError):pass
    return None

def match_event(fight,card,events):
    from zoneinfo import ZoneInfo
    day=datetime.fromisoformat(card["date"]).date()
    choices={}
    for e in events:
        home,away=event_participants(e)
        direct=same_name(fight["fighter_a"],home) and same_name(fight["fighter_b"],away)
        reverse=same_name(fight["fighter_b"],home) and same_name(fight["fighter_a"],away)
        if direct==reverse:continue
        stamp=event_stamp(e)
        eid=e.get("id") or e.get("eventId")
        if not eid or stamp is None:continue
        delta=abs((stamp.astimezone(ZoneInfo("America/Chicago")).date()-day).days)
        if delta>1:continue
        choices[str(eid)]=(delta,direct,stamp,e)
    if not choices:return None
    best=min(x[0] for x in choices.values())
    matches=[(eid,x[1],x[2],x[3]) for eid,x in choices.items() if x[0]==best]
    return matches[0] if len(matches)==1 else None

def event_list(payload):
    if isinstance(payload,dict):
        payload=payload.get("events",payload.get("data",[]))
    if not isinstance(payload,list):
        raise ValueError("Invalid UFC market event list")
    return [e for e in payload if isinstance(e,dict)]

def ufc_event(e):
    league=e.get("league")
    if isinstance(league,dict):
        league=[league.get("slug"),league.get("name")]
    else:
        league=[league,e.get("leagueSlug")]
    # Reject other MMA promotions even if a fighter name happens to match.
    return any(norm(v).startswith("ufc") or norm(v).startswith("ultimatefightingchampionship") for v in league if v)

def discover_events(key,now):
    params={"apiKey":key,"status":"pending","from":now.isoformat(),"to":(now+timedelta(days=90)).isoformat(),"limit":1000}
    configured=os.getenv("UFC_ODDS_SPORT","").strip()
    sport_slugs=list(dict.fromkeys(x for x in (configured,"mixed-martial-arts","mma") if x))
    found={}
    for sport in sport_slugs:
        try:
            events=event_list(api_get("events",{**params,"sport":sport}))
            matches=[e for e in events if ufc_event(e)]
            print(f"UFC odds discovery: sport={sport}, events={len(events)}, UFC={len(matches)}",flush=True)
            for e in matches:
                eid=e.get("id") or e.get("eventId")
                if eid is not None:found[str(eid)]=e
            if found:break
        except Exception as exc:
            print("UFC odds discovery failed:",sport,type(exc).__name__,flush=True)
    # Some older feeds identify UFC with a league filter but omit league metadata.
    if not found:
        for sport in sport_slugs:
            try:
                events=event_list(api_get("events",{**params,"sport":sport,"league":os.getenv("UFC_ODDS_LEAGUE","ufc")}))
                for e in events:
                    eid=e.get("id") or e.get("eventId")
                    if eid is not None and (ufc_event(e) or not e.get("league")):found[str(eid)]=e
                print(f"UFC league-filter discovery: sport={sport}, matches={len(found)}",flush=True)
                if found:break
            except Exception as exc:
                print("UFC league discovery failed:",sport,type(exc).__name__,flush=True)
    return list(found.values())

def recover_events(key,cards,events,books,now):
    # Use the documented bookmaker filter to recover any listings absent
    # from the broad discovery response. Never change confirmed slate dates.
    found={str(e.get("id") or e.get("eventId")):e for e in events}
    def missing():
        return [(c,f) for c in cards[:2] for f in c["fights"]
                if f.get("status")=="scheduled" and not match_event(f,c,list(found.values()))]
    if not missing():return list(found.values())
    for book in books.split(",")[:4]:
        try:
            payload=api_get("events",{"apiKey":key,"sport":"mixed-martial-arts",
                "bookmaker":book.strip(),"status":"pending","from":now.isoformat(),
                "to":(now+timedelta(days=45)).isoformat(),"limit":1000})
            for e in event_list(payload):
                if ufc_event(e) and (e.get("id") or e.get("eventId")):
                    found[str(e.get("id") or e.get("eventId"))]=e
        except Exception as exc:
            print("UFC bookmaker event discovery:",book,type(exc).__name__,flush=True)
        if not missing():break
    # Search by full fighter name only when normal discovery failed.
    # The result still must match both fighters and the scheduled date.
    pending=missing()[:24]
    def search(pair):
        c,f=pair
        try:
            payload=api_get("events/search",{"apiKey":key,"query":f["fighter_a"],"status":"upcoming"})
            return [e for e in event_list(payload) if ufc_event(e) and match_event(f,c,[e])]
        except Exception as exc:
            print("UFC fighter event search:",type(exc).__name__,flush=True)
            return []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for candidates in pool.map(search,pending):
            for e in candidates:
                found[str(e.get("id") or e.get("eventId"))]=e
    print(f"UFC targeted recovery: {len(found)-len(events)} additional events; {len(missing())} unresolved current/next fights",flush=True)
    return list(found.values())

def selected_books(key):
    configured=os.getenv("UFC_ODDS_BOOKMAKERS","").strip()
    if configured:return configured
    try:
        payload=api_get("bookmakers/selected",{"apiKey":key})
        if isinstance(payload,dict):
            payload=payload.get("bookmakers",payload.get("selected",payload.get("data",[])))
        names=[v if isinstance(v,str) else v.get("name") for v in payload if isinstance(v,(str,dict))] if isinstance(payload,list) else []
        names=list(dict.fromkeys(n for n in names if n))
        if names:return ",".join(names[:30])
    except Exception as exc:
        print("UFC selected bookmaker lookup failed:",type(exc).__name__,flush=True)
    return "FanDuel,DraftKings"

def markets(cards, outcome_state=None, diagnostics=None):
    load_dotenv()
    diagnostics=diagnostics if diagnostics is not None else {}
    key=os.getenv("ODDS_API_IO_KEY")
    if not key:
        diagnostics["status"]="missing_api_key"
        print("UFC odds unavailable: ODDS_API_IO_KEY not configured",flush=True)
        return {}
    books=selected_books(key)
    now=datetime.now(timezone.utc)
    events=discover_events(key,now)
    events=recover_events(key,cards,events,books,now)
    diagnostics.update(provider_events=len(events),requested_bookmakers=books.split(","))
    targets={}
    for card in cards:
        for f in card["fights"]:
            if f.get("status") != "scheduled":continue
            match=match_event(f,card,events)
            if match:
                eid,a_home,stamp,event=match
                if eid in targets:continue
                targets[eid]=(f,a_home,event_participants(event))
                f["market_event_id"]=eid
                # Sportsbook event times may be placeholders; never override broadcast times.
                f["market_start_time"]=stamp.isoformat()
                rounds=event.get("scheduledRounds",event.get("scheduled_rounds"))
                if str(rounds) in ("3","5") and f.get("scheduled_rounds") not in (3,5):
                    f["scheduled_rounds"]=int(rounds)
                    f["rounds_source"]="Odds-API.io event"
                project_outcomes(f,outcome_state)
    # Public matchup metadata, not API credentials or full provider responses.
    diagnostics["provider_event_sample"]=[{"id":e.get("id"),"home":event_participants(e)[0],
        "away":event_participants(e)[1],"date":str(e.get("date") or e.get("startTime") or ""),
        "league":e.get("league")} for e in sorted(events,key=lambda e:str(e.get("date") or e.get("startTime") or ""))[:30]]
    diagnostics["unmatched_fights"]=[{"date":c["date"],"a":f["fighter_a"],"b":f["fighter_b"]}
        for c in cards for f in c["fights"] if f.get("status")=="scheduled" and not f.get("market_event_id")]
    diagnostics["matched_fights"]=len(targets)
    print(f"UFC odds matches: {len(targets)} of {sum(f.get('status')=='scheduled' for c in cards for f in c['fights'])} scheduled fights",flush=True)
    snapshots=fetch_many(targets,lambda eid:api_get("odds",{"apiKey":key,"eventId":eid,"bookmakers":books}),
        lambda ids:api_get("odds/multi",{"apiKey":key,"eventIds":",".join(ids),"bookmakers":books}),workers=3)
    # The documented default is the books already selected on the account.
    # Do not change account selection or purchase a different tier.
    def unwrap(payload):
        return payload.get("data") if isinstance(payload,dict) and isinstance(payload.get("data"),dict) else payload
    def has_bookmakers(payload):
        payload=unwrap(payload)
        return isinstance(payload,dict) and bool(payload.get("bookmakers"))
    snapshots={eid:unwrap(v) for eid,v in snapshots.items()}
    if targets and not any(has_bookmakers(x) for x in snapshots.values()):
        # Probe several fights on the first two cards, including main events,
        # rather than assuming one empty prelim proves all prices unavailable.
        near_ids=[eid for eid,(f,_,_) in targets.items() if f.get("date") in {c["date"] for c in cards[:2]}]
        near_ids=near_ids or list(targets)
        probes=list(dict.fromkeys([near_ids[0],near_ids[len(near_ids)//2],near_ids[-1]]))
        diagnostics["single_event_probes"]=[]
        def probe(eid):
            results=[]
            for mode in ("explicit","account_default"):
                try:
                    params={"apiKey":key,"eventId":eid}
                    if mode=="explicit":params["bookmakers"]=books
                    item=unwrap(api_get("odds",params))
                    results.append((mode,item))
                    if has_bookmakers(item):break
                except Exception as exc:results.append((mode,{"error_type":type(exc).__name__}))
            return eid,results
        modes=set()
        with ThreadPoolExecutor(max_workers=3) as pool:
            for eid,results in pool.map(probe,probes):
                for mode,item in results:
                    diagnostics["single_event_probes"].append({"event_id":eid,"mode":mode,"response_keys":sorted(item.keys()) if isinstance(item,dict) else [],"bookmaker_data":has_bookmakers(item)})
                    if has_bookmakers(item):
                        snapshots[eid]=item
                        modes.add(mode)
        if modes:
            remaining=[eid for eid in near_ids if not has_bookmakers(snapshots.get(eid))]
            # Bounded current/next recovery; avoid duplicate calls for later cards.
            mode="account_default" if "account_default" in modes else "explicit"
            def single_fetch(eid):
                try:
                    params={"apiKey":key,"eventId":eid}
                    if mode=="explicit":params["bookmakers"]=books
                    return eid,unwrap(api_get("odds",params))
                except Exception:return eid,{}
            with ThreadPoolExecutor(max_workers=4) as pool:
                for eid,item in pool.map(single_fetch,remaining):
                    if has_bookmakers(item):snapshots[eid]=item
    # Never accept a non-selected book when an explicit selection is configured.
    diagnostics["snapshots"]=len(snapshots)
    diagnostics["snapshots_with_bookmakers"]=sum(has_bookmakers(v) for v in snapshots.values())
    output={}
    observed=set()
    for eid,(fight,a_home,(home_name,away_name)) in targets.items():
        provider_names={"a":home_name if a_home else away_name,"b":away_name if a_home else home_name}
        raw=snapshots.get(eid,{})
        if not isinstance(raw,dict):continue
        entries=raw.get("bookmakers",{})
        if isinstance(entries,list):
            entries={str(b.get("name") or b.get("title") or b.get("key")):b.get("markets") or b.get("odds") or [] for b in entries if isinstance(b,dict)}
        if not isinstance(entries,dict):continue
        quotes=[]
        for book,items in entries.items():
            if os.getenv("UFC_ODDS_BOOKMAKERS","").strip() and norm(book) not in {norm(b) for b in books.split(",")}:continue
            if isinstance(items,dict):items=[dict(v,name=v.get("name") or k) for k,v in items.items() if isinstance(v,dict)]
            if not isinstance(items,list):continue
            for m in items:
                if not isinstance(m,dict):continue
                label=market_name(m)
                observed.add(label)
                kind=norm(label)
                for row in rows(m):
                    if kind in ("ml","moneyline","matchwinner","fightwinner"):
                        h,a=american(row.get("home")),american(row.get("away"))
                        if h is None or a is None or american(row.get("draw")) is not None:continue
                        for side,price in (("a",h if a_home else a),("b",a if a_home else h)):
                            quotes.append({"type":"moneyline","pick":fight["fighter_"+side]+" ML","odds":price,
                                "probability":fight.get("win_probability_"+side),"bookmaker":book})
                    else:
                        quotes.extend(parse_market(fight,kind,row,book,norm,a_home,provider_names))
        output[fight["id"]]=quotes
    diagnostics.update(quoted_fights=sum(bool(q) for q in output.values()),quotes=sum(map(len,output.values())),observed_markets=sorted(observed))
    diagnostics["status"]="ok" if diagnostics["quotes"] else "no_quotes"
    print("UFC odds coverage:",diagnostics,flush=True)
    return output
