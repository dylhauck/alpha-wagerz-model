"""International soccer: isolated ESPN competition feeds using the established MLS regulation model."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from pathlib import Path
import importlib.util
import json
import os
import sys
from providers.mls import update as shared
from providers.mls import player_props as pp
from providers.mls.availability import parse_espn

ROOT=Path(__file__).resolve().parents[1]
DEST=ROOT.parent/"alpha-wagerz-web/public/data/international/soccer"
COMPETITIONS={
    "Premier League":("eng.1",("englandpremierleague","englishpremierleague","premierleague","englandpremierleagueepl")),
    "La Liga":("esp.1",("spainlaliga","laliga","spanishlaliga","spainprimera division")),
    "Bundesliga":("ger.1",("germanybundesliga","bundesliga","germanbundesliga")),
    "Serie A":("ita.1",("italyseriea","seriea","italianseriea")),
    "Ligue 1":("fra.1",("franceligue1","ligue1","frenchligue1")),
    "Champions League":("uefa.champions",("uefachampionsleague","internationalclubsuefachampionsleague","europeuefachampionsleague","championsleague","internationalchampionsleague")),
    "Liga MX":("mex.1",("mexicoligamx","ligamx","mexicoligamxapertura","mexicoligamxclausura","mexicoligamxplayoffs")),
    "World Cup":("fifa.world",("fifaworldcup","worldcup","internationalworldcup","worldfifaworldcup","worldworldcup")),
}

def league_matches(league,aliases):
    vals=[league.get("slug"),league.get("name")] if isinstance(league,dict) else [league]
    names={shared.norm(v) for v in vals if v}
    if any(any(x in n for x in ("women","u19","u20","u21","u23","reserve","qualif","youth","friendly","virtual","esoccer")) for n in names):return False
    allowed={shared.norm(a) for a in aliases}
    return bool(names & allowed)

def competition_module(label):
    """Use a separate module instance: no globals in MLS or other competitions are modified."""
    code,aliases=COMPETITIONS[label]
    spec=importlib.util.spec_from_file_location("soccer_"+code.replace(".","_"),shared.__file__)
    m=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    m.ESPN=shared.ESPN.rsplit("/",1)[0]+"/"+code
    m.CACHE=ROOT/"data/cache/international/soccer"/code
    # Some ESPN international competitions reject the league teams endpoint
    # or the limit parameter. Scoreboard competitors are authoritative IDs.
    import requests
    import time
    def get(path,params=None):
        url=m.ESPN+"/"+path
        attempts=[params]
        if params and "limit" in params:attempts.append({k:v for k,v in params.items() if k!="limit"})
        last=None
        for query in attempts:
            for attempt in range(3):
                try:
                    response=requests.get(url,params=query,timeout=(5,20),headers={"Accept":"application/json","User-Agent":"Mozilla/5.0"})
                    response.raise_for_status()
                    data=response.json()
                    if not isinstance(data,dict):raise ValueError("Invalid ESPN response")
                    return data
                except requests.HTTPError as exc:
                    last=exc;status=exc.response.status_code if exc.response is not None else None
                    if status in (429,500,502,503,504) and attempt<2:
                        time.sleep(2**attempt);continue
                    break
                except requests.RequestException as exc:
                    last=exc
                    if attempt<2:time.sleep(2**attempt);continue
                    break
        raise last
    m.get=get

    m.is_mls_league=lambda lg:league_matches(lg,aliases)
    def directory():
        teams={}
        try:data=m.get("teams",{"limit":100})
        except requests.RequestException as exc:
            print(label,"team directory unavailable; discovering teams from scoreboard:",str(exc),flush=True)
            return teams
        for sport in data.get("sports",[]):
            for league in sport.get("leagues",[]):
                for item in league.get("teams",[]):
                    add_team(teams,item.get("team") or {})
        if not teams:print(label,"discovering teams from scoreboard",flush=True)
        return teams
    m.directory=directory
    original=m.parse_game
    def parse_game(e,teams):
        # Historical and relegated teams may not appear in the current directory.
        for comp in e.get("competitions",[]):
            for side in comp.get("competitors",[]):
                add_team(teams,side.get("team") or {})
        return original(e,teams)
    m.parse_game=parse_game
    # Use bounded seven-day queries rather than month-sized requests that
    # can be rejected or truncated by international competition scoreboards.
    def schedule(teams,today):
        from datetime import date
        start=date(today.year-1,1,1);end=today+timedelta(days=60)
        windows=[]
        while start<=end:
            stop=min(start+timedelta(days=6),end)
            windows.append((start,stop));start=stop+timedelta(days=1)
        def fetch(lo,hi):
            dates=lo.strftime("%Y%m%d") if lo==hi else lo.strftime("%Y%m%d")+"-"+hi.strftime("%Y%m%d")
            try:
                payload=m.get("scoreboard",{"dates":dates,"limit":100})
                events=payload.get("events")
                if not isinstance(events,list):raise ValueError("Missing scoreboard events")
                if len(events)<100:return events
            except requests.HTTPError as exc:
                status=exc.response.status_code if exc.response is not None else None
                if status not in (400,404,422):raise
                if lo==hi:raise
            if lo==hi:raise ValueError("Truncated single-day scoreboard")
            mid=lo+(hi-lo)//2
            return fetch(lo,mid)+fetch(mid+timedelta(days=1),hi)
        def one(window):
            lo,hi=window
            path=m.CACHE/("week-"+lo.isoformat()+"-"+hi.isoformat()+".json")
            if hi<today-timedelta(days=7) and path.exists():
                try:
                    cached=json.loads(path.read_text())
                    if isinstance(cached,list):return cached
                except (OSError,ValueError):pass
            events=fetch(lo,hi)
            if hi<today-timedelta(days=7):m.write(path,events)
            return events
        games={};failed=[]
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures=[(w,pool.submit(one,w)) for w in windows]
            for w,future in futures:
                try:events=future.result()
                except Exception as exc:
                    failed.append((w,str(exc)))
                    continue
                for event in events:
                    game=m.parse_game(event,teams)
                    if game:games[game["game_id"]]=game
        if failed:
            print(label,"scoreboard window failures:",len(failed),"examples:",failed[:3],flush=True)
        if any(w[1]>=today-timedelta(days=7) for w,_ in failed):
            raise RuntimeError("Recent or future scoreboard coverage incomplete; prior feeds preserved")
        if not any(g["scores"] for g in games.values()):raise RuntimeError("No verified regulation results; prior feeds preserved")
        return sorted(games.values(),key=lambda x:(x["game_datetime_utc"],x["game_id"]))
    m.schedule=schedule
    return m

def add_team(teams,t):
    tid=str(t.get("id") or "");name=t.get("displayName")
    if not tid or not name or shared.norm(name).startswith(("tbd","tba","winner","loser","unknown")):return
    row={"id":tid,"name":name,"abbr":t.get("abbreviation") or name,"logo":next((x["href"] for x in t.get("logos",[]) if x.get("href")),""),"aliases":[v for v in (name,t.get("shortDisplayName"),t.get("name"),t.get("location")) if v]}
    old=teams.get(tid)
    if old:
        row["aliases"]=list(dict.fromkeys(old["aliases"]+row["aliases"]))
        row["logo"]=row["logo"] or old["logo"]
    teams[tid]=row

def availability(m,teams,ids,today):
    try:league=parse_espn(m.get("injuries"),teams,today)
    except Exception:league={}
    def one(tid):
        try:rows=parse_espn(m.get(f"teams/{tid}/injuries"),teams,today,tid).get(tid,[])
        except Exception:rows=[]
        merged={}
        for r in league.get(tid,[])+rows:
            pid=r["player_id"]
            if pid not in merged or r["reported"]>=merged[pid]["reported"]:merged[pid]=r
        return tid,list(merged.values()) or None
    with ThreadPoolExecutor(max_workers=5) as pool:return dict(pool.map(one,ids))

def settle_pick(p,g,player_rows):
    if not g or not g.get("scores",{}).get("Full Game"):return "pending"
    a,h=g["scores"]["Full Game"];category=p["category"];label=p["label"]
    if category=="Moneylines":
        winner=g["home_team"] if h>a else g["away_team"] if a>h else "Draw"
        return "win" if label==winner+" ML" else "loss"
    if category=="Spreads":
        try:team,line=label.rsplit(" ",1);line=float(line)
        except ValueError:return "pending"
        if team not in (g["home_team"],g["away_team"]):return "pending"
        value=(h-a if team==g["home_team"] else a-h)+line
    elif category=="Over / Unders":
        try:side,line=label.split(" ",1);line=float(line)
        except ValueError:return "pending"
        if side not in ("Over","Under"):return "pending"
        value=(a+h-line)*(1 if side=="Over" else -1)
    elif category=="Player Props":return pp.settle_prop(p,g,player_rows)
    elif category=="Anytime Goal Scorer":
        if g.get("status") not in ("STATUS_FULL_TIME","STATUS_FINAL","STATUS_FINAL_FT"):return "pending"
        name=label.removesuffix(" to score")
        matches=[r for r in player_rows if r["game_id"]==g["game_id"] and shared.norm(r["player"])==shared.norm(name)]
        if len(matches)!=1 or matches[0].get("goals") is None:return "pending"
        return "win" if matches[0]["goals"]>0 else "loss"
    else:return "pending"
    return "win" if value>0 else "loss" if value<0 else "push"

def ticket_groups(picks):
    """Single source of truth for published and archived tickets, distinct matches only."""
    import math
    categories=("Moneylines","Spreads","Over / Unders","Player Props","Combos","Anytime Goal Scorer")
    unique={}
    for p in picks:
        o,prob=p.get("odds"),p.get("probability")
        if p.get("category") not in categories or not isinstance(o,int) or abs(o)<100 or abs(o)>100000 or not isinstance(prob,(float,int)) or not 0<prob<1:continue
        d=1+o/100 if o>0 else 1+100/-o
        if p["category"]!="Anytime Goal Scorer" and prob<=1/d:continue
        k=(p["game_id"],p["category"],p["label"])
        if k not in unique or o>unique[k]["odds"]:unique[k]=p
    legs=sorted(unique.values(),key=lambda p:(-p["probability"],p["game_id"],p["label"]))
    def ticket(ls):
        return {"legs":ls,"d":math.prod(1+p["odds"]/100 if p["odds"]>0 else 1+100/-p["odds"] for p in ls),"p":math.prod(p["probability"] for p in ls)}
    groups={}
    for category in categories:
        pool=[p for p in legs if category==p["category"] or category=="Combos"]
        groups["Straight Bets:"+category]=[ticket([p]) for p in pool if p["odds"]>=-150][:6]
        for mode,threshold in (("Parlays",6),("Lottos",101)):
            chosen=[];seen=set()
            for start in range(min(len(pool),80)):
                ls=[];ids=set()
                for p in pool[start:]+pool[:start]:
                    if p["game_id"] in ids:continue
                    ls.append(p);ids.add(p["game_id"])
                    if len(ls)>=3 and (category!="Combos" or len({x["category"] for x in ls})>=2):
                        t=ticket(ls[:]);k=tuple(sorted((x["game_id"],x["label"]) for x in ls))
                        if t["d"]>=threshold and k not in seen:
                            if not any(len(set(k)&set(old))/max(len(k),len(old))>=.8 for old in seen):
                                chosen.append(t);seen.add(k)
                            break
                    if len(ls)>=20:break
                if len(chosen)>=6:break
            groups[mode+":"+category]=chosen
    return groups

def grade_groups(groups,finals,rows):
    import copy
    result=copy.deepcopy(groups)
    for ts in result.values():
        for t in ts:
            for p in t["legs"]:p["grade"]=settle_pick(p,finals.get(p["game_id"]),rows)
            grades=[p["grade"] for p in t["legs"]]
            t["grade"]="loss" if "loss" in grades else "pending" if "pending" in grades else "push" if all(g=="push" for g in grades) else "win"
    return result

def odds_schedule(m,label,teams,today):
    """Use the configured licensed odds provider when ESPN rejects access."""
    from providers.nba.nba_live_markets import api_get
    from providers.ufc.markets import event_participants,event_stamp
    import hashlib
    key=os.environ["ODDS_API_IO_KEY"]
    def get(endpoint,**params):
        data=api_get(endpoint,{"apiKey":key,**params})
        if isinstance(data,dict):
            data=next((data[k] for k in ("events","leagues","data") if isinstance(data.get(k),list)),None)
        if not isinstance(data,list):raise ValueError("Invalid odds provider "+endpoint+" response")
        return data
    catalog=get("leagues",sport="football",all="true")
    print(label,"provider league matches:",[(x.get("slug"),x.get("name")) for x in catalog if isinstance(x,dict) and league_matches(x,COMPETITIONS[label][1])],flush=True)
    slugs={x["slug"] for x in catalog if isinstance(x,dict) and x.get("slug") and league_matches(x,COMPETITIONS[label][1])}
    if not slugs:raise RuntimeError("No verified odds league for "+label)
    games={}
    now=datetime.now(timezone.utc)
    provider_ids={}
    def team(name,provider_id=None):
        # Retain the established name-hash ID and consolidate verified aliases
        # by the provider participant ID when supplied.
        if provider_id is not None and str(provider_id) in provider_ids:
            tid=provider_ids[str(provider_id)]
            if name not in teams[tid]["aliases"]:teams[tid]["aliases"].append(name)
            return tid
        aliases=[tid for tid,t in teams.items() if shared.norm(name) in {shared.norm(v) for v in [t["name"],*t["aliases"]]}]
        tid=aliases[0] if len(aliases)==1 else "odds-"+hashlib.sha256(shared.norm(name).encode()).hexdigest()[:20]
        teams.setdefault(tid,{"id":tid,"name":name,"abbr":name,"logo":"","aliases":[name]})
        if provider_id is not None:provider_ids[str(provider_id)]=tid
        return tid
    def parse(e,slug,finished):
        if not isinstance(e,dict):return
        lg=e.get("league")
        if lg and not league_matches(lg,COMPETITIONS[label][1]):return
        h,a=event_participants(e);dt=event_stamp(e);eid=e.get("id") or e.get("eventId")
        if not eid or not dt or not a or not h or shared.norm(a)==shared.norm(h):return
        if any(shared.norm(n).startswith(("tbd","tba","winner","loser","unknown")) for n in (a,h)):return
        status=e.get("status")
        if finished and (status not in ("settled","finished") or dt>=now):return
        if not finished and status not in ("pending","live","settled","finished","awaiting_result"):return
        if not finished and dt.astimezone(shared.CT).date()<today:return
        ai,hi=team(a,e.get("awayId")),team(h,e.get("homeId"))
        scores={}
        if finished or status in ("settled","finished"):
            # Explicit regulation period only: never mistake extra time for 90 minutes.
            raw=e.get("scores") or {};periods=raw.get("periods") or {}
            def pair(p):
                if not isinstance(p,dict):return None
                v=[shared.number(p.get(k)) for k in ("away","home")]
                return v if all(n is not None and n>=0 and n.is_integer() for n in v) else None
            full=pair(periods.get("ft"))
            first=pair(periods.get("p1"));second=pair(periods.get("p2"))
            if full is not None:scores["Full Game"]=full
            elif first is not None and second is not None:scores["Full Game"]=[first[i]+second[i] for i in range(2)]
            if first is not None:scores["1H"]=first
            if second is not None:scores["2H"]=second
            if "Full Game" not in scores and finished:return
        gid="odds-"+str(eid)
        state="post" if status in ("settled","finished") else "in" if status=="live" else "pre" if dt>now and status=="pending" else "unknown"
        match_status="STATUS_FULL_TIME" if state=="post" and scores.get("Full Game") is not None else "STATUS_FINAL_UNVERIFIED" if state=="post" else "STATUS_IN_PROGRESS" if state=="in" else "STATUS_SCHEDULED" if state=="pre" else "STATUS_UNCONFIRMED"
        if gid in games and games[gid]["state"]=="post" and state!="post":return
        games[gid]={"game_id":gid,"game_date":dt.astimezone(shared.CT).date().isoformat(),"game_datetime_utc":dt.astimezone(timezone.utc).isoformat(),"away_team_id":ai,"home_team_id":hi,"away_team":teams[ai]["abbr"],"home_team":teams[hi]["abbr"],"venue":None,"neutral":label=="World Cup","state":state,"status":match_status,"scores":scores}
    for slug in sorted(slugs):
        # Historical events are available starting December 2025, max 31 days per query.
        from datetime import date
        start=max(date(2025,12,1),today-timedelta(days=730))
        while start<=today:
            end=min(start+timedelta(days=29),today)
            path=m.CACHE/("odds-v2-"+hashlib.sha256(slug.encode()).hexdigest()[:10]+"-"+start.isoformat()+".json")
            if end<today-timedelta(days=7) and path.exists():
                batch=json.loads(path.read_text())
            else:
                batch=get("historical/events",sport="football",league=slug,**{"from":start.isoformat()+"T00:00:00Z","to":(end+timedelta(days=1)).isoformat()+"T00:00:00Z"})
                if end<today-timedelta(days=7):m.write(path,batch)
            for e in batch:parse(e,slug,True)
            start=end+timedelta(days=1)
        # Request the complete Central Time day, not only future kickoff times.
        start_today=datetime.combine(today,datetime.min.time(),tzinfo=shared.CT).astimezone(timezone.utc)
        for e in get("events",sport="football",league=slug,status="pending,live,settled",limit=5000,**{"from":start_today.isoformat(),"to":(now+timedelta(days=60)).isoformat()}):parse(e,slug,False)
    if not any(g["scores"] for g in games.values()):print(label,"No verified regulation history; projections withheld",flush=True)
    if not teams:raise RuntimeError("No verified teams in odds provider")
    return sorted(games.values(),key=lambda g:g["game_datetime_utc"])

def odds_direct_markets(m,games):
    from providers.bookmakers import configured_books
    from providers.nba.nba_live_markets import api_get
    from providers.odds_bulk import fetch_many
    from providers.ufc.markets import snapshot_books
    key=os.environ["ODDS_API_IO_KEY"];books=configured_books()
    ids={g["game_id"].removeprefix("odds-"):g["game_id"] for g in games}
    if not ids:return {},{"status":"no_games"}
    snaps=fetch_many(ids,lambda eid:api_get("odds",{"apiKey":key,"eventId":eid,"bookmakers":",".join(books)}),lambda es:api_get("odds/multi",{"apiKey":key,"eventIds":",".join(es),"bookmakers":",".join(books)}),workers=3)
    result={}
    for eid,gid in ids.items():
        snap=snaps.get(eid,{})
        if str(snap.get("id",snap.get("eventId","")))!=eid or snap.get("status") not in (None,"pending"):continue
        parts={}
        for book,items in snapshot_books(snap).items():
            if shared.norm(book) not in {shared.norm(b) for b in books}:continue
            for period,markets in m.parse_markets(book,items).items():
                for kind,value in markets.items():
                    target=parts.setdefault(period,{})
                    if kind in ("scorers","player_props"):target.setdefault(kind,[]).extend(value)
                    else:target.setdefault(kind,value)
        result[gid]=parts
    return result,{"status":"ok" if any(result.values()) else "no_verified_markets","matched":len(result),"requested":len(ids),"books":books}

def reconcile_today(m,code,games,teams,today,now):
    """Supplement Odds-API fixtures with the independently verified daily scoreboard."""
    from providers.soccer_stats import source_team_matches
    old=m.ESPN
    try:
        m.ESPN="https://site.web.api.espn.com/apis/site/v2/sports/soccer/"+code
        payload=m.get("scoreboard",{"dates":today.strftime("%Y%m%d"),"limit":100})
        events=payload.get("events")
        if not isinstance(events,list) or len(events)>=100:raise ValueError("Incomplete daily scoreboard")
        src={};official=[]
        for e in events:
            g=m.parse_game(e,src)
            if g and g["game_date"]==today.isoformat():official.append(g)
    except Exception as exc:
        print(code,"daily scoreboard unavailable:",type(exc).__name__,flush=True)
        return games
    finally:m.ESPN=old
    crosswalk=source_team_matches(teams,src)
    # New ESPN-only clubs keep their own authoritative identity.
    for sid,t in src.items():
        if sid not in crosswalk:
            tid="espn-"+sid
            teams.setdefault(tid,{**t,"id":tid})
            crosswalk[sid]=tid
    by_id={g["game_id"]:g for g in games}
    for g in official:
        a,h=crosswalk[g["away_team_id"]],crosswalk[g["home_team_id"]]
        matches=[v for v in by_id.values() if v["game_date"]==g["game_date"] and
                 v["away_team_id"]==a and v["home_team_id"]==h and
                 abs((m.stamp(v["game_datetime_utc"])-m.stamp(g["game_datetime_utc"])).total_seconds())<=3*3600]
        if len(matches)>1:continue
        if matches:
            v=matches[0]
            # ESPN is authoritative for kickoff and match state; retain odds ID.
            # Preserve independently verified final regulation scores if needed.
            scores=g["scores"] or (v["scores"] if g["state"]=="post" else {})
            by_id[v["game_id"]]={**v,"game_datetime_utc":g["game_datetime_utc"],"venue":g.get("venue") or v.get("venue"),
                                "state":g["state"],"status":g["status"],"scores":scores}
        else:
            gid="espn-"+g["game_id"]
            by_id[gid]={**g,"game_id":gid,"away_team_id":a,"home_team_id":h,
                        "away_team":teams[a]["name"],"home_team":teams[h]["name"]}
    return sorted(by_id.values(),key=lambda g:g["game_datetime_utc"])


def select_slates(games,today,now,stamp):
    # Retain today's games even after kickoff or full time. On a day without
    # games keep the existing next-available-matchday convention.
    day=today.isoformat()
    eligible=[g for g in games if g["game_date"]==day or
              (g["game_date"]>day and g["state"]=="pre" and stamp(g["game_datetime_utc"])>now)]
    dates=sorted({g["game_date"] for g in eligible})[:2]
    return dates,[g for g in eligible if g["game_date"] in dates]


def run_league(label,today,now):
    m=competition_module(label);code=COMPETITIONS[label][0]
    folder=DEST/code
    # ESPN returned widespread 403s in Actions. Use licensed data by default.
    teams={};fallback=True
    if os.getenv("INTERNATIONAL_SOCCER_SOURCE","odds").lower()=="espn":
        try:
            teams=m.directory();games=m.schedule(teams,today);fallback=False
        except Exception as exc:
            print(label,"ESPN unavailable; switching to licensed provider:",type(exc).__name__,flush=True)
            teams={};games=odds_schedule(m,label,teams,today)
    else:games=odds_schedule(m,label,teams,today)
    if fallback:games=reconcile_today(m,code,games,teams,today,now)
    archive_path=folder/"archive.json"
    archived=json.loads(archive_path.read_text()) if archive_path.exists() else {}
    # Keep already-published same-day fixtures if a provider temporarily omits
    # them, without claiming a live or final status that was not observed.
    known={g["game_id"] for g in games}
    for gid,g in archived.items():
        same_fixture=any(v["game_date"]==g["game_date"] and v["away_team_id"]==g["away_team_id"] and v["home_team_id"]==g["home_team_id"] for v in games)
        if gid not in known and not same_fixture and g["game_date"]==today.isoformat() and all(g[k] in teams for k in ("away_team_id","home_team_id")):
            games.append({**g,"state":"unknown","status":"STATUS_UNCONFIRMED","scores":{}})
    history=[g for g in games if g.get("state")=="post" and g["scores"] and m.stamp(g["game_datetime_utc"])<now]
    eligible=[g for g in games if all(g[k] in teams for k in ("away_team_id","home_team_id"))
              and all(not shared.norm(teams[g[side+"_team_id"]]["name"]).startswith(("tbd","tba","winner","loser","unknown")) for side in ("away","home"))]
    dates,active=select_slates(eligible,today,now,m.stamp)
    pregame=[g for g in active if g["state"]=="pre" and m.stamp(g["game_datetime_utc"])>now]
    training_history=[g for g in history if g["game_date"]<today.isoformat()]
    ids=sorted({g[k] for g in active for k in ("away_team_id","home_team_id")})
    forecast,validation=m.train(training_history)
    if fallback:
        from providers.soccer_stats import enrich,enrich_espn
        if os.getenv("SOCCER_STATS_API_KEY","").strip():
            rows,rosters,reports,coverage=enrich(code,history,active,teams,m.CACHE,today)
        else:
            rows,rosters,reports,coverage=enrich_espn(m,code,history,active,teams,today,availability)
    else:
        rows,coverage=m.player_history(history,teams)
        rosters=m.roster(teams,ids);reports=availability(m,teams,ids,today)
    players={str(y):m.aggregate_players([r for r in rows if r["game_date"].startswith(str(y))]) for y in (today.year,today.year-1)}
    markets,market_status=odds_direct_markets(m,[g for g in pregame if g["game_id"].startswith("odds-")]) if fallback else m.markets(pregame,teams)
    regulation=pp.regulation_rows(history,rows)
    profiles=pp.recent_profiles(regulation)
    cutoff=(today-timedelta(days=365)).isoformat()
    current_regulation=m.aggregate_players([r for r in regulation if r["game_date"]>=cutoff])
    graph_history=history;graph_rows=regulation
    if code=="uefa.champions" and fallback and not os.getenv("SOCCER_STATS_API_KEY","").strip():
        from providers.soccer_stats import domestic_graph_history
        extra_games,extra_rows=domestic_graph_history(m,teams,ids,rosters,history,regulation)
        graph_history=history+extra_games
        graph_rows=pp.regulation_rows(graph_history,regulation+extra_rows)
        coverage["domestic_graph_matches"]=len(extra_games)
    from providers.soccer_stats import supplemental_match_history,display_history,display_opponent_stats
    extra_history,extra_opponent_rows,history_coverage=supplemental_match_history(m,code,history,active,teams,coverage,today)
    display_results=history+extra_history
    display_rows=regulation+extra_opponent_rows
    coverage["matchup_history"]=history_coverage
    projected=[]
    for g in active:
        is_pregame=g in pregame
        saved=archived.get(g["game_id"],{}) if not is_pregame else {}
        # Retain captured pregame bets and prices. Refresh the informational
        # graph for every slate game using ONLY matches before its matchday.
        models={p:v for p in m.PERIODS if (v:=forecast(g,p)) is not None}
        if not is_pregame and saved.get("projections"):models=saved["projections"]
        market=markets.get(g["game_id"],{}) if is_pregame else saved.get("markets",{})
        prior_rows=[r for r in regulation if r["game_date"]<g["game_date"]]
        prior_players=m.aggregate_players([r for r in prior_rows if r["game_date"]>=cutoff])
        # Do not retroactively apply newly reported availability to a past graph.
        game_reports=reports if is_pregame else {}
        scorers=m.graph_scorers(g,prior_players,rosters,game_reports,{},market)
        scorer_picks=m.matchup_scorer_picks(g,models.get("Full Game"),scorers,training_history if not is_pregame else history,prior_rows,require_odds=False,lookback_days=365) if is_pregame else []
        # Use actual pregame appearance samples. For a sparse club, domestic
        # results supplement the graph; never change its published pick model.
        graph_cutoff=(m.stamp(g["game_datetime_utc"]).date()-timedelta(days=365)).isoformat()
        observed=[r for r in graph_rows if graph_cutoff<=r["game_date"]<g["game_date"]]
        graph_players=m.aggregate_players(observed)
        graph_scorers=m.graph_scorers(g,graph_players,rosters,game_reports,{},market)
        # Three observed games may be displayed as a provisional historical
        # estimate for a team with no five-appearance players, not a betting pick.
        present={r["team_id"] for r in graph_scorers}
        graph_scorers+= [r for r in m.graph_scorers(g,graph_players,rosters,game_reports,{},market,minimum_samples=3)
                         if r["team_id"] not in present]
        graph_models=m.matchup_scorer_picks(g,models.get("Full Game"),graph_scorers,graph_history,observed,require_odds=False,minimum_samples=5,lookback_days=365)
        graph_by={(r["team_id"],r["player_id"]):r for r in graph_models}
        for r in graph_scorers:
            estimate=graph_by.get((r["team_id"],r["player_id"]))
            r["graph_probability"]=estimate["probability"] if estimate else r["probability"]
            r["graph_samples"]=estimate["model_samples"] if estimate else r["goals_samples"]
            r["graph_basis"]="matchup" if estimate else "historical"
            r["graph_scope"]="club competitions" if code=="uefa.champions" and any(x["game_id"].startswith("espn-domestic-") for x in observed if x["team_id"]==r["team_id"] and x["player_id"]==r["player_id"]) else "competition"
        game_profiles=pp.player_game_data(g,prior_players,rosters,game_reports,{},market,prior_rows,scorers,scorer_picks,m.norm)
        picks=([p for p in m.candidates(g,models.get("Full Game"),market.get("Full Game",{}),scorer_picks) if p["category"] in ("Moneylines","Spreads","Over / Unders","Anytime Goal Scorer")]+pp.prop_candidates(g,game_profiles)) if is_pregame else saved.get("picks",[])
        if not is_pregame:
            # Never create retrospective betting recommendations or overwrite
            # an archived price. Keep an existing graph if coverage regresses.
            covered={r["team_id"] for r in graph_scorers}
            graph_scorers += [r for r in saved.get("scorers",[]) if r["team_id"] not in covered]
        h2h,recent_form=display_history(g,display_results)
        # A separate latest pregame player-market snapshot avoids losing props
        # after kickoff without altering captured ticket prices or picks.
        display_market=market if is_pregame else saved.get("player_market_snapshot",market)
        if is_pregame and not any(display_market.get("Full Game",{}).get(k) for k in ("scorers","player_props")):
            display_market=archived.get(g["game_id"],{}).get("player_market_snapshot",market)
        extended=pp.player_game_data(g,graph_players,rosters,game_reports,{},display_market,observed,graph_scorers,graph_models,m.norm)
        pool={(p["team_id"],p["player_id"]):p for p in extended}
        pool.update({(p["team_id"],p["player_id"]):p for p in (game_profiles or saved.get("player_details",[]))})
        display_profiles=pp.display_player_props(g,list(pool.values()),observed,display_market,graph_scorers,m.norm)
        display_profiles=display_opponent_stats(g,display_profiles,display_rows)
        projected.append({**g,"league":label,"projections":models if is_pregame else saved.get("projections",{}),"markets":market,"scorers":graph_scorers,"history":h2h,"recent_form":recent_form,"picks":picks,"player_details":display_profiles,"player_market_snapshot":display_market})
    for g in projected:
        if g["state"]=="pre" and m.stamp(g["game_datetime_utc"])>now:
            captured=archived.setdefault(g["game_id"],g)
            snapshot=g.get("player_market_snapshot",{})
            if any(snapshot.get("Full Game",{}).get(k) for k in ("scorers","player_props")):
                captured["player_market_snapshot"]=snapshot
            captured["player_details"]=g["player_details"]
    ticket_path=folder/"tickets.json"
    stored=json.loads(ticket_path.read_text()) if ticket_path.exists() else {}
    finals={g["game_id"]:g for g in history}
    for gid,g in archived.items():
        if gid in finals:
            g["scores"]=finals[gid]["scores"]
            for p in g.get("picks",[]):p["grade"]=settle_pick(p,finals[gid],rows)
    # Keep historical archive bounded without rewriting captured pregame models.
    cutoff=(today-timedelta(days=120)).isoformat()
    archived={gid:g for gid,g in archived.items() if g["game_date"]>=cutoff}
    previous=max((g["game_date"] for g in archived.values() if g["game_date"]<today.isoformat() and g.get("scores",{}).get("Full Game")),default=None)
    meta={"generated_at":now.isoformat(),"schedule_status":"ok","league":label,"teams":list(teams.values()),"current_season":today.year,"team_seasons":{str(y):m.team_stats(history,teams,y) for y in (today.year,today.year-1)},"player_seasons":players,"player_profiles":profiles,"injuries":reports,"latest_availability":{},"coverage":{"schedule_source":"Odds-API.io" if fallback else "ESPN","players":coverage,"markets":market_status,"validation":validation},"model":"independent competition-specific Poisson regulation scoring baseline"}
    feeds={}
    for i,name in enumerate(("current","next")):
        d=dates[i] if i<len(dates) else None
        feeds[name]={**meta,"slate_date":d,"games":[g for g in projected if g["game_date"]==d]}
    feeds["previous"]={**meta,"slate_date":previous,"games":[g for g in archived.values() if previous and g["game_date"]==previous and g.get("scores",{}).get("Full Game")]}
    for name in ("current","next"):
        feed=feeds[name];d=feed["slate_date"]
        # Publish immutable groups made from the same pregame snapshots shown in Previous Slate.
        if d and d not in stored:
            captured=[g for g in archived.values() if g["game_date"]==d and m.stamp(g["game_datetime_utc"])>now]
            stored[d]=ticket_groups([p for g in captured for p in g.get("picks",[])])
        feed["ticket_groups"]=stored.get(d,{})
    feeds["previous"]["ticket_groups"]=grade_groups(stored.get(previous,{}),finals,rows)
    stored={d:groups for d,groups in stored.items() if d>=cutoff}
    return code,feeds,archived,stored

def run():
    from dotenv import load_dotenv
    load_dotenv(ROOT/".env")
    now=datetime.now(shared.CT);today=now.date()
    status={}
    # Sequential league updates keep the shared sportsbook quota bounded.
    for label in COMPETITIONS:
        if os.getenv("INTERNATIONAL_SOCCER_LEAGUE") and COMPETITIONS[label][0]!=os.environ["INTERNATIONAL_SOCCER_LEAGUE"]:continue
        try:
            code,feeds,archive,stored=run_league(label,today,now)
            folder=DEST/code
            for name,feed in feeds.items():
                assert len({g["game_id"] for g in feed["games"]})==len(feed["games"])
                for g in feed["games"]:
                    for m in g.get("projections",{}).values():
                        assert abs(sum(m[k] for k in ("home_win_probability","away_win_probability","draw_probability"))-1)<.00001
                json.dumps(feed,allow_nan=False)
            for name,feed in feeds.items():shared.write(folder/name/"slate.json",feed)
            shared.write(folder/"archive.json",archive)
            shared.write(folder/"tickets.json",stored)
            status[label]={"code":code,"status":"ok","games":{k:len(v["games"]) for k,v in feeds.items()}}
        except Exception as exc:
            status[label]={"code":COMPETITIONS[label][0],"status":"unavailable","error":type(exc).__name__}
            import traceback
            print(label,"update failed:",type(exc).__name__,str(exc),flush=True)
            traceback.print_exc()
    if not any(v["status"]=="ok" for v in status.values()):raise RuntimeError("All international soccer league updates failed")
    index=DEST/"index.json"
    prior=json.loads(index.read_text()).get("leagues",{}) if index.exists() else {}
    shared.write(index,{"generated_at":now.isoformat(),"leagues":{**prior,**status}})
    print(json.dumps(status),flush=True)

if __name__=="__main__":run()
