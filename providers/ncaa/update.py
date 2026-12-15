"""Independent men's Division I basketball / FBS football data foundation.

ESPN IDs are the canonical joins. Historical scores are never used as live
odds. The scoring model is a baseline with chronological residual validation,
not a calibrated college betting system. No professional-league priors.
"""
from collections import defaultdict, deque, Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import argparse
import json
import math
import os
import re
import statistics
import unicodedata

import pandas as pd
import requests

ROOT = Path(__file__).resolve().parents[2]
CT = ZoneInfo("America/Chicago")
ESPN = "https://site.api.espn.com/apis/site/v2/sports/"
ARCHIVE = "https://github.com/sportsdataverse/sportsdataverse-data/releases/download/"
CONFIG = {
    "basketball": dict(endpoint="basketball/mens-college-basketball", group=50,
        tag="espn_mens_college_basketball_schedules", file="mbb_schedule",
        odds_sport="basketball", league_tokens=("ncaab","ncaamb","ncaabasketball","ncaamensbasketball","menscollegebasketball","collegebasketball"),
        periods={"1H":(0,), "2H":(1,)}, history_days=35, window=25),
    "football": dict(endpoint="football/college-football", group=80,
        tag="cfb_schedules", file="cfb_schedules", odds_sport="american-football",
        league_tokens=("ncaaf","ncaafootball","collegefootball","ncaafbs"),
        periods={"Q1":(0,), "Q2":(1,), "Q3":(2,), "Q4":(3,), "1H":(0,1), "2H":(2,3)},
        history_days=105, window=12),
}

def now():
    return datetime.now(CT)

def norm(v):
    return "".join(c for c in unicodedata.normalize("NFKD",str(v or "")).casefold() if c.isalnum())

def uid(v):
    try:
        n=float(v)
        return str(int(n)) if math.isfinite(n) and n.is_integer() and n>0 else ""
    except (TypeError,ValueError):
        return ""

def number(v):
    try:
        n=float(v)
        return n if math.isfinite(n) else None
    except (TypeError,ValueError):
        return None

def save(path,obj):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj,ensure_ascii=False,allow_nan=False,indent=2)+"\n",encoding="utf-8")
    tmp.replace(path)

def fetch(cfg,endpoint,params=None):
    r=requests.get(ESPN+cfg["endpoint"]+"/"+endpoint,params=params,
        timeout=(4,10),headers={"Accept":"application/json","User-Agent":"AlphaWagerz/1.0"})
    r.raise_for_status()
    return r.json()

def date_for(value):
    try:
        d=datetime.fromisoformat(str(value).replace("Z","+00:00"))
        return d.astimezone(CT) if d.tzinfo else None
    except (TypeError,ValueError):
        return None

def season_for(sport,day):
    return day.year+int(day.month>=8) if sport=="basketball" else day.year-int(day.month<3)

def parse_lines(value):
    # Pandas/Arrow may represent nested parquet lists as numpy arrays.
    # Decode JSON arrays as well as the existing delimited numeric format.
    if not isinstance(value,(list,tuple,str)) and hasattr(value,"tolist"):
        value=value.tolist()
    if isinstance(value,str) and value.strip().startswith("["):
        try:
            decoded=json.loads(value)
            if isinstance(decoded,list):value=decoded
        except ValueError:
            pass
    if isinstance(value,(list,tuple)):
        values=[number(x.get("value") if isinstance(x,dict) else x) for x in value]
    elif isinstance(value,str) and re.fullmatch(r"\s*[\[\(]?\s*\d+(?:\s*[,;|]\s*\d+)*\s*[\]\)]?\s*",value):
        values=[float(v) for v in re.findall(r"\d+",value)]
    else:
        return []
    return [int(v) for v in values] if values and all(v is not None and v>=0 and v.is_integer() for v in values) else []

def period_scores(cfg,away,home,ascore,hscore):
    a,h=parse_lines(away),parse_lines(home)
    n=2 if cfg["group"]==50 else 4
    if len(a)!=len(h) or len(a)<n or sum(a)!=ascore or sum(h)!=hscore:
        return {}
    # Regulation only; do not roll overtime into second half.
    return {k:[sum(a[i] for i in indices),sum(h[i] for i in indices)] for k,indices in cfg["periods"].items()}

