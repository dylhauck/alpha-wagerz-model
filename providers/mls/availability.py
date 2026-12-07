"""MLS availability reports: keep official round reports distinct from current injuries."""
from collections import defaultdict
from html.parser import HTMLParser
from datetime import date
import re
import unicodedata
import requests

URL="https://www.mlssoccer.com/league-reports/player-availability-report/"

def norm(value):
    return re.sub(r"[^a-z0-9]","",unicodedata.normalize("NFKD",str(value or "")).encode("ascii","ignore").decode().lower())

class ReportText(HTMLParser):
    blocks={"div","section","article","p","li","h1","h2","h3","h4","h5","h6","br","ul","ol","tr","td","th","header"}
    ignored={"script","style","noscript","svg","nav","footer"}
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lines=[];self.parts=[];self.skip=[]
    def flush(self):
        line=" ".join("".join(self.parts).split())
        if line:self.lines.append(line)
        self.parts=[]
    def handle_starttag(self,tag,attrs):
        if tag in self.ignored:
            self.flush();self.skip.append(tag)
        elif not self.skip and tag in self.blocks:self.flush()
    def handle_endtag(self,tag):
        if self.skip:
            if tag==self.skip[-1]:self.skip.pop()
        elif tag in self.blocks:self.flush()
    def handle_data(self,data):
        if not self.skip:self.parts.append(data)

def parse_official(html,teams):
    parser=ReportText();parser.feed(html);parser.flush()
    index=defaultdict(set)
    for tid,t in teams.items():
        if norm(t["name"]).startswith("tbd"):continue
        for name in [t["name"],*t.get("aliases",[])]:
            if name:index[norm(name)].add(tid)
        # Provider spelling omits FC on Vancouver's verified identity.
        if str(tid)=="9727" and norm(t["name"]) in ("vancouverwhitecaps","vancouverwhitecapsfc"):
            index["vancouverwhitecapsfc"].add(tid)
    heading=False;round_label=None;tid=None;reports={};pending=set()
    for line in parser.lines:
        if norm(line)=="playeravailabilityreport":heading=True;continue
        if not heading:continue
        m=re.match(r"UPDATED THROUGH\s*:\s*(.+)",line,re.I)
        if m:round_label=m.group(1).strip();tid=None;continue
        if not round_label:continue
        ids=index.get(norm(line),set())
        if ids:
            tid=next(iter(ids)) if len(ids)==1 else None
            continue
        if not tid:continue
        if re.search(r"\b(report|update)\s+(will be|not yet|pending|unavailable)",line,re.I):
            pending.add(tid);reports.pop(tid,None);continue
        if tid in pending:continue
        if norm(line) in ("none","noinjuries","noinjuriesreported"):
            reports.setdefault(tid,[]);continue
        # Preserve the exact name and reason from the official club report.
        m=re.fullmatch(r"(OUT|QUESTIONABLE|DOUBTFUL|PROBABLE|SUSPENDED)\s*:\s*(.+?)\s*\(([^()]*)\)\s*",line,re.I)
        if not m:continue
        status,name,detail=m.groups()
        if not name.strip() or not detail.strip():continue
        row={"team_id":tid,"player_id":None,"player":name.strip(),"position":None,"status":status.title(),"detail":detail.strip(),"reported":None,"source":"MLS official availability report"}
        items=reports.setdefault(tid,[])
        if row not in items:items.append(row)
    if not heading or not round_label or not (reports or pending):
        raise ValueError("Unrecognized MLS availability report")
    return reports,{"round":round_label,"source":"MLS official availability report","url":URL,"pending_teams":sorted(pending)}

def fetch_official(teams,ids):
    try:
        response=requests.get(URL,timeout=(4,12),headers={"User-Agent":"Mozilla/5.0","Accept":"text/html"})
        response.raise_for_status()
        reports,meta=parse_official(response.text,teams)
        return {tid:reports[tid] for tid in ids if tid in reports},{**meta,"status":"ok","matched_teams":len(set(ids)&set(reports))}
    except Exception as exc:
        return {},{"status":"unavailable","error":type(exc).__name__}

def parse_espn(payload,teams,today,requested=None):
    """Accept league/team groups and dated recent individual records only."""
    if not isinstance(payload,dict) or not isinstance(payload.get("injuries"),list):
        raise ValueError("Missing ESPN injury list")
    result=defaultdict(list)
    def walk(row,parent=None):
        if not isinstance(row,dict):return
        team=row.get("team") or {}
        explicit=str(team.get("id") or row.get("teamId") or "") if isinstance(team,dict) else ""
        if isinstance(row.get("injuries"),list):
            tid=explicit or str(row.get("id") or "") or parent or requested
            if tid not in teams or (requested and tid!=requested):return
            for item in row["injuries"]:walk(item,tid)
            return
        tid=explicit or parent or requested
        if tid not in teams or (parent and tid!=parent) or (requested and tid!=requested):return
        athlete=row.get("athlete") or {}
        if not isinstance(athlete,dict):return
        at=athlete.get("team") or {}
        if isinstance(at,dict) and at.get("id") and str(at["id"])!=tid:return
        pid=str(athlete.get("id") or "")
        name=athlete.get("displayName") or athlete.get("fullName")
        status=row.get("status")
        if isinstance(status,dict):status=status.get("name") or status.get("description")
        statuses={"out":"Out","doubtful":"Doubtful","questionable":"Questionable","probable":"Probable","daytoday":"Day-to-Day","suspended":"Suspended","injuredreserve":"Injured Reserve","outforseason":"Out for season"}
        status=statuses.get(norm(status))
        try:day=date.fromisoformat(str(row.get("date") or "")[:10])
        except ValueError:return
        if not pid or not isinstance(name,str) or not name.strip() or not status or not 0<=(today-day).days<=14:return
        pos=athlete.get("position") or {};details=row.get("details") or {}
        result[tid].append({"team_id":tid,"player_id":pid,"player":name.strip(),"position":pos.get("abbreviation") if isinstance(pos,dict) else None,"status":status,"detail":row.get("shortComment") or (details.get("type") if isinstance(details,dict) else None),"reported":day.isoformat(),"source":"ESPN"})
    for row in payload["injuries"]:walk(row)
    return dict(result)

def load(teams,ids,today,get):
    from concurrent.futures import ThreadPoolExecutor
    ids=[tid for tid in ids if tid in teams and not norm(teams[tid]["name"]).startswith("tbd")]
    reports={tid:None for tid in ids}
    diagnostics={}
    try:
        league=parse_espn(get("injuries"),teams,today)
        diagnostics["espn_league"]={"status":"ok","teams_with_rows":len(league)}
    except Exception as exc:
        league={};diagnostics["espn_league"]={"status":"unavailable","error":type(exc).__name__}
    def one(tid):
        try:return tid,parse_espn(get(f"teams/{tid}/injuries"),teams,today,tid).get(tid,[]),None
        except Exception as exc:return tid,[],type(exc).__name__
    with ThreadPoolExecutor(max_workers=5) as pool:
        official=pool.submit(fetch_official,teams,ids)
        for tid,rows,error in pool.map(one,ids):
            combined={}
            for row in league.get(tid,[])+rows:
                pid=row["player_id"]
                if pid not in combined or row["reported"]>=combined[pid]["reported"]:combined[pid]=row
            # An empty ESPN feed does not establish a complete team report.
            reports[tid]=sorted(combined.values(),key=lambda r:r["player"]) or None
            diagnostics[tid]={"espn_team_error":error,"rows":len(combined)}
        latest,meta=official.result()
    return reports,latest,{"espn":diagnostics,"official":meta}
