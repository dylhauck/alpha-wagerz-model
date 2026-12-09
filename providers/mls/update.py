"""MLS-only schedule, observed statistics, regulation score model and verified markets."""
import json
import math
import os
import re
import time
import unicodedata
from collections import defaultdict, Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import requests
from providers.mls import player_props as pp

ROOT=Path(__file__).resolve().parents[2]
CACHE=ROOT/"data/cache/mls"
OUT=ROOT/"data/processed/mls"
WEB=ROOT.parent/"alpha-wagerz-web/public/data/mls"
CT=ZoneInfo("America/Chicago")
ESPN="https://site.api.espn.com/apis/site/v2/sports/soccer/usa.1"
PERIODS=("Full Game","1H","2H")

def norm(x):
    return re.sub(r"[^a-z0-9]","",unicodedata.normalize("NFKD",str(x or "")).encode("ascii","ignore").decode().lower())

def number(x):
    try:
        if isinstance(x,bool):return None
        n=float(x)
        return n if math.isfinite(n) else None
    except (ValueError,TypeError):return None

def stamp(x):
    return datetime.fromisoformat(str(x).replace("Z","+00:00"))

def get(path,params=None):
    r=requests.get(ESPN+"/"+path,params=params,timeout=(4,12))
    r.raise_for_status()
    data=r.json()
    if not isinstance(data,dict):raise ValueError("Invalid ESPN response")
    return data

def write(path,payload):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload,allow_nan=False,separators=(",",":")),encoding="utf-8")
    tmp.replace(path)

def directory():
    data=get("teams",{"limit":100})
    teams={}
    for sport in data.get("sports",[]):
        for league in sport.get("leagues",[]):
            for item in league.get("teams",[]):
                t=item.get("team",{})
                if t.get("id") and t.get("displayName"):
                    teams[str(t["id"])]={"id":str(t["id"]),"name":t["displayName"],"abbr":t.get("abbreviation") or t["displayName"],"logo":next((x["href"] for x in t.get("logos",[]) if x.get("href")),""),"aliases":[x for x in (t.get("displayName"),t.get("shortDisplayName"),t.get("name"),t.get("location")) if x]}
    if len(teams)<25:raise ValueError("Incomplete MLS team directory")
    return teams

def parse_game(e,teams):
    try:
        c=e["competitions"][0]; side={x["homeAway"]:x for x in c["competitors"]}
        a,h=side["away"],side["home"]; ai,hi=str(a["team"]["id"]),str(h["team"]["id"])
        if ai==hi or ai not in teams or hi not in teams:return None
        dt=stamp(c.get("date") or e["date"])
        if dt.tzinfo is None:return None
        st=(c.get("status") or e.get("status") or {}).get("type",{})
        state=st.get("state"); status=str(st.get("name","")).upper()
        if state not in ("pre","in","post") or any(x in status for x in ("CANCEL","POSTPON","ABANDON","SUSPEND")):return None
        g={"game_id":str(e["id"]),"game_date":dt.astimezone(CT).date().isoformat(),"game_datetime_utc":dt.astimezone(timezone.utc).isoformat(),"away_team_id":ai,"home_team_id":hi,"away_team":teams[ai]["abbr"],"home_team":teams[hi]["abbr"],"venue":(c.get("venue") or {}).get("fullName"),"neutral":c.get("neutralSite") is True,"state":state,"status":status,"scores":{}}
        if state=="post" and st.get("completed") is True:
            # Only confirmed regulation scores; never include shootout or extra-time goals.
            av,hv=number(a.get("score")),number(h.get("score"))
            def halves(x):
                rows=x.get("linescores") or []
                values=[number(r.get("value")) for r in rows]
                return values if len(values)>=2 and all(v is not None and v>=0 and v.is_integer() for v in values[:2]) else []
            aa,hh=halves(a),halves(h)
            if aa and hh and (len(aa)>2 or len(hh)>2 or any(x in status for x in ("EXTRA","PENALTY","AET")) or (sum(aa)==av and sum(hh)==hv)):
                g["scores"]={"Full Game":[sum(aa[:2]),sum(hh[:2])],"1H":[aa[0],hh[0]],"2H":[aa[1],hh[1]]}
            elif status in ("STATUS_FULL_TIME","STATUS_FINAL","STATUS_FINAL_FT") and av is not None and hv is not None and min(av,hv)>=0 and av.is_integer() and hv.is_integer():
                g["scores"]={"Full Game":[av,hv]}
        return g
    except (KeyError,ValueError,TypeError,IndexError,AttributeError):return None