def archive(sport,year,cache):
    cfg=CONFIG[sport]
    name=f'{cfg["file"]}_{year}.parquet'
    path=cache/name
    cache.mkdir(parents=True,exist_ok=True)
    if not path.exists() or (year>=season_for(sport,now().date()) and now().timestamp()-path.stat().st_mtime>18*3600):
        tmp=path.with_suffix(".tmp")
        try:
            with requests.get(f'{ARCHIVE}{cfg["tag"]}/{name}',stream=True,timeout=(5,30)) as response:
                response.raise_for_status()
                with tmp.open("wb") as f:
                    for chunk in response.iter_content(1024*1024):f.write(chunk)
            frame=pd.read_parquet(tmp)
            if not {"game_id","away_id","home_id"}.issubset(frame.columns) or frame.empty:
                raise ValueError("Unexpected archive schema")
            tmp.replace(path)
        except Exception:
            tmp.unlink(missing_ok=True)
            if not path.exists():raise
    frame=pd.read_parquet(path)
    out=[]
    for row in frame.to_dict("records"):
        if sport=="basketball":
            if row.get("status_type_name")!="STATUS_FINAL" or not bool(row.get("status_type_completed")):continue
            # Retain verified final scores against non-Division I schools.
            # The same games can already enter through the recent scoreboard.
            if number(row.get("season_type")) not in (2,3):continue
            a,h=number(row.get("away_score")),number(row.get("home_score"))
            day=str(row.get("game_date"))[:10]
            lines=period_scores(cfg,row.get("away_linescores"),row.get("home_linescores"),a,h)
        else:
            if row.get("status")!="STATUS_FINAL" or not bool(row.get("completed")) or row.get("fbs_game") is not True:continue
            if number(row.get("season_type_id")) not in (2,3):continue
            a,h=number(row.get("away_points")),number(row.get("home_points"))
            dt=date_for(row.get("start_date"))
            day=dt.date().isoformat() if dt else ""
            lines={}
        gid,ai,hi=uid(row.get("game_id")),uid(row.get("away_id")),uid(row.get("home_id"))
        if not gid or not ai or not hi or ai==hi or a is None or h is None or min(a,h)<0 or a==h:continue
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}",day) or day>=now().date().isoformat():continue
        out.append({"id":gid,"date":day,"season":year,"away":ai,"home":hi,"neutral":row.get("neutral_site") is True,
                    "scores":{"Full Game":[a,h],**lines}})
    return out

def scoreboard(sport,day,cache):
    cfg=CONFIG[sport]
    p=cache/f"scoreboard-{day.isoformat()}.json"
    past=day<now().date()-timedelta(days=2)
    if past and p.exists():
        raw=json.loads(p.read_text(encoding="utf-8"))
    else:
        raw=fetch(cfg,"scoreboard",{"dates":day.strftime("%Y%m%d"),"groups":cfg["group"],"limit":1000})
        if not isinstance(raw.get("events"),list) or len(raw["events"])>=1000:
            raise ValueError("Incomplete ESPN scoreboard")
        # Do not permanently cache games that have not actually finished.
        if past and all(e.get("status",{}).get("type",{}).get("state")=="post" for e in raw["events"]):
            save(p,raw)
    events=raw["events"]
    if sport=="football":
        # The date scoreboard may provide the week at the top level rather
        # than on every event. Only inherit it for the same regular season.
        season=raw.get("season") or {}
        if isinstance(season,dict) and number(season.get("type"))==2:
            events=[{**e,"week":raw.get("week") if e.get("week") is None else e.get("week")} if
                    number((e.get("season") or {}).get("type"))==2 and
                    number(season.get("year")) is not None and
                    number((e.get("season") or {}).get("year"))==number(season.get("year"))
                    else e for e in events]
    return events

def football_schedule_metadata(event,competition,season_type):
    """Preserve provider week and named postseason event; never infer week from date."""
    def week_number(value):
        if isinstance(value,dict):value=value.get("number")
        if isinstance(value,bool):return None
        n=number(value)
        return int(n) if n is not None and n.is_integer() and 0<=n<=30 else None
    week=week_number(event.get("week"))
    if week is None:week=week_number(competition.get("week"))
    names=[]
    for source in (competition,event):
        notes=source.get("notes")
        if not isinstance(notes,list):continue
        for note in notes:
            if not isinstance(note,dict):continue
            headline=note.get("headline")
            if isinstance(headline,str) and headline.strip():
                names.append(" ".join(headline.split()))
    # CFP stages take priority over bowl branding when both are reported.
    for name in names:
        lower=name.casefold()
        if re.search(r"\b(?:cfp|college football playoff)\b",lower):
            stage=None
            if re.search(r"\b(?:first|1st)\s+round\b",lower):stage="First Round"
            elif re.search(r"\bquarter[ -]?finals?\b",lower):stage="Quarterfinal"
            elif re.search(r"\bsemi[ -]?finals?\b",lower):stage="Semifinal"
            elif re.search(r"\b(?:national championship|championship(?: game)?|final)\b",lower):stage="National Championship"
            return {"week":week,"season_type":int(season_type),"event_name":name,
                    "schedule_label":"CFP "+stage if stage and stage!="National Championship" else stage or "College Football Playoff"}
    for name in names:
        if re.search(r"\bchampionship\b",name,re.I):
            return {"week":week,"season_type":int(season_type),"event_name":name,"schedule_label":name}
    if season_type==3:
        for name in names:
            if re.search(r"\b(?:bowl|classic)\b",name,re.I):
                return {"week":week,"season_type":3,"event_name":name,"schedule_label":name}
        return {"week":week,"season_type":3,"event_name":None,"schedule_label":"Postseason"}
    return {"week":week,"season_type":int(season_type),"event_name":None,
            "schedule_label":f"Week {week}" if week is not None else None}

