"""Independent international basketball scoring models using licensed fixtures."""
from datetime import datetime, timedelta, timezone
from collections import defaultdict
from pathlib import Path
import json, math, re
from providers.international_baseball import get, rows, event, save, tickets
from providers.ncaa import update as shared
from providers.nba import nba_live_markets as api
from providers.bookmakers import configured_books
from providers.odds_bulk import fetch_many
from providers.international_competitions import excluded_age_or_amateur, competition_name, basketball_gender

ROOT=Path(__file__).resolve().parents[1]
DEST=ROOT.parent/"alpha-wagerz-web/public/data/international/basketball"
PERIODS=("Full Game","Q1","Q2","Q3","Q4","1H","2H")
def eligible(row):
    if not isinstance(row,dict) or not row.get("slug") or not row.get("name"):return False
    if any(excluded_age_or_amateur(row.get(k)) for k in ("slug","name")):return False
    s=re.sub(r"[^a-z0-9]","",str(row["slug"]).lower())
    n=re.sub(r"[^a-z0-9]","",str(row["name"]).lower())
    return not any(v.startswith(("usa","unitedstates")) or any(x in v for x in ("virtual","esports","simulated","ebasketball","ncaa","collegebasketball","nbagleague")) or v in ("nba","wnba","nbaplayoffs","wnbaplayoffs") for v in (s,n))
def gender(row):return basketball_gender(row)
def pair(v):
    if not isinstance(v,dict):return None
    a,h=(v.get(k) for k in ("away","home"))
    if any(isinstance(x,bool) or x is None for x in (a,h)):return None
    try:a,h=float(a),float(h)
    except (TypeError,ValueError):return None
    return [int(a),int(h)] if all(math.isfinite(x) and x>=0 and x.is_integer() for x in (a,h)) else None
def scores(e):
    if e.get("status") not in ("settled","finished"):return {}
    raw=e.get("scores") or {};parts=raw.get("periods") or {}
    out={}
    full=pair(raw)
    if full is None:return out
    out["Full Game"]=full
    for i in range(1,5):
        v=pair(parts.get("q"+str(i))) or pair(parts.get("p"+str(i)))
        if v is not None:out["Q"+str(i)]=v
    if all("Q"+str(i) in out for i in range(1,5)):
        if any(sum(out["Q"+str(i)][j] for i in range(1,5))>full[j] for j in (0,1)):
            return {"Full Game":full}
    for h,qs in (("1H",("Q1","Q2")),("2H",("Q3","Q4"))):
        if all(q in out for q in qs):out[h]=[sum(out[q][j] for q in qs) for j in (0,1)]
    return out
def participant_logo(e,side):
    """Only use an explicit logo supplied for this participant."""
    participant=e.get(side)
    values=[e.get(side+"Logo"),e.get(side+"_logo")]
    if isinstance(participant,dict):values.extend([participant.get("logo"),participant.get("image")])
    for value in values:
        if isinstance(value,str) and re.fullmatch(r"https://[^\s<>]+",value):return value
    return None

def attach_metadata(g,e):
    for side in ("away","home"):
        logo=participant_logo(e,side)
        if logo:g[side+"_logo"]=logo
    return g

def observed_tables(teams,year):
    """Rank observed calendar-year records, not official competition standings."""
    groups=defaultdict(list)
    for t in teams.values():
        z=t["seasons"].get(str(year))
        if z and z["games"]:groups[(t["gender"],t["league"])].append((t,z))
    for group in groups.values():
        group.sort(key=lambda x:(-x[1]["win_pct"],-(x[1]["points_g"]-x[1]["allowed_g"]),x[0]["team_name"]))
        previous=None;rank=0
        for i,(t,z) in enumerate(group,1):
            key=(z["win_pct"],z["points_g"]-z["allowed_g"])
            if key!=previous:rank=i
            previous=key
            z["observed_rank"]=rank

def read(name,default):
    p=DEST/name
    return json.loads(p.read_text()) if p.exists() else default
