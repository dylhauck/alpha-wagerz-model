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
from providers.soccer_projection_history import champions_history, regulation_periods, display_projections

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
    "Europa League":("uefa.europa",("Europa League","europeuefaeuropaleague","internationalclubsuefaeuropaleague",)),
    "Conference League":("uefa.europa.conf",("Conference League","europeuefaconferenceleague","internationalclubsuefaconferenceleague","uefaeuropaconferenceleague",)),
    "English Championship":("eng.2",("English Championship","englandchampionship","englandeflchampionship",)),
    "English League One":("eng.3",("English League One","englandleagueone","englandleague1",)),
    "English League Two":("eng.4",("English League Two","englandleaguetwo","englandleague2",)),
    "FA Cup":("eng.fa",("FA Cup","englandfacup",)),
    "EFL Cup":("eng.league_cup",("EFL Cup","englandeflcup","englandleaguecup",)),
    "Eredivisie":("ned.1",("Eredivisie","netherlandseredivisie",)),
    "Primeira Liga":("por.1",("Primeira Liga","portugalprimeiraliga","portugalligaportugal",)),
    "Scottish Premiership":("sco.1",("Scottish Premiership","scotlandpremiership",)),
    "Turkish Süper Lig":("tur.1",("Turkish Süper Lig","turkeysuperlig",)),
    "Saudi Pro League":("ksa.1",("Saudi Pro League","saudiarabia pro league",)),
    "Belgian Pro League":("bel.1",("Belgian Pro League","belgiumfirstdivisiona","belgiumproleague",)),
    "Brazil Série A":("bra.1",("Brazil Série A","brazilseriea","brazilbrasileiraoseriea",)),
    "Brazil Série B":("bra.2",("Brazil Série B","brazilserieb","brazilbrasileiraoserieb",)),
    "Argentine Primera División":("arg.1",("Argentine Primera División","argentinaprimeradivision","argentinaligaprofesional",)),
    "Copa Libertadores":("conmebol.libertadores",("Copa Libertadores",)),
    "Copa Sudamericana":("conmebol.sudamericana",("Copa Sudamericana",)),
    "J1 League":("jpn.1",("J1 League","japanjleague","japanj1league",)),
    "J2 League":("jpn.2",("J2 League","japanj2league",)),
    "K League 1":("kor.1",("K League 1","southkoreakleague1",)),
    "K League 2":("kor.2",("K League 2","southkoreakleague2",)),
    "Chinese Super League":("chn.1",("Chinese Super League","chinasuperleague",)),
    "Australian A-League":("aus.1",("Australian A-League","australiaaleague","australiaaleaguemen",)),
    "Iceland Besta deild":("isl.1",("Iceland Besta deild","icelandbestadeild","icelandurvalsdeild",)),
    "European Championship":("uefa.euro",("European Championship",)),
    "UEFA Nations League":("uefa.nations",("UEFA Nations League",)),
    "Copa América":("conmebol.america",("Copa América",)),
    "NWSL":("usa.nwsl",("NWSL","usanwsl","usanationalwomenssoccerleague",)),
    "Women's Super League":("eng.w.1",("Women's Super League","englandwomenssuperleague","englandwsl",)),
    "Liga F":("esp.w.1",("Liga F","spainligaf","spainprimeradivisionwomen",)),
    "Frauen-Bundesliga":("ger.w.1",("Frauen-Bundesliga","germanybundesligawomen","germanyfrauenbundesliga",)),
    "Serie A Women":("ita.w.1",("Serie A Women","italyserieawomen",)),
    "Première Ligue":("fra.w.1",("Première Ligue","francepremiereliguewomen","francedivision1women",)),
    "Liga MX Femenil":("mex.w.1",("Liga MX Femenil","mexicoligamxfemenil","mexicoligamxwomen",)),
    "Women's Champions League":("uefa.wchampions",("Women's Champions League","uefawomenschampionsleague","europeuefawomenschampionsleague",)),
    "Women's World Cup":("fifa.wwc",("Women's World Cup","fifawomensworldcup",)),
}