def event_record(sport,e,teams):
    cfg=CONFIG[sport]
    comps=e.get("competitions",[])
    if len(comps)!=1:return None
    c=comps[0];st=c.get("status",{}).get("type",{})
    dt=date_for(c.get("date",e.get("date")))
    season=number(e.get("season",{}).get("year"))
    typ=number(e.get("season",{}).get("type"))
    if dt is None or season is None or typ not in (2,3):return None
    by={x.get("homeAway"):x for x in c.get("competitors",[])}
    if set(by)!={"away","home"}:return None
    gid=uid(e.get("id"));ids={}
    for side,x in by.items():
        t=x.get("team") or {};tid=uid(t.get("id"))
        if not tid or not t.get("displayName"):return None
        ids[side]=tid
        if t.get("isNational"):return None
        teams[tid]={"id":tid,"abbr":str(t.get("abbreviation") or tid).upper(),
            "name":t["displayName"],"logo":t.get("logo") or next((l.get("href") for l in t.get("logos",[]) if l.get("href")),None),
            "aliases":[v for v in (t.get("displayName"),t.get("shortDisplayName"),t.get("location"),
                         (str(t.get("location",""))+" "+str(t.get("name",""))).strip()) if v]}
    if not gid or ids["away"]==ids["home"]:return None
    day=dt.date().isoformat()
    row={"game_id":gid,"game_date":day,"game_datetime_utc":dt.astimezone(timezone.utc).isoformat(),
        "season":str(int(season)),"status":"scheduled","status_code":1,"is_neutral":c.get("neutralSite") is True,
        "venue":(c.get("venue") or {}).get("fullName"),"time_tbd":bool(c.get("timeValid") is False or e.get("timeValid") is False)}
    if sport=="football":
        row.update(football_schedule_metadata(e,c,typ))
    for side,x in by.items():
        row[side+"_team_id"]=ids[side]
        row[side+"_record"]=next((r.get("summary") for r in x.get("records",[]) if r.get("type")=="total" or r.get("name")=="overall"),None)
    if st.get("name")=="STATUS_FINAL" and st.get("completed") is True and day<now().date().isoformat():
        a,h=number(by["away"].get("score")),number(by["home"].get("score"))
        if a is None or h is None or min(a,h)<0 or a==h:return None
        return {"id":gid,"date":day,"season":int(season),"away":ids["away"],"home":ids["home"],
            "neutral":row["is_neutral"],"scores":{"Full Game":[a,h],**period_scores(cfg,by["away"].get("linescores"),by["home"].get("linescores"),a,h)}}
    if st.get("state")=="pre" and not any(v in str(st.get("name","")).lower() for v in ("cancel","postpon","suspend")) and dt>=now():
        return row
    return None

def team_directory(cfg):
    data=fetch(cfg,"teams",{"limit":1000,"groups":cfg["group"]})
    teams={}
    for s in data.get("sports",[]):
        for league in s.get("leagues",[]):
            for entry in league.get("teams",[]):
                t=entry.get("team",{});tid=uid(t.get("id"))
                if not tid or not t.get("displayName"):continue
                teams[tid]={"id":tid,"abbr":str(t.get("abbreviation") or tid).upper(),"name":t["displayName"],
                    "logo":next((x.get("href") for x in t.get("logos",[]) if x.get("href")),None),
                    "aliases":[v for v in (t.get("displayName"),t.get("shortDisplayName"),t.get("location"),
                        (str(t.get("location",""))+" "+str(t.get("name",""))).strip()) if v]}
    if len(teams)<100:raise ValueError("Incomplete college team directory")
    return teams

