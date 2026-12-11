"""Archive original pregame feed rows and grade verified team outcomes.
No historical predictions are reconstructed from final results.
Run per sport, before publishing its website data.
"""
import argparse
import json
import math
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from providers.nba.schedule_reconcile import ALIASES as NBA_ALIASES
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

CT = ZoneInfo("America/Chicago")
SPORTS = {
    "nba": ("basketball/nba", "betting_projections.json"),
    "wnba": ("basketball/wnba", "betting_projections.json"),
    "nfl": ("football/nfl", "game_projections.json"),
    "nhl": ("hockey/nhl", "projections.json"),
    "mlb": ("baseball/mlb", "game_projections.json"),
    "ncaa-basketball": ("basketball/mens-college-basketball", "betting_projections.json"),
    "ncaa-football": ("football/college-football", "game_projections.json"),
    "ncaa-baseball": ("baseball/college-baseball", "betting_projections.json"),
    "mls": ("soccer/usa.1", "slate.json"),
    "ufc": ("mma/ufc", "events.json"),
}
FILES = (
    "slate.json", "all_games.json", "betting_projections.json", "game_projections.json",
    "projections.json", "team_projections.json", "period_projections.json", "period_markets.json", "live_team_markets.json", "market.json",
    "market_lines.json", "player_props.json", "player_prop_markets.json",
    "odds.json",
    "player_projections.json", "first_basket.json", "first_basket_markets.json",
    "anytime_goals.json", "touchdown_projections.json", "hr_targets.json", "events.json",
)

def read(path):
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8-sig"))

def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(path)

def rows(payload, key="games"):
    if isinstance(payload, list):
        return payload
    return payload.get(key, []) if isinstance(payload, dict) and isinstance(payload.get(key), list) else []

def gid(row):
    return str(row.get("game_id") or row.get("id") or "")

def normalize(value):
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())

def stamp(value):
    try:
        t = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return t.astimezone(timezone.utc) if t.tzinfo is not None else None
    except (ValueError, TypeError):
        return None

def start_time(row):
    for key in ("game_datetime_utc", "start_time_utc", "commence_time", "session_start_time", "startTimeUTC", "gameDate", "scheduled_time"):
        t = stamp(row.get(key))
        if t is not None:
            return t
    # NFL slate times are Eastern local clock values (including 20:15).
    return None

def matchup(row):
    return str(row.get("away_team") or row.get("away") or row.get("fighter_a") or ""), str(row.get("home_team") or row.get("home") or row.get("fighter_b") or "")

def number(value):
    return float(value) if isinstance(value, (float, int)) and not isinstance(value, bool) and math.isfinite(value) else None

def compare(value):
    return "push" if abs(value) < 1e-8 else "win" if value > 0 else "loss"

def grade_pick(label, away, home, a, h, sport):
    if a is None or h is None:
        return "pending"
    if label == "Draw ML":
        return ("win" if a == h else "loss") if sport == "mls" else "pending"
    for team, own, opp in ((away, a, h), (home, h, a)):
        if label == team + " ML":
            if a == h and sport == "mls":
                return "loss"
            return compare(own-opp)
        m = re.fullmatch(re.escape(team) + r" ([+-]?\d+(?:\.\d+)?)(?: spread| puck line)?", label)
        if m:
            line = float(m[1])
            if sport == "mls" and line % 1 != .5:
                return "pending"
            return compare(own-opp+line)
    for team,own in ((away,a),(home,h)):
        m=re.fullmatch(re.escape(team)+r" (Over|Under) (\d+(?:\.\d+)?)(?: team total)?",label,re.I)
        if m:return compare((own-float(m[2]))*(1 if m[1].lower()=="over" else -1))
    m = re.fullmatch(r"(Over|Under) (\d+(?:\.\d+)?)", label)
    if m:
        line = float(m[2])
        if sport == "mls" and line % 1 != .5:
            return "pending"
        return compare((a+h-line)*(1 if m[1]=="Over" else -1))
    return "pending"