def schedule(teams,today):
    start=date(today.year-1,1,1); end=today+timedelta(days=60)
    months=[]; d=start
    while d<=end:
        nxt=(d.replace(day=28)+timedelta(days=4)).replace(day=1)
        months.append((d,min(end,nxt-timedelta(days=1))));d=nxt
    def one(window):
        a,b=window; path=CACHE/f"schedule-{a:%Y-%m}.json"
        if b<today-timedelta(days=7) and path.exists():
            try:return json.loads(path.read_text())
            except Exception:pass
        def fetch_window(lo,hi):
            params={"dates":f"{lo:%Y%m%d}" if lo==hi else f"{lo:%Y%m%d}-{hi:%Y%m%d}","limit":100}
            try:
                data=get("scoreboard",params)
                events=data.get("events")
                if not isinstance(events,list):raise ValueError("Incomplete MLS schedule window")
                if len(events)<100:return events
            except requests.HTTPError as exc:
                if exc.response is None or exc.response.status_code not in (400,404):raise
                if lo==hi:
                    # Retry the documented single-day endpoint without a limit.
                    events=get("scoreboard",{"dates":f"{lo:%Y%m%d}"}).get("events")
                    if isinstance(events,list):return events
                    raise ValueError("Incomplete MLS daily schedule")
            if lo==hi:raise ValueError("Truncated MLS daily schedule")
            mid=lo+(hi-lo)//2
            return fetch_window(lo,mid)+fetch_window(mid+timedelta(days=1),hi)
        events=fetch_window(a,b)
        if b<today-timedelta(days=7):write(path,events)
        return events
    with ThreadPoolExecutor(max_workers=5) as pool: batches=list(pool.map(one,months))
    games={}
    for batch in batches:
        for e in batch:
            g=parse_game(e,teams)
            if g:games[g["game_id"]]=g
    if not any(g["scores"] for g in games.values()):raise ValueError("No verified MLS history")
    return sorted(games.values(),key=lambda x:(x["game_datetime_utc"],x["game_id"]))

def distribution(rate):
    values=[math.exp(-rate)]
    for k in range(1,25):values.append(values[-1]*rate/k)
    total=sum(values)
    return [v/total for v in values]

def model_probs(a,h):
    pa,ph=distribution(a),distribution(h)
    away=draw=home=0
    for i,x in enumerate(pa):
        for j,y in enumerate(ph):
            if i>j:away+=x*y
            elif i==j:draw+=x*y
            else:home+=x*y
    return {"away_score":round(a,3),"home_score":round(h,3),"projected_total":round(a+h,3),"home_margin":round(h-a,3),"away_win_probability":away,"draw_probability":draw,"home_win_probability":home,"btts_probability":(1-pa[0])*(1-ph[0])}

def train(history):
    hist=defaultdict(list);league=defaultdict(list); validation=defaultdict(list)
    def predict(g,p):
        a,h=g["away_team_id"],g["home_team_id"]; ar=hist[p,a][-24:]; hr=hist[p,h][-24:]; lr=league[p]
        if len(ar)<5 or len(hr)<5 or len(lr)<50:return None
        la=sum(x[0] for x in lr)/len(lr);lh=sum(x[1] for x in lr)/len(lr);avg=(la+lh)/2
        if avg<=0:return None
        def mean(rows,i):return (sum(x[i] for x in rows)+5*avg)/(len(rows)+5)
        av=(mean(ar,0)+mean(hr,1))/2;hv=(mean(hr,0)+mean(ar,1))/2
        if not g["neutral"]:av*=la/avg;hv*=lh/avg
        return model_probs(max(.03,av),max(.03,hv))
    days=defaultdict(list)
    for g in history:
        if g["scores"]:days[g["game_date"]].append(g)
    for day in sorted(days):
        for g in days[day]:
            for p,(a,h) in g["scores"].items():
                m=predict(g,p)
                if m:
                    actual=[a>h,a==h,h>a];probs=[m["away_win_probability"],m["draw_probability"],m["home_win_probability"]]
                    validation[p].append(sum((x-y)**2 for x,y in zip(probs,actual)))
        for g in days[day]:
            for p,(a,h) in g["scores"].items():
                hist[p,g["away_team_id"]].append((a,h));hist[p,g["home_team_id"]].append((h,a));league[p].append((a,h))
    def forecast(g,p):
        m=predict(g,p)
        if not m or len(validation[p])<50:return None
        return {**m,"validation_samples":len(validation[p]),"sample_games":min(24,len(hist[p,g["away_team_id"]]),len(hist[p,g["home_team_id"]]))}
    return forecast,{p:{"samples":len(v),"brier":sum(v)/len(v)} for p,v in validation.items() if v}

