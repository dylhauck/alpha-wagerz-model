"""Match current UFC cards to pending Odds-API.io events by exact fighter pair/date."""
import os
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
from dotenv import load_dotenv
from providers.nba.nba_live_markets import api_get, american, rows, market_name
from providers.odds_bulk import fetch_many
from providers.ufc.market_outcomes import parse_market, numbered_orientation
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
         "roqueconceicaomoreirajunior":"roqueconceicao", "christopherpadilla":"chrispadilla"}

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

def selected_names(payload):
    """Accept explicit selection collections, not the global bookmaker catalog."""
    if isinstance(payload,dict):
        for name in ("bookmakers","selectedBookmakers","selected_bookmakers","selected","data"):
            if name in payload:
                return selected_names(payload[name])
        return []
    if isinstance(payload,str):
        payload=payload.split(",")
    if not isinstance(payload,list):return []
    names=[v if isinstance(v,str) else v.get("name") or v.get("bookmaker") for v in payload if isinstance(v,(str,dict))]
    return list(dict.fromkeys(n.strip() for n in names if isinstance(n,str) and n.strip()))[:30]


def selected_books(key, diagnostics=None):
    diagnostics=diagnostics if diagnostics is not None else {}
    configured=os.getenv("UFC_ODDS_BOOKMAKERS","").strip()
    try:
        payload=api_get("bookmakers/selected",{"apiKey":key})
        names=selected_names(payload)
        diagnostics["selected_response_keys"]=sorted(payload) if isinstance(payload,dict) else []
        diagnostics["account_selected_bookmakers"]=names
        if configured:
            requested={norm(x) for x in configured.split(",")}
            names=[n for n in names if norm(n) in requested]
        # The provider may auto-add a requested unselected book. Never do
        # that implicitly: no account changes or disruption of other sports.
        return ",".join(names)
    except Exception as exc:
        diagnostics["selected_lookup_error"]=safe_error(exc)
        return ""


def safe_error(exc):
    # Shared HTTP adapter exceptions may include URLs and provider text.
    # Log only status and exception class, never raw request data or keys.
    match=re.search(r"HTTP (\d{3})",str(exc))
    return "HTTP "+match[1] if match else type(exc).__name__


def priced_events(key,cards,books,now,diagnostics):
    """Provider-documented bookmaker filter returns only priced fixtures.
    Query independently of broad discovery (which includes unpriced events).
    """
    all_events={}
    per_book={}
    wanted=[(c,f) for c in cards[:2] for f in c["fights"] if f.get("status")=="scheduled"]
    def fetch(book):
        try:
            payload=api_get("events",{"apiKey":key,"sport":"mixed-martial-arts",
                "bookmaker":book,"status":"pending","from":now.isoformat(),
                "to":(now+timedelta(days=90)).isoformat(),"limit":1000})
            events=[e for e in event_list(payload) if ufc_event(e) and (e.get("id") or e.get("eventId"))]
            matched={m[0] for c,f in wanted if (m:=match_event(f,c,events))}
            return book,events,{"ufc_events":len(events),"current_next_matched":len(matched)}
        except Exception as exc:
            return book,[],{"error":safe_error(exc)}
    with ThreadPoolExecutor(max_workers=3) as pool:
        for book,events,report in pool.map(fetch,books.split(",")):
            per_book[book]=report
            for event in events:
                all_events[str(event.get("id") or event.get("eventId"))]=event
    diagnostics["priced_events_by_book"]=per_book
    print("UFC priced event discovery:",per_book,flush=True)
    return list(all_events.values())


UFC_MARKET_NAMES="ML,Spread,Totals,Total Rounds,Fight to Go the Distance,Method of Victory,Round Betting"

def snapshot_books(payload):
    """Normalize bookmaker containers without changing individual prices."""
    if not isinstance(payload,dict):return {}
    entries=payload.get("bookmakers",{})
    if isinstance(entries,list):
        entries={str(b.get("name") or b.get("title") or b.get("key")):b.get("markets") or b.get("odds") or []
                 for b in entries if isinstance(b,dict)}
    if not isinstance(entries,dict):return {}
    result={}
    for book,items in entries.items():
        if isinstance(items,dict):
            items=[dict(v,name=v.get("name") or k) for k,v in items.items() if isinstance(v,dict)]
        if isinstance(items,list):
            result[book]=[m for m in items if isinstance(m,dict) and list(rows(m))]
    return result

def market_families(payload):
    families=set()
    for items in snapshot_books(payload).values():
        for market in items:
            name=norm(market_name(market))
            if name in ("ml","moneyline","matchwinner","fightwinner"):families.add("moneyline")
            elif name in ("spread","pointspread","fightspread","handicap"):families.add("spread")
            elif name in ("total","totals","totalrounds","overunder","roundtotal"):families.add("total")
            elif name in ("methodofvictory","winningmethod","methodofwin","winnermethod"):families.add("method")
            elif name in ("fightdistance","goesthedistance","fighttogothedistance"):families.add("distance")
            elif name in ("roundbetting","winninground"):families.add("round")
    return families

