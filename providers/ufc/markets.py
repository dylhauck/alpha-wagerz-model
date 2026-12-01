"""Match current UFC cards to pending Odds-API.io events by exact fighter pair/date."""
import os
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from dotenv import load_dotenv
from providers.nba.nba_live_markets import api_get, american, rows, market_name
from providers.odds_bulk import fetch_many
from providers.ufc.market_outcomes import parse_market
from providers.ufc.outcomes import project_outcomes

def norm(value):
    if isinstance(value,dict):
        value=value.get("name") or value.get("team") or ""
    return re.sub(r"[^a-z0-9]","",unicodedata.normalize("NFKD",str(value or "")).lower())

def markets(cards, outcome_state=None):
    load_dotenv()
    key=os.getenv("ODDS_API_IO_KEY")
    if not key:
        return {}
    books=os.getenv("UFC_ODDS_BOOKMAKERS","FanDuel,DraftKings")
    now=datetime.now(timezone.utc)
    # Configurable provider league slug; never use odds for a different promotion.
    payload=api_get("events",{"apiKey":key,"sport":"mma","league":os.getenv("UFC_ODDS_LEAGUE","ufc"),
        "status":"pending","from":now.isoformat(),"to":(now+timedelta(days=90)).isoformat()})
    events=payload.get("events",payload.get("data",[])) if isinstance(payload,dict) else payload
    if not isinstance(events,list):
        raise ValueError("Invalid UFC market event list")
    targets={}
    for card in cards:
        for f in card["fights"]:
            if f.get("status") != "scheduled":continue
            names={norm(f["fighter_a"]),norm(f["fighter_b"])}
            matches=[]
            for e in events:
                if not isinstance(e,dict):continue
                home=norm(e.get("home") or e.get("homeTeam") or e.get("home_team"))
                away=norm(e.get("away") or e.get("awayTeam") or e.get("away_team"))
                dt=e.get("date") or e.get("startTime") or e.get("commence_time")
                try:
                    stamp=datetime.fromisoformat(str(dt).replace("Z","+00:00"))
                    if stamp.tzinfo is None:continue
                    if abs((stamp.date()-datetime.fromisoformat(card["date"]).date()).days)>1:continue
                except (ValueError,TypeError):continue
                if {home,away}==names and (e.get("id") or e.get("eventId")):
                    matches.append((str(e.get("id") or e.get("eventId")),home,stamp,e))
            if len(matches)==1:
                eid,home,stamp,event=matches[0]
                targets[eid]=(f,home)
                # Sportsbook event times may be placeholders; never override broadcast times.
                f["market_start_time"]=stamp.isoformat()
                rounds=event.get("scheduledRounds",event.get("scheduled_rounds"))
                if str(rounds) in ("3","5") and f.get("scheduled_rounds") not in (3,5):
                    f["scheduled_rounds"]=int(rounds)
                    f["rounds_source"]="Odds-API.io event"
                project_outcomes(f,outcome_state)
    snapshots=fetch_many(targets,lambda eid:api_get("odds",{"apiKey":key,"eventId":eid,"bookmakers":books}),
        lambda ids:api_get("odds/multi",{"apiKey":key,"eventIds":",".join(ids),"bookmakers":books}),workers=3)
    output={}
    for eid,(fight,home) in targets.items():
        raw=snapshots.get(eid,{})
        entries=raw.get("bookmakers",{})
        if isinstance(entries,list):
            entries={str(b.get("name") or b.get("title")):b.get("markets",[]) for b in entries if isinstance(b,dict)}
        if not isinstance(entries,dict):continue
        quotes=[]
        a_home=norm(fight["fighter_a"])==home
        for book,items in entries.items():
            if norm(book) not in {norm(b) for b in books.split(",")} or not isinstance(items,list):continue
            for m in items:
                if not isinstance(m,dict):continue
                label=market_name(m)
                kind=norm(label)
                for row in rows(m):
                    if kind in ("ml","moneyline","matchwinner","fightwinner"):
                        h,a=american(row.get("home")),american(row.get("away"))
                        if h is None or a is None:continue
                        for side,price in (("a",h if a_home else a),("b",a if a_home else h)):
                            quotes.append({"type":"moneyline","pick":fight["fighter_"+side]+" ML","odds":price,
                                "probability":fight.get("win_probability_"+side),"bookmaker":book})
                    else:
                        quotes.extend(parse_market(fight,kind,row,book,norm,a_home))
        output[fight["id"]]=quotes
    return output
