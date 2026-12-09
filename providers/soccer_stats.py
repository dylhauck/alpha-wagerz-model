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

def team_keys(name):
    raw=str(name or "").strip()
    cleaned=re.sub(r"^(?:FC|CF|SC|AC|AS|RC|CD)\s+|\s+(?:FC|CF|SC|AC|AS|RC|CD)$","",raw,flags=re.I)
    return u.team_keys(raw)|u.team_keys(cleaned)

def source_team_matches(teams,source_teams):
    aliases=defaultdict(set)
    for tid,t in teams.items():
        for name in [t["name"],*t.get("aliases",[])]:
            for key in team_keys(name):aliases[key].add(tid)
    result={}
    for sid,t in source_teams.items():
        candidates=set().union(*(aliases[k] for k in team_keys(t.get("name"))))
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
    days=sorted({g["game_date"] for g in history if g.get("scores",{}).get("Full Game")},reverse=True)
    # Fetch whole matchweeks rather than only 12 individual dates.
    week_days=defaultdict(list)
    fixtures_by_week=defaultdict(list)
    for day in days:
        d=date.fromisoformat(day);week_days[d-timedelta(days=d.weekday())].append(day)
    for g in history:
        d=date.fromisoformat(g["game_date"])
        fixtures_by_week[d-timedelta(days=d.weekday())].append(g)
    priority_order={g["game_id"]:i for i,g in enumerate(u.balanced_team_queue(history,ids,target=18))}
    def week_order(week):
        return (min((priority_order[g["game_id"]] for g in fixtures_by_week[week]),default=len(history)),-week.toordinal())
    cached={};weeks=[]
    def read(path):
        try:
            data=json.loads(path.read_text())
            if isinstance(data,list):return data
        except (OSError,ValueError):pass
        return None
    for week,days_in_week in week_days.items():
        end=min(week+timedelta(days=6),today)
        path=directory/("week-"+week.isoformat()+"-"+end.isoformat()+".json")
        data=read(path)
        if data is not None:
            cached[week.isoformat()+"-week"]=data;continue
        missing=False
        for day in days_in_week:
            data=read(directory/(day+".json"))
            if data is None:missing=True
            else:cached[day]=data
        if missing:weeks.append((week,end,path))
    def fetch_range(start,end):
        query=start.strftime("%Y%m%d") if start==end else start.strftime("%Y%m%d")+"-"+end.strftime("%Y%m%d")
        result=m.get("scoreboard",{"dates":query,"limit":100})
        events=result.get("events")
        if not isinstance(events,list):raise ValueError("Missing scoreboard")
        if len(events)>=100:
            if start==end:raise ValueError("Truncated single-day scoreboard")
            mid=start+(end-start)//2
            return fetch_range(start,mid)+fetch_range(mid+timedelta(days=1),end)
        return events
    def fetch(window):
        start,end,path=window
        events=fetch_range(start,end)
        if end<today:m.write(path,events)
        return events
    weeks.sort(key=lambda window:week_order(window[0]))
    errors=[];attempted=0
    limit=max(1,min(60,int(os.getenv("SOCCER_ESPN_WEEKS_PER_LEAGUE","26"))))
    if weeks:
        window=weeks.pop(0);attempted+=1
        try:cached[window[0].isoformat()+"-week"]=fetch(window)
        except Exception as exc:errors.append(type(exc).__name__);weeks=[]
    def one(window):
        try:return window[0].isoformat()+"-week",fetch(window),None
        except Exception as exc:return window[0].isoformat()+"-week",None,type(exc).__name__
    with ThreadPoolExecutor(max_workers=3) as pool:
        for day,events,error in pool.map(one,weeks[:max(0,limit-attempted)]):
            attempted+=1
            if error:errors.append(error)
            elif events is not None:cached[day]=events
    for events in cached.values():
        for e in events:
            try:g=m.parse_game(e,source_teams)
            except (ValueError,KeyError,TypeError):continue
            if g and "Full Game" in g.get("scores",{}) and g.get("status") in ("STATUS_FULL_TIME","STATUS_FINAL","STATUS_FINAL_FT"):
                source_games[g["game_id"]]=g
    if not source_games:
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
        "errors":errors[:10],"roster_teams":sum(bool(p) for p in rosters.values()),"summaries":cov,
        "team_coverage":{tid:{"observed_matches":len({r["game_id"] for r in rows if r["team_id"]==tid and r.get("goals") is not None}),
                               "roster_players":len(rosters.get(tid,set()))} for tid in sorted(ids)}}