def team_stats(history,teams,year):
    out={}
    for g in history:
        if not g["game_date"].startswith(str(year)) or "Full Game" not in g["scores"]:continue
        a,h=g["scores"]["Full Game"]
        for tid,f,c in ((g["away_team_id"],a,h),(g["home_team_id"],h,a)):
            r=out.setdefault(tid,{"team_id":tid,"team":teams[tid]["abbr"],"name":teams[tid]["name"],"games":0,"wins":0,"draws":0,"losses":0,"goals":0,"against":0,"clean_sheets":0})
            r["games"]+=1;r["wins"]+=int(f>c);r["draws"]+=int(f==c);r["losses"]+=int(f<c);r["goals"]+=f;r["against"]+=c;r["clean_sheets"]+=int(c==0)
    for r in out.values():
        r.update(goal_difference=r["goals"]-r["against"],goals_per_game=round(r["goals"]/r["games"],2),against_per_game=round(r["against"]/r["games"],2))
    return list(out.values())

def summary_players(data,g,teams):
    # ESPN soccer summaries expose named roster entries and actual substitutions.
    result=[]
    for group in data.get("rosters",[]):
        tid=str((group.get("team") or {}).get("id",""))
        if tid not in (g["away_team_id"],g["home_team_id"]):continue
        opp=g["home_team_id"] if tid==g["away_team_id"] else g["away_team_id"]
        for p in group.get("roster",[]):
            a=p.get("athlete") or {}; aid=str(a.get("id") or "")
            if not aid or not a.get("displayName"):continue
            stats={}
            for x in p.get("stats",p.get("statistics",[])) or []:
                if isinstance(x,dict):
                    n=number(x.get("value",x.get("displayValue")))
                    if n is not None:stats[norm(x.get("name"))]=n
            if p.get("starter") is not True and not p.get("subbedIn") and not any(stats.values()):continue
            row={"player_id":aid,"player":a["displayName"],"team_id":tid,"team":teams[tid]["abbr"],"opponent_id":opp,"position":(p.get("position") or a.get("position") or {}).get("abbreviation"),"game_id":g["game_id"],"game_date":g["game_date"],"starts":int(p.get("starter") is True)}
            for key,aliases in {"goals":("totalgoals","goals"),"assists":("goalassists","assists"),"shots":("totalshots","shots"),"shots_on_target":("shotsontarget",),"minutes":("minutesplayed","minutes"),"saves":("saves","totalsaves"),"yellow_cards":("yellowcards",),"red_cards":("redcards",)}.items():
                row[key]=next((stats[x] for x in aliases if x in stats),None)
            result.append(row)
    return result

def balanced_missing(games):
    """Interleave seasons, newest first within each season."""
    groups=defaultdict(list)
    for g in sorted(games,key=lambda x:(x["game_date"],x["game_id"]),reverse=True):
        groups[g["game_date"][:4]].append(g)
    years=sorted(groups,reverse=True)
    return [groups[y][i] for i in range(max(map(len,groups.values()),default=0))
            for y in years if i<len(groups[y])]


def balanced_team_queue(games,priority_team_ids,covered=None,target=18):
    """Allocate historical requests across slate teams before general backfill."""
    priority=set(priority_team_ids or ())
    counts=Counter(covered or {})
    remaining=sorted(games,key=lambda g:(g["game_date"],g["game_id"]),reverse=True)
    ordered=[]
    while remaining and priority:
        def score(g):
            tids={g["away_team_id"],g["home_team_id"]}&priority
            deficits=[target-counts[t] for t in tids if counts[t]<target]
            return (max(deficits,default=0),sum(deficits),g["game_date"],g["game_id"])
        best=max(remaining,key=score)
        if score(best)[0]<=0:break
        remaining.remove(best);ordered.append(best)
        for tid in {best["away_team_id"],best["home_team_id"]}&priority:counts[tid]+=1
    return ordered+balanced_missing(remaining)