def prediction_rows(row, sport):
    result = []
    if sport == "mls":
        for p in row.get("picks", []):
            if p.get("label") and number(p.get("probability")) is not None:
                result.append({"label":p["label"],"category":p.get("category",""),"odds":p.get("odds"),"probability":p["probability"]})
        return result
    away, home = matchup(row)
    m = row.get("model")
    m = m if isinstance(m, dict) else {}
    probs = row.get("probabilities") or row.get("win_probability") or m
    if not isinstance(probs, dict):
        probs = {}
    pa = number(probs.get("away_win_probability", probs.get("away", row.get("away_win_probability"))))
    ph = number(probs.get("home_win_probability", probs.get("home", row.get("home_win_probability"))))
    if sport == "ufc":
        pa, ph = number(row.get("win_probability_a")), number(row.get("win_probability_b"))
    if away and home and pa is not None and ph is not None and pa != ph:
        p = max(pa, ph)
        result.append({"label": (away if pa > ph else home)+" ML","category":"Projected winner","probability":p/100 if p>1 else p})
    return result

def get_json(url, params=None):
    r = requests.get(url, params=params, timeout=8)
    r.raise_for_status()
    return r.json()

def scoreboard(sport, day):
    league = SPORTS[sport][0]
    params = {"dates":day.replace("-",""), "limit":1000}
    if sport.startswith("ncaa-"):
        params["groups"] = 50 if sport=="ncaa-basketball" else 80 if sport=="ncaa-football" else 1
    data = get_json("https://site.api.espn.com/apis/site/v2/sports/"+league+"/scoreboard", params)
    return data.get("events", [])

def score_number(value):
    if isinstance(value,str) and re.fullmatch(r"\d+(?:\.0+)?",value.strip()):
        value=float(value)
    n=number(value)
    return int(n) if n is not None and n>=0 and n.is_integer() else None

def expected_periods(sport):
    if sport in ("nba","wnba","nfl","ncaa-football"):
        return {"Q1","Q2","Q3","Q4","1H","2H"}
    if sport=="nhl":
        return {"P1","P2","P3"}
    if sport in ("ncaa-basketball","mls"):
        return {"1H","2H"}
    return set()

def period_scores(away, home, sport):
    """Read explicit regulation period scores; never infer missing periods."""
    count = 2 if sport in ("ncaa-basketball","mls") else 3 if sport=="nhl" else 4 if sport in ("nba","wnba","nfl","ncaa-football") else 0
    if not count:
        return {}
    def extract(team):
        lines=team.get("linescores",[])
        result={}
        for i,line in enumerate(lines):
            if not isinstance(line,dict):continue
            n=score_number(line.get("value",line.get("displayValue")))
            p=score_number(line.get("period",i+1))
            if p is not None and p>0 and n is not None:
                result[p]=n
        return result
    a,h=extract(away),extract(home)
    out={}
    for i in range(1,count+1):
        if count!=2 and i in a and i in h:
            out[("P" if count==3 else "Q")+str(i)]=[a[i],h[i]]
    if count in (2,4):
        mid=count//2
        for key,indices in (("1H",range(1,mid+1)),("2H",range(mid+1,count+1))):
            if all(i in a and i in h for i in indices):
                out[key]=[sum(a[i] for i in indices),sum(h[i] for i in indices)]
    return out

def period_key(value):
    k=normalize(value)
    aliases={"1sthalf":"1H","2ndhalf":"2H","firsthalf":"1H","secondhalf":"2H",
             "1stperiod":"P1","2ndperiod":"P2","3rdperiod":"P3",
             "1stquarter":"Q1","2ndquarter":"Q2","3rdquarter":"Q3","4thquarter":"Q4"}
    return aliases.get(k,str(value).upper())

