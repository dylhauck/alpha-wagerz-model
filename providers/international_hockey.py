"""Discover senior international ice hockey competitions from the provider."""
import re
from providers.international_baseball import get, rows
from providers.international_competitions import excluded_age_or_amateur, competition_name

def eligible(row):
    if not isinstance(row, dict) or not row.get("slug") or not row.get("name"):
        return False
    for key in ("slug", "name"):
        value = str(row[key]).lower()
        if excluded_age_or_amateur(re.sub(r"[_-]", " ", value)):
            return False
        compact = re.sub(r"[^a-z0-9]", "", value)
        if any(x in compact for x in ("virtual", "esport", "simulated", "ehockey", "fieldhockey", "rollerhockey", "floorball")):
            return False
        if re.search(r"(?:^|[^a-z0-9])(?:nhl|ahl|echl|pwhl|ncaa)(?:$|[^a-z0-9])", value):
            return False
    return True

def discover_leagues():
    catalog = rows(get("leagues", sport="ice-hockey", all="true"))
    leagues = {r["slug"]: {"name": competition_name(r["name"])} for r in catalog if eligible(r)}
    if not leagues:
        raise RuntimeError("No eligible international hockey competitions in provider catalog")
    return leagues



from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
from providers.international_baseball import CT, event, final, norm
from providers.international_basketball import pair, attach_metadata

DEST = Path(__file__).resolve().parents[2] / "alpha-wagerz-web/public/data/international/hockey"

def normalize_event(raw, slug, meta):
    if not isinstance(raw, dict) or not isinstance(raw.get("league"), dict) or raw["league"].get("slug") != slug:
        return None
    game = event(raw, meta["name"], slug)
    if game:
        for side in ("away", "home"):
            game[side+"_team_id"] = slug+":"+norm(game[side+"_name"])
        attach_metadata(game, raw)
    return game

def completed(raw, game, now):
    result = final(raw, game, now)
    if result is None:
        return None
    game = dict(game)
    game["scores"] = {"Full Game": [result["away_runs"], result["home_runs"]]}
    parts = raw["scores"].get("periods") or {}
    if isinstance(parts, dict):
        for i in range(1, 4):
            score = pair(parts.get("p"+str(i)))
            if score is not None:
                game["scores"]["P"+str(i)] = score
        if all("P"+str(i) in game["scores"] for i in range(1,4)):
            regulation = [sum(game["scores"]["P"+str(i)][j] for i in range(1,4)) for j in (0,1)]
            if all(regulation[j] <= game["scores"]["Full Game"][j] for j in (0,1)):
                game["scores"]["Regulation"] = regulation
            else:
                game["scores"] = {"Full Game": game["scores"]["Full Game"]}
        for key in ("ot", "so"):
            score = pair(parts.get(key))
            if score is not None:
                game.setdefault("reported_extra_periods", {})[key] = score
    return game