def verified_snapshot(payload,eid):
    return (isinstance(payload,dict) and payload.get("status") in (None,"pending")
            and str(payload.get("id",payload.get("eventId","")))==str(eid))

def recover_partial_snapshots(key, snapshots, eligible_ids, books, diagnostics):
    """One filtered multi-odds pass for priced fights on the active two cards.

    The initial bulk endpoint can return only core markets. Re-request the
    exact UFC market names in at most three batches (10 events per request).
    Use a refreshed full snapshot only if it contains all initial market
    labels/rows and adds coverage; do not combine prices from separate
    snapshots or assume an unlisted market is available.
    """
    wanted={"moneyline","spread","total","method","distance","round"}
    missing=[eid for eid in dict.fromkeys(eligible_ids)
             if not wanted.issubset(market_families(snapshots.get(eid)))]
    chunks=[missing[i:i+10] for i in range(0,min(len(missing),30),10)]
    def fetch(chunk):
        try:
            payload=api_get("odds/multi",{"apiKey":key,"eventIds":",".join(chunk),
                "bookmakers":books,"markets":UFC_MARKET_NAMES})
            if isinstance(payload,dict):payload=payload.get("data",payload.get("events",payload))
            if isinstance(payload,dict):payload=list(payload.values())
            if not isinstance(payload,list):return [],"invalid_response"
            return [x for x in payload if isinstance(x,dict) and
                    str(x.get("id",x.get("eventId",""))) in chunk],None
        except Exception as exc:return [],safe_error(exc)
    def inventory(payload):
        return {(norm(book),norm(market_name(m))):sum(1 for _ in rows(m))
                for book,items in snapshot_books(payload).items() for m in items}
    improved=0
    errors={}
    reports={}
    with ThreadPoolExecutor(max_workers=3) as pool:
        for items,error in pool.map(fetch,chunks):
            if error:errors[error]=errors.get(error,0)+1
            for item in items:
                eid=str(item.get("id",item.get("eventId","")))
                if not verified_snapshot(item,eid):continue
                previous=snapshots.get(eid,{})
                before,after=inventory(previous),inventory(item)
                # Avoid replacing useful prices with a partial filtered response.
                complete=all(after.get(k,0)>=count for k,count in before.items())
                gained=any(count>before.get(k,0) for k,count in after.items())
                reports[eid]={"before":sorted(market_families(previous)),
                              "returned":sorted(market_families(item)),
                              "accepted":bool(complete and gained)}
                if complete and gained:
                    snapshots[eid]=item
                    improved+=1
    diagnostics["partial_market_recovery"]={"requested":sum(map(len,chunks)),
        "batches":len(chunks),"improved":improved,"errors":errors,"events":reports}
    return snapshots