def run():
    now=datetime.now(shared.CT);today=now.date();day=today.isoformat()
    catalog=rows(get("leagues",sport="basketball",all="true"))
    leagues={x["slug"]:{"name":competition_name(x["name"]),"gender":gender(x)} for x in catalog if eligible(x)}
    if not leagues:raise RuntimeError("No eligible international basketball competitions")
    history=read("history.json",{});archive=read("archive.json",{});pending={};coverage={}
    def normalize_game(g):
        meta=leagues[g["league_slug"]];g["league"]=meta["name"];g["gender"]=meta["gender"]
        for side in ("away","home"):g[side+"_team_id"]=meta["gender"]+":"+meta["name"]+":"+shared.norm(g[side+"_name"])
        return g
    history={k:normalize_game(g) for k,g in history.items() if g.get("league_slug") in leagues}
    archive={k:normalize_game(g) for k,g in archive.items() if g.get("league_slug") in leagues}
    for slug,meta in leagues.items():
        label=meta["name"];local={};upcoming={}
        try:
            start=max(datetime(2025,12,1).date(),today-timedelta(days=14 if any(g["league_slug"]==slug for g in history.values()) else 365))
            while start<=today:
                end=min(today,start+timedelta(days=29))
                for e in rows(get("historical/events",sport="basketball",league=slug,**{"from":start.isoformat()+"T00:00:00Z","to":(end+timedelta(days=1)).isoformat()+"T00:00:00Z"})):
                    g=event(e,label,slug);sc=scores(e)
                    if g and sc and (e.get("league") or {}).get("slug")==slug and datetime.fromisoformat(g["game_datetime_utc"])<now:
                        g.update(scores=sc,gender=meta["gender"],away_team_id=slug+":"+shared.norm(g["away_name"]),home_team_id=slug+":"+shared.norm(g["home_name"]));local[g["game_id"]]=normalize_game(attach_metadata(g,e))
                start=end+timedelta(days=1)
            for e in rows(get("events",sport="basketball",league=slug,status="pending",**{"from":now.astimezone(timezone.utc).isoformat(),"to":(now+timedelta(days=14)).astimezone(timezone.utc).isoformat()})):
                g=event(e,label,slug)
                if g and (e.get("league") or {}).get("slug")==slug and e.get("status")=="pending" and datetime.fromisoformat(g["game_datetime_utc"])>now:
                    g.update(gender=meta["gender"],away_team_id=slug+":"+shared.norm(g["away_name"]),home_team_id=slug+":"+shared.norm(g["home_name"]));upcoming[g["game_id"]]=normalize_game(attach_metadata(g,e))
            history.update(local);pending.update(upcoming);coverage[slug]="ok"
        except Exception as exc:
            coverage[slug]="unavailable";print(slug,type(exc).__name__,flush=True)
    if not any(v=="ok" for v in coverage.values()):raise RuntimeError("All basketball leagues failed")
    shared.CONFIG["international-basketball"]={"window":25,"periods":{p:() for p in PERIODS[1:]}}
    books=configured_books()
    days=sorted({g["game_date"] for g in pending.values() if g["game_date"]>=day})
    next_day=next((d for d in days if d>day),None)
    active={k:g for k,g in pending.items() if g["game_date"] in (day,next_day)}
    snapshots=fetch_many(active,lambda eid:get("odds",eventId=eid,bookmakers=",".join(books)),lambda ids:get("odds/multi",eventIds=",".join(ids),bookmakers=",".join(books)),workers=3) if active else {}
    by_league=defaultdict(list)
    for g in history.values():by_league[(g["gender"],g["league"])].append(g)
    forecasts={};validation={}
    for slug in {(g["gender"],g["league"]) for g in active.values()}:
        forecasts[slug],validation[" | ".join(slug)]=shared.train("international-basketball",[{"date":g["game_date"],"away":g["away_team_id"],"home":g["home_team_id"],"neutral":False,"scores":g["scores"]} for g in by_league[slug] if g["game_date"]<day])
    for gid,g in active.items():
        full={};periods={};item=snapshots.get(gid,{})
        if isinstance(item,dict) and str(item.get("id",item.get("eventId","")))==gid and item.get("status") in (None,"pending"):
            for book,markets in api.bookmaker_items(item,books):
                f,ps=api.parse_team(book,markets);full=api.merge_market(full,f)
                for p,m in ps.items():
                    if p in PERIODS:periods[p]=api.merge_market(periods.get(p),m)
        forecast=forecasts[(g["gender"],g["league"])]
        g["projections"]={p:forecast(g["away_team_id"],g["home_team_id"],p,False) for p in PERIODS}
        g["markets"]={"Full Game":full,**periods};g["model"]=g["projections"]["Full Game"];g["market"]=full
        prior=sorted([x for x in by_league[(g["gender"],g["league"])] if x["game_date"]<g["game_date"]],key=lambda x:x["game_datetime_utc"],reverse=True)
        ids={g["away_team_id"],g["home_team_id"]}
        g["history"]=[x for x in prior if {x["away_team_id"],x["home_team_id"]}==ids][:10]
        g["recent_form"]={tid:[x for x in prior if tid in (x["away_team_id"],x["home_team_id"])][:5] for tid in ids}
        archive[gid]=g
    for gid,g in archive.items():
        if gid in history:g["result"]=history[gid]["scores"]
    cutoff=(today-timedelta(days=120)).isoformat()
    archive={k:g for k,g in archive.items() if g["game_date"]>=cutoff}
    previous=max((g["game_date"] for g in archive.values() if g.get("result") and g["game_date"]<day),default=None)
    # Team records are observed calendar-year results, not official standings.
    teams={}
    for g in history.values():
        for j,side in enumerate(("away","home")):
            tid=g[side+"_team_id"];t=teams.setdefault(tid,{"team_id":tid,"team_name":g[side+"_name"],"league":g["league"],"league_slug":g["league_slug"],"gender":g["gender"],"seasons":{}})
            z=t["seasons"].setdefault(g["game_date"][:4],{"games":0,"wins":0,"losses":0,"points":0,"allowed":0})
            a,b=g["scores"]["Full Game"][j],g["scores"]["Full Game"][1-j]
            z["games"]+=1;z["wins"]+=int(a>b);z["losses"]+=int(a<b);z["points"]+=a;z["allowed"]+=b
    # Retain source-provided logos, including teams with no historical games yet.
    for g in sorted([*history.values(),*archive.values(),*active.values()],key=lambda g:g["game_datetime_utc"]):
        for side in ("away","home"):
            tid=g[side+"_team_id"]
            t=teams.setdefault(tid,{"team_id":tid,"team_name":g[side+"_name"],"league":g["league"],"league_slug":g["league_slug"],"gender":g["gender"],"seasons":{}})
            if g.get(side+"_logo"):t["logo"]=g[side+"_logo"]
    for t in teams.values():
        for z in t["seasons"].values():
            z.update(points_g=z["points"]/z["games"],allowed_g=z["allowed"]/z["games"],win_pct=100*z["wins"]/z["games"])
    for year in (today.year,today.year-1):observed_tables(teams,year)
    feed={"standings_basis":"observed calendar-year results; not official league standings","generated_at":now.isoformat(),"leagues":leagues,"coverage":coverage,"validation":validation,"teams":list(teams.values()),"current_season":today.year,"last_season":today.year-1,"current":[g for g in archive.values() if g["game_date"]==day],"next":[g for g in active.values() if g["game_date"]==next_day],"previous":[g for g in archive.values() if previous and g["game_date"]==previous and g.get("result")]}
    stored=read("tickets.json",{});feed["picks"]={}
    for slate in ("current","next","previous"):
        feed["picks"][slate]={}
        for key in ("All","Men","Women",*sorted({m["gender"]+":"+m["name"] for m in leagues.values()})):
            gs=[g for g in feed[slate] if key=="All" or key==g["gender"] or key==g["gender"]+":"+g["league"]]
            if not gs:continue
            date=gs[0]["game_date"];k=date+":"+key
            if slate!="previous" and all(datetime.fromisoformat(g["game_datetime_utc"])>now for g in gs):stored[k]=tickets(gs)
            groups=json.loads(json.dumps(stored.get(k,{})))
            if slate=="previous":
                from providers.international_baseball import settle_tickets
                groups=settle_tickets(groups,{gid:{"away_runs":g["scores"]["Full Game"][0],"home_runs":g["scores"]["Full Game"][1]} for gid,g in history.items()})
            feed["picks"][slate][key]=groups
    for name,obj in (("history.json",history),("archive.json",archive),("tickets.json",stored),("feed.json",feed)):save(DEST/name,obj)
    print("International basketball:",len(leagues),"competitions;",len(active),"active fixtures",flush=True)
if __name__=="__main__":run()