def period_selections(raw, away, home, sport):
    models={}
    markets={}
    for name in ("projection","team_projections.json","period_projections.json"):
        payload=raw.get(name,{})
        for row in ([payload] if name=="projection" else rows(payload)):
            for p,m in (row.get("periods") or (row.get("projections",{}) if sport=="mls" else {})).items():
                if isinstance(m,dict):models[period_key(p)]=m
    for name in ("projection","live_team_markets.json","period_markets.json"):
        payload=raw.get(name,{})
        for row in ([payload] if name=="projection" else rows(payload)):
            for p,m in (row.get("periods") or (row.get("markets",{}) if sport=="mls" else {})).items():
                if isinstance(m,dict):markets[period_key(p)]=m
    out=[]
    for period,m in models.items():
        if period not in ("Q1","Q2","Q3","Q4","P1","P2","P3","1H","2H"):continue
        q=markets.get(period,{})
        moneyline=q.get("moneyline")
        if not isinstance(moneyline,dict):moneyline={}
        for side,team in (("away",away),("home",home)):
            prob=number(m.get(side+"_win_probability"))
            if prob is not None and 0<=prob<=100:
                out.append({"period":period,"category":"Period Moneylines","label":team+" ML",
                            "probability":prob/100 if prob>1 else prob,"odds":moneyline.get(side),"status":"pending"})
        # Archive model-favored side of explicit spreads/totals. A point projection
        # alone does not imply a calibrated probability.
        a=number(m.get("away_score",m.get("away_points",m.get("away_goals"))))
        h=number(m.get("home_score",m.get("home_points",m.get("home_goals"))))
        if a is None or h is None:continue
        spread=q.get("spread") or {}
        if not isinstance(spread,dict):spread={}
        for side,team,margin in (("away",away,a-h),("home",home,h-a)):
            line=number(spread.get(side+"_line"))
            if line is None and sport=="mls":
                v=number(spread.get("line"))
                if v is not None:line=v if side=="home" else -v
            if line is not None and margin+line>0:
                out.append({"period":period,"category":"Period Spreads","label":f"{team} {line:+g} spread",
                            "probability":None,"odds":spread.get(side+"_odds",spread.get(side)),"status":"pending"})
        total=q.get("total") or {}
        if not isinstance(total,dict):total={}
        line=number(total.get("line"))
        if line is not None and a+h!=line:
            side="over" if a+h>line else "under"
            out.append({"period":period,"category":"Period Totals","label":f"{side.title()} {line:g}",
                        "probability":None,"odds":total.get(side+"_odds",total.get(side)),"status":"pending"})
    return out

def espn_ids(game):
    ident=str(game.get("id",""))
    ids={ident[5:]} if ident.startswith("espn:") else set()
    slate=game.get("feeds",{}).get("slate.json",{}).get("games",[])
    for row in [game.get("projection",{}),*slate]:
        value=row.get("espn_event_id")
        if value is not None and str(value).isdigit():ids.add(str(value))
    previous=game.get("result",{}).get("event_id")
    if previous is not None and str(previous).isdigit():ids.add(str(previous))
    return ids