def save(path, data):
    """Write compact hockey feeds atomically without changing their schema."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(path)
    print(f"Hockey feed {path.name}: {path.stat().st_size:,} bytes", flush=True)

def read(name):
    path = DEST / name
    return json.loads(path.read_text()) if path.exists() else {}

def summarize_games(games):
    n = len(games)
    wins = sum(a>b for a,b,reg in games)
    losses = sum(a<b for a,b,reg in games)
    gf = sum(a for a,b,reg in games)
    ga = sum(b for a,b,reg in games)
    return {"games":n,"wins":wins,"losses":losses,"ties":n-wins-losses,
            "goals_for":gf,"goals_against":ga,"goals_for_g":gf/n if n else None,
            "goals_against_g":ga/n if n else None,"win_pct":100*wins/n if n else None,
            "verified_extra_time_wins":sum(a>b and reg is not None and reg[0]==reg[1] for a,b,reg in games),
            "verified_extra_time_losses":sum(a<b and reg is not None and reg[0]==reg[1] for a,b,reg in games),
            "regulation_score_coverage":sum(reg is not None for a,b,reg in games)}

def team_statistics(history, pending, today):
    from collections import defaultdict
    teams = {}
    samples = defaultdict(list)
    for g in sorted([*history.values(), *pending.values()], key=lambda g:g["game_datetime_utc"]):
        for side in ("away","home"):
            tid = g[side+"_team_id"]
            t = teams.setdefault(tid, {"team_id":tid,"team_name":g[side+"_name"],
                "league":g["league"],"league_slug":g["league_slug"],"seasons":{}})
            if g.get(side+"_logo"):
                t["logo"] = g[side+"_logo"]
    for g in sorted(history.values(), key=lambda g:g["game_datetime_utc"]):
        if g["game_date"] > today.isoformat():
            continue
        full = pair(dict(zip(("away","home"),g.get("scores",{}).get("Full Game",[]))))
        if full is None:
            continue
        reg = g["scores"].get("Regulation")
        for j,side in enumerate(("away","home")):
            samples[g[side+"_team_id"]].append((g["game_date"],side,(full[j],full[1-j],reg)))
    groups = defaultdict(list)
    for tid,t in teams.items():
        records = samples[tid]
        t["recent_form"] = {str(n):summarize_games([x[2] for x in records[-n:]]) for n in (5,10)}
        for year in (today.year-1,today.year):
            subset = [x for x in records if x[0][:4]==str(year)]
            if not subset:
                continue
            z = summarize_games([x[2] for x in subset])
            z.update({side:summarize_games([x[2] for x in subset if x[1]==side]) for side in ("home","away")})
            t["seasons"][str(year)] = z
            groups[(t["league_slug"],year)].append(z)
    for group in groups.values():
        baseline = sum(z["goals_for"] for z in group)/sum(z["games"] for z in group)
        for z in group:
            # Shrink small samples toward the observed competition mean.
            n = z["games"]
            z["offensive_rating"] = (z["goals_for"]+10*baseline)/(n+10)/baseline*100 if baseline>0 and n>=5 else None
            z["defensive_rating"] = (z["goals_against"]+10*baseline)/(n+10)/baseline*100 if baseline>0 and n>=5 else None
            z["overall_rating"] = 100+z["offensive_rating"]-z["defensive_rating"] if z["offensive_rating"] is not None else None
        for z in group:
            z["observed_rank"] = 1+sum((x["win_pct"],x["goals_for_g"]-x["goals_against_g"])>(z["win_pct"],z["goals_for_g"]-z["goals_against_g"]) for x in group)
    return {"standings_basis":"observed calendar-year results, not official standings",
            "rating_basis":"provider final scores; league-relative, 100 average, lower defensive rating is better",
            "current_season":today.year,"last_season":today.year-1,"teams":list(teams.values())}

def forecast(game, prior, period):
    import math
    rows = [g for g in prior if period in g["scores"]]
    if len(rows)<30:
        return None
    means = [sum(g["scores"][period][j] for g in rows)/len(rows) for j in (0,1)]
    if min(means)<=0:
        return None
    baseline = sum(means)/2
    def strength(tid):
        samples = []
        for g in rows:
            for j,side in enumerate(("away","home")):
                if g[side+"_team_id"]==tid:
                    a,b=g["scores"][period][j],g["scores"][period][1-j]
                    samples.append((a,b,means[j],means[1-j]))
        # Shrink sparse team samples toward the observed league baseline.
        if not samples:
            return (1.0, 1.0)
        samples=samples[-25:]
        weights=[0.96**(len(samples)-1-i) for i in range(len(samples))]
        return tuple((sum(w*s[j] for w,s in zip(weights,samples))+10*baseline)/
                     (sum(w*s[j+2] for w,s in zip(weights,samples))+10*baseline) for j in (0,1))
    a,h = strength(game["away_team_id"]),strength(game["home_team_id"])
    if a is None or h is None:
        return None
    rates=[means[0]*a[0]*h[1],means[1]*h[0]*a[1]]
    def poisson(rate):
        p=[math.exp(-rate)]
        for k in range(1,max(25,int(rate+12*math.sqrt(rate))+1)):
            p.append(p[-1]*rate/k)
        return [v/sum(p) for v in p]
    pa,ph=map(poisson,rates)
    joint=[(i,j,x*y) for i,x in enumerate(pa) for j,y in enumerate(ph)]
    # Full-game scores are provider finals, not regulation scores. Estimate
    # the allocation of tied Poisson outcomes using observed extra-time wins.
    if period=="Full Game":
        extra=[g for g in rows if "Regulation" in g["scores"] and g["scores"]["Regulation"][0]==g["scores"]["Regulation"][1] and g["scores"][period][0]!=g["scores"][period][1]]
        # Symmetric prior when observed extra-time outcomes are sparse.
        home_extra=(sum(g["scores"][period][1]>g["scores"][period][0] for g in extra)+5)/(len(extra)+10)
        # Use regulation scoring rates for the underlying distribution, then
        # allocate tied games to a one-goal final margin.
        regulation=forecast(game,prior,"Regulation")
        if regulation is None:
            return None
        joint=[]
        for i,j,p in regulation["score_distribution"]:
            if i==j:
                joint.extend([(i+1,j,p*(1-home_extra)),(i,j+1,p*home_extra)])
            else:
                joint.append((i,j,p))
    away=sum(p for i,j,p in joint if i>j)
    home=sum(p for i,j,p in joint if j>i)
    draw=sum(p for i,j,p in joint if i==j)
    ag=sum(i*p for i,j,p in joint);hg=sum(j*p for i,j,p in joint)
    margin=hg-ag;total=ag+hg
    return {"away_projected_goals":ag,"home_projected_goals":hg,"projected_total":total,
            "away_margin":-margin,"home_margin":margin,
            "away_win_probability":100*away,"home_win_probability":100*home,"draw_probability":100*draw,
            "margin_sd":math.sqrt(sum(p*(j-i-margin)**2 for i,j,p in joint)),
            "total_sd":math.sqrt(sum(p*(i+j-total)**2 for i,j,p in joint)),
            "score_distribution":joint,"training_games":len(rows),
            "team_training_games":{side:sum(game[side+"_team_id"] in (g["away_team_id"],g["home_team_id"]) for g in rows) for side in ("away","home")}}

def projections(history,pending,now):
    from collections import defaultdict
    periods=("Full Game","Regulation","P1","P2","P3")
    groups=defaultdict(list)
    for g in sorted(history.values(),key=lambda g:g["game_datetime_utc"]):
        if g["game_date"]<now.date().isoformat():
            groups[g["league_slug"]].append(g)
    validation={}
    for slug, games in groups.items():
        metrics={p:{"games":0,"brier_sum":0.0,"total_error_sum":0.0} for p in periods}
        for g in games[-100:]:
            prior=[x for x in games if x["game_date"]<g["game_date"]]
            for p in periods:
                if p not in g["scores"]:continue
                m=forecast(g,prior,p)
                if m is None:continue
                a,h=g["scores"][p]
                z=metrics[p];z["games"]+=1
                z["brier_sum"]+=sum((m[k]/100-v)**2 for k,v in (("away_win_probability",int(a>h)),("home_win_probability",int(h>a)),("draw_probability",int(a==h))))
                z["total_error_sum"]+=abs(m["projected_total"]-a-h)
        validation[slug]={p:{"games":z["games"],"brier":z["brier_sum"]/z["games"] if z["games"] else None,"total_mae":z["total_error_sum"]/z["games"] if z["games"] else None} for p,z in metrics.items()}
    for g in pending.values():
        if datetime.fromisoformat(g["game_datetime_utc"])<=now:
            continue
        prior=groups[g["league_slug"]]
        g["projections"]={p:forecast(g,prior,p) for p in periods}
        g["model"]=g["projections"]["Full Game"]
        g["projection_diagnostics"]={p:("available" if m else "insufficient league scoring or regulation history") for p,m in g["projections"].items()}
    return validation

def market_probabilities(model, market):
    if not model:
        return {}
    joint=model["score_distribution"]
    out={}
    def probability(values):
        return {"win":sum(p for v,p in values if v>0),
                "push":sum(p for v,p in values if v==0),
                "loss":sum(p for v,p in values if v<0)}
    ml=market.get("moneyline")
    if ml:
        for side in ("away","home"):
            if side in ml:
                out["moneyline:"+side]=probability([((i-j) if side=="away" else (j-i),p) for i,j,p in joint])
                if "draw" in ml:
                    out["moneyline:"+side]["loss"]+=out["moneyline:"+side]["push"]
                    out["moneyline:"+side]["push"]=0.0
        if "draw" in ml:
            out["moneyline:draw"]=probability([(1 if i==j else -1,p) for i,j,p in joint])
    sp=market.get("spread")
    if sp:
        for side in ("away","home"):
            out["spread:"+side]=probability([((i-j if side=="away" else j-i)+sp[side+"_line"],p) for i,j,p in joint])
    total=market.get("total")
    if total:
        for side in ("over","under"):
            out["total:"+side]=probability([((i+j-total["line"])*(1 if side=="over" else -1),p) for i,j,p in joint])
    return out

def parse_hockey_quotes(book, markets):
    from providers.nba import nba_live_markets as api
    from providers.nhl.live_markets import hockey_markets
    result={}
    for row in markets:
        if not isinstance(row,dict):continue
        name=api.market_name(row).lower()
        if re.search(r"alternate|alternative|player|team total|team goals|shootout|overtime only|correct score|race to|\balt\b",name):continue
        period=None
        for i,word,ordinal in ((1,"first","1st"),(2,"second","2nd"),(3,"third","3rd")):
            if re.search(rf"\b(?:{i}|{word}|{ordinal})\s*(?:period|per|prd)\b|\b(?:period|per|prd)\s*{i}\b|\b(?:p{i}|{i}p)\b",name):
                period="P"+str(i);break
        regulation=bool(re.search(r"regulation|60\s*(?:min|minute)|3\s*[- ]?way|three\s*[- ]?way|1x2",name))
        three=bool(re.search(r"3\s*[- ]?way|three\s*[- ]?way|1x2",name))
        if three or any(any(k in x and x[k] not in (None,"") for k in ("draw","tie","drawOdds")) for x in api.rows(row) if isinstance(x,dict)):
            if not (three or re.search(r"money.?line|winner|result|\bml\b",name)):continue
            for x in api.rows(row):
                prices={s:api.american(api.first(x,*keys)) for s,keys in (("away",("away","awayOdds","away_odds")),("home",("home","homeOdds","home_odds")),("draw",("draw","tie","drawOdds")))}
                if all(v is not None for v in prices.values()):
                    result.setdefault(period or "Regulation",{}).setdefault("moneyline",prices)
                    break
            continue
        # Unqualified full-game markets have ambiguous settlement in international leagues.
        if not period and not regulation and not re.search(r"includ\w*\s*(?:ot|overtime)|incl\.?\s*(?:ot|overtime)|\bwith overtime\b",name):continue
        if re.search(r"exclud\w*\s*(?:ot|overtime)|without overtime",name):regulation=True
        converted=hockey_markets([row])
        full,parts=api.parse_team(book,converted)
        parsed=parts.get("Q"+period[-1],{}) if period else full
        target=result.setdefault(period or ("Regulation" if regulation else "Full Game"),{})
        for kind in ("moneyline","spread","total"):
            value=parsed.get(kind)
            if value and kind not in target:target[kind]=value
    return {p:{"bookmaker":book,**m} for p,m in result.items() if m}

def refresh_markets(pending,now,previous=None):
    from providers.bookmakers import configured_books
    from providers.odds_bulk import fetch_many
    from providers.nba import nba_live_markets as api
    day=now.date().isoformat()
    future=[g for g in pending.values() if datetime.fromisoformat(g["game_datetime_utc"])>now]
    next_day=min((g["game_date"] for g in future if g["game_date"]>day),default=None)
    active={g["game_id"]:g for g in future if g["game_date"] in (day,next_day)}
    if not active:return
    books=configured_books()
    snapshots=fetch_many(active,lambda eid:get("odds",eventId=eid,bookmakers=",".join(books)),lambda ids:get("odds/multi",eventIds=",".join(ids),bookmakers=",".join(books)),workers=3)
    for gid,g in active.items():
        item=snapshots.get(gid,{})
        quotes={}
        if isinstance(item,dict) and str(item.get("id",item.get("eventId","")))==gid and item.get("status") in (None,"pending"):
            for book,markets in api.bookmaker_items(item,books):
                for period,market in parse_hockey_quotes(book,markets).items():
                    quotes.setdefault(period,[]).append({**market,"probabilities":market_probabilities(g.get("projections",{}).get(period),market)})
        old=(previous or {}).get(gid,{})
        # Preserve missing book/market combinations from the last pregame snapshot.
        for period,markets in old.get("market_quotes",{}).items():
            current=quotes.setdefault(period,[])
            for market in markets:
                existing=next((m for m in current if m.get("bookmaker")==market.get("bookmaker")),None)
                if existing is None:
                    current.append(dict(market))
                else:
                    for kind in ("moneyline","spread","total"):
                        if kind in market and kind not in existing:existing[kind]=market[kind]
            for market in current:
                market["probabilities"]=market_probabilities(g.get("projections",{}).get(period),market)
        g["market_quotes"]=quotes
        g["markets"]={}
        for period,markets in quotes.items():
            combined={"probabilities":{},"market_bookmakers":{}}
            for market in markets:
                for kind in ("moneyline","spread","total"):
                    if kind in market and kind not in combined:
                        combined[kind]=market[kind]
                        combined["market_bookmakers"][kind]=market.get("bookmaker")
                        combined["probabilities"].update({k:v for k,v in market.get("probabilities",{}).items() if k.startswith(kind+":")})
            if combined["market_bookmakers"]:g["markets"][period]=combined
        g["market_diagnostics"]={p:[k for k in ("moneyline","spread","total") if k not in g["markets"].get(p,{})] for p in ("Full Game","Regulation","P1","P2","P3")}
        g["market"]=g["markets"].get("Full Game",{})

def hockey_candidates(game):
    import math
    best={}
    for period,quotes in game.get("market_quotes",{}).items():
        for quote in quotes:
            for key,prob in quote.get("probabilities",{}).items():
                kind,side=key.split(":")
                market=quote.get(kind) or {}
                price=market.get(side if kind=="moneyline" else side+"_odds")
                line=0 if kind=="moneyline" else market.get(side+"_line" if kind=="spread" else "line")
                if not isinstance(price,int) or isinstance(price,bool) or abs(price)<100 or not isinstance(line,(int,float)) or not math.isfinite(line):continue
                # Avoid Asian quarter lines, whose split settlement is not modeled.
                if kind!="moneyline" and line*2!=round(line*2):continue
                w,p,l=(prob.get(k) for k in ("win","push","loss"))
                if not all(isinstance(x,(int,float)) and math.isfinite(x) and 0<=x<=1.000000001 for x in (w,p,l)) or abs(w+p+l-1)>1e-6:continue
                if w<=0 or l<=0:continue
                decimal=1+price/100 if price>0 else 1+100/abs(price)
                if w*(decimal-1)<=l:continue
                name=game.get(side+"_name",side.title())
                label=(name+" ML" if kind=="moneyline" else f"{name} {line:+g}" if kind=="spread" else f"{side.title()} {line:g}")
                three=kind=="moneyline" and "draw" in market
                ident=f'{game["game_id"]}:{period}:{kind}:{side}:{line}:{three}'
                leg={"id":ident,"game_id":game["game_id"],"league":game["league"],"league_slug":game["league_slug"],
                     "game":game["away_name"]+" @ "+game["home_name"],"period":period,"kind":kind,"side":side,
                     "line":line,"pick":period+" "+label,"odds":price,"bookmaker":quote["bookmaker"],
                     "probability":w,"push_probability":p,"three_way":three}
                if ident not in best or price>best[ident]["odds"]:best[ident]=leg
    return list(best.values())

def hockey_tickets(games):
    import math
    legs=sorted([l for g in games for l in hockey_candidates(g)],key=lambda l:(-l["probability"],l["id"]))
    def ticket(ls):
        d=math.prod(1+l["odds"]/100 if l["odds"]>0 else 1+100/abs(l["odds"]) for l in ls)
        return {"legs":ls,"odds":round(100*(d-1)) if d>=2 else round(-100/(d-1)),
                "probability":math.prod(l["probability"] for l in ls),
                "probability_basis":"independent game win estimate"}
    out={}
    for kind in ("moneyline","spread","total","combos"):
        pool=[l for l in legs if kind=="combos" or l["kind"]==kind]
        singles=[];seen=set()
        for l in pool:
            if l["odds"]>=-150 and l["game_id"] not in seen:
                singles.append(ticket([l]));seen.add(l["game_id"])
            if len(singles)==6:break
        out["straight:"+kind]=singles
        for typ,threshold in (("parlay",500),("lotto",10000)):
            selected=[];seen=set()
            # All legs must be available at the same sportsbook.
            for book in sorted({l["bookmaker"] for l in pool}):
                bp=[l for l in pool if l["bookmaker"]==book]
                for start in range(min(len(bp),60)):
                    batch=[];ids=set()
                    for l in bp[start:]+bp[:start]:
                        if l["game_id"] in ids:continue
                        batch.append(l);ids.add(l["game_id"])
                        if len(batch)>=3:
                            t=ticket(batch[:]);key=tuple(sorted(x["id"] for x in batch))
                            if t["odds"]>=threshold and key not in seen and (kind!="combos" or len({x["kind"] for x in batch})>1):
                                selected.append(t);seen.add(key);break
                        if len(batch)>=20:break
                    if len(selected)>=6:break
                if len(selected)>=6:break
            out[typ+":"+kind]=selected
    return out

def settle_hockey(groups,history):
    for tickets in groups.values():
        for ticket in tickets:
            for leg in ticket["legs"]:
                score=history.get(leg["game_id"],{}).get("scores",{}).get(leg["period"])
                if score is None:
                    leg["grade"]="pending";continue
                a,h=score;side=leg["side"];kind=leg["kind"]
                margin=a-h if side=="away" else h-a
                if kind=="moneyline":
                    value=(1 if a==h else -1) if side=="draw" else (-1 if a==h and leg["three_way"] else margin)
                elif kind=="spread":value=margin+leg["line"]
                else:value=(a+h-leg["line"])*(1 if side=="over" else -1)
                leg["grade"]="win" if value>0 else "loss" if value<0 else "push"
            states=[l["grade"] for l in ticket["legs"]]
            ticket["grade"]="loss" if "loss" in states else "pending" if "pending" in states else "push" if all(s=="push" for s in states) else "win"
    return groups

def build_picks(pending,history,now):
    day=now.date().isoformat()
    stored=read("tickets.json")
    archive=read("archive.json")
    for gid,g in pending.items():
        if g.get("projections") and datetime.fromisoformat(g["game_datetime_utc"])>now:
            archive[gid]=g
    for gid,g in archive.items():
        if gid in history:g["result"]=history[gid]["scores"]
    cutoff=(now.date()-timedelta(days=120)).isoformat()
    archive={gid:g for gid,g in archive.items() if g["game_date"]>=cutoff}
    stored={d:v for d,v in stored.items() if d>=cutoff}
    next_day=min((g["game_date"] for g in pending.values() if g["game_date"]>day),default=None)
    previous=max((g["game_date"] for g in archive.values() if g["game_date"]<day and g.get("result")),default=None)
    feed={}
    for slate,date in (("current",day),("next",next_day),("previous",previous)):
        feed[slate]={}
        if not date:continue
        games=[g for g in (archive.values() if slate=="previous" else pending.values()) if g["game_date"]==date]
        for key in ("All",*sorted({g["league_slug"] for g in games})):
            gs=[g for g in games if key=="All" or g["league_slug"]==key]
            if not gs:continue
            saved=stored.setdefault(date,{})
            if slate!="previous" and all(datetime.fromisoformat(g["game_datetime_utc"])>now for g in gs):
                saved[key]=hockey_tickets(gs)
            feed[slate][key]=settle_hockey(json.loads(json.dumps(saved.get(key,{}))),history)
    # Historical snapshots need display markets, not every bookmaker quote.
    # Keep upcoming snapshots intact for pregame market recovery.
    compact_archive = {}
    for gid, game in archive.items():
        snapshot = dict(game)
        if snapshot["game_date"] < day:
            snapshot.pop("market_quotes", None)
            snapshot.pop("model", None)  # Full Game is already in projections.
            snapshot.pop("market", None)  # Full Game is already in markets.
            snapshot.pop("projection_diagnostics", None)
            snapshot.pop("market_diagnostics", None)
        compact_archive[gid] = snapshot
    save(DEST/"archive.json",compact_archive)
    save(DEST/"tickets.json",stored)
    save(DEST/"picks.json",feed)

def run():
    now = datetime.now(CT)
    today = now.date()
    leagues = discover_leagues()
    history = read("history.json")
    old_schedule = read("schedule.json")
    pending = {}
    coverage = {}
    for slug, meta in leagues.items():
        state = coverage[slug] = {"history": "ok", "schedule": "ok"}
        start = max(datetime(2025,12,1).date(), today-timedelta(days=14 if any(g["league_slug"] == slug for g in history.values()) else 365))
        try:
            while start <= today:
                end = min(today, start+timedelta(days=29))
                for raw in rows(get("historical/events", sport="ice-hockey", league=slug, **{"from":start.isoformat()+"T00:00:00Z","to":(end+timedelta(days=1)).isoformat()+"T00:00:00Z"})):
                    game = completed(raw, normalize_event(raw, slug, meta), now) if isinstance(raw, dict) else None
                    if game:
                        history[game["game_id"]] = game
                start = end+timedelta(days=1)
        except (RuntimeError, ValueError, TimeoutError, ConnectionError) as exc:
            state["history"] = "unavailable"
            print("Historical refresh failed", slug, type(exc).__name__, flush=True)
        try:
            fresh = {}
            for raw in rows(get("events", sport="ice-hockey", league=slug, status="pending", **{"from":now.astimezone(timezone.utc).isoformat(),"to":(now+timedelta(days=30)).astimezone(timezone.utc).isoformat()})):
                game = normalize_event(raw, slug, meta)
                if game and raw.get("status") == "pending" and datetime.fromisoformat(game["game_datetime_utc"]) > now:
                    fresh[game["game_id"]] = game
            pending.update(fresh)
        except (RuntimeError, ValueError, TimeoutError, ConnectionError) as exc:
            state["schedule"] = "unavailable"
            pending.update({k:g for k,g in old_schedule.items() if g["league_slug"] == slug and datetime.fromisoformat(g["game_datetime_utc"]) > now})
            print("Schedule refresh failed", slug, type(exc).__name__, flush=True)
    if not any(s["schedule"] == "ok" for s in coverage.values()):
        raise RuntimeError("All hockey schedule refreshes failed")
    if not history and not any(s["history"] == "ok" for s in coverage.values()):
        raise RuntimeError("No hockey history available")
    # Retain today's previously discovered fixtures after puck drop.
    pending.update({k:g for k,g in old_schedule.items() if g["league_slug"] in leagues and g["game_date"] == today.isoformat() and datetime.fromisoformat(g["game_datetime_utc"]) <= now and k not in pending})
    # Freeze started fixtures at their last published pregame snapshot.
    archived = read("archive.json")
    for gid,g in archived.items():
        if g.get("game_date") == today.isoformat() and datetime.fromisoformat(g["game_datetime_utc"]) <= now:
            pending[gid] = dict(g)
    started = {gid:g for gid,g in pending.items() if datetime.fromisoformat(g["game_datetime_utc"]) <= now}
    future = {gid:g for gid,g in pending.items() if gid not in started}
    validation = projections(history, future, now)
    refresh_markets(future, now, {**archived, **old_schedule})
    for gid,g in started.items():
        if gid in history:
            g["result"] = history[gid]["scores"]
    pending.update(future)
    pending.update(started)
    # Distributions are needed for market calculations only; do not persist bulky grids.
    for g in pending.values():
        for m in (g.get("projections") or {}).values():
            if m: m.pop("score_distribution", None)
        if g.get("model"): g["model"].pop("score_distribution", None)
    build_picks(pending, history, now)
    save(DEST/"validation.json", validation)
    save(DEST/"teams.json", team_statistics(history, pending, today))
    save(DEST/"history.json", history)
    save(DEST/"schedule.json", pending)
    save(DEST/"coverage.json", {"generated_at":now.isoformat(),"leagues":leagues,"coverage":coverage})
    print("International hockey:",len(history),"completed games;",len(pending),"scheduled fixtures",flush=True)

if __name__ == "__main__":
    run()
