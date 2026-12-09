"""Optional licensed API-Football player enrichment for Odds-API.io schedules.

Odds-API.io supplies fixtures, results and odds, not historical player box
scores. Keep its event IDs and join statistics only on unambiguous team,
kickoff and regulation-score identities. No credentials are committed.
"""
from collections import defaultdict
from datetime import datetime, timezone, timedelta
import json
import os
import time
import re
import requests
from providers.mls import update as u

LEAGUES={"eng.1":39,"esp.1":140,"ger.1":78,"ita.1":135,"fra.1":61,
         "uefa.champions":2,"mex.1":262,"fifa.world":1}

# Explicit club aliases observed across the two schedule/statistics providers.
CLUB_ALIASES=(
    ("Inter Milano","Inter Milan","Internazionale"),
    ("Bodoe/Glimt","Bodo/Glimt","Bodø/Glimt"),
    ("Fenerbahce Istanbul","Fenerbahce"),
    ("Racing Club De Lens","RC Lens","Lens"),
    ("Lille OSC","LOSC Lille","Lille"),
    ("Como 1907","Como"),
    ("Real Betis Seville","Real Betis"),
    ("SK Slovan Bratislava","Slovan Bratislava"),
    ("Athletic Bilbao","Athletic Club"),
    ("Hamburger SV","Hamburg","Hamburger Sport-Verein"),
    ("Udinese Calcio","Udinese"),
    ("Frosinone Calcio","Frosinone"),
    ("Olympique Lyonnais","Lyon"),
    ("Olympique Marseille","Olympique de Marseille","Marseille"),
    ("AS Monaco","Monaco"),
    ("AC Milan","Milan"),
    ("SSC Napoli","Napoli"),
    ("AS Roma","Roma"),
    ("SS Lazio","Lazio"),
    ("Juventus FC","Juventus"),
    ("Atalanta BC","Atalanta"),
    ("ACF Fiorentina","Fiorentina"),
    ("Bologna FC","Bologna"),
    ("Torino FC","Torino"),
    ("Genoa CFC","Genoa"),
    ("Parma Calcio","Parma"),
    ("Hellas Verona","Verona"),
    ("Cagliari Calcio","Cagliari"),
    ("US Lecce","Lecce"),
    ("FC St. Pauli","St. Pauli"),
    ("Borussia Monchengladbach","Borussia Mönchengladbach","Gladbach"),
    ("FSV Mainz 05","Mainz","Mainz 05"),
)
ALIAS_KEYS=[{u.norm(n) for n in group} for group in CLUB_ALIASES]

def team_keys(name):
    raw=str(name or "").strip()
    cleaned=re.sub(r"^(?:FC|CF|SC|AC|AS|RC|CD)\s+|\s+(?:FC|CF|SC|AC|AS|RC|CD)$","",raw,flags=re.I)
    keys=u.team_keys(raw)|u.team_keys(cleaned)
    return keys | set().union(*(group for group in ALIAS_KEYS if keys & group))

def source_team_matches(teams,source_teams):
    aliases=defaultdict(set)
    for tid,t in teams.items():
        for name in [t["name"],*t.get("aliases",[])]:
            for key in team_keys(name):aliases[key].add(tid)
    result={}
    for sid,t in source_teams.items():
        candidates=set().union(*(aliases[k] for k in team_keys(t.get("name"))))
        if not candidates:
            candidates=set().union(*(aliases[k] for name in t.get("aliases",[]) if name and len(u.norm(name))>=5 for k in team_keys(name)))
        if len(candidates)==1:result[sid]=next(iter(candidates))
    # A source competition should never contain two different IDs for one club.
    counts=defaultdict(list)
    for sid,tid in result.items():counts[tid].append(sid)
    return {sid:tid for sid,tid in result.items() if len(counts[tid])==1}