def match_final(game, events, sport):
    # Exact event ID first, otherwise require unique team pairing on the archived date.
    away, home = game["away"], game["home"]
    schedule=next(iter(game.get("feeds",{}).get("slate.json",{}).get("games",[])),{})
    projection=game.get("projection",{})
    team_ids={side:str(schedule.get(side+"_team_id") or projection.get(side+"_team_id") or "") for side in ("away","home")}
    archived_id = str(game["id"]).removeprefix("espn:")
    explicit_ids=espn_ids(game)
    def team_code(name):
        code=str(name or "").strip().upper()
        if sport=="nba":code=NBA_ALIASES.get(code,code)
        elif sport=="nfl":code={"JAC":"JAX","WSH":"WAS","LA":"LAR"}.get(code,code)
        elif sport=="nhl":code={"NJ":"NJD","SJ":"SJS","LA":"LAK","TB":"TBL","MON":"MTL"}.get(code,code)
        return normalize(code)
    found = []
    for e in events:
        for c in e.get("competitions", []):
            comp = c.get("competitors", [])
            a = next((t for t in comp if t.get("homeAway")=="away"), None)
            h = next((t for t in comp if t.get("homeAway")=="home"), None)
            if not a or not h:
                continue
            aid, hid = a.get("team",{}), h.get("team",{})
            def aliases(team):
                return {team_code(team.get(k)) for k in ("abbreviation","displayName","shortDisplayName","name") if team.get(k)}
            exact = bool({str(e.get("id")),str(c.get("id"))}&({archived_id}|explicit_ids))
            paired = all(
                team_code(name) in aliases(team)
                or bool(team_ids[side] and team_ids[side]==str(team.get("id")))
                for side,name,team in (("away",away,aid),("home",home,hid))
            )
            # Require a verified matchup, plus date for date-based fallback.
            # Explicit ESPN IDs can be used even if summary omits the date.
            if not paired:
                continue
            actual=stamp(c.get("date") or e.get("date"))
            scheduled=stamp(game.get("start"))
            if actual and scheduled and actual.astimezone(CT).date()!=scheduled.astimezone(CT).date():
                continue
            if not actual and not ({str(e.get("id")),str(c.get("id"))}&explicit_ids):
                continue
            found.append((exact,e,c,a,h))
    exact = [x for x in found if x[0]]
    found = exact or found
    if len(found)!=1:
        return None
    _,e,c,a,h = found[0]
    status = (c.get("status") or e.get("status") or {}).get("type",{})
    if not status.get("completed") or status.get("state")!="post" or any(x in str(status.get("name","")).upper() for x in ("CANCEL","POSTPON","SUSPEND","FORFEIT")):
        return None
    # Soccer full-time bets exclude extra time and shootouts. Do not infer settlement.
    if sport=="mls" and status.get("name") not in ("STATUS_FULL_TIME","STATUS_FINAL","STATUS_FINAL_FT"):
        return None
    try:
        sa,sh=score_number(a["score"]),score_number(h["score"])
        if sa is None or sh is None:return None
        return {"away_score":sa,"home_score":sh,"event_id":str(e["id"]),"periods":period_scores(a,h,sport)}
    except (ValueError, KeyError, TypeError):
        return None

def summary_result(game,payload,sport,event_id):
    header=payload.get("header",{})
    if not isinstance(header,dict) or str(header.get("id",""))!=str(event_id):
        return None
    event={"id":str(event_id),"competitions":header.get("competitions",[])}
    return match_final(game,[event],sport)

def incomplete(game,sport):
    result=game.get("result",{})
    valid={k for k,v in result.get("periods",{}).items() if isinstance(v,(list,tuple)) and len(v)==2 and all(score_number(n) is not None for n in v)}
    return (score_number(result.get("away_score")) is None or score_number(result.get("home_score")) is None
            or not expected_periods(sport)<=valid
            or not result.get("facts",{}).get("players")
            or (any(p.get("category")=="First Basket" for p in game.get("selections",[])) and not result.get("facts",{}).get("first_basket")))

def resolve_result(game,events,sport):
    old=game.get("result",{})
    candidate=match_final(game,events,sport)
    final=dict(candidate or old)
    ids=espn_ids(game)
    if candidate:ids={candidate["event_id"]}
    if len(ids)==1:
        event_id=next(iter(ids))
        try:
            payload=get_json("https://site.api.espn.com/apis/site/v2/sports/"+SPORTS[sport][0]+"/summary",{"event":event_id})
            if not isinstance(payload,dict):return final
            direct=summary_result(game,payload,sport,event_id)
            if direct:
                periods={**(old.get("periods",{}) if old.get("event_id")==event_id else {}),
                         **final.get("periods",{}),**direct.get("periods",{})}
                final={**final,**direct,"periods":periods}
            if (candidate or direct) and final.get("event_id")==event_id and str(payload.get("header",{}).get("id",""))==event_id:
                facts=summary_facts(payload,sport)
                oldfacts=old.get("facts",{}) if old.get("event_id")==event_id else {}
                final["facts"]={"players":{**oldfacts.get("players",{}),**facts["players"]},
                                "first_basket":facts["first_basket"] or oldfacts.get("first_basket")}
        except (requests.RequestException,ValueError,TypeError,KeyError,AttributeError):
            pass
    if final and old.get("event_id")==final.get("event_id"):
        final["periods"]={**old.get("periods",{}),**final.get("periods",{})}
        if "facts" not in final and "facts" in old:final["facts"]=old["facts"]
    return final