def collect(sport,cache,teams):
    today=now().date();cfg=CONFIG[sport]
    history={};upcoming={};errors=[]
    dates=[today+timedelta(days=i) for i in range(-cfg["history_days"],15)]
    def get(day):
        try:return day,scoreboard(sport,day,cache),None
        except Exception as e:return day,[],type(e).__name__
    with ThreadPoolExecutor(max_workers=8) as pool:
        for day,events,error in pool.map(get,dates):
            if error:
                errors.append((day.isoformat(),error))
                if day>=today:raise RuntimeError("Unverified future schedule "+day.isoformat())
            for e in events:
                row=event_record(sport,e,teams)
                if not row:continue
                if "scores" in row:history[row["id"]]=row
                elif row["game_date"]>=today.isoformat():upcoming[row["game_id"]]=row
    # Display abbreviation collisions must not become team identity collisions.
    counts=Counter(t["abbr"] for t in teams.values())
    for tid,t in teams.items():
        if counts[t["abbr"]]>1:t["abbr"]+=f"-{tid}"
    for row in upcoming.values():
        for side in ("away","home"):
            t=teams[row[side+"_team_id"]]
            row[side+"_team"]=row[side+"_abbr"]=t["abbr"]
    ordered=sorted(upcoming.values(),key=lambda x:x["game_datetime_utc"])
    days=sorted({g["game_date"] for g in ordered})[:2]
    return history,[[g for g in ordered if g["game_date"]==d] for d in (days+[None,None])[:2]],errors

def train(sport,games):
    """Predict before observing each date; estimate residual dispersion on prior games.

    Rolling team scoring and opposing defense; no NFL/NBA constants.
    Previous-season observations decay via the bounded history window.
    """
    window=CONFIG[sport]["window"]
    league=defaultdict(lambda:[0,0.0,0,0.0]);hist=defaultdict(lambda:defaultdict(lambda:deque(maxlen=window)))
    errors=defaultdict(list)
    half_shares=defaultdict(lambda:[0,0.0,0.0])
    def predict(a,h,p,neutral):
        l=league[p];ar=hist[p][a];hr=hist[p][h]
        if l[0]<50 or min(len(ar),len(hr))<5:return None
        mu=l[1]/l[0]
        adv=l[3]/l[2] if l[2] and not neutral else 0
        def adj(rows,i):return (sum(x[i] for x in rows)+5*mu)/(len(rows)+5)
        return max(0,(adj(ar,0)+adj(hr,1))/2-adv/2),max(0,(adj(hr,0)+adj(ar,1))/2+adv/2)
    def half_fallback(a,h,p,neutral):
        # Use only prior observed college half scores and an independently
        # computed full-game forecast. No fixed 50/50 split or invented scores.
        if sport!="basketball" or p not in ("1H","2H"):return None
        count,numerator,denominator=half_shares[p]
        if count<50 or denominator<=0:return None
        share=numerator/denominator
        full=predict(a,h,"Full Game",neutral)
        if not full or not 0<share<1:return None
        return full[0]*share,full[1]*share
    by_day=defaultdict(list)
    for g in games:by_day[g["date"]].append(g)
    for day in sorted(by_day):
        updates=[]
        for g in by_day[day]:
            a,h=g["away"],g["home"]
            for p,(av,hv) in g["scores"].items():
                pre=predict(a,h,p,g["neutral"])
                if pre:errors[p].append((hv-av-(pre[1]-pre[0]),hv+av-sum(pre)))
                if sport=="basketball" and p in ("1H","2H"):
                    # Validate the fallback independently, strictly before this date.
                    alt=half_fallback(a,h,p,g["neutral"])
                    if alt:errors["fallback_"+p].append((hv-av-(alt[1]-alt[0]),hv+av-sum(alt)))
                updates.append((a,h,p,av,hv,g["neutral"]))
        for a,h,p,av,hv,neutral in updates:
            hist[p][a].append((av,hv));hist[p][h].append((hv,av))
            l=league[p];l[0]+=1;l[1]+=(av+hv)/2
            if not neutral:l[2]+=1;l[3]+=hv-av
        if sport=="basketball":
            for g in by_day[day]:
                scores=g["scores"]
                if not all(k in scores for k in ("Full Game","1H","2H")):continue
                total=sum(scores["Full Game"])
                if total<=0 or sum(scores["1H"])+sum(scores["2H"])>total:continue
                for p in ("1H","2H"):
                    share=half_shares[p];share[0]+=1;share[1]+=sum(scores[p]);share[2]+=total
    def forecast(a,h,p,neutral=False):
        f=predict(a,h,p,neutral);err=errors[p]
        fallback=False
        if (not f or len(err)<50) and sport=="basketball" and p in ("1H","2H"):
            f=half_fallback(a,h,p,neutral);err=errors["fallback_"+p];fallback=True
        if not f or len(err)<50:return None
        if fallback:
            # Include bias in the residual scale for the less specific model.
            ms=math.sqrt(statistics.mean(x[0]**2 for x in err));ts=math.sqrt(statistics.mean(x[1]**2 for x in err))
        else:
            ms=statistics.stdev(x[0] for x in err);ts=statistics.stdev(x[1] for x in err)
        if min(ms,ts)<=0:return None
        av,hv=f; margin=hv-av
        prob=.5*(1+math.erf(margin/(ms*math.sqrt(2))))
        return {"away_score":round(av,2),"home_score":round(hv,2),"projected_total":round(av+hv,2),
            "home_margin":round(margin,2),"away_margin":round(-margin,2),
            "home_win_probability":round(100*prob,5),"away_win_probability":round(100*(1-prob),5),
            "margin_sd":ms,"total_sd":ts,"validation_samples":len(err),
            "sample_games":min(len(hist["Full Game" if fallback else p][a]),len(hist["Full Game" if fallback else p][h])),
            **({"method":"full_game_half_share","half_share_samples":half_shares[p][0]} if fallback else {})}
    return forecast,{p:{"residual_samples":len(e),"margin_rmse":math.sqrt(statistics.mean(x[0]**2 for x in e)),
        "total_rmse":math.sqrt(statistics.mean(x[1]**2 for x in e))} for p,e in errors.items() if e}