def player_history(history,teams,full_backfill=False,priority_team_ids=None,max_requests=None):
    # Keep the existing cache; balance missing matches across both seasons.
    candidates=list({g["game_id"]:g for g in history if "Full Game" in g["scores"]}.values())
    cached={};missing=[]
    for g in candidates:
        p=CACHE/"summaries"/(g["game_id"]+".json")
        if p.exists():
            try:
                rows=json.loads(p.read_text())
                if isinstance(rows,list) and rows and all(
                    isinstance(r,dict) and r.get("game_id")==g["game_id"]
                    and r.get("game_date")==g["game_date"]
                    and r.get("team_id") in (g["away_team_id"],g["home_team_id"])
                    and r.get("player_id") for r in rows):
                    cached[g["game_id"]]=rows;continue
            except (OSError,ValueError,TypeError):pass
        missing.append(g)
    def one(g):
        try:
            rows=summary_players(get("summary",{"event":g["game_id"]}),g,teams)
            if rows:write(CACHE/"summaries"/(g["game_id"]+".json"),rows)
            return rows
        except Exception:return []
    if priority_team_ids:
        covered=Counter(tid for batch in cached.values() for tid in {r["team_id"] for r in batch if r.get("goals") is not None})
        queue=balanced_team_queue(missing,priority_team_ids,covered)
    else:queue=balanced_missing(missing)
    if max_requests is not None:queue=queue[:max(0,max_requests)]
    elif not full_backfill:queue=queue[:60]
    # The dedicated bootstrap can attempt all missing matches. A soft time
    # budget leaves time for publishing and saving cache on slow providers.
    deadline=time.monotonic()+(15*60 if full_backfill else 5*60)
    fresh=[];attempted=0;workers=8 if full_backfill else 6
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for i in range(0,len(queue),workers):
            if time.monotonic()>=deadline:break
            batch=queue[i:i+workers]
            fresh.extend(pool.map(one,batch));attempted+=len(batch)
    rows=[r for batch in list(cached.values())+fresh for r in batch]
    loaded={r["game_id"] for r in rows}
    by_season={}
    for year in sorted({g["game_date"][:4] for g in candidates}):
        ids={g["game_id"] for g in candidates if g["game_date"].startswith(year)}
        by_season[year]={"matches_with_players":len(ids&loaded),"historical_matches":len(ids)}
    return rows,{"matches_with_players":len(loaded),"historical_matches":len(candidates),
                 "by_season":by_season,"requests_attempted":attempted,
                 "requests_without_rows":attempted-sum(bool(batch) for batch in fresh),
                 "remaining_matches":len(candidates)-len(loaded),"full_backfill":full_backfill}


def aggregate_players(rows):
    grouped=defaultdict(list)
    for r in rows:grouped[r["player_id"],r["team_id"]].append(r)
    out=[]
    for group in grouped.values():
        last=max(group,key=lambda r:r["game_date"]);n=len(group)
        r={k:last[k] for k in ("player_id","player","team_id","team","position")}
        r.update(games=n,starts=sum(x["starts"] for x in group))
        for k in ("goals","assists","shots","shots_on_target","minutes","saves","yellow_cards","red_cards"):
            observed=[x[k] for x in group if x.get(k) is not None]
            r[k]=sum(observed) if observed else None
            r[k+"_per_game"]=round(sum(observed)/len(observed),3) if observed else None
            r[k+"_samples"]=len(observed)
        r["scoring_games"]=sum(x["goals"]>0 for x in group if x.get("goals") is not None)
        out.append(r)
    return out

def roster_ids(payload):
    """Read ESPN flat athletes, position groups and nested athlete entries."""
    ids=set()
    def walk(entries):
        if not isinstance(entries,list):return
        for entry in entries:
            if not isinstance(entry,dict):continue
            children=entry.get("items") or entry.get("athletes") or entry.get("players")
            if isinstance(children,list):
                walk(children);continue
            a=entry.get("athlete") or entry.get("player") or entry
            if isinstance(a,dict) and a.get("id"):ids.add(str(a["id"]))
    walk(payload.get("athletes") or payload.get("roster") or payload.get("players"))
    return ids

def roster(teams,ids):
    def one(tid):
        if norm(teams[tid]["name"]).startswith("tbd"):return tid,set()
        try:return tid,roster_ids(get(f"teams/{tid}/roster"))
        except Exception:return tid,set()
    with ThreadPoolExecutor(max_workers=5) as pool:return dict(pool.map(one,ids))

def graph_scorers(g,players,rosters,reports,latest_reports,market,minimum_samples=5):
    """Historical appearance scoring estimates, not confirmed lineup probabilities."""
    result=[]
    tids=(g["away_team_id"],g["home_team_id"])
    for r in players:
        tid=r["team_id"]
        if tid not in tids or r["player_id"] not in rosters.get(tid,set()) or r["goals_samples"]<minimum_samples:continue
        current=reports.get(tid)
        prior=latest_reports.get(tid)
        # Current dated reports override older official rows for the same player.
        def matches_player(x):
            return (str(x["player_id"])==r["player_id"] if x.get("player_id")
                    else norm(x.get("player"))==norm(r["player"]))
        matched=[x for x in (current or []) if matches_player(x)]
        if not matched:matched=[x for x in (prior or []) if matches_player(x)]
        if any(norm(x["status"]) not in ("available","active","probable") for x in matched):continue
        # Missing injury coverage is not a reason to erase verified historical data.
        p=(r["scoring_games"]+.5)/(r["goals_samples"]+1)
        quotes=[q for q in market.get("Full Game",{}).get("scorers",[]) if norm(q["player"])==norm(r["player"])]
        same=[x for x in players if x["team_id"] in tids and norm(x["player"])==norm(r["player"])]
        quote=max(quotes,key=lambda x:x["odds"]) if quotes and len(same)==1 else {}
        result.append({**r,"probability":p,"odds":quote.get("odds"),
                       "availability_status":"reported" if matched and current and any(matches_player(x) for x in current) else "unconfirmed"})
    return sorted(result,key=lambda x:-x["probability"])

