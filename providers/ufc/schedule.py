"""ESPN UFC scoreboard cross-check for announced bout formats and status."""
from datetime import datetime, timedelta, timezone
import re
import unicodedata
import requests

URL="https://site.api.espn.com/apis/site/v2/sports/mma/ufc/scoreboard"

def key(s):
    return re.sub(r"[^a-z0-9]","",unicodedata.normalize("NFKD",str(s)).lower())

def fetch_cards(days=120):
    now=datetime.now(timezone.utc)
    dates=now.strftime("%Y%m%d")+"-"+(now+timedelta(days=days)).strftime("%Y%m%d")
    response=requests.get(URL,params={"dates":dates,"limit":100},timeout=(4,10))
    response.raise_for_status()
    data=response.json()
    if not isinstance(data.get("events"),list):raise ValueError("Invalid ESPN UFC scoreboard")
    return data["events"]

def attach_card_time(fight, bout):
    """ESPN pre-fight dates are broadcast/card schedule times, not walkout times."""
    if not bout.get("timeValid") or not bout.get("date"):
        return
    try:
        stamp = datetime.fromisoformat(str(bout["date"]).replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            return
    except (ValueError, TypeError):
        return
    fight["session_start_time"] = stamp.isoformat()
    fight["session_time_source"] = URL
    fight.pop("scheduled_time", None)


def enrich(cards, events):
    for card in cards:
        date=datetime.fromisoformat(card["date"]).date()
        for fight in card["fights"]:
            pair={key(fight["fighter_a"]),key(fight["fighter_b"])}
            matches=[]
            for event in events:
                if not str(event.get("name","")).startswith("UFC"):continue
                for order,bout in enumerate(event.get("competitions",[])):
                    athletes={key(c.get("athlete",{}).get("fullName") or c.get("athlete",{}).get("displayName") or "") for c in bout.get("competitors",[])}
                    try:
                        start=datetime.fromisoformat(bout.get("date","").replace("Z","+00:00"))
                        if start.tzinfo is None or abs((start.date()-date).days)>1:continue
                    except (ValueError,TypeError):continue
                    if athletes==pair:matches.append((event,bout,start,order))
            if len(matches)!=1:continue
            event,bout,start,order=matches[0]
            status=bout.get("status",{}).get("type",{})
            rounds=bout.get("format",{}).get("regulation",{}).get("periods")
            if rounds in (3,5):
                fight["scheduled_rounds"]=rounds
                fight["rounds_source"]=URL
            attach_card_time(fight, bout)
            fight["card_order"]=order
            fight["card_order_source"]=URL
            if status.get("name") in ("STATUS_CANCELED","STATUS_CANCELLED","STATUS_POSTPONED","STATUS_SUSPENDED"):
                fight["status"]="cancelled" if "CANCEL" in status["name"] else "postponed"
                fight["availability_report"]={"status":fight["status"],"reason":status.get("description") or status["name"],"source":"https://www.espn.com/mma/fightcenter/_/id/"+str(event.get("id"))+"/league/ufc"}
    return cards


def fallback_cards(events,history):
    """ESPN cards if UFCStats schedule fails, using only exact unique history IDs."""
    from collections import defaultdict
    from zoneinfo import ZoneInfo
    names=defaultdict(set)
    for f in history:
        for side in ("a","b"):
            names[key(f["fighter_"+side])].add(f["fighter_"+side+"_id"])
    cards=[]
    today=datetime.now(ZoneInfo("America/Chicago")).date()
    for event in events:
        name=event.get("name","")
        if not name.startswith("UFC") or not event.get("id"):continue
        if event.get("status",{}).get("type",{}).get("state") in ("post","in"):continue
        try:
            start=datetime.fromisoformat(event["date"].replace("Z","+00:00"))
            if start.tzinfo is None:continue
            date=start.astimezone(ZoneInfo("America/Chicago")).date()
        except (KeyError,ValueError,TypeError):continue
        if date<today:continue
        eid="espn-"+str(event["id"])
        card={"id":eid,"name":name,"date":date.isoformat(),"source":URL,"fights":[]}
        for order,bout in enumerate(event.get("competitions",[])):
            athletes=bout.get("competitors",[])
            status=bout.get("status",{}).get("type",{})
            scheduled=status.get("name")=="STATUS_SCHEDULED" or (status.get("state")=="pre" and status.get("name") not in ("STATUS_CANCELED","STATUS_CANCELLED","STATUS_POSTPONED","STATUS_SUSPENDED"))
            if len(athletes)!=2 or not scheduled or not bout.get("id"):continue
            pair=[]
            for c in athletes:
                athlete=c.get("athlete",{})
                nm=athlete.get("fullName") or athlete.get("displayName") or c.get("displayName")
                aid=c.get("id") or athlete.get("id")
                if not nm or not aid:break
                matches=names[key(nm)]
                fid=next(iter(matches)) if len(matches)==1 else "espn-"+str(aid)
                pair.append((nm,fid))
            if len(pair)!=2 or pair[0][1]==pair[1][1]:continue
            a,b=pair
            f={"id":eid+"-"+"-".join(sorted((a[1],b[1]))),"event_id":eid,"date":date.isoformat(),"status":"scheduled",
               "fighter_a":a[0],"fighter_a_id":a[1],"fighter_b":b[0],"fighter_b_id":b[1],
               "weight_class":bout.get("type",{}).get("abbreviation"),"source":URL}
            rounds=bout.get("format",{}).get("regulation",{}).get("periods")
            if rounds in (3,5):f["scheduled_rounds"]=rounds;f["rounds_source"]=URL
            attach_card_time(f, bout)
            f["card_order"]=order
            f["card_order_source"]=URL
            card["fights"].append(f)
        if card["fights"]:cards.append(card)
    return sorted(cards,key=lambda x:x["date"])[:4]
