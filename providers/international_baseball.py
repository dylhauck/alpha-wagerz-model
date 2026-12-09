"""International baseball: isolated team models, genuine provider fixtures and markets."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from collections import defaultdict
from zoneinfo import ZoneInfo
import json, os, math, re
from providers.ncaa import update as shared
from providers.ncaa.baseball import team_block
from providers.nba import nba_live_markets as api
from providers.bookmakers import configured_books
from providers.odds_bulk import fetch_many

CT=ZoneInfo("America/Chicago")
ROOT=Path(__file__).resolve().parents[1]
DEST=ROOT.parent/"alpha-wagerz-web/public/data/international/baseball"
def norm(s): return re.sub(r"[^a-z0-9]","",str(s or "").lower())
def league_name(row):
    if not isinstance(row,dict):return None
    names={norm(row.get("slug")),norm(row.get("name"))}
    for label,aliases in {"NPB":{"japannpb","npb","japannpbplayoffs","japannipponprofessionalbaseball"},"KBO":{"southkoreakbo","koreakbo","kbo","southkoreakboplayoffs","koreakboplayoffs"},"World Baseball Classic":{"worldbaseballclassic","internationalworldbaseballclassic","worldworldbaseballclassic"}}.items():
        if names & aliases:return label
def rows(p):
    if isinstance(p,list):return p
    if isinstance(p,dict):
        for k in ("events","leagues","data","results","items"):
            if isinstance(p.get(k),list):return p[k]
    raise ValueError("Unexpected provider list schema")
def get(endpoint,**params):
    return api.api_get(endpoint,{"apiKey":os.environ["ODDS_API_IO_KEY"],**params})
def event(e,label,slug):
    if not isinstance(e,dict):return None
    a,h=e.get("away"),e.get("home")
    if not isinstance(a,str) or not isinstance(h,str) or not norm(a) or not norm(h) or norm(a)==norm(h) or not e.get("id"):return None
    if any(norm(n) in {"tbd","tba","unknown","winner","loser"} for n in (a,h)):return None
    try:
        dt=datetime.fromisoformat(e["date"].replace("Z","+00:00"))
        if dt.tzinfo is None:return None
    except (KeyError,ValueError,TypeError):return None
    return {"game_id":str(e["id"]),"league":label,"league_slug":slug,"game_date":dt.astimezone(CT).date().isoformat(),"game_datetime_utc":dt.astimezone(timezone.utc).isoformat(),"season":str(dt.year),"away_name":a,"home_name":h,"away_team":a,"home_team":h,"away_team_id":label+":"+norm(a),"home_team_id":label+":"+norm(h)}
def final(e,g,now):
    if not g or e.get("status") not in ("settled","finished") or datetime.fromisoformat(g["game_datetime_utc"])>=now:return None
    s=e.get("scores")
    if not isinstance(s,dict):return None
    a,h=s.get("away"),s.get("home")
    try:
        if isinstance(a,bool) or isinstance(h,bool):return None
        av,hv=float(a),float(h)
        if not all(math.isfinite(x) and x>=0 and x.is_integer() for x in (av,hv)):return None
    except (TypeError,ValueError):return None
    return {**g,"away_runs":int(av),"home_runs":int(hv)}
def save(path,data):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix(".tmp");tmp.write_text(json.dumps(data,ensure_ascii=False,allow_nan=False),encoding="utf-8");tmp.replace(path)
def run():
    now=datetime.now(CT);today=now.date();books=configured_books()
    catalog=rows(get("leagues",sport="baseball"))
    leagues={r["slug"]:league_name(r) for r in catalog if isinstance(r,dict) and r.get("slug") and league_name(r)}
    if not leagues:raise RuntimeError("No matching international baseball leagues found")
    old={}
    path=DEST/"history.json"
    if path.exists():old={g["game_id"]:g for g in json.loads(path.read_text())["games"]}
    pending={};history=dict(old)
    for slug,label in leagues.items():
        start=today-timedelta(days=14 if any(g["league_slug"]==slug for g in old.values()) else 730)
        while start<=today:
            end=min(start+timedelta(days=29),today)
            batch=rows(get("historical/events",sport="baseball",league=slug,**{"from":start.isoformat()+"T00:00:00Z","to":(end+timedelta(days=1)).isoformat()+"T00:00:00Z"}))
            for e in batch:
                g=final(e,event(e,label,slug),now)
                if g:history[g["game_id"]]=g
            start=end+timedelta(days=1)
        for e in rows(get("events",sport="baseball",league=slug,status="pending",**{"from":now.astimezone(timezone.utc).isoformat(),"to":(now+timedelta(days=30)).astimezone(timezone.utc).isoformat()})):
            g=event(e,label,slug)
            if g and e.get("status")=="pending" and datetime.fromisoformat(g["game_datetime_utc"])>now:pending[g["game_id"]]=g
    games=sorted(pending.values(),key=lambda g:g["game_datetime_utc"])
    finals=sorted(history.values(),key=lambda g:g["game_datetime_utc"])
    shared.CONFIG["international-baseball"]={"window":25,"periods":{}}
    forecasts={};validation={}
    for label in set(leagues.values()):
        forecasts[label],validation[label]=shared.train("international-baseball",[{"date":g["game_date"],"away":g["away_team_id"],"home":g["home_team_id"],"neutral":label=="World Baseball Classic","scores":{"Full Game":[g["away_runs"],g["home_runs"]]}} for g in finals if g["league"]==label])
    snapshots=fetch_many(pending,lambda eid:get("odds",eventId=eid,bookmakers=",".join(books)),lambda ids:get("odds/multi",eventIds=",".join(ids),bookmakers=",".join(books)),workers=3) if pending else {}
    for g in games:
        item=snapshots.get(g["game_id"],{})
        market={}
        if isinstance(item,dict) and str(item.get("id",item.get("eventId","")))==g["game_id"] and item.get("status") in (None,"pending"):
            market,_,_,_=shared.college_market_snapshot("international-baseball",item,books)
        g["model"]=forecasts[g["league"]](g["away_team_id"],g["home_team_id"],"Full Game",g["league"]=="World Baseball Classic")
        g["market"]=market
    archive_path=DEST/"archive.json"
    archived=json.loads(archive_path.read_text()).get("games",[]) if archive_path.exists() else []
    archive={g["game_id"]:g for g in archived}
    for g in games:
        if g["model"] and g["market"]:archive.setdefault(g["game_id"],g)
    for gid,g in archive.items():
        if gid in history:g["result"]={k:history[gid][k] for k in ("away_runs","home_runs")}
    teams={}
    for g in finals:
        for side in ("away","home"):
            tid=g[side+"_team_id"];teams[tid]={"team_id":tid,"team_name":g[side+"_name"],"league":g["league"]}
    for tid,t in teams.items():
        t["seasons"]={str(y):team_block([{"away_id":g["away_team_id"],"home_id":g["home_team_id"],"away_runs":g["away_runs"],"home_runs":g["home_runs"]} for g in finals if g["season"]==str(y)],tid) for y in (today.year,today.year-1)}
    future=next((g["game_date"] for g in games if g["game_date"]>today.isoformat()),None)
    previous=max((g["game_date"] for g in archive.values() if g.get("result")),default=None)
    data={"generated_at":now.isoformat(),"current_season":today.year,"last_season":today.year-1,"leagues":leagues,"validation":validation,"teams":list(teams.values()),"current":[g for g in games if g["game_date"]==today.isoformat()],"next":[g for g in games if g["game_date"]==future],"previous":[g for g in archive.values() if g.get("result") and g["game_date"]==previous]}
    for name,payload in [("history.json",{"games":finals}),("archive.json",{"games":list(archive.values())}),("feed.json",data)]:save(DEST/name,payload)
    print("International baseball:",len(finals),"verified finals;",len(games),"pending fixtures")
if __name__=="__main__":run()