def fixture_matches(games,fixtures,crosswalk):
    by_pair=defaultdict(list)
    for f in fixtures:
        fixture=f.get("fixture") or {};teams=f.get("teams") or {}
        away=str((teams.get("away") or {}).get("id") or "")
        home=str((teams.get("home") or {}).get("id") or "")
        if away not in crosswalk or home not in crosswalk or not fixture.get("id"):continue
        try:dt=u.stamp(fixture["date"])
        except (KeyError,ValueError,TypeError):continue
        by_pair[crosswalk[away],crosswalk[home]].append((dt,f))
    out={}
    for g in games:
        try:dt=u.stamp(g["game_datetime_utc"])
        except (KeyError,ValueError,TypeError):continue
        candidates=[]
        for other,f in by_pair[g["away_team_id"],g["home_team_id"]]:
            if abs((other-dt).total_seconds())>3600:continue
            if g.get("scores"):
                if (f.get("fixture",{}).get("status") or {}).get("short")!="FT":continue
                full=(f.get("score") or {}).get("fulltime") or {}
                if [full.get("away"),full.get("home")]!=g["scores"].get("Full Game"):continue
            candidates.append(f)
        if len(candidates)==1:out[g["game_id"]]=candidates[0]
    counts=defaultdict(int)
    for f in out.values():counts[f["fixture"]["id"]]+=1
    return {gid:f for gid,f in out.items() if counts[f["fixture"]["id"]]==1}

def position(value):
    return {"Goalkeeper":"G","Defender":"D","Midfielder":"M","Attacker":"F"}.get(value,value)

def player_rows(payload,g,teams,crosswalk):
    result=[]
    for side in payload:
        tid=crosswalk.get(str((side.get("team") or {}).get("id") or ""))
        if tid not in (g["away_team_id"],g["home_team_id"]):continue
        opp=g["home_team_id"] if tid==g["away_team_id"] else g["away_team_id"]
        for entry in side.get("players",[]):
            p=entry.get("player") or {};stats=entry.get("statistics") or []
            if not p.get("id") or not p.get("name") or len(stats)!=1:continue
            s=stats[0];info=s.get("games") or {}
            minutes=u.number(info.get("minutes"))
            if minutes is None or minutes<=0:continue
            goals=s.get("goals") or {};shots=s.get("shots") or {};cards=s.get("cards") or {}
            values={"goals":goals.get("total"),"assists":goals.get("assists"),"shots":shots.get("total"),
                    "shots_on_target":shots.get("on"),"minutes":minutes,"saves":goals.get("saves"),
                    "yellow_cards":cards.get("yellow"),"red_cards":cards.get("red")}
            # Null is missing, not zero. In particular goalkeeper-only fields
            # and provider-specific omissions must not become fabricated counts.
            row={k:u.number(v) for k,v in values.items()}
            result.append({**row,"player_id":"af-"+str(p["id"]),"player":p["name"],"team_id":tid,"team":teams[tid]["abbr"],
                           "opponent_id":opp,"position":position(info.get("position")),"game_id":g["game_id"],
                           "game_date":g["game_date"],"starts":int(info.get("substitute") is False)})
    return result

class Client:
    def __init__(self,key,cache,max_requests):
        self.key=key;self.cache=cache;self.max_requests=max_requests;self.calls=0;self.errors=[]
    def get(self,endpoint,params,cache_key=None,ttl=0):
        path=self.cache/(cache_key+".json") if cache_key else None
        if path and path.exists():
            try:
                if ttl<0 or time.time()-path.stat().st_mtime<ttl:
                    data=json.loads(path.read_text())
                    if isinstance(data,list):return data
            except (OSError,ValueError):pass
        if self.calls>=self.max_requests:return None
        self.calls+=1
        try:
            response=requests.get("https://v3.football.api-sports.io/"+endpoint,params=params,
                                  headers={"x-apisports-key":self.key,"Accept":"application/json"},timeout=(5,20))
            response.raise_for_status()
            data=response.json()
            if data.get("errors") or not isinstance(data.get("response"),list):
                raise ValueError("Provider returned error or invalid response")
            if (data.get("paging") or {}).get("total",1)>1:
                raise ValueError("Unretrieved provider pages")
            result=data["response"]
            if path and result:u.write(path,result)
            return result
        except (requests.RequestException,ValueError,TypeError,KeyError) as exc:
            self.errors.append(type(exc).__name__)
            return None

