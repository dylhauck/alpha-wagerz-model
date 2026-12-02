"""Fetch NFL quarter/half markets separately from full-game market.json."""
from __future__ import annotations
import json
import os
from providers.bookmakers import configured_books
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from dotenv import load_dotenv
from providers.nba.nba_live_markets import api_get, parse_team, merge_market, norm, market_name, bookmaker_items
from providers.odds_bulk import fetch_many
from providers.nfl.nfl_odds import normalize_team

ROOT=Path(__file__).resolve().parents[2]
load_dotenv(ROOT/".env")
MODEL=ROOT/"data"/"processed"/"nfl"
WEB=ROOT.parent/"alpha-wagerz-web"/"public"/"data"/"nfl"

def normalize_period_markets(markets):
    """Accept quarter/half naming variants without changing sportsbook prices."""
    normalized=[]
    from providers.nba.nba_live_markets import period_key
    for market in markets:
        if not isinstance(market,dict):continue
        name=market_name(market)
        period=period_key(name)
        if not period:continue
        kind=name.lower()
        if re.search(r"\b(?:3\s*[- ]?way|three\s*[- ]?way|1x2)\b",kind):continue
        if any(x in kind for x in ("player","alternate","alternative","odd/even","race to")):continue
        if "team" in kind and any(x in kind for x in ("total","points")):category="Team Total"
        elif re.search(r"\bml\b",kind) or any(x in kind for x in ("moneyline","money line","winner","to win","result")):category="Moneyline"
        elif any(x in kind for x in ("spread","handicap","point line")):category="Spread"
        elif any(x in kind for x in ("total","over/under","over under","points")):category="Total"
        else:continue
        row=dict(market)
        row["name"]=period+" "+category+(" "+name if category=="Team Total" else "")
        if not isinstance(row.get("odds"),list):
            choices=row.get("outcomes") or row.get("selections")
            if isinstance(choices,list):row["odds"]=choices
        normalized.append(row)
    return normalized

def build_nfl_period_markets():
    key=os.getenv("ODDS_API_IO_KEY")
    if not key:
        print("NFL period markets: missing ODDS_API_IO_KEY; preserving existing files",flush=True)
        return
    books=configured_books("NFL_ODDS_API_IO_BOOKMAKERS")
    now=datetime.now(timezone.utc)
    try:
        events=api_get("events",{"apiKey":key,"sport":"american-football",
            "league":os.getenv("NFL_ODDS_API_IO_LEAGUE","usa-nfl"),
            "status":"pending","from":(now-timedelta(hours=3)).isoformat(),
            "to":(now+timedelta(days=8)).isoformat()})
        if isinstance(events,dict): events=events.get("events",[])
        if not isinstance(events,list): raise ValueError("Invalid events response")
    except Exception as exc:
        print(f"NFL period markets event fetch failed: {exc}",flush=True)
        return
    for subdir in ("","next"):
        slate_path=MODEL/subdir/"slate.json"
        if not slate_path.exists(): continue
        slate=json.loads(slate_path.read_text(encoding="utf-8"))
        games=slate if isinstance(slate,list) else slate.get("games",[])
        lookup={(normalize_team(g.get("away_team") or g.get("away")),
                 normalize_team(g.get("home_team") or g.get("home"))):g
                for g in games if isinstance(g,dict)}
        targets=[]
        for e in events:
            if not isinstance(e,dict): continue
            away=normalize_team(e.get("away"))
            home=normalize_team(e.get("home"))
            game=lookup.get((away,home))
            eid=e.get("id") or e.get("eventId")
            if game is not None and eid: targets.append((eid,game,away,home))
        if not targets:
            print(f"NFL {subdir or 'current'}: no matching pending events",flush=True)
            continue
        def single(eid):
            return api_get("odds",{"apiKey":key,"eventId":eid,"bookmakers":",".join(books)})
        def multi(ids):
            return api_get("odds/multi",{"apiKey":key,"eventIds":",".join(ids),"bookmakers":",".join(books)})
        try:
            fetched=fetch_many([x[0] for x in targets],single,multi,workers=3)
        except Exception as exc:
            print(f"NFL period odds fetch failed: {exc}",flush=True)
            continue
        output=[]
        for eid,g,away,home in targets:
            raw=fetched.get(str(eid))
            if not isinstance(raw,dict): continue
            if "bookmakers" not in raw and isinstance(raw.get("data"),dict):raw=raw["data"]
            items=bookmaker_items(raw, books)
            periods={}
            for book in books:
                entry=next(((n,m) for n,m in items if norm(n)==norm(book)),None)
                if not entry:continue
                converted=normalize_period_markets(entry[1])
                _,parsed=parse_team(entry[0],converted)
                print(f"NFL {away} @ {home} {book}: {len(converted)} recognized quarter/half markets, parsed {list(parsed)}",flush=True)
                for label,market in parsed.items():
                    periods[label]=merge_market(periods.get(label),market)
            if periods:
                for label in ("Q1","Q2","Q3","Q4","1H","2H"):
                    if label not in periods:
                        print(f"NFL {away} @ {home}: {label} sportsbook markets unavailable",flush=True)
                output.append({"game_id":g.get("game_id"),"away_team":away,
                    "home_team":home,"periods":periods})
            else:
                print(f"NFL {away} @ {home}: provider returned no recognized period markets",flush=True)
        if not output:
            print(f"NFL {subdir or 'current'}: no parsed period markets; preserving previous file",flush=True)
            continue
        payload={"generated_at":now.isoformat(),"games":output}
        for directory in (MODEL/subdir,WEB/subdir):
            directory.mkdir(parents=True,exist_ok=True)
            (directory/"period_markets.json").write_text(json.dumps(payload,indent=2),encoding="utf-8")
        print(f"NFL {subdir or 'current'}: saved period markets for {len(output)} games",flush=True)

if __name__=="__main__":
    build_nfl_period_markets()