def league_matches(league,aliases):
    vals=[league.get("slug"),league.get("name")] if isinstance(league,dict) else [league]
    names={shared.norm(v) for v in vals if v}
    if any(any(x in n for x in ("virtual","esoccer")) for n in names):return False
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
        matches=[r for r in player_rows if r["game_id"]==g["game_id"] and
                 ((r.get("player_id")==p["player_id"] and r.get("team_id")==p.get("team_id")) if p.get("player_id") else shared.norm(r["player"])==shared.norm(name))]
        if len(matches)!=1 or matches[0].get("goals") is None:return "pending"
        return "win" if matches[0]["goals"]>0 else "loss"
    else:return "pending"
    return "win" if value>0 else "loss" if value<0 else "push"

PICK_CATEGORIES=("Moneylines","Spreads","Over / Unders","Player Props","Combos","Anytime Goal Scorer")

def ticket_groups(picks):
    """Build diverse regulation tickets using actual quotes, one leg per fixture."""
    import math
    unique={}
    def decimal(p):return 1+p["odds"]/100 if p["odds"]>0 else 1+100/-p["odds"]
    for p in picks:
        o,prob=p.get("odds"),p.get("probability")
        if p.get("category") not in PICK_CATEGORIES or p["category"]=="Combos" or not isinstance(o,int) or not 100<=abs(o)<=100000 or not isinstance(prob,(float,int)) or not 0<prob<1:continue
        if p["category"]!="Anytime Goal Scorer" and prob<=1/decimal(p):continue
        key=(p["game_id"],p["category"],p["label"])
        if key not in unique or o>unique[key]["odds"]:unique[key]=p
    legs=sorted(unique.values(),key=lambda p:(-p["probability"],-decimal(p),p["game_id"],p["label"]))
    def ticket(ls):
        return {"legs":list(ls),"d":math.prod(decimal(p) for p in ls),"p":math.prod(p["probability"] for p in ls)}
    def signature(ls):return frozenset((p["game_id"],p["category"],p["label"]) for p in ls)
    def diverse_straights(pool):
        result=[];used=set()
        for p in pool:
            if p["odds"]<-150:continue
            key=(p["game_id"],p.get("player_id") or p["label"])
            if key in used:continue
            result.append(ticket([p]));used.add(key)
            if len(result)==6:break
        return result
    def search(pool,category,threshold):
        by_game=defaultdict(list)
        for p in pool:by_game[p["game_id"]].append(p)
        if len(by_game)<3:return []
        # Bound the search but retain both high-confidence and high-price
        # alternatives per fixture, plus market diversity for mixed tickets.
        options={}
        for gid,ps in by_game.items():
            chosen={}
            def keep(seq):
                for p in seq:chosen[(p["category"],p["label"])]=p
            keep(ps[:12]);keep(sorted(ps,key=lambda p:(-decimal(p),-p["probability"]))[:8])
            if category=="Combos":
                for c in PICK_CATEGORIES:
                    subset=[p for p in ps if p["category"]==c]
                    keep(subset[:3]);keep(sorted(subset,key=decimal,reverse=True)[:2])
            options[gid]=list(chosen.values())
        games=sorted(options,key=lambda gid:(-max(decimal(p) for p in options[gid]),gid))
        if math.prod(sorted((max(decimal(p) for p in ps) for ps in options.values()),reverse=True)[:20])<threshold:return []
        # Beam keeps probability and payout alternatives at each leg count.
        # A high-price path is retained even when short favorites dominate.
        beam={0:[((),1.,1.)]};qualified={}
        for gid in games:
            next_beam={n:list(states) for n,states in beam.items()}
            for n,states in beam.items():
                if n>=20:continue
                target=next_beam.setdefault(n+1,[])
                for ls,d,prob in states:
                    for p in options[gid]:
                        nd=d*decimal(p);np=prob*p["probability"];new=ls+(p,)
                        if n+1>=3 and nd>=threshold and (category!="Combos" or len({v["category"] for v in new})>=2):
                            qualified[signature(new)]=(new,nd,np)
                        else:target.append((new,nd,np))
            beam={}
            for n,states in next_beam.items():
                ranked=sorted(states,key=lambda x:(-x[2],-x[1]))
                priced=sorted(states,key=lambda x:(-x[1],-x[2]))
                mixed=sorted(states,key=lambda x:-(x[2]*min(x[1]/threshold,1)**.5))
                retained={}
                for state in ranked[:28]+priced[:20]+mixed[:28]:
                    retained[signature(state[0])]=state
                beam[n]=list(retained.values())
            if len(qualified)>4000:
                qualified=dict(sorted(qualified.items(),key=lambda item:-item[1][2])[:2000])
        ordered=sorted(qualified.items(),key=lambda item:(-item[1][2],len(item[1][0]),-item[1][1]))
        result=[];seen=[]
        for sig,(ls,d,prob) in ordered:
            if any(len(sig&old)/max(len(sig),len(old))>=.8 for old in seen):continue
            result.append(ticket(ls));seen.append(sig)
            if len(result)==6:break
        return result
    groups={}
    for category in PICK_CATEGORIES:
        pool=[p for p in legs if p["category"]==category or category=="Combos"]
        groups["Straight Bets:"+category]=diverse_straights(pool)
        for mode,threshold in (("Parlays",6),("Lottos",101)):
            groups[mode+":"+category]=search(pool,category,threshold)
    return groups

