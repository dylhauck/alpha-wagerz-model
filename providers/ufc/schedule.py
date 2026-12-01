"""ESPN UFC scoreboard cross-check for announced bout formats and status."""
from datetime import datetime, timedelta, timezone
import re
import unicodedata
import requests

URL="https://site.api.espn.com/apis/site/v2/sports/mma/ufc/scoreboard"

def key(s):
    return re.sub(r"[^a-z0-9]","",unicodedata.normalize("NFKD",str(s)).lower())

def fetch_cards(days=60):
    now=datetime.now(timezone.utc)
    dates=now.strftime("%Y%m%d")+"-"+(now+timedelta(days=days)).strftime("%Y%m%d")
    response=requests.get(URL,params={"dates":dates,"limit":100},timeout=(4,10))
    response.raise_for_status()
    data=response.json()
    if not isinstance(data.get("events"),list):raise ValueError("Invalid ESPN UFC scoreboard")
    return data["events"]

def enrich(cards, events):
    for card in cards:
        date=datetime.fromisoformat(card["date"]).date()
        for fight in card["fights"]:
            pair={key(fight["fighter_a"]),key(fight["fighter_b"])}
            matches=[]
            for event in events:
                if not str(event.get("name","")).startswith("UFC"):continue
                for bout in event.get("competitions",[]):
                    athletes={key(c.get("athlete",{}).get("fullName") or c.get("athlete",{}).get("displayName") or "") for c in bout.get("competitors",[])}
                    try:
                        start=datetime.fromisoformat(bout.get("date","").replace("Z","+00:00"))
                        if start.tzinfo is None or abs((start.date()-date).days)>1:continue
                    except (ValueError,TypeError):continue
                    if athletes==pair:matches.append((event,bout,start))
            if len(matches)!=1:continue
            event,bout,start=matches[0]
            status=bout.get("status",{}).get("type",{})
            rounds=bout.get("format",{}).get("regulation",{}).get("periods")
            if rounds in (3,5):
                fight["scheduled_rounds"]=rounds
                fight["rounds_source"]=URL
            if bout.get("timeValid"):
                fight["scheduled_time"]=start.isoformat()
            if status.get("name") in ("STATUS_CANCELED","STATUS_CANCELLED","STATUS_POSTPONED","STATUS_SUSPENDED"):
                fight["status"]="cancelled" if "CANCEL" in status["name"] else "postponed"
                fight["availability_report"]={"status":fight["status"],"reason":status.get("description") or status["name"],"source":"https://www.espn.com/mma/fightcenter/_/id/"+str(event.get("id"))+"/league/ufc"}
    return cards
