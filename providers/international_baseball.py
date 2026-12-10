"""International baseball: isolated team models, genuine provider fixtures and markets."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from collections import defaultdict
from zoneinfo import ZoneInfo
import json, os, math, re, time
from providers.ncaa import update as shared
from providers.ncaa.baseball import team_block
from providers.nba import nba_live_markets as api
from providers.bookmakers import configured_books
from providers.odds_bulk import fetch_many
from providers.international_competitions import excluded_age_or_amateur, competition_name

CT=ZoneInfo("America/Chicago")
ROOT=Path(__file__).resolve().parents[1]
DEST=ROOT.parent/"alpha-wagerz-web/public/data/international/baseball"
def norm(s): return re.sub(r"[^a-z0-9]","",str(s or "").lower())
def excluded_league(value):
    n=norm(value)
    return excluded_age_or_amateur(value) or n.startswith(("usa","unitedstates","usamilb")) or any(x in n for x in ("virtual","esports","simulated","ebaseball","mlb","milb","minorleague","ncaa","college","university","majorleaguebaseball","triplea","doublea","higha","singlea","complexleague","appalachianleague","northwoodsleague","arizonafallleague"))

def league_name(row):
    if not isinstance(row,dict):return None
    names={norm(row.get("slug")),norm(row.get("name"))}
    if any(excluded_league(v) for v in (row.get("slug"),row.get("name"))):return None
    for label,aliases in {"NPB":{"japannpb","npb","japannpbplayoffs","japannipponprofessionalbaseball","nipponprofessionalbaseball","japannpbregularseason","japannpbclimaxseries"},"KBO":{"southkoreakbo","koreakbo","kbo","southkoreakboplayoffs","koreakboplayoffs","southkoreakboleague","koreakboleague","korearepublickbo","southkoreakoreabaseballorganization"},"World Baseball Classic":{"worldbaseballclassic","internationalworldbaseballclassic","worldworldbaseballclassic","internationalworldbaseballclassicwbc","worldbaseballclassicwbc","internationalwbc"}}.items():
        if names & aliases:return label
    # Preserve the established aliases; discover other real baseball competitions
    # from the licensed catalog without merging unrelated leagues by name.
    slug=str(row.get("slug") or "").strip()
    name=str(row.get("name") or "").strip()
    if not slug or not name:return None
    if any(x in n for n in names for x in ("virtual","esports","simulated","ebaseball","mlb","ncaabaseball","collegebaseball","majorleaguebaseball")):return None
    return competition_name(name)
def rows(p):
    if isinstance(p,list):return p
    if isinstance(p,dict):
        for k in ("events","leagues","data","results","items"):
            if isinstance(p.get(k),list):return p[k]
    raise ValueError("Unexpected provider list schema")
def get(endpoint,**params):
    for attempt in range(3):
        try:
            return api.api_get(endpoint,{"apiKey":os.environ["ODDS_API_IO_KEY"],**params})
        except (TimeoutError, ConnectionError, RuntimeError) as exc:
            retryable=isinstance(exc,(TimeoutError,ConnectionError)) or str(exc).startswith(("Network error:", "HTTP 429:", "HTTP 500:", "HTTP 502:", "HTTP 503:", "HTTP 504:"))
            if not retryable or attempt==2:raise
            print("Retrying",endpoint,params.get("league",""),"attempt",attempt+2,flush=True)
            time.sleep(2**attempt)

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
def grade(leg, result):
    if not result:return "pending"
    a,h=result["away_runs"],result["home_runs"]
    side,kind,line=leg["side"],leg["kind"],leg["line"]
    margin=(h-a if side=="home" else a-h)
    value=margin if kind=="moneyline" else margin+line if kind=="spread" else (a+h-line)*(1 if side=="over" else -1)
    return "win" if value>0 else "loss" if value<0 else "push"

def candidates(g):
    m=g.get("model") or {};market=g.get("market") or {};out=[]
    if not m:return out
    def cdf(v,sd):return .5*(1+math.erf(v/(sd*math.sqrt(2)))) if sd and sd>0 else None
    def add(kind,side,line,price,p):
        if not isinstance(price,int) or isinstance(price,bool) or abs(price)<100 or not isinstance(p,(int,float)) or not 0<p<1:return
        implied=100/(100+price) if price>0 else -price/(100-price)
        if p<=implied:return
        name=g.get(side+"_name",side.title())
        pick=name+" ML" if kind=="moneyline" else f"{name} {line:+g}" if kind=="spread" else f"{side.title()} {line:g}"
        out.append({"id":g["game_id"]+":"+kind+":"+side,"game_id":g["game_id"],"league":g["league"],"game":g["away_name"]+" @ "+g["home_name"],"kind":kind,"side":side,"line":line,"pick":pick,"odds":price,"probability":p})
    ml=market.get("moneyline") or {};sp=market.get("spread") or {};tot=market.get("total") or {}
    for side in ("away","home"):
        p=m.get(side+"_win_probability")
        if isinstance(p,(int,float)):add("moneyline",side,0,ml.get(side),p/100)
        line=sp.get(side+"_line")
        # Half-run lines avoid uncertain push probabilities in the baseline.
        if isinstance(line,(float,int)) and abs(line)%1==.5:
            add("spread",side,line,sp.get(side+"_odds"),cdf(m[side+"_margin"]+line,m.get("margin_sd")))
    line=tot.get("line")
    if isinstance(line,(float,int)) and line%1==.5:
        p=cdf(m["projected_total"]-line,m.get("total_sd"))
        if p is not None:
            add("total","over",line,tot.get("over_odds"),p)
            add("total","under",line,tot.get("under_odds"),1-p)
    return out

def tickets(games):
    legs=sorted([l for g in games for l in candidates(g)],key=lambda l:(-l["probability"],l["id"]))
    def decimal(p):return 1+p/100 if p>0 else 1+100/abs(p)
    def ticket(ls):
        d=math.prod(decimal(l["odds"]) for l in ls)
        return {"legs":ls,"odds":round(100*(d-1)) if d>=2 else round(-100/(d-1)),"probability":math.prod(l["probability"] for l in ls)}
    out={}
    for kind in ("moneyline","spread","total","combos"):
        pool=[l for l in legs if kind=="combos" or l["kind"]==kind]
        out["straight:"+kind]=[ticket([l]) for l in pool if l["odds"]>=-150][:6]
        for typ,threshold in (("parlay",500),("lotto",10000)):
            selected=[];seen=set()
            for start in range(min(len(pool),60)):
                batch=[];ids=set()
                for l in pool[start:]+pool[:start]:
                    if l["game_id"] in ids:continue
                    batch.append(l);ids.add(l["game_id"])
                    if len(batch)>=3:
                        t=ticket(batch[:]);key=tuple(sorted(x["id"] for x in batch))
                        if t["odds"]>=threshold and key not in seen and (kind!="combos" or len({x["kind"] for x in batch})>1):
                            selected.append(t);seen.add(key);break
                    if len(batch)>=20:break
                if len(selected)>=6:break
            out[typ+":"+kind]=selected
    return out

def settle_tickets(groups, results):
    for group in groups.values():
        for t in group:
            for l in t["legs"]:l["grade"]=grade(l,results.get(l["game_id"]))
            states=[l["grade"] for l in t["legs"]]
            t["grade"]="loss" if "loss" in states else "pending" if "pending" in states else "push" if all(s=="push" for s in states) else "win"
    return groups

def run():
    now=datetime.now(CT);today=now.date();books=configured_books()
    catalog=rows(get("leagues",sport="baseball",all="true"))
    print("Baseball league catalog:", [(r.get("slug"),r.get("name")) for r in catalog if isinstance(r,dict)],flush=True)
    leagues={r["slug"]:league_name(r) for r in catalog if isinstance(r,dict) and r.get("slug") and league_name(r)}
    if not leagues:raise RuntimeError("No matching international baseball leagues in full provider catalog; see slug/name diagnostic above")
    old={}
    path=DEST/"history.json"
    if path.exists():old={g["game_id"]:g for g in json.loads(path.read_text())["games"] if not excluded_league(g.get("league")) and not excluded_league(g.get("league_slug"))}
    for g in old.values():
        g["league"]=leagues.get(g["league_slug"],competition_name(g["league"]))
        for side in ("away","home"):g[side+"_team_id"]=g["league"]+":"+norm(g[side+"_name"])
    pending={};history=dict(old);coverage={}
    for slug,label in leagues.items():
        coverage[slug]={"history":"ok","schedule":"ok"}
        try:
            start=max(datetime(2025,12,1).date(),today-timedelta(days=14 if any(g["league_slug"]==slug for g in old.values()) else 730))
            while start<=today:
                end=min(start+timedelta(days=29),today)
                batch=rows(get("historical/events",sport="baseball",league=slug,**{"from":start.isoformat()+"T00:00:00Z","to":(end+timedelta(days=1)).isoformat()+"T00:00:00Z"}))
                for e in batch:
                    g=final(e,event(e,label,slug),now)
                    if g and league_name(e.get("league"))==label and e["league"].get("slug")==slug:history[g["game_id"]]=g
                start=end+timedelta(days=1)
        except (TimeoutError, ConnectionError, RuntimeError, ValueError) as exc:
            coverage[slug]["history"]="unavailable"
            print("::warning::Baseball historical refresh failed:",slug,type(exc).__name__,flush=True)
        fresh={}
        try:
            for e in rows(get("events",sport="baseball",league=slug,status="pending",**{"from":now.astimezone(timezone.utc).isoformat(),"to":(now+timedelta(days=30)).astimezone(timezone.utc).isoformat()})):
                g=event(e,label,slug)
                if g and league_name(e.get("league"))==label and e["league"].get("slug")==slug and e.get("status")=="pending" and datetime.fromisoformat(g["game_datetime_utc"])>now:fresh[g["game_id"]]=g
            pending.update(fresh)
        except (TimeoutError, ConnectionError, RuntimeError, ValueError) as exc:
            coverage[slug]["schedule"]="unavailable"
            print("::warning::Baseball schedule refresh failed:",slug,type(exc).__name__,flush=True)
    if not any(v["schedule"]=="ok" for v in coverage.values()):
        raise RuntimeError("All international baseball schedules failed; retain previous R2 publication")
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
            # Accept only exact full-game labels; exclude inning and alternate markets.
            for book,ms in api.bookmaker_items(item,books):
                allowed=[]
                for x in ms:
                    n=norm(api.market_name(x))
                    if n in {"ml","moneyline","runline","spread","handicap","total","totals","gametotal","overunder"}:
                        allowed.append({**x,"name":"Spread" if n=="runline" else "Total" if n in {"totals","gametotal","overunder"} else api.market_name(x)})
                full,_=api.parse_team(book,allowed)
                market=api.merge_market(market,full)
        g["model"]=forecasts[g["league"]](g["away_team_id"],g["home_team_id"],"Full Game",g["league"]=="World Baseball Classic")
        g["market"]=market
    archive_path=DEST/"archive.json"
    archived=json.loads(archive_path.read_text()).get("games",[]) if archive_path.exists() else []
    archive={g["game_id"]:g for g in archived if not excluded_league(g.get("league")) and not excluded_league(g.get("league_slug"))}
    for g in archive.values():g["league"]=leagues.get(g["league_slug"],competition_name(g["league"]))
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
    data={"coverage":coverage,"generated_at":now.isoformat(),"current_season":today.year,"last_season":today.year-1,"leagues":leagues,"validation":validation,"teams":list(teams.values()),"current":[g for g in games if g["game_date"]==today.isoformat()],"next":[g for g in games if g["game_date"]==future],"previous":[g for g in archive.values() if g.get("result") and g["game_date"]==previous]}
    # Freeze the exact displayed ticket groups once per league/date selection.
    ticket_path=DEST/"tickets.json"
    stored=json.loads(ticket_path.read_text()) if ticket_path.exists() else {}
    results={gid:{"away_runs":g["away_runs"],"home_runs":g["home_runs"]} for gid,g in history.items()}
    data["picks"]={}
    valid_ids=set(history)|set(pending)|set(archive)
    for slate in ("current","next","previous"):
        data["picks"][slate]={}
        for label in ["All",*sorted(set(leagues.values())|{g["league"] for g in finals})]:
            subset=[g for g in data[slate] if label=="All" or g["league"]==label]
            date=subset[0]["game_date"] if subset else None
            key=str(date)+":"+label
            if slate!="previous" and date:
                stored.setdefault(key,tickets(subset))
            groups={category:[ticket for ticket in ts if all(not excluded_league(l.get("league")) and l.get("game_id") in valid_ids for l in ticket["legs"])] for category,ts in stored.get(key,{}).items()}
            if key in stored:stored[key]=groups
            data["picks"][slate][label]=settle_tickets(groups,results) if slate=="previous" else groups
    save(ticket_path,stored)
    for name,payload in [("history.json",{"games":finals}),("archive.json",{"games":list(archive.values())}),("feed.json",data)]:save(DEST/name,payload)
    print("International baseball:",len(finals),"verified finals;",len(games),"pending fixtures")
if __name__=="__main__":run()