def enrich(code,history,active,teams,cache,today):
    key=os.getenv("SOCCER_STATS_API_KEY","").strip()
    ids={g[k] for g in active for k in ("away_team_id","home_team_id")}
    unavailable=([],{},dict.fromkeys(ids),{"matches_with_players":0,"historical_matches":len(history),"status":"stats_provider_not_configured"})
    if not key or code not in LEAGUES:return unavailable
    limit=max(0,min(250,int(os.getenv("SOCCER_STATS_REQUESTS_PER_LEAGUE","40"))))
    c=Client(key,cache/"api-football",limit)
    fixtures={}
    # European seasons straddle calendar years. Include both starts and
    # the prior season; dated source fixture matching prevents leakage.
    years=sorted({today.year-2,today.year-1,today.year})
    for year in years:
        batch=c.get("fixtures",{"league":LEAGUES[code],"season":year},"fixtures-"+str(year),ttl=86400)
        for f in batch or []:
            if (f.get("league") or {}).get("id")==LEAGUES[code] and (f.get("fixture") or {}).get("id"):
                fixtures[f["fixture"]["id"]]=f
    source_teams={}
    for f in fixtures.values():
        for side in ("home","away"):
            t=(f.get("teams") or {}).get(side) or {}
            if t.get("id") and t.get("name"):source_teams[str(t["id"])]=t
    crosswalk=source_team_matches(teams,source_teams)
    # Reconcile using the authoritative fixture ID, not just a player name.
    matched=fixture_matches(history+active,list(fixtures.values()),crosswalk)
    rosters={};reports=dict.fromkeys(ids)
    for sid,tid in crosswalk.items():
        logo=source_teams[sid].get("logo")
        if logo and not teams[tid].get("logo"):teams[tid]["logo"]=logo
        if tid not in ids:continue
        result=c.get("players/squads",{"team":sid})
        if result is None:continue
        entries=[r for r in result if str((r.get("team") or {}).get("id"))==sid]
        if len(entries)==1:
            rosters[tid]={"af-"+str(p["id"]) for p in entries[0].get("players",[]) if p.get("id")}
    for g in active:
        f=matched.get(g["game_id"])
        if not f:continue
        fid=f["fixture"]["id"]
        result=c.get("injuries",{"fixture":fid})
        if result is None:continue
        for r in result:
            tid=crosswalk.get(str((r.get("team") or {}).get("id") or ""))
            p=r.get("player") or {}
            if tid not in (g["away_team_id"],g["home_team_id"]) or not p.get("id") or not p.get("name"):continue
            status=p.get("type")
            if not status:continue
            if reports.get(tid) is None:reports[tid]=[]
            reports[tid].append({"player_id":"af-"+str(p["id"]),"player":p["name"],"status":status,
                                 "detail":p.get("reason"),"reported":today.isoformat(),"source":"API-Football fixture injury report"})
    # Cache completed player box scores. Prioritize active teams on the
    # current slate, then newest matches to fill coverage incrementally.
    rows=[];loaded=set();queue=sorted(history,key=lambda g:(bool({g["away_team_id"],g["home_team_id"]}&ids),g["game_date"],g["game_id"]),reverse=True)
    for g in queue:
        f=matched.get(g["game_id"])
        if not f:continue
        fid=f["fixture"]["id"]
        data=c.get("fixtures/players",{"fixture":fid},"players-"+str(fid),ttl=-1)
        if data is None:continue
        result=player_rows(data,g,teams,crosswalk)
        if result:rows.extend(result);loaded.add(g["game_id"])
    return rows,rosters,reports,{"matches_with_players":len(loaded),"historical_matches":len(history),"matched_fixtures":len(matched),
                                 "status":"ok" if loaded else "no_verified_player_data","source":"API-Football",
                                 "requests":c.calls,"errors":c.errors[:10],"roster_teams":len(rosters)}