def college_league(cfg,event):
    lg=event.get("league") or {}
    vals=[lg.get("slug"),lg.get("name")] if isinstance(lg,dict) else [lg]
    for v in vals:
        n=norm(v)
        if "women" in n or "womens" in n or "ncaaw" in n:continue
        if cfg["odds_sport"]=="american-football" and n in {
            "usacollege","usaconferenceusachampionship","usasunbeltconferencechampionship",
            "usapac12conferencechampionship","usabig12conferencechampionship",
            "usamountainwestconferencechampionship","usaatlanticcoastconferencechampionship",
            "usamidamericanconferencechampionship","usasoutheasternconferencechampionship",
            "usaamericanconferencechampionship","usabigtenconferencechampionship"}:
            # FBS conference championships use separate observed provider league slugs.
            # The subsequent exact ESPN-team/date join is still mandatory.
            return True
        if n in {"ncaa","usancaa"} or any(n==t or n=="usa"+t or n=="unitedstates"+t for t in cfg["league_tokens"]):
            return True
    return False

def market_families(market):
    return sorted(k for k in ("moneyline","spread","total","team_totals") if market.get(k))


def college_market_snapshot(sport,item,books):
    from providers.nba import nba_live_markets as shared
    from providers.ufc.markets import snapshot_books
    full_game={};periods={};quotes=[];audit={}
    for book,items in snapshot_books(item).items():
        if norm(book) not in {norm(b) for b in books}:continue
        if sport=="football":
            from providers.touchdown_markets import parse_anytime
            quotes.extend(parse_anytime(book,items))
        full,parts=shared.parse_team(book,items)
        full_game=shared.merge_market(full_game,full)
        for p,m in parts.items():
            if p in CONFIG[sport]["periods"] and market_families(m):
                periods[p]=shared.merge_market(periods.get(p),m)
        audit[book]={"names":sorted({shared.market_name(m) for m in items})[:150],
                     "full_game":market_families(full),
                     "periods":{p:market_families(m) for p,m in parts.items() if market_families(m)}}
    return full_game,periods,quotes,audit


def missing_college_periods(sport,periods):
    return [p for p in CONFIG[sport]["periods"]
            if not all((periods.get(p) or {}).get(k) for k in ("moneyline","spread","total"))]


def add_moneyline_probabilities(market):
    """Two-sided, same-market no-vig probability, not an Alpha prediction."""
    ml=market.get("moneyline")
    if not isinstance(ml,dict):return
    def implied(price):
        v=number(price)
        if v is None or abs(v)<100:return None
        return 100/(100+v) if v>0 else -v/(100-v)
    away,home=implied(ml.get("away")),implied(ml.get("home"))
    if away is None or home is None:return
    ml.update(away_implied_probability=away,home_implied_probability=home,
              away_no_vig_probability=away/(away+home),home_no_vig_probability=home/(away+home))


