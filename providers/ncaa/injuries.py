"""College availability reports. Empty feeds do not establish healthy rosters."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from html.parser import HTMLParser
import re
import unicodedata

import requests

ESPN="https://site.api.espn.com/apis/site/v2/sports/"
ACTION={"basketball":"https://www.actionnetwork.com/ncaab/injury-report",
        "football":"https://www.actionnetwork.com/ncaaf/injury-report"}

def norm(v):
    return "".join(c for c in unicodedata.normalize("NFKD",str(v or "")).casefold() if c.isalnum())

def identity(v):
    return str(v).strip() if str(v or "").strip().isdigit() else ""

def clean(v):
    return " ".join(v.split()) if isinstance(v,str) else ""

def status_label(v):
    if isinstance(v,dict):v=v.get("name") or v.get("description")
    token=norm(v)
    return {"out":"Out","outforseason":"Out for season","seasonending":"Out for season",
            "doubtful":"Doubtful","questionable":"Questionable","probable":"Probable",
            "daytoday":"Day-to-Day","gametimedecision":"Game-Time Decision",
            "injuredreserve":"Injured Reserve","ir":"Injured Reserve","ofs":"Out for season","outseason":"Out for season","quest":"Questionable","prb":"Probable","suspended":"Suspended",
            "available":"Available","active":"Available","healthy":"Available"}.get(token)

def parse_espn(payload,teams,requested_team=None):
    if not isinstance(payload,dict) or not isinstance(payload.get("injuries"),list):
        raise ValueError("Missing ESPN injuries array")
    output=[]
    def entry(x,parent=None):
        if not isinstance(x,dict):return
        team=x.get("team") or {}
        explicit=identity(team.get("id")) if isinstance(team,dict) else ""
        if not explicit:explicit=identity(x.get("teamId"))
        tid=explicit or parent or requested_team
        if isinstance(x.get("injuries"),list):
            group=explicit or identity(x.get("id")) or parent or requested_team
            if requested_team and group!=requested_team:return
            for item in x["injuries"]:entry(item,group)
            return
        if tid not in teams or (parent and tid!=parent) or (requested_team and tid!=requested_team):return
        athlete=x.get("athlete") or {}
        if not isinstance(athlete,dict):return
        name=clean(athlete.get("displayName") or athlete.get("fullName"))
        pid=identity(athlete.get("id"));status=status_label(x.get("status"))
        at=athlete.get("team") or {}
        if isinstance(at,dict) and identity(at.get("id")) and identity(at.get("id"))!=tid:return
        if not name or not pid or not status:return
        injury=x.get("injury") or {}
        if not isinstance(injury,dict):injury={}
        pos=athlete.get("position") or {}
        output.append({"team_id":tid,"team":teams[tid]["abbr"],"player_id":pid,
            "player_name":name,"position":clean(pos.get("abbreviation")) if isinstance(pos,dict) else clean(pos),
            "status":status,"detail":clean(injury.get("type") or x.get("shortComment")),
            "report_date":clean(x.get("date")),"source":"ESPN college"})
    for item in payload["injuries"]:entry(item)
    return output

class Tables(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables=[];self.table=None;self.row=None;self.cell=None
    def handle_starttag(self,tag,attrs):
        if tag=="table":self.table=[]
        elif tag=="tr" and self.table is not None:self.row=[]
        elif tag in ("td","th") and self.row is not None:self.cell=[]
    def handle_data(self,data):
        if self.cell is not None:self.cell.append(data)
    def handle_endtag(self,tag):
        if tag in ("td","th") and self.cell is not None:
            self.row.append(clean("".join(self.cell)));self.cell=None
        elif tag=="tr" and self.row is not None:
            if self.table is not None:self.table.append(self.row)
            self.row=None
        elif tag=="table" and self.table is not None:
            self.tables.append(self.table);self.table=None

def report_day(text,today):
    # The public table labels updates by month and day, not a full timestamp.
    try:
        d=datetime.strptime(text,"%b %d").date().replace(year=today.year)
        if d>today:d=d.replace(year=today.year-1)
        return d if (today-d).days<=180 else None
    except (ValueError,TypeError):return None

def parse_action(html,teams,today):
    parser=Tables();parser.feed(html)
    index=defaultdict(set)
    for tid,team in teams.items():
        for name in (team["name"],*team.get("aliases",[])):
            if name:index[norm(name)].add(tid)
    records=[];matched_tables=0;unknown_teams=set()
    for rows in parser.tables:
        if not rows:continue
        header=next((i for i,r in enumerate(rows) if [norm(c) for c in r]==
                     ["name","pos","status","injury","update","updated"]),None)
        if header is None:continue
        matched_tables+=1;tid=None
        for row in rows[header+1:]:
            if row and row[0] and all(not v for v in row[1:]):
                ids=index.get(norm(row[0]),set())
                tid=next(iter(ids)) if len(ids)==1 else None
                if not tid:unknown_teams.add(row[0])
                continue
            if not tid or len(row)!=6:continue
            name,pos,raw_status,injury,_,updated=row
            status=status_label(raw_status);day=report_day(updated,today)
            if not status or not day or not name or len(name.split())<2:continue
            if status not in ("Out","Out for season") and (today-day).days>7:continue
            if (today-day).days>60:continue
            # Do not invent ESPN IDs for third-party reports. Source directly
            # identifies the full player name and team. Retain report date.
            records.append({"team_id":tid,"team":teams[tid]["abbr"],"player_id":None,
                "player_name":name,"position":pos,"status":status,"detail":injury,
                "report_date":day.isoformat(),"source":"Action Network"})
    if not matched_tables:raise ValueError("Public injury table missing")
    return records,sorted(unknown_teams)

def merge_reports(rows):
    groups=defaultdict(list)
    for row in rows:groups[(row["team_id"],norm(row["player_name"]))].append(row)
    output=[]
    for values in groups.values():
        ids={x["player_id"] for x in values if x.get("player_id")}
        if len(ids)>1:continue
        # Prefer newer dated evidence; same-day ESPN takes precedence.
        chosen=max(values,key=lambda x:((x.get("report_date") or "")[:10],x["source"].startswith("Kickoff Status"),x["source"]=="ESPN college"))
        if chosen["status"]=="Available":continue
        output.append({**chosen,"player_id":next(iter(ids),None)})
    return sorted(output,key=lambda x:(x["team"],x["player_name"]))

def load_injuries(sport,cfg,teams,slates):
    diag={"sources":{},"team_requests":0,"team_errors":0}
    collected=[]
    def espn(endpoint,tid=None):
        r=requests.get(ESPN+cfg["endpoint"]+"/"+endpoint,params={"limit":1000},
                       timeout=(3,5),headers={"Accept":"application/json","User-Agent":"AlphaWagerz/1.0"})
        r.raise_for_status()
        return parse_espn(r.json(),teams,tid)
    try:
        league=espn("injuries");collected.extend(league)
        diag["sources"]["espn"]={"status":"ok" if league else "empty","rows":len(league)}
    except Exception as exc:
        diag["sources"]["espn"]={"status":"unavailable","error":type(exc).__name__}
    def secondary():
        response=requests.get(ACTION[sport],timeout=(4,8),
                              headers={"User-Agent":"AlphaWagerz/1.0","Accept":"text/html"})
        response.raise_for_status()
        return parse_action(response.text,teams,datetime.now(timezone.utc).date())
    # Only query uncovered teams in current/next slates, capped to protect
    # daily runtime. League and secondary reports cover more than the slate.
    covered={r["team_id"] for r in collected}
    ids=list(dict.fromkeys(g[side+"_team_id"] for slate in slates for g in slate for side in ("away","home")
                           if g[side+"_team_id"] in teams and g[side+"_team_id"] not in covered))[:24]
    def team_fetch(tid):
        try:return espn(f"teams/{tid}/injuries",tid),False
        except Exception:return [],True
    with ThreadPoolExecutor(max_workers=12) as pool:
        extra=pool.submit(secondary)
        from providers.ncaa.availability import fetch_availability
        fallback=pool.submit(fetch_availability,sport,teams,slates,datetime.now(timezone.utc).date())
        for rows,error in pool.map(team_fetch,ids):
            collected.extend(rows);diag["team_requests"]+=1;diag["team_errors"]+=int(error)
        try:
            rows,unmatched=extra.result();collected.extend(rows)
            diag["sources"]["action_network"]={"status":"ok" if rows else "empty","rows":len(rows),"unmatched_teams":unmatched}
        except Exception as exc:
            diag["sources"]["action_network"]={"status":"unavailable","error":type(exc).__name__}
        try:
            rows,coverage=fallback.result();collected.extend(rows)
            diag["sources"]["public_availability"]={"status":"ok" if rows else "empty","rows":len(rows),**coverage}
        except Exception as exc:
            diag["sources"]["public_availability"]={"status":"unavailable","error":type(exc).__name__,"detail":str(exc)[:160]}
    reports=merge_reports(collected)
    diag["reported_players"]=len(reports)
    diag["scope"]="Reported availability only; missing players are not confirmed healthy."
    status="partial" if reports else "unavailable"
    print("NCAA injury coverage",sport,diag,flush=True)
    return reports,status,diag