def summary_facts(payload, sport):
    """Only use explicit official box-score columns and made field goals."""
    facts = {"players": {}, "first_basket": None}
    athlete_names={}
    for team in payload.get("boxscore", {}).get("players", []):
        for group in team.get("statistics", []):
            labels = group.get("keys") or group.get("labels") or []
            for entry in group.get("athletes", []):
                if entry.get("didNotPlay") or entry.get("active") is False:
                    continue
                athlete = entry.get("athlete", {})
                name = normalize(athlete.get("displayName") or athlete.get("fullName"))
                if not name:
                    continue
                if athlete.get("id") is not None:athlete_names[str(athlete["id"])]=name
                target = facts["players"].setdefault(name, {})
                for label, value in zip(labels, entry.get("stats", [])):
                    try:
                        n = float(value)
                        if math.isfinite(n):
                            target[normalize(str(group.get("name",""))+":"+label)] = n
                            target.setdefault(normalize(label), n)
                    except (TypeError, ValueError):
                        # Made-attempted shooting columns are explicit counts.
                        if normalize(label) in ("3pt","threepointfieldgoalsmade") and re.fullmatch(r"\d+-\d+",str(value)):
                            target["fg3m"] = int(str(value).split("-")[0])
    if sport in ("nba","wnba","ncaa-basketball"):
        plays = payload.get("plays", [])
        first = [p for p in plays if p.get("scoringPlay") is True and p.get("scoreValue") in (2,3)
                 and p.get("period",{}).get("number")==1 and p.get("shootingPlay") is True]
        if first:
            # Require the feed to include the opening period and a named shooter.
            try:
                play = min(first,key=lambda p:int(p["sequenceNumber"]))
                participants = play.get("participants", [])
                athlete = participants[0].get("athlete",{}) if participants else {}
                name = normalize(athlete.get("displayName") or athlete.get("fullName")) or athlete_names.get(str(athlete.get("id")))
                if name:
                    facts["first_basket"] = name
            except (KeyError,ValueError,TypeError):
                pass
    return facts

def grade_selection(label, game, sport, period=None):
    final=game.get("result",{})
    a,h=final.get("away_score"),final.get("home_score")
    if period:
        scores=final.get("periods",{}).get(period_key(period))
        if not scores:return "pending"
        # Two-way period moneyline settlement varies by book on ties.
        if label.endswith(" ML") and scores[0]==scores[1] and sport!="mls":return "pending"
        return grade_pick(label,game["away"],game["home"],*scores,sport)
    if sport!="ufc":
        team=grade_pick(label,game["away"],game["home"],a,h,sport)
        if team!="pending":
            return team
    facts=final.get("facts",{})
    m=re.fullmatch(r"(.*?) · First Basket",label)
    if m and facts.get("first_basket"):
        name=normalize(m[1])
        if name==facts["first_basket"]:return "win"
        if name in facts.get("players",{}):return "loss"
    m=re.fullmatch(r"(.*?) (Over|Under) (\d+(?:\.\d+)?) (.+)",label)
    if m:
        player=facts.get("players",{}).get(normalize(m[1]),{})
        metrics={"pts":("pts","points"),"reb":("reb","rebounds"),"ast":("ast","assists"),
                 "fg3m":("fg3m","threepointfieldgoalsmade"),"shotson goal":("shots","sog"),
                 "shot s on goal":("shots","sog"),"shotsongoal":("shots","sog"),
                 "passingyards":("passingyds",),"rushingyards":("rushingyds",),
                 "receivingyards":("receivingyds",),"receptions":("receivingrec","receptions"),
                 "passingtouchdowns":("passingtd",),"passingattempts":("passingatt",),
                 "rushingattempts":("rushingcar",),"interceptions":("passingint",)}
        metric=normalize(m[4])
        aliases={"points":("pts","points"),"rebounds":("reb","rebounds"),"assists":("ast","assists"),
                 "threes":("fg3m",),"3pm":("fg3m",),"3pt":("fg3m",),"threepointers":("fg3m",),
                 "threepointersmade":("fg3m",),"steals":("stl","steals"),"blocks":("blk","blocks"),
                 "turnovers":("to","turnovers"),"goals":("g","goals"),
                 "strikeouts":("pitchingk","pitchingso"),"passingcompletions":("passingcompletions","passingcmp"),
                 "receivingtouchdowns":("receivingtd",),"rushingtouchdowns":("rushingtd",)}
        keys=metrics.get(metric,aliases.get(metric,()))
        value=next((player[k] for k in keys if k in player),None)
        combos={"pra":("pts","reb","ast"),"pointsreboundsassists":("pts","reb","ast"),
                "pr":("pts","reb"),"pointsrebounds":("pts","reb"),"pa":("pts","ast"),"pointsassists":("pts","ast"),
                "ra":("reb","ast"),"reboundsassists":("reb","ast"),"stocks":("stl","blk")}
        parts=combos.get(metric)
        if value is None and parts and all(k in player for k in parts):value=sum(player[k] for k in parts)
        if value is not None:return compare((value-float(m[3]))*(1 if m[2]=="Over" else -1))
    if label.endswith(" · Anytime Goal"):
        player=facts.get("players",{}).get(normalize(label.removesuffix(" · Anytime Goal")),{})
        goals=player.get("goals",player.get("g"))
        if goals is not None:return "win" if goals>0 else "loss"
    if label.endswith(" · Anytime TD"):
        player=facts.get("players",{}).get(normalize(label.removesuffix(" · Anytime TD")),{})
        if "rushingtd" in player and "receivingtd" in player:
            # A return TD is not represented by rushing/receiving totals.
            if player["rushingtd"]+player["receivingtd"]>0:return "win"
    return "pending"