def refresh_slate_tickets(stored,day,games,now,stamp):
    """Refresh future slates, but never rewrite tickets after their first kickoff."""
    if not day:return {}
    previous=stored.get(day,{})
    pending=[g for g in games if g.get("state")=="pre" and stamp(g["game_datetime_utc"])>now]
    if not pending:return previous
    started=len(pending)!=len(games)
    if started and any(previous.values()):return previous
    fresh=ticket_groups([p for g in pending for p in g.get("picks",[])])
    if started and not any(fresh.values()):
        # Empty generated category groups must not diverge from the saved slate.
        # Preserve any existing snapshot; otherwise persist the exact empty groups.
        if day not in stored:stored[day]=fresh
        return stored[day]
    # Replace incomplete early snapshots once real data arrives. Do not erase
    # an already published slate when the entire odds source briefly fails.
    if not any(fresh.values()) and any(previous.values()):return previous
    stored[day]=fresh
    return fresh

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
    catalog=globals().get("_LEAGUE_CATALOG")
    if catalog is None:
        catalog=get("leagues",sport="football",all="true")
        globals()["_LEAGUE_CATALOG"]=catalog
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

def alternate_full_game_lines(m,book,items):
    from providers.nba.nba_live_markets import american,rows,market_name
    result=[]
    for market in items:
        name=m.norm(market_name(market))
        if name not in ("spread","totals"):continue
        sides=("away","home") if name=="spread" else ("over","under")
        for r in rows(market):
            line=m.number(r.get("hdp",r.get("line")))
            if line is None or abs(line%1-.5)>1e-8:continue
            prices={side:american(r.get(side)) for side in sides}
            if not all(v is not None for v in prices.values()):continue
            result.append({"kind":"spread" if name=="spread" else "total","line":line,"bookmaker":book,**prices})
    return result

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
            alternate=alternate_full_game_lines(m,book,items)
            if alternate:parts.setdefault("Full Game",{}).setdefault("alternate_lines",[]).extend(alternate)
            for period,markets in m.parse_markets(book,items).items():
                for kind,value in markets.items():
                    target=parts.setdefault(period,{})
                    if kind in ("scorers","player_props"):target.setdefault(kind,[]).extend(value)
                    else:target.setdefault(kind,value)
        result[gid]={period:{k:v for k,v in values.items() if v} for period,values in parts.items() if any(values.values())}
    quoted=sum(bool(v) for v in result.values())
    return result,{"status":"ok" if quoted else "no_verified_markets","matched":len(result),"with_quotes":quoted,"requested":len(ids),"books":books}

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