def markets(cards, outcome_state=None, diagnostics=None):
    load_dotenv()
    diagnostics=diagnostics if diagnostics is not None else {}
    key=os.getenv("ODDS_API_IO_KEY")
    if not key:
        diagnostics["status"]="missing_api_key"
        print("UFC odds unavailable: ODDS_API_IO_KEY not configured",flush=True)
        return {}
    books=selected_books(key,diagnostics)
    if not books:
        diagnostics["status"]="no_verified_selected_books"
        print("UFC: no verified account-selected bookmakers",diagnostics,flush=True)
        return {}
    now=datetime.now(timezone.utc)
    events=discover_events(key,now)
    priced=priced_events(key,cards,books,now,diagnostics)
    events=recover_events(key,cards,events,books,now)
    diagnostics.update(provider_events=len(events),requested_bookmakers=books.split(","))
    targets={}
    for card in cards:
        for f in card["fights"]:
            if f.get("status") != "scheduled":continue
            # Prefer an event explicitly listed with prices over an unpriced
            # duplicate; both must pass the same fighter/date checks.
            match=match_event(f,card,priced) or match_event(f,card,events)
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
    def unwrap(payload):
        return payload.get("data") if isinstance(payload,dict) and isinstance(payload.get("data"),dict) else payload
    def has_bookmakers(payload):
        payload=unwrap(payload)
        return isinstance(payload,dict) and bool(payload.get("bookmakers"))
    snapshots={eid:unwrap(v) for eid,v in snapshots.items()}
    # /odds requires bookmakers. An unfiltered request is a 400, not a
    # recovery strategy. Retry explicit catalog markets only for events the
    # bookmaker-filtered endpoint actually says are priced.
    priced_ids={str(e.get("id") or e.get("eventId")) for e in priced}
    retry=[eid for eid in targets if eid in priced_ids and not has_bookmakers(snapshots.get(eid))]
    diagnostics["explicit_market_retry_count"]=len(retry)
    if retry:
        names=UFC_MARKET_NAMES
        def retry_one(eid):
            try:
                payload=unwrap(api_get("odds",{"apiKey":key,"eventId":eid,"bookmakers":books,"markets":names}))
                return eid,payload,None
            except Exception as exc:return eid,{},safe_error(exc)
        failures={}
        with ThreadPoolExecutor(max_workers=3) as pool:
            for eid,item,error in pool.map(retry_one,retry):
                if has_bookmakers(item):snapshots[eid]=item
                if error:failures[error]=failures.get(error,0)+1
        diagnostics["explicit_market_retry_errors"]=failures
    active_fight_ids={f["id"] for card in cards[:2] for f in card["fights"] if f.get("status")=="scheduled"}
    eligible=[eid for eid,(fight,_,__) in targets.items() if eid in priced_ids and fight["id"] in active_fight_ids]
    recover_partial_snapshots(key,snapshots,eligible,books,diagnostics)
    diagnostics["snapshots"]=len(snapshots)
    diagnostics["snapshots_with_bookmakers"]=sum(has_bookmakers(v) for v in snapshots.values())
    output={}
    observed=set()
    specialty_samples={}
    orientation_counts={}
    fight_market_coverage={}
    for eid,(fight,a_home,(home_name,away_name)) in targets.items():
        provider_names={"a":home_name if a_home else away_name,"b":away_name if a_home else home_name}
        raw=snapshots.get(eid,{})
        if not isinstance(raw,dict) or raw.get("status") not in (None,"pending"):continue
        if raw.get("id") is not None and str(raw["id"])!=eid:continue
        entries=snapshot_books(raw)
        quotes=[]
        coverage={}
        for book,items in entries.items():
            if norm(book) not in {norm(b) for b in books.split(",")}:continue
            orientation=numbered_orientation(items,book,norm)
            start=len(quotes)
            coverage[book]={"market_labels":sorted({market_name(m) for m in items}),
                "numbered_home":orientation}
            if norm(book) in ("bet365","bet365nj"):
                label="1_home" if orientation is True else "1_away" if orientation is False else "unresolved"
                orientation_counts[label]=orientation_counts.get(label,0)+1
            for m in items:
                if not isinstance(m,dict):continue
                label=market_name(m)
                observed.add(label)
                kind=norm(label)
                for row in rows(m):
                    if kind in ("methodofvictory","roundbetting","fighttogothedistance"):
                        # Bounded, public market-only data for identifying the
                        # exact provider row schema; never include request URLs or keys.
                        sample_key=book+" | "+label
                        examples=specialty_samples.setdefault(sample_key,[])
                        if len(examples)<8:
                            sample={k:v for k,v in row.items() if k in
                                    ("label","name","selection","hdp","odds","price","home","away","yes","no","over","under")
                                    and isinstance(v,(str,int,float,type(None)))}
                            sample["row_keys"]=sorted(row)
                            if sample not in examples:examples.append(sample)
                    if kind in ("ml","moneyline","matchwinner","fightwinner"):
                        h,a=american(row.get("home")),american(row.get("away"))
                        if h is None or a is None or american(row.get("draw")) is not None:continue
                        for side,price in (("a",h if a_home else a),("b",a if a_home else h)):
                            quotes.append({"type":"moneyline","pick":fight["fighter_"+side]+" ML","odds":price,
                                "probability":fight.get("win_probability_"+side),"bookmaker":book})
                    else:
                        quotes.extend(parse_market(fight,kind,row,book,norm,a_home,provider_names,orientation))
            coverage[book]["parsed_counts"]={k:sum(q["type"]==k for q in quotes[start:])
                for k in ("moneyline","spread","total","ko","submission","decision","distance","round")}
        if fight["id"] in active_fight_ids:
            fight_market_coverage[eid]={"fighter_a":fight["fighter_a"],"fighter_b":fight["fighter_b"],"books":coverage}
        output[fight["id"]]=quotes
    diagnostics["fight_market_coverage"]=fight_market_coverage
    diagnostics.update(quoted_fights=sum(bool(q) for q in output.values()),quotes=sum(map(len,output.values())),observed_markets=sorted(observed),specialty_market_samples=specialty_samples,numbered_label_orientation=orientation_counts)
    diagnostics["status"]="ok" if diagnostics["quotes"] else "no_quotes"
    diagnostics["market_counts"]={k:sum(q["type"]==k for rows_ in output.values() for q in rows_) for k in ("moneyline","spread","total","ko","submission","decision","distance","round")}
    if not diagnostics["quotes"] and not any(x.get("ufc_events",0) for x in diagnostics["priced_events_by_book"].values()):
        diagnostics["status"]="no_selected_book_coverage"
    print("UFC odds coverage:",diagnostics,flush=True)
    return output