def enrich_espn(m,code,history,active,teams,today,availability):
    """Use ESPN's public web scoreboard when available, independently of odds.

    Request a bounded number of completed days, retain the same provider IDs
    for historical stats and current rosters, and reject ambiguous matches.
    A failed/denied provider request is not retried through other hosts.
    """
    from concurrent.futures import ThreadPoolExecutor
    from datetime import date
    ids={g[k] for g in active for k in ("away_team_id","home_team_id")}
    empty=lambda status:([],{},dict.fromkeys(ids),{"matches_with_players":0,"historical_matches":len(history),"status":status})
    if os.getenv("SOCCER_ESPN_ENRICHMENT","true").lower()!="true":return empty("espn_enrichment_disabled")
    if not history:return empty("no_verified_regulation_history")
    # Official public web scoreboard host; retain the Odds-API.io schedule.
    m.ESPN="https://site.web.api.espn.com/apis/site/v2/sports/soccer/"+code
    directory=m.CACHE/"espn-enrichment"
    source_teams={};source_games={}
    # ESPN's web scoreboard accepts single-day queries, but returned HTTP
    # errors for date ranges. Never let one failed range cancel the backfill.
    priority_order={g["game_id"]:i for i,g in enumerate(u.balanced_team_queue(history,ids,target=24))}
    by_day=defaultdict(list)
    for g in history:
        if g.get("scores",{}).get("Full Game"):by_day[g["game_date"]].append(g)
    days=sorted(by_day,key=lambda day:(min(priority_order[g["game_id"]] for g in by_day[day]),day))
    cached={};missing=[]
    for day in days:
        path=directory/(day+".json")
        try:
            data=json.loads(path.read_text())
            if not isinstance(data,list):raise ValueError("Invalid cache")
            cached[day]=data
        except (OSError,ValueError):missing.append(day)
    def fetch(day):
        result=m.get("scoreboard",{"dates":day.replace("-",""),"limit":100})
        events=result.get("events")
        if not isinstance(events,list) or len(events)>=100:raise ValueError("Missing or truncated scoreboard")
        if day<today.isoformat() and events:m.write(directory/(day+".json"),events)
        return events
    def one(day):
        try:return day,fetch(day),None
        except requests.HTTPError as exc:
            return day,None,"HTTP "+str(exc.response.status_code if exc.response is not None else "unknown")
        except Exception as exc:return day,None,type(exc).__name__
    errors=[];attempted=0
    limit=max(1,min(370,int(os.getenv("SOCCER_ESPN_DAYS_PER_LEAGUE","60"))))
    # Bounded batches permit isolated failures without hammering a denied endpoint.
    with ThreadPoolExecutor(max_workers=4) as pool:
        for offset in range(0,min(limit,len(missing)),8):
            batch=missing[offset:min(offset+8,limit)]
            results=list(pool.map(one,batch));attempted+=len(results)
            for day,events,error in results:
                if error:errors.append(error)
                elif events is not None:cached[day]=events
            if len(results)>=4 and all(error in ("HTTP 401","HTTP 403","HTTP 429") for _,_,error in results):break
    for events in cached.values():
        for e in events:
            try:g=m.parse_game(e,source_teams)
            except (ValueError,KeyError,TypeError):continue
            if g and "Full Game" in g.get("scores",{}) and g.get("status") in ("STATUS_FULL_TIME","STATUS_FINAL","STATUS_FINAL_FT"):
                source_games[g["game_id"]]=g
    if hasattr(m,"directory"):
        try:
            for sid,t in m.directory().items():
                if sid in source_teams:
                    t={**source_teams[sid],**t,"aliases":list(dict.fromkeys(source_teams[sid].get("aliases",[])+t.get("aliases",[])))}
                source_teams[sid]=t
        except Exception:pass
    if not source_games and not source_teams:
        return empty("espn_unavailable" if errors else "no_verified_espn_matches")
    crosswalk=source_team_matches(teams,source_teams)
    fixtures=[{"fixture":{"id":g["game_id"],"date":g["game_datetime_utc"],"status":{"short":"FT"}},
               "teams":{"away":{"id":g["away_team_id"]},"home":{"id":g["home_team_id"]}},
               "score":{"fulltime":{"away":g["scores"]["Full Game"][0],"home":g["scores"]["Full Game"][1]}}}
              for g in source_games.values()]
    matches=fixture_matches(history,fixtures,crosswalk)
    inverse={f["fixture"]["id"]:gid for gid,f in matches.items()}
    official={g["game_id"]:g for g in history}
    matched_history=[source_games[gid] for gid in inverse]
    source_ids=[sid for sid,tid in crosswalk.items() if tid in ids]
    summary_limit=max(1,min(600,int(os.getenv("SOCCER_ESPN_SUMMARIES_PER_LEAGUE","180"))))
    source_rows,cov=m.player_history(matched_history,source_teams,full_backfill=summary_limit>180,priority_team_ids=source_ids,max_requests=summary_limit)
    rows=[]
    for r in source_rows:
        gid=inverse.get(r.get("game_id"))
        tid=crosswalk.get(r.get("team_id"));opp=crosswalk.get(r.get("opponent_id"))
        if not gid or not tid or not opp:continue
        g=official[gid]
        if {tid,opp}!={g["away_team_id"],g["home_team_id"]}:continue
        rows.append({**r,"game_id":gid,"game_date":g["game_date"],"team_id":tid,"opponent_id":opp,"team":teams[tid]["abbr"]})
    # If the live source is down, don't flood it with roster/injury requests.
    rosters={};reports=dict.fromkeys(ids)
    if source_ids:
        # One failed historical window must not suppress every current roster.
        rosters={crosswalk[sid]:p for sid,p in m.roster(source_teams,source_ids).items() if sid in crosswalk}
        reports.update({crosswalk[sid]:r for sid,r in availability(m,source_teams,source_ids,today).items() if sid in crosswalk})
    for sid,tid in crosswalk.items():
        source=source_teams[sid]
        if source.get("logo") and not teams[tid].get("logo"):teams[tid]["logo"]=source["logo"]
    return rows,rosters,reports,{"matches_with_players":len({r["game_id"] for r in rows}),
        "historical_matches":len(history),"status":"ok" if rows else "no_verified_espn_player_data",
        "source":"ESPN public web scoreboard","matched_fixtures":len(matches),"requests_attempted":attempted,
        "espn_team_ids":{tid:sid for sid,tid in crosswalk.items() if tid in ids},
        "errors":errors[:10],"roster_teams":sum(bool(p) for p in rosters.values()),"summaries":cov,
        "team_coverage":{tid:{"observed_matches":len({r["game_id"] for r in rows if r["team_id"]==tid and r.get("goals") is not None}),
                               "roster_players":len(rosters.get(tid,set()))} for tid in sorted(ids)}}