def parse_markets(book,items):
    from providers.nba.nba_live_markets import american,rows,market_name
    output={}
    for m in items:
        name=norm(market_name(m));p="Full Game"
        for suffix,period in (("ht","1H"),("1h","1H"),("2h","2H")):
            if name.endswith(suffix):name=name[:-len(suffix)];p=period;break
        if name not in ("ml","spread","totals","bothteamstoscore","teamtotalhome","teamtotalaway","anytimegoalscorer","firstgoalscorer") and name not in pp.PROP_STATS and name!="playertoscore":continue
        target=output.setdefault(p,{})
        for r in rows(m):
            def prices(*keys):
                vals=[american(r.get(k)) for k in keys]
                return vals if all(x is not None for x in vals) else None
            if name in pp.PROP_STATS and p=="Full Game":
                quote=pp.parse_player_market(name,m,r,book,norm,number,american)
                if quote:target.setdefault("player_props",[]).append(quote)
            elif name=="ml":
                q=prices("away","draw","home")
                if q:target.setdefault("moneyline",dict(zip(("away","draw","home"),q),bookmaker=book))
            elif name in ("spread","totals","teamtotalhome","teamtotalaway"):
                line=number(r.get("hdp"));q=prices(*(("away","home") if name=="spread" else ("over","under")))
                # Only half-goal lines have unambiguous binary settlement.
                if line is None or abs(line%1-.5)>1e-8 or not q:continue
                k={"spread":"spread","totals":"total","teamtotalhome":"home_total","teamtotalaway":"away_total"}[name]
                cand=dict(zip(("away","home") if name=="spread" else ("over","under"),q),line=line,bookmaker=book)
                old=target.get(k)
                if not old or sum(abs(x+110) for x in q)<sum(abs(old[x]+110) for x in (("away","home") if name=="spread" else ("over","under"))):target[k]=cand
            elif name=="bothteamstoscore":
                q=prices("yes","no")
                if q:target.setdefault("btts",{"yes":q[0],"no":q[1],"bookmaker":book})
            elif name in ("anytimegoalscorer","playertoscore") and p=="Full Game":
                label=m.get("label") or m.get("player") or r.get("label") or r.get("player") or r.get("name")
                line=number(r.get("hdp",r.get("line")))
                # Anytime scoring means at least one goal, not 2+, 3+ or first goal.
                if line is not None and line!=.5:continue
                price=american(r.get("over",r.get("odds",r.get("price",r.get("yes")))))
                if isinstance(label,str) and label.strip() and price is not None:target.setdefault("scorers",[]).append({"player":label.strip(),"odds":price,"bookmaker":book})
    # Some books return multiple conflicting prices under the same player label.
    # Without an explicit distinction, never use the longest price as anytime.
    full=output.get("Full Game",{})
    if "scorers" in full:
        grouped=defaultdict(list)
        for q in full["scorers"]:grouped[norm(q["player"])].append(q)
        full["scorers"]=[qs[0] for qs in grouped.values() if len({q["odds"] for q in qs})==1]
    return output

def is_mls_league(league):
    """Allow only MLS first-team league and postseason names, not affiliate competitions."""
    if isinstance(league,dict):values=(league.get("name"),league.get("slug"))
    elif isinstance(league,str):values=(league,)
    else:return False
    bases=("mls","majorleaguesoccer","majorleaguesoccermls","mlsmajorleaguesoccer")
    prefixes=("","usa","us","unitedstates","usacanada","northamerica")
    stages=("","regularseason","playoff","playoffs","postseason","cup","cupplayoffs","mlscup","mlscupplayoffs","final","finals","easternconference","westernconference","easternconferenceplayoffs","westernconferenceplayoffs")
    allowed={prefix+base+stage for prefix in prefixes for base in bases for stage in stages}
    names=[norm(v) for v in values if v]
    # Both supplied identifiers must be compatible; explicitly exclude reserve leagues.
    return any(n in allowed or n in ("mlscup","usamlscup","unitedstatesmlscup") for n in names) and not any(
        any(bad in n for bad in ("nextpro","mlsnext","allstar","leaguescup","opencup","reserve","academy")) for n in names)