def market_rows(sport,games,teams):
    from providers.bookmakers import configured_books
    from providers.nba import nba_live_markets as shared
    from providers.odds_bulk import fetch_many
    from providers.ufc.markets import event_participants,event_stamp
    cfg=CONFIG[sport];key=os.getenv("ODDS_API_IO_KEY")
    if not key or not games:return [],{"status":"no_key_or_games"}
    books=configured_books()
    # Exact identity + local date, never use NCAA abbreviations as aliases.
    aliases=defaultdict(set)
    for tid,t in teams.items():
        for v in [t["name"],*t["aliases"]]:
            if norm(v):aliases[norm(v)].add(tid)
    try:
        events=shared.api_get("events",{"apiKey":key,"sport":cfg["odds_sport"],"status":"pending",
            "from":now().astimezone(timezone.utc).isoformat(),
            "to":(datetime.fromisoformat(games[-1]["game_datetime_utc"])+timedelta(days=1)).isoformat(),"limit":1000})
        if isinstance(events,dict):events=events.get("events",events.get("data",[]))
        if not isinstance(events,list):raise ValueError("Invalid events")
        index=defaultdict(set)
        leagues=Counter(str((e.get("league") or {}).get("slug") or (e.get("league") or {}).get("name")) if isinstance(e.get("league"),dict) else str(e.get("league")) for e in events if isinstance(e,dict))
        for e in events:
            if not isinstance(e,dict) or not college_league(cfg,e):continue
            h,a=event_participants(e);dt=event_stamp(e);eid=e.get("id") or e.get("eventId")
            ah,aa=aliases[norm(h)],aliases[norm(a)]
            if dt and eid and len(ah)==len(aa)==1:
                index[(next(iter(aa)),next(iter(ah)),dt.astimezone(CT).date().isoformat())].add(str(eid))
        targets={}
        for g in games:
            matches=index[(g["away_team_id"],g["home_team_id"],g["game_date"])]
            if len(matches)==1:targets[next(iter(matches))]=g
        snapshots=fetch_many(targets,lambda eid:shared.api_get("odds",{"apiKey":key,"eventId":eid,"bookmakers":",".join(books)}),
            lambda ids:shared.api_get("odds/multi",{"apiKey":key,"eventIds":",".join(ids),"bookmakers":",".join(books)}),workers=3)
        rows=[];market_audit={};retry_count=0
        # At most four additional single-event requests, football only, to
        # distinguish incomplete bulk results from unavailable book markets.
        for eid,g in targets.items():
            item=snapshots.get(eid,{})
            if not isinstance(item,dict) or str(item.get("id",item.get("eventId","")))!=eid or item.get("status") not in (None,"pending"):continue
            full,periods,quotes,audit=college_market_snapshot(sport,item,books)
            diagnostic={"bulk":audit,"missing_before_retry":missing_college_periods(sport,periods)}
            if sport=="football" and diagnostic["missing_before_retry"] and retry_count<4:
                retry_count+=1
                try:
                    fresh=shared.api_get("odds",{"apiKey":key,"eventId":eid,"bookmakers":",".join(books)})
                    if isinstance(fresh,dict) and isinstance(fresh.get("data"),dict):fresh=fresh["data"]
                    if not isinstance(fresh,dict) or str(fresh.get("id",fresh.get("eventId","")))!=eid or fresh.get("status") not in (None,"pending"):
                        raise ValueError("Unverified single-event snapshot")
                    fresh_full,fresh_periods,fresh_quotes,fresh_audit=college_market_snapshot(sport,fresh,books)
                    diagnostic["single"]=fresh_audit
                    # Preserve complete existing two-sided markets. Fill only
                    # missing families from the independently verified event.
                    full=shared.merge_market(full,fresh_full)
                    for p,m in fresh_periods.items():
                        periods[p]=shared.merge_market(periods.get(p),m)
                    if not quotes:quotes=fresh_quotes
                except Exception as exc:
                    diagnostic["single_error"]=type(exc).__name__
            diagnostic["missing_after_retry"]=missing_college_periods(sport,periods)
            diagnostic["configured_books"]=books
            market_audit[str(g["game_id"])]=diagnostic
            add_moneyline_probabilities(full)
            row={"game_id":g["game_id"],"away_team":g["away_team"],"home_team":g["home_team"],
                 "full_game":full,"periods":periods}
            if sport=="football":row["anytime_td_quotes"]=quotes
            rows.append(row)
        return rows,{"status":"ok" if any(market_families(r["full_game"]) or r["periods"] for r in rows) else "no_quotes",
                     "matched":len(targets),"market_games":len(rows),"event_leagues":dict(leagues),
                     "single_event_retries":retry_count,"period_market_audit":market_audit}
    except Exception as e:
        return [],{"status":"provider_error","error":type(e).__name__}