def parse_standings(payload, teams, *, espn_ids=False):
    """Only provider-published season records and table ranks; never calendar-year ranks."""
    from providers.soccer_stats import source_team_matches
    source_teams = {}
    rows = defaultdict(list)

    def integer(value, minimum=0):
        if type(value) in (int, float) and value >= minimum and value < 10000 and value == int(value):
            return int(value)
        return None

    def visit(node, parent=""):
        if not isinstance(node, dict):
            return
        group = node.get("name") or node.get("abbreviation") or parent
        for entry in (node.get("standings") or {}).get("entries", []):
            team = entry.get("team") or {}
            sid = str(team.get("id") or "")
            name = team.get("displayName") or team.get("name")
            if not sid or not name:
                continue
            source_teams[sid] = {"name": name, "aliases": [v for v in
                (name, team.get("shortDisplayName"), team.get("location"), team.get("name")) if v]}
            stats = {s.get("name"): s.get("value") for s in entry.get("stats", [])}
            wins, draws, losses = (integer(stats.get(k)) for k in ("wins", "ties", "losses"))
            games = integer(stats.get("gamesPlayed"))
            rank = integer(stats.get("rank"), 1)
            if None in (wins, draws, losses) or (games is not None and games != wins + draws + losses):
                continue
            rows[sid].append({"wins": wins, "draws": draws, "losses": losses,
                              "rank": rank, "group": group if isinstance(group, str) else "",
                              "source": "ESPN"})
        for child in node.get("children", []):
            visit(child, group)

    visit(payload)
    crosswalk = source_team_matches(teams, source_teams)
    if espn_ids:
        crosswalk = {sid: sid for sid in source_teams if sid in teams}
    result = {}
    for sid, tid in crosswalk.items():
        # Do not choose arbitrarily between multiple stages/tables for a club.
        candidates = rows.get(sid, [])
        if candidates and all(row == candidates[0] for row in candidates):
            result[tid] = candidates[0]
    return result