def team_keys(value):
    raw=norm(value)
    if not raw:return set()
    # Remove only standalone club suffixes; keep exact aliases and reject collisions.
    cleaned=norm(re.sub(r"\s+(?:FC|SC|CF)\.?$","",str(value).strip(),flags=re.I))
    # Saint/St. spelling is a provider naming difference, not a different club.
    variants={raw,cleaned}
    for key in list(variants):
        if key.startswith("saintlouis"):variants.add("stlouis"+key[len("saintlouis"):])
        if key.startswith("stlouis"):variants.add("saintlouis"+key[len("stlouis"):])
    return variants - {""}

def markets(games,teams):
    from providers.bookmakers import configured_books
    from providers.nba.nba_live_markets import api_get
    from providers.odds_bulk import fetch_many
    from providers.ufc.markets import snapshot_books,event_participants,event_stamp
    key=os.getenv("ODDS_API_IO_KEY")
    if not key or not games:return {},{"status":"no_key_or_games"}
    books=configured_books()
    try:
        leagues=api_get("leagues",{"apiKey":key,"sport":"football"})
        if isinstance(leagues,dict):leagues=leagues.get("leagues",leagues.get("data",[]))
        # Regular season and postseason may be advertised as separate leagues.
        if not isinstance(leagues,list):raise ValueError("Invalid football league response")
        slugs=sorted({x["slug"] for x in leagues if isinstance(x,dict) and x.get("slug") and is_mls_league(x)})
        nearby=[{"name":x.get("name"),"slug":x.get("slug")} for x in leagues
                if isinstance(x,dict) and any(v in norm(str(x.get("name"))+str(x.get("slug"))) for v in ("mls","majorleaguesoccer"))][:20]
        params={"apiKey":key,"sport":"football","status":"pending","limit":5000}
        events=[]
        for slug in slugs:
            batch=api_get("events",{**params,"league":slug})
            if isinstance(batch,dict):batch=batch.get("events",batch.get("data",[]))
            if not isinstance(batch,list):raise ValueError("Invalid MLS event response")
            events.extend(e for e in batch if isinstance(e,dict) and (not e.get("league") or is_mls_league(e["league"])))
        if not slugs or not events:
            # A dated event search can recover an MLS competition missing from the league directory.
            starts=[stamp(g["game_datetime_utc"]) for g in games]
            batch=api_get("events",{**params,"from":(min(starts)-timedelta(hours=2)).isoformat(),
                                    "to":(max(starts)+timedelta(hours=2)).isoformat()})
            if isinstance(batch,dict):batch=batch.get("events",batch.get("data",[]))
            if not isinstance(batch,list):raise ValueError("Invalid football event response")
            events.extend(e for e in batch if isinstance(e,dict) and is_mls_league(e.get("league")))
        aliases=defaultdict(set)
        for tid,t in teams.items():
            for v in [*t["aliases"],t["name"],t["abbr"]]:
                for key_name in team_keys(v):aliases[key_name].add(tid)
        def team_ids(value):
            return set().union(*(aliases[k] for k in team_keys(value)))
        targets={}
        for e in events:
            h,a=event_participants(e);dt=event_stamp(e);eid=e.get("id") or e.get("eventId")
            if not dt or not eid or e.get("status") not in (None,"pending"):continue
            ai,hi=team_ids(a),team_ids(h)
            match=[g for g in games if ai=={g["away_team_id"]} and hi=={g["home_team_id"]} and abs((dt-stamp(g["game_datetime_utc"])).total_seconds())<=7200]
            if len(match)==1:targets[str(eid)]=match[0]["game_id"]
        # Report unmatched provider identities to distinguish missing quotes from alias failures.
        unmatched=[{"home":event_participants(e)[0],"away":event_participants(e)[1],
                    "id":str(e.get("id") or e.get("eventId") or "")}
                   for e in events if str(e.get("id") or e.get("eventId") or "") not in targets][:20]
        # Ambiguous duplicate event matches are not used.
        counts=Counter(targets.values());targets={k:v for k,v in targets.items() if counts[v]==1}
        snaps=fetch_many(targets,lambda eid:api_get("odds",{"apiKey":key,"eventId":eid,"bookmakers":",".join(books)}),lambda ids:api_get("odds/multi",{"apiKey":key,"eventIds":",".join(ids),"bookmakers":",".join(books)}),workers=3)
        result={}
        for eid,gid in targets.items():
            snap=snaps.get(eid,{})
            if str(snap.get("id",snap.get("eventId","")))!=eid or snap.get("status") not in (None,"pending"):continue
            parts={}
            for book,items in snapshot_books(snap).items():
                if norm(book) not in {norm(b) for b in books}:continue
                for p,markets in parse_markets(book,items).items():
                    target=parts.setdefault(p,{})
                    for k,v in markets.items():
                        if k in ("scorers","player_props"):target.setdefault(k,[]).extend(v)
                        else:target.setdefault(k,v)
            result[gid]=parts
        quoted=sum(bool(parts) for parts in result.values())
        return result,{"status":"ok" if quoted else "no_verified_markets","matched":len(result),
                       "quoted":quoted,"events_found":len(events),"books":books,"leagues":slugs,"league_candidates":nearby,"unmatched_events":unmatched}
    except Exception as e:return {},{"status":"provider_error","error":type(e).__name__}