def run(sport):
    cfg=CONFIG[sport];cache=ROOT/"data/cache/ncaa"/sport
    teams=team_directory(cfg)
    recent,slates,failures=collect(sport,cache,teams)
    year=season_for(sport,now().date())
    historical={};archive_errors={}
    for y in (year-1,year):
        try:
            for g in archive(sport,y,cache):historical[g["id"]]=g
        except Exception as e:archive_errors[str(y)]=type(e).__name__
    for gid,g in recent.items():
        if gid in historical:
            g={**g,"scores":{**historical[gid]["scores"],**g["scores"]}}
        historical[gid]=g
    if not historical:raise RuntimeError("No verified college history")
    period_archive={}
    if sport=="football":
        from providers.ncaa.period_history import enrich_football_history
        period_archive=enrich_football_history(historical,year,cache)
    forecast,validation=train(sport,list(historical.values()))
    markets,coverage=market_rows(sport,[g for slate in slates for g in slate],teams)
    from providers.ncaa.injuries import load_injuries
    injuries,status,injury_coverage=load_injuries(sport,cfg,teams,slates)
    previous_injuries=[]
    if sport=="football":
        from providers.ncaa.availability import previous_game_reports
        try:
            previous_injuries,previous_coverage=previous_game_reports(teams,slates,historical,now().date(),injuries,injury_coverage)
        except Exception as exc:
            previous_coverage={"status":"unavailable","error":type(exc).__name__}
        injury_coverage["previous_reports"]=previous_coverage
    from providers.ncaa.ats import load_ats
    ats_by_year,ats_diagnostics=load_ats(year,cache,teams,historical,sport=sport)
    team_stats=[]
    for tid,t in teams.items():
        blocks={}
        for label,y in (("current_season",year),("last_season",year-1)):
            scores=[]
            for g in historical.values():
                if g["season"]!=y or tid not in (g["away"],g["home"]):continue
                a,h=g["scores"]["Full Game"];scores.append((a,h) if g["away"]==tid else (h,a))
            n=len(scores);w=sum(a>b for a,b in scores)
            blocks[label]={"season":str(y),"games":n,"record":{"wins":w,"losses":n-w,"win_pct":w/n if n else None},
                "per_game":{"pts":statistics.mean(a for a,b in scores),"pts_allowed":statistics.mean(b for a,b in scores),
                            "point_diff":statistics.mean(a-b for a,b in scores)} if n else {}}
            blocks[label]["ats"]=ats_by_year.get(y,{}).get(tid)
        team_stats.append({"team":t["abbr"],"team_name":t["name"],"team_id":tid,**blocks})
    stamp=datetime.now(timezone.utc).isoformat()
    meta={"generated_at":stamp,"league":"NCAA "+sport.title(),"current_season":str(year),"last_season":str(year-1),
          "model_version":"college-scoring-baseline-v2" if sport=="basketball" else "college-scoring-baseline-v1","calibrated":False}
    feeds={"teams.json":[{k:v for k,v in t.items() if k!="aliases"} for t in teams.values()],
        "team_stats.json":{**meta,"teams":team_stats},"model_status.json":{**meta,"history_games":len(historical),
        "archive_errors":archive_errors,"historical_scoreboard_errors":failures,"score_model":validation,"market_coverage":coverage,
        "injury_status":status,"injury_coverage":injury_coverage,"slate_games":[len(x) for x in slates]}}
    feeds["model_status.json"]["period_history"]={"archives":period_archive,"games_with_periods":sum(len(g["scores"])>1 for g in historical.values()),"games_total":len(historical)}
    feeds["model_status.json"]["ats_coverage"]=ats_diagnostics
    feeds["team_stats.json"]["ats_coverage"]=ats_diagnostics
    from providers.ncaa.players import load_player_stats
    game_logs={}
    basketball_matchups,basketball_baskets=[],[]
    player_data=load_player_stats(sport,year,cache,historical,teams,game_logs=game_logs)
    feeds["player_stats.json"]={**meta,**player_data}
    feeds["model_status.json"]["player_history"]={k:v for k,v in player_data.items() if k!="players"}
    feeds["model_status.json"]["player_count"]=len(player_data["players"])
    td_models,td_quotes=[],[]
    if sport=="football":
        from providers.touchdown_markets import college_td_quotes,college_rosters
        from providers.ncaa.matchup_history import matchup_players
        rosters=college_rosters(cfg,slates,fetch)
        td_models,td_quotes,td_coverage=college_td_quotes(cfg,slates,markets,player_data["players"],teams,injuries,fetch,rosters=rosters)
        for slate in slates:
            for game in slate:game["players"]=matchup_players(game,game_logs,historical,rosters,teams)
        feeds["model_status.json"]["matchup_history_coverage"]={str(g["game_id"]):{side:{"roster_players":len(rows),"players_with_history":sum(r["games_vs_opponent"]>0 for r in rows)} for side,rows in g["players"].items()} for slate in slates for g in slate}
        feeds["model_status.json"]["touchdown_coverage"]=td_coverage
    if sport=="basketball":
        from providers.touchdown_markets import college_rosters
        from providers.ncaa.basketball_details import load_openings,build_basketball
        with ThreadPoolExecutor(max_workers=2) as pool:
            roster_job=pool.submit(college_rosters,cfg,slates,fetch)
            opening_job=pool.submit(load_openings,year,cache)
            rosters=roster_job.result();openings,archive_coverage=opening_job.result()
        basketball_matchups,basketball_baskets,detail_coverage=build_basketball(slates,year,game_logs,historical,rosters,teams,injuries,openings,player_data["available_seasons"])
        feeds["model_status.json"]["basketball_details"]={**detail_coverage,"opening_archives":archive_coverage,"calibrated":False}
    for i,slate in enumerate(slates):
        prefix="next/" if i else ""
        sm={**meta,"slate_date":slate[0]["game_date"] if slate else None,"game_count":len(slate)}
        ids={g["game_id"] for g in slate}
        mrows=[r for r in markets if r["game_id"] in ids]
        projections=[];nfl_projections=[];nfl_periods=[];nfl_markets=[]
        for g in slate:
            a,h=g["away_team_id"],g["home_team_id"]
            model=forecast(a,h,"Full Game",g["is_neutral"])
            if model:model["projected_winner"]=g["home_team"] if model["home_margin"]>=0 else g["away_team"]
            periods={k:v for k in cfg["periods"] if (v:=forecast(a,h,k,g["is_neutral"])) is not None}
            projections.append({**g,"model":model or {},"periods":periods})
            if model:
                nfl_projections.append({**g,"projected_score":{"away":model["away_score"],"home":model["home_score"]},
                    "projected_total":model["projected_total"],"expected_margin":model["home_margin"],
                    "projected_margin":model["home_margin"],"away_win_probability":model["away_win_probability"]/100,
                    "home_win_probability":model["home_win_probability"]/100,"margin_sd":model["margin_sd"],"total_sd":model["total_sd"]})
            nfl_periods.append({"game_id":g["game_id"],"away":g["away_team"],"home":g["home_team"],
                "periods":{("1st Half" if k=="1H" else "2nd Half" if k=="2H" else k):
                    {"away_points":v["away_score"],"home_points":v["home_score"],"away_win_probability":v["away_win_probability"]/100,
                     "home_win_probability":v["home_win_probability"]/100,"sample_games":v["sample_games"],
                     "margin_sd":v["margin_sd"],"total_sd":v["total_sd"],"validation_samples":v["validation_samples"],
                     **({"method":v["method"],"half_share_samples":v["half_share_samples"]} if v.get("method")=="full_game_half_share" else {})} for k,v in periods.items()}})
        for r in mrows:
            f=r["full_game"];sp=f.get("spread") or {};tot=f.get("total") or {}
            nfl_markets.append({"game_id":r["game_id"],"away_team":r["away_team"],"home_team":r["home_team"],
                "moneyline":f.get("moneyline"),"spread":{"away":sp.get("away_line"),"home":sp.get("home_line"),
                "away_price":sp.get("away_odds"),"home_price":sp.get("home_odds")},"game_total":tot.get("line"),
                "game_total_prices":{"over":tot.get("over_odds"),"under":tot.get("under_odds")},"team_totals":f.get("team_totals"),
                "source":{"provider":"Odds-API.io","sportsbook":f.get("bookmaker")}})
        files={"slate.json":{"games":slate},"betting_projections.json":{"games":projections},"team_projections.json":{"games":projections},
            "live_team_markets.json":{"games":mrows},"injuries.json":{"injuries":injuries,"status":status,"coverage":injury_coverage,"games":slate},
            "game_projections.json":{"games":nfl_projections},"period_projections.json":{"games":nfl_periods},
            "period_markets.json":{"games":mrows},"market.json":{"games":nfl_markets}}
        if sport=="football":
            slate_team_ids={g[side+"_team_id"] for g in slate for side in ("away","home")}
            files["injuries.json"]["previous_injuries"]=[r for r in previous_injuries if r["team_id"] in slate_team_ids]
            files["touchdown_projections.json"]={"players":[p for p in td_models if p["game_id"] in ids]}
            files["player_props.json"]={"props":[q for q in td_quotes if q["game_id"] in ids]}
        if sport=="basketball":
            files["player_matchups.json"]={"games":[g for g in basketball_matchups if g["game_id"] in ids]}
            files["first_basket.json"]={"games":[g for g in basketball_baskets if g["game_id"] in ids],"model":"historical opening field goal baseline","calibrated":False}
        for name,payload in files.items():feeds[prefix+name]={**sm,**payload}
    # Validate all JSON before writing, and publish only this sport's files.
    for v in feeds.values():json.dumps(v,allow_nan=False)
    for root in (ROOT/"data/processed/ncaa"/sport,ROOT.parent/"alpha-wagerz-web/public/data/ncaa"/sport):
        for name,payload in feeds.items():save(root/name,payload)
    print("NCAA",sport,"published",feeds["model_status.json"],flush=True)

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("sport",choices=CONFIG)
    run(parser.parse_args().sport)