def capture(root, sport, now):
    folder = root / ("ncaa/"+sport.split("-",1)[1] if sport.startswith("ncaa-") else "" if sport=="mlb" else sport)
    archive = root / "previous" / sport
    state = read(archive/"archive.json")
    if not isinstance(state,dict):
        raise ValueError("Invalid archive")
    days = state.get("days", {})
    for base in (folder, folder/("tomorrow" if sport=="mlb" else "next")):
        feeds = {name:read(base/name) for name in FILES if (base/name).is_file()}
        source = feeds.get(SPORTS[sport][1],{})
        slate = rows(feeds.get("slate.json", feeds.get("all_games.json",{})))
        proj = rows(source)
        if sport=="ufc":
            proj = [fight for event in rows(source,"events") for fight in event.get("fights",[])]
        for row in proj:
            ident = gid(row)
            if not ident:
                continue
            schedule = next((g for g in slate if gid(g)==ident),{})
            merged = {**schedule,**row}
            start = start_time(merged)
            if start is None:
                market = next((g for g in rows(feeds.get("market.json",{})) if gid(g)==ident),{})
                start = start_time(market)
            if start is None or start <= now:
                continue
            away, home = matchup(merged)
            if not away or not home:
                continue
            day = start.astimezone(CT).date().isoformat()
            # Preserve the first snapshot and separately retain a coherent, newer
            # pre-start snapshot when it includes additional available markets.
            bucket = days.setdefault(day,{})
            raw = {}
            for name,payload in feeds.items():
                matched = [r for r in rows(payload) if gid(r)==ident]
                if isinstance(payload,dict):
                    for field in ("props","players","best_bets"):
                        extra = [r for r in rows(payload,field) if str(r.get("game_id",""))==ident]
                        if extra:
                            raw.setdefault(name,{})[field]=extra
                if matched:
                    raw.setdefault(name,{})["games"]=matched
            raw["projection"] = row
            baskets = []
            for g in raw.get("first_basket.json",{}).get("games",[]):
                for p in g.get("players",[]):
                    name = p.get("player_name") or p.get("player")
                    prob = number(p.get("probability"))
                    if name and prob is not None:
                        baskets.append({"label":str(name)+" · First Basket","category":"First Basket","probability":prob/100 if prob>1 else prob,"status":"pending"})
            snapshot={"id":ident,"away":away,"home":home,"start":start.isoformat(),
                           "captured_at":now.isoformat(),"projection":row,"feeds":raw,
                           "selections":prediction_rows(row,sport)+baskets+period_selections(raw,away,home,sport)}
            prior=bucket.get(ident)
            if prior is None:
                bucket[ident]=snapshot
            elif not prior.get("result") and prior.get("away")==away and prior.get("home")==home:
                old=prior.get("latest_pregame",prior)
                old_stamp=stamp(old.get("captured_at"))
                def coverage(feeds):
                    out=set()
                    for name,payload in feeds.items():
                        if name=="projection":continue
                        for item in rows(payload):
                            for k in ("full_game","periods","markets","moneyline","spread","total","game_total","team_totals"):
                                value=item.get(k)
                                if isinstance(value,dict):
                                    out.update((name,k,sub) for sub,v in value.items() if v is not None and v!={})
                                elif value is not None:
                                    out.add((name,k,"value"))
                    return out
                # Never replace the richer snapshot with empty market feeds.
                if (old_stamp is not None and old_stamp<now and
                    set(old.get("feeds",{}))<=set(raw) and
                    coverage(old.get("feeds",{}))<=coverage(raw)):
                    prior["latest_pregame"]=snapshot
    # Grade only archived days before today; never substitute current projections.
    today = now.astimezone(CT).date().isoformat()
    past = sorted((d for d in days if d<today),reverse=True)
    # Revisit retained dates. Empty periods and empty boxscores are incomplete.
    for day in past[:14]:
        games=days[day]
        pending=[g for g in games.values() if incomplete(g,sport)]
        if pending:
            try:
                events=scoreboard(sport,day)
            except (requests.RequestException,ValueError):
                events=[]
            with ThreadPoolExecutor(max_workers=4) as pool:
                results=list(pool.map(lambda g:resolve_result(g,events,sport),pending))
            for g,final in zip(pending,results):
                if final:g["result"]=final
        for g in games.values():
            if not g.get("result"):continue
            for snapshot in (g,g.get("latest_pregame",{})):
                for p in snapshot.get("selections",[]):
                    p["status"]=grade_selection(p["label"],g,sport,p.get("period"))
        print("Previous slate settlement:",sport,day,"final",sum(bool(g.get("result")) for g in games.values()),
              "games",len(games),"incomplete",sum(incomplete(g,sport) for g in games.values()),flush=True)
    completed = next((day for day in past if any(g.get("result") for g in days[day].values())),None)
    previous=completed or (past[0] if past else None)
    keep=set(sorted(days,reverse=True)[:14])
    if previous:
        keep.add(previous)
    # Settle exact frozen tickets, without regenerating selections.
    ticket_days=state.get("tickets",{})
    for day,slots in ticket_days.items():
        for slot in slots.values():
            for group in slot.get("groups",[]):
                for ticket in group.get("tickets",[]):
                    statuses=[]
                    for leg in ticket.get("legs",[]):
                        matches=[g for ident,g in days.get(day,{}).items()
                                 if leg["id"].startswith(ident+":") and leg["game"]==g["away"]+" @ "+g["home"]]
                        status=grade_selection(leg["pick"],matches[0],sport,leg.get("period")) if len(matches)==1 else "pending"
                        leg["status"]=status
                        statuses.append(status)
                    ticket["status"]=("loss" if "loss" in statuses else "pending" if not statuses or "pending" in statuses
                                      else "win" if "win" in statuses else "push" if "push" in statuses else "void")
    write(archive/"archive.json",{"sport":sport,"days":{d:days[d] for d in sorted(keep)},"previous_date":previous,
                                 "tickets":{d:v for d,v in ticket_days.items() if d in keep}})
    print("Previous slate:",sport,previous,"archived days",len(keep))

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("sport",choices=SPORTS)
    parser.add_argument("web_data",type=Path)
    args=parser.parse_args()
    capture(args.web_data,args.sport,datetime.now(timezone.utc))