def matchup_scorer_picks(g,model,scorers,history,rows,require_odds=True,minimum_samples=10,lookback_days=None):
    """Conservative, uncalibrated pregame estimates using observed regulation appearances."""
    if not model:return []
    tids=(g["away_team_id"],g["home_team_id"])
    # Exclude extra-time and shootout matches from player scoring samples.
    from datetime import date
    cutoff=(date.fromisoformat(g["game_date"])-timedelta(days=lookback_days)).isoformat() if lookback_days else None
    games={x["game_id"]:x for x in history if x["game_date"]<g["game_date"]
           and (x["game_date"]>=cutoff if cutoff else x["game_date"][:4]==g["game_date"][:4])
           and x.get("status") in ("STATUS_FULL_TIME","STATUS_FINAL","STATUS_FINAL_FT")
           and "Full Game" in x["scores"]}
    observed=defaultdict(set);player_rows=defaultdict(dict)
    for r in rows:
        gid=r["game_id"];tid=r["team_id"]
        if gid not in games or tid not in tids:continue
        if r.get("goals") is not None:
            observed[tid].add(gid)
            player_rows[tid,r["player_id"]][gid]=r
    result=[]
    for s in scorers:
        if require_odds and s.get("odds") is None:continue
        tid=s["team_id"];appearances=player_rows[tid,s["player_id"]]
        if not appearances:continue
        first=min(games[gid]["game_date"] for gid in appearances)
        recent=sorted((gid for gid in observed[tid] if games[gid]["game_date"]>=first),
                      key=lambda gid:(games[gid]["game_date"],gid))[-24:]
        samples=[gid for gid in recent if gid in appearances]
        if len(samples)<minimum_samples:continue
        scored=sum(appearances[gid]["goals"]>0 for gid in samples)
        if not scored:continue
        actual_rate=sum(games[gid]["scores"]["Full Game"][0 if games[gid]["away_team_id"]==tid else 1]
                        for gid in samples)/len(samples)
        forecast=model["away_score" if tid==tids[0] else "home_score"]
        if actual_rate<=0 or forecast<=0:continue
        conditional=(scored+.5)/(len(samples)+1)
        adjusted=-math.expm1(math.log1p(-conditional)*forecast/actual_rate)
        # Nonappearance is treated conservatively as no goal, rather than
        # assuming a confirmed starting XI or any particular book's void rule.
        probability=adjusted*len(samples)/len(recent)
        if 0<probability<1:
            result.append({**s,"probability":probability,"model":"matchup-adjusted historical scoring and appearance baseline",
                           "model_samples":len(samples),"appearance_samples":len(recent)})
    return result

def candidates(g,model,market,scorers):
    result=[]
    def add(category,label,price,p):
        if price is not None and p is not None and 0<=p<=1:result.append({"game_id":g["game_id"],"matchup":g["away_team"]+" @ "+g["home_team"],"category":category,"label":label,"odds":price,"probability":p})
    if not model:return result
    a,h=model["away_score"],model["home_score"];pa,ph=distribution(a),distribution(h)
    ml=market.get("moneyline",{})
    for side,label,key in (("away",g["away_team"],"away_win_probability"),("draw","Draw","draw_probability"),("home",g["home_team"],"home_win_probability")):add("Moneylines",label+" ML",ml.get(side),model[key])
    for key,category in (("spread","Spreads"),("total","Over / Unders"),("home_total","Team Totals"),("away_total","Team Totals")):
        q=market.get(key,{})
        if "line" not in q:continue
        line=q["line"]
        if key=="spread":
            p=sum(x*y for i,x in enumerate(pa) for j,y in enumerate(ph) if j-i+line>0)
            add(category,f'{g["home_team"]} {line:+g}',q.get("home"),p);add(category,f'{g["away_team"]} {-line:+g}',q.get("away"),1-p)
        else:
            p=sum(x*y for i,x in enumerate(pa) for j,y in enumerate(ph) if (i+j if key=="total" else j if key=="home_total" else i)>line)
            prefix="" if key=="total" else (g["home_team"] if key=="home_total" else g["away_team"])+" "
            add(category,f"{prefix}Over {line:g}",q.get("over"),p);add(category,f"{prefix}Under {line:g}",q.get("under"),1-p)
    bt=market.get("btts",{});p=model["btts_probability"]
    add("Both Teams To Score","BTTS Yes",bt.get("yes"),p);add("Both Teams To Score","BTTS No",bt.get("no"),1-p)
    for s in scorers:
        if s.get("odds") is not None:add("Anytime Goal Scorer",s["player"]+" to score",s["odds"],s["probability"])
    return result