def domestic_graph_history(m,teams,ids,rosters,history,rows):
    """Reuse verified domestic ESPN box scores for Champions League graphs.

    ESPN athlete IDs are shared across competitions. Match club identities
    first; only retain rows from a player's verified current club. Keep these
    samples out of the competition-specific betting model and ticket grading.
    """
    known={g["game_id"]:g for g in history}
    existing={(r["game_id"],r["team_id"],r["player_id"]) for r in rows}
    extra_games={};extra_rows=[]
    for code in ("eng.1","esp.1","ger.1","ita.1","fra.1","mex.1"):
        cache=m.CACHE.parent/code
        directory=cache/"espn-enrichment"
        source_teams={};games={}
        for path in sorted(directory.glob("*.json")):
            if path.name.startswith("week-"):continue
            try:events=json.loads(path.read_text())
            except (OSError,ValueError):continue
            if not isinstance(events,list):continue
            for event in events:
                g=m.parse_game(event,source_teams)
                if g and g.get("status") in ("STATUS_FULL_TIME","STATUS_FINAL","STATUS_FINAL_FT") and "Full Game" in g.get("scores",{}):
                    games[g["game_id"]]=g
        crosswalk=source_team_matches(teams,source_teams)
        for sid,g in games.items():
            tids=(g["away_team_id"],g["home_team_id"])
            mapped=[crosswalk.get(t,"espn-"+t) for t in tids]
            if not set(mapped)&set(ids):continue
            gid="espn-domestic-"+sid
            if gid in known or gid in extra_games:continue
            try:sample=json.loads((cache/"summaries"/(sid+".json")).read_text())
            except (OSError,ValueError):continue
            if not isinstance(sample,list):continue
            matched=[]
            for r in sample:
                tid=r.get("team_id");opp=r.get("opponent_id")
                if r.get("game_id")!=sid or r.get("game_date")!=g["game_date"] or {tid,opp}!=set(tids):continue
                target=crosswalk.get(tid)
                if target not in ids or r.get("player_id") not in rosters.get(target,set()):continue
                if (gid,target,r["player_id"]) in existing:continue
                matched.append({**r,"game_id":gid,"team_id":target,"opponent_id":crosswalk.get(opp,"espn-"+opp),"team":teams[target]["abbr"]})
            if matched:
                extra_games[gid]={**g,"game_id":gid,"away_team_id":mapped[0],"home_team_id":mapped[1]}
                extra_rows.extend(matched)
    return list(extra_games.values()),extra_rows