def current_standings(code, teams, *, espn_ids=False):
    import requests
    try:
        response = requests.get(
            "https://site.web.api.espn.com/apis/v2/sports/soccer/" + code + "/standings",
            timeout=(5, 15), headers={"Accept": "application/json", "User-Agent": "Mozilla/5.0"})
        response.raise_for_status()
        result = parse_standings(response.json(), teams, espn_ids=espn_ids)
        print(code, "current standings matched:", len(result), flush=True)
        return result
    except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError) as exc:
        print(code, "current standings unavailable:", type(exc).__name__, flush=True)
        return {}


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
    training_history=[{**g,"scores":regulation_periods(g["scores"])} for g in history if g["game_date"]<today.isoformat()]
    ids=sorted({g[k] for g in active for k in ("away_team_id","home_team_id")})
    if fallback:
        from providers.soccer_stats import enrich,enrich_espn
        if os.getenv("SOCCER_STATS_API_KEY","").strip():
            rows,rosters,reports,coverage=enrich(code,history,active,teams,m.CACHE,today)
        else:
            rows,rosters,reports,coverage=enrich_espn(m,code,history,active,teams,today,availability)
    else:
        rows,coverage=m.player_history(history,teams)
        rosters=m.roster(teams,ids);reports=availability(m,teams,ids,today)
    scoring_coverage={"training_matches":len(training_history)}
    if code=="uefa.champions" and fallback:
        training_history,scoring_coverage=champions_history(m,training_history,teams,today)
    forecast,validation=m.train(training_history)
    print(label,"scoring coverage:",scoring_coverage,"validation:",validation,flush=True)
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
        models,projection_basis=display_projections(forecast,g,saved,is_pregame,m.PERIODS)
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
        # Use the competition baseline first. For sparse Champions League
        # player coverage, a full ten verified club appearances may supplement
        # player props without weakening the sample threshold or inventing odds.
        if is_pregame:
            pick_scorers=m.matchup_scorer_picks(g,models.get("Full Game"),graph_scorers,graph_history,observed,require_odds=True,minimum_samples=10,lookback_days=365)
            pick_profiles=pp.player_game_data(g,graph_players,rosters,game_reports,{},market,observed,graph_scorers,pick_scorers,m.norm)
            full=market.get("Full Game",{})
            picks=[p for p in m.candidates(g,models.get("Full Game"),full,pick_scorers) if p["category"] in ("Moneylines","Spreads","Over / Unders","Anytime Goal Scorer")]
            scorer_ids=defaultdict(list)
            for s in pick_scorers:scorer_ids[s["player"]+" to score"].append(s)
            for p in picks:
                if p["category"]=="Anytime Goal Scorer" and len(scorer_ids[p["label"]])==1:
                    s=scorer_ids[p["label"]][0];p.update(player_id=s["player_id"],team_id=s["team_id"])
            picks=[p for p in picks if p["category"]!="Anytime Goal Scorer" or p.get("player_id")]
            picks+=pp.prop_candidates(g,pick_profiles)
            for q in full.get("alternate_lines",[]):
                picks.extend(p for p in m.candidates(g,models.get("Full Game"),{q["kind"]:q},[]) if p["category"] in ("Spreads","Over / Unders"))
            dedup={}
            for p in picks:
                key=(p["category"],p["label"])
                if key not in dedup or p["odds"]>dedup[key]["odds"]:dedup[key]=p
            picks=list(dedup.values())
        else:picks=saved.get("picks",[])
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
        projected.append({**g,"league":label,"projections":models,"projection_basis":projection_basis,"markets":market,"scorers":graph_scorers,"history":h2h,"recent_form":recent_form,"picks":picks,"player_details":display_profiles,"player_market_snapshot":display_market})
    for g in projected:
        if g["state"]=="pre" and m.stamp(g["game_datetime_utc"])>now:
            captured=archived.get(g["game_id"])
            # Future game snapshots can refresh until the slate has begun.
            # Preserve the prior snapshot if this run lost its market data.
            same_day=[x for x in projected if x["game_date"]==g["game_date"]]
            before_first=all(x["state"]=="pre" and m.stamp(x["game_datetime_utc"])>now for x in same_day)
            if captured is None or (before_first and g.get("picks")):
                archived[g["game_id"]]=g
            elif not captured.get("picks") and not captured.get("projections") and g.get("projections"):
                archived[g["game_id"]]={**g,"markets":g.get("markets") or captured.get("markets",{})}
            captured=archived[g["game_id"]]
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
    standings=current_standings(code,teams,espn_ids=not fallback)
    meta={"standings":standings,"generated_at":now.isoformat(),"schedule_status":"ok","league":label,"teams":list(teams.values()),"current_season":today.year,"team_seasons":{str(y):m.team_stats(history,teams,y) for y in (today.year,today.year-1)},"player_seasons":players,"player_profiles":profiles,"injuries":reports,"latest_availability":{},"coverage":{"schedule_source":"Odds-API.io" if fallback else "ESPN","players":coverage,"markets":market_status,"validation":validation,"scoring_history":scoring_coverage},"model":"independent competition-specific Poisson regulation scoring baseline"}
    feeds={}
    for i,name in enumerate(("current","next")):
        d=dates[i] if i<len(dates) else None
        feeds[name]={**meta,"slate_date":d,"games":[g for g in projected if g["game_date"]==d]}
    feeds["previous"]={**meta,"slate_date":previous,"games":[g for g in archived.values() if previous and g["game_date"]==previous and g.get("scores",{}).get("Full Game")]}
    for name in ("current","next"):
        feed=feeds[name];d=feed["slate_date"]
        feed["ticket_groups"]=refresh_slate_tickets(stored,d,feed["games"],now,m.stamp)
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