def run():
    from dotenv import load_dotenv
    load_dotenv(ROOT/".env")
    today=datetime.now(CT).date(); generated=datetime.now(timezone.utc).isoformat()
    teams=directory();games=schedule(teams,today)
    history=[g for g in games if g["game_date"]<=today.isoformat() and g["scores"]]
    pending=[g for g in games if g["state"]=="pre" and stamp(g["game_datetime_utc"])>datetime.now(timezone.utc)]
    dates=sorted({g["game_date"] for g in pending})[:2]
    # Current = earliest upcoming match date, next = following date (not arbitrary tomorrow).
    slates=[[g for g in pending if g["game_date"]==d] for d in dates]
    while len(slates)<2:slates.append([])
    active=slates[0]+slates[1]; ids=sorted({g[k] for g in active for k in ("away_team_id","home_team_id")})
    forecast,validation=train(history)
    rows,coverage=player_history(history,teams,full_backfill=os.getenv("MLS_FULL_BACKFILL","").lower()=="true")
    player_seasons={str(y):aggregate_players([r for r in rows if r["game_date"].startswith(str(y))]) for y in (today.year,today.year-1)}
    from providers.mls.availability import load as load_availability
    rosters=roster(teams,ids);reports,latest_reports,injury_coverage=load_availability(teams,ids,today,get); odds,market_status=markets(active,teams)
    regulation=pp.regulation_rows(history,rows)
    profiles=pp.recent_profiles(regulation)
    current_regulation=aggregate_players([r for r in regulation if r["game_date"].startswith(str(today.year))])
    for idx,slate in enumerate(slates):
        out=[]
        for g in slate:
            projections={p:m for p in PERIODS if (m:=forecast(g,p)) is not None}; market=odds.get(g["game_id"],{})
            scorers=graph_scorers(g,current_regulation,rosters,reports,latest_reports,market)
            from providers.soccer_stats import display_history
            h2h,recent_form=display_history(g,history)
            # Scorer selections use a distinct matchup-adjusted baseline; other player props stay disabled.
            scorer_picks=matchup_scorer_picks(g,projections.get("Full Game"),scorers,history,regulation,require_odds=False)
            game_profiles=pp.player_game_data(g,player_seasons[str(today.year)],rosters,reports,latest_reports,market,regulation,scorers,scorer_picks,norm)
            picks=candidates(g,projections.get("Full Game"),market.get("Full Game",{}),scorer_picks)+pp.prop_candidates(g,game_profiles)
            game_profiles=pp.display_player_props(g,game_profiles,regulation,market,scorers,norm)
            out.append({**g,"projections":projections,"markets":market,"scorers":sorted(scorers,key=lambda x:-x["probability"]),"history":h2h,"recent_form":recent_form,"picks":picks,"player_details":game_profiles})
        payload={"generated_at":generated,"slate_date":dates[idx] if idx<len(dates) else None,"schedule_status":"ok","games":out,"teams":list(teams.values()),"team_seasons":{str(y):team_stats(history,teams,y) for y in (today.year,today.year-1)},"player_seasons":player_seasons,"player_profiles":profiles,"current_season":today.year,"injuries":reports,"latest_availability":latest_reports,"availability_report":injury_coverage["official"],"coverage":{"injuries":injury_coverage,"rosters":{tid:len(pids) for tid,pids in rosters.items()},"players":coverage,"markets":market_status,"validation":validation},"model":"independent Poisson regulation goals; chronological baseline; uncalibrated"}
        for folder in ([OUT,WEB] if WEB.parent.parent.exists() else [OUT]):
            write(folder/("next" if idx else "")/"slate.json",payload)
    print("MLS update:",len(history),"history games; slates",list(map(len,slates)),"player coverage",coverage,"market coverage",market_status,"injury coverage",injury_coverage,flush=True)

if __name__=="__main__":run()