def display_history(g, history):
    """Informational results only: strict pre-matchday, no duplicate fixtures."""
    tids={g["away_team_id"],g["home_team_id"]}
    unique={}
    for row in history:
        if row.get("game_date","")>=g["game_date"] or row.get("state")!="post":continue
        if not row.get("scores",{}).get("Full Game") or not tids.intersection((row["away_team_id"],row["home_team_id"])):continue
        key=(row["game_date"],row["away_team_id"],row["home_team_id"])
        unique.setdefault(key,row)
    ordered=sorted(unique.values(),key=lambda x:(x["game_date"],x["game_datetime_utc"]),reverse=True)
    return ([r for r in ordered if {r["away_team_id"],r["home_team_id"]}==tids][:10],
            {tid:[r for r in ordered if tid in (r["away_team_id"],r["home_team_id"])][:5] for tid in sorted(tids)})


def supplemental_match_history(m,code,history,active,teams,coverage,today):
    """Look up older, all-competition results for active clubs, without training on them.

    Reuse the verified ESPN identity crosswalk. Cache completed season schedules;
    a missing/denied source is not evidence that clubs never played.
    """
    from concurrent.futures import ThreadPoolExecutor
    from copy import deepcopy
    ids={g[k] for g in active for k in ("away_team_id","home_team_id")}
    mapping={str(sid):tid for tid,sid in coverage.get("espn_team_ids",{}).items() if tid in ids}
    for tid in ids:
        if tid.startswith("espn-"):mapping.setdefault(tid[5:],tid)
        elif tid.isdigit():mapping.setdefault(tid,tid)
    if not mapping:return [],[],{"schedule_requests":0,"supplemental_results":0,"status":"no_verified_team_crosswalk"}
    old=m.ESPN
    m.ESPN="https://site.web.api.espn.com/apis/site/v2/sports/soccer/all"
    cache=m.CACHE/"matchup-history"
    tasks=[(sid,year) for year in range(today.year,today.year-4,-1) for sid in sorted(mapping)]
    def schedule(task):
        sid,year=task;path=cache/("team-"+sid+"-"+str(year)+".json")
        try:
            if year<today.year-1 or time.time()-path.stat().st_mtime<12*3600:
                events=json.loads(path.read_text())
                if isinstance(events,list):return events,False,None
        except (OSError,ValueError):pass
        try:
            data=m.get("teams/"+sid+"/schedule",{"season":year})
            requested=data.get("requestedSeason")
            if isinstance(requested,dict):requested=requested.get("year")
            if requested is not None and str(requested)!=str(year):raise ValueError("Unexpected schedule season")
            events=data.get("events")
            if not isinstance(events,list):raise ValueError("Missing schedule")
            # Do not permanently cache an empty or wrong-season response.
            events=[e for e in events if isinstance(e,dict) and str(e.get("date",""))[:4] in (str(year),str(year+1))]
            if events:m.write(path,events)
            return events,True,None
        except Exception as exc:return [],True,type(exc).__name__
    results=[];errors=[];attempted=0;deadline=time.monotonic()+120
    try:
        with ThreadPoolExecutor(max_workers=6) as pool:
            for i in range(0,len(tasks),6):
                if time.monotonic()>=deadline:break
                batch=list(pool.map(schedule,tasks[i:i+6]))
                for events,called,error in batch:
                    results.extend(events);attempted+=int(called)
                    if error:errors.append(error)
        source_teams={};source_games={}
        for event in results:
            try:
                # Team schedule endpoints can represent score as a nested object.
                e=deepcopy(event)
                for comp in e.get("competitions",[]):
                    for side in comp.get("competitors",[]):
                        if isinstance(side.get("score"),dict):side["score"]=side["score"].get("value",side["score"].get("displayValue"))
                g=m.parse_game(e,source_teams)
                if g and g.get("state")=="post" and g.get("scores",{}).get("Full Game") is not None:
                    source_games[g["game_id"]]=g
            except (KeyError,TypeError,ValueError,AttributeError):continue
        crosswalk=source_team_matches(teams,source_teams)
        # Do not accept a conflicting name join in place of an already verified ID.
        for sid,tid in mapping.items():
            if sid in source_teams:crosswalk[sid]=tid
        known={(g["game_date"],g["away_team_id"],g["home_team_id"]):g for g in history if g.get("scores",{}).get("Full Game") is not None}
        extra={};summary_games={}
        pairs={frozenset((g["away_team_id"],g["home_team_id"])) for g in active}
        for sid,g in source_games.items():
            a,h=(crosswalk.get(g[k],"espn-"+g[k]) for k in ("away_team_id","home_team_id"))
            if a==h or not ids.intersection((a,h)):continue
            if not any(g["game_date"]<x["game_date"] and {a,h}.intersection((x["away_team_id"],x["home_team_id"])) for x in active):continue
            key=(g["game_date"],a,h)
            old_game=known.get(key)
            if old_game and old_game["scores"]["Full Game"]!=g["scores"]["Full Game"]:continue
            mapped={**g,"game_id":"espn-history-"+sid,"away_team_id":a,"home_team_id":h,
                    "away_team":teams.get(a,source_teams[g["away_team_id"]])["name"],
                    "home_team":teams.get(h,source_teams[g["home_team_id"]])["name"]}
            if not old_game:extra[key]=mapped
            if frozenset((a,h)) in pairs and g.get("status") in ("STATUS_FULL_TIME","STATUS_FINAL","STATUS_FINAL_FT"):
                summary_games[sid]=(g,old_game or mapped,a,h)
        # Only fetch actual head-to-head box scores, not every club's schedule.
        # Use a separate display cache and never feed these rows to picks.
        wanted=sorted(summary_games.values(),key=lambda v:v[0]["game_date"],reverse=True)[:40]
        def summary(item):
            g,target,a,h=item;path=cache/("summary-"+g["game_id"]+".json")
            try:
                raw=json.loads(path.read_text())
                if not isinstance(raw,list):raise ValueError("Invalid cache")
            except (OSError,ValueError):
                try:
                    raw=m.summary_players(m.get("summary",{"event":g["game_id"]}),g,source_teams)
                    if raw:m.write(path,raw)
                except Exception:return []
            by_id={g["away_team_id"]:a,g["home_team_id"]:h}
            return [{**r,"game_id":target["game_id"],"game_date":target["game_date"],"team_id":by_id[r["team_id"]],"opponent_id":by_id[r["opponent_id"]]}
                    for r in raw if r.get("game_id")==g["game_id"] and r.get("team_id") in by_id and r.get("opponent_id") in by_id and r.get("player_id")]
        samples=[]
        with ThreadPoolExecutor(max_workers=6) as pool:
            for i in range(0,len(wanted),6):
                if time.monotonic()>=deadline:break
                for batch in pool.map(summary,wanted[i:i+6]):samples.extend(batch)
        return list(extra.values()),samples,{"schedule_requests":attempted,"supplemental_results":len(extra),"player_rows":len(samples),"errors":errors[:10],"status":"ok" if results else "unavailable"}
    finally:m.ESPN=old


def display_opponent_stats(g,details,rows):
    """Merge verified appearances only; include past clubs versus this opponent."""
    from providers.mls import player_props as pp
    by_player=defaultdict(dict)
    for r in rows:
        if r["game_date"]>=g["game_date"]:continue
        key=(r["player_id"],r.get("opponent_id"))
        by_player[key].setdefault(r["game_id"],r)
    for p in details:
        samples=list(by_player[p["player_id"],p["opponent_id"]].values())
        if samples:p["opponent_stats"]=pp.averages(samples)
    return details
