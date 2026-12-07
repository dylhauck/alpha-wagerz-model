"""Public availability fallbacks. Team/date joins are exact; unofficial game notes are excluded."""
from collections import defaultdict
from datetime import timedelta
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from urllib.parse import urljoin,urlparse
import re
import requests
from providers.ncaa.injuries import norm,status_label,report_day

class Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.heading="";self.head=None;self.head_text=[];self.tables=[];self.table=None
        self.row=None;self.cell=None;self.links=[];self.words=[];self.skip=0
    def handle_starttag(self,tag,attrs):
        if tag in ("script","style"):self.skip+=1
        if self.skip:return
        if tag in ("h1","h2","h3","h4"):
            self.head=tag;self.head_text=[]
        elif tag=="a":
            href=dict(attrs).get("href")
            if href:self.links.append(href)
        elif tag=="table":self.table=(self.heading,[])
        elif tag=="tr" and self.table is not None:self.row=[]
        elif tag in ("td","th") and self.row is not None:self.cell=[]
    def handle_data(self,data):
        if self.skip:return
        self.words.append(data)
        if self.head:self.head_text.append(data)
        if self.cell is not None:self.cell.append(data)
    def handle_endtag(self,tag):
        if tag in ("script","style"):
            self.skip=max(0,self.skip-1);return
        if self.skip:return
        if tag==self.head:
            self.heading=" ".join(" ".join(self.head_text).split());self.head=None
        elif tag in ("td","th") and self.cell is not None:
            self.row.append(" ".join("".join(self.cell).split()));self.cell=None
        elif tag=="tr" and self.row is not None:
            if self.table:self.table[1].append(self.row)
            self.row=None
        elif tag=="table" and self.table is not None:
            self.tables.append(self.table);self.table=None

def index_teams(teams):
    index=defaultdict(set)
    for tid,t in teams.items():
        # ESPN's Charlotte school label can be UNC Charlotte or Charlotte 49ers.
        # Provider aliases are tied to the verified ESPN school identity.
        extra=("Charlotte","UNC Charlotte") if str(tid)=="2429" and norm(t["name"]) in ("charlotte49ers","unccharlotte49ers") else ()
        for name in (t["name"],*t.get("aliases",[]),*extra):
            if name:index[norm(name)].add(tid)
    return index

def team_id(index,name):
    ids=index.get(norm(name),set())
    return next(iter(ids)) if len(ids)==1 else None

def record(tid,teams,name,pos,status,detail,day,source,**extra):
    return {"team_id":tid,"team":teams[tid]["abbr"],"player_id":None,"player_name":name,
            "position":pos,"status":status,"detail":detail,"report_date":day.isoformat(),"source":source,**extra}

def parse_basketball(html,teams,today):
    page=Page();page.feed(html);index=index_teams(teams);out=[];matched=0
    for heading,rows in page.tables:
        tid=team_id(index,heading)
        if not tid or not rows or [norm(x) for x in rows[0]]!=["player","status","injury","updated"]:continue
        matched+=1
        for row in rows[1:]:
            if len(row)!=4:continue
            name,raw,detail,updated=row
            # The public table appends position to the player's full name.
            m=re.fullmatch(r"(.+?[a-z0-9.])\s*(PG|SG|SF|PF|G|F|C|NA)",name)
            if not m:continue
            name,pos=m[1].strip(),m[2]
            status=status_label(raw);day=report_day(updated,today)
            if not status or not day or len(name.split())<2 or re.match(r"^[A-Z]\.\s",name):continue
            if status not in ("Out for season","Out") and (today-day).days>7:continue
            if (today-day).days>60:continue
            out.append(record(tid,teams,name,pos,status,detail,day,"BoydsBets"))
    if not matched:raise ValueError("No recognized basketball injury tables")
    return out,{"tables":matched}

def kickoff_links(html,slates,teams):
    page=Page();page.feed(html);games=defaultdict(list)
    for slate in slates:
        for g in slate:
            ids=(g["away_team_id"],g["home_team_id"])
            if all(tid in teams for tid in ids):
                games[g["game_date"]].append((g,index_teams({tid:teams[tid] for tid in ids})))
    matched={}
    for href in page.links:
        url=urljoin("https://kickoffstatus.com/",href);p=urlparse(url)
        if p.scheme!="https" or p.netloc!="kickoffstatus.com":continue
        m=re.fullmatch(r"/games/(\d{4}-\d{2}-\d{2})-(.+)-at-(.+)/?",p.path)
        if not m:continue
        # Match inside the verified date/opponent pair. Global college aliases
        # can collide with unrelated schools, even when this fixture is unique.
        candidates=[]
        for g,index in games[m[1]]:
            a,h=team_id(index,m[2]),team_id(index,m[3])
            if a and h and a!=h and {a,h}=={g["away_team_id"],g["home_team_id"]}:
                candidates.append(g)
        if len(candidates)==1:
            g=candidates[0]
            matched.setdefault(str(g["game_id"]),set()).add(p.path.rstrip("/")+"/")
    by_id={str(g["game_id"]):g for group in games.values() for g,_ in group}
    return [("https://kickoffstatus.com"+next(iter(paths)),by_id[gid])
            for gid,paths in matched.items() if len(paths)==1]

def parse_kickoff(html,g,teams,today,url):
    page=Page();page.feed(html);text=" ".join(" ".join(page.words).split())
    m=re.search(r"latest official report\s*\([^)]*\)\s*posted\s*(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s+([A-Z][a-z]{2}\s+\d{1,2})",text,re.I)
    if not m:return []
    day=report_day(m[1],today)
    if not day or (today-day).days>7 or day.isoformat()>g["game_date"]:return []
    if not re.search(r"Source:\s*official\s+.+?availability report",text,re.I):return []
    expected={tid:teams[tid] for tid in (g["away_team_id"],g["home_team_id"])}
    index=index_teams(expected);out=[]
    for heading,rows in page.tables:
        school=re.split(r"\s+\d+\s+(?:Out|Quest|Doubt|Prob|Avail)",heading,maxsplit=1,flags=re.I)[0].strip()
        tid=team_id(index,school)
        if not tid or not rows:continue
        keys=[norm(x) for x in rows[0]]
        if keys not in (["player","pos","status"],["player","pos","status","reporthistory"]):continue
        for row in rows[1:]:
            if len(row)!=len(keys):continue
            name=re.sub(r"\s*#\d+\s*$","",row[0]).strip();status=status_label(row[2])
            if not status or len(name.split())<2:continue
            out.append(record(tid,teams,name,row[1],status,"Availability report",day,
                              "Kickoff Status (conference report)",game_id=str(g["game_id"]),source_url=url))
    return out

def fetch_availability(sport,teams,slates,today):
    def get(url):
        r=requests.get(url,timeout=(4,8),headers={"User-Agent":"AlphaWagerz/1.0","Accept":"text/html"})
        r.raise_for_status();return r.text
    if sport=="basketball":
        return parse_basketball(get("https://www.boydsbets.com/ncaa-basketball-injuries/"),teams,today)
    targets=kickoff_links(get("https://kickoffstatus.com/"),slates,teams)
    def one(target):
        url,g=target
        try:return parse_kickoff(get(url),g,teams,today,url),False
        except Exception:return [],True
    with ThreadPoolExecutor(max_workers=8) as pool:results=list(pool.map(one,targets[:24]))
    rows=[r for group,_ in results for r in group]
    reported=defaultdict(set)
    for r in rows:reported[r["game_id"]].add(r["team_id"])
    return rows,{"matched_games":len(targets),"errors":sum(e for _,e in results),
                 "reported_teams_by_game":{gid:sorted(ids) for gid,ids in reported.items()}}


def previous_game_reports(teams,slates,historical,today,current_rows,coverage,get=None):
    """Display-only latest completed-game reports, never current injury inputs."""
    if get is None:
        def get(url):
            r=requests.get(url,timeout=(4,8),headers={"User-Agent":"AlphaWagerz/1.0","Accept":"text/html"})
            r.raise_for_status()
            return r.text
    covered={r["team_id"] for r in current_rows}
    reported=coverage.get("sources",{}).get("public_availability",{}).get("reported_teams_by_game",{})
    covered.update(tid for ids in reported.values() for tid in ids)
    wanted=list(dict.fromkeys(g[side+"_team_id"] for slate in slates for g in slate
                              for side in ("away","home") if g[side+"_team_id"] in teams
                              and g[side+"_team_id"] not in covered))[:24]
    if not wanted:return [],{"requested_teams":0,"matched_teams":0,"errors":0}
    latest={}
    earliest=(today-timedelta(days=21)).isoformat()
    for g in historical.values():
        if not earliest<=g["date"]<today.isoformat():continue
        for tid in (g["away"],g["home"]):
            if tid in wanted and (tid not in latest or g["date"]>latest[tid]["date"]):
                latest[tid]=g
    # Discover team URLs from the public directory rather than guessing slugs.
    page=Page();page.feed(get("https://kickoffstatus.com/teams/"))
    index=index_teams(teams);urls=defaultdict(set)
    # Also discover the opponent's page: either team can link the exact
    # same completed fixture. This avoids losing a report due to one
    # provider team page missing its historical link.
    lookup_ids={tid for g in latest.values() for tid in (g["away"],g["home"])}
    for href in page.links:
        url=urljoin("https://kickoffstatus.com/",href);p=urlparse(url)
        m=re.fullmatch(r"/teams/([^/]+)/?",p.path)
        if p.scheme!="https" or p.netloc!="kickoffstatus.com" or not m:continue
        tid=team_id(index,m[1])
        if tid in lookup_ids:urls[tid].add("https://kickoffstatus.com"+p.path.rstrip("/")+"/")
    def one(tid):
        if tid not in latest:return [],False,"no_recent_completed_game"
        g=latest[tid]
        prior={"game_id":str(g["id"]),"game_date":g["date"],
               "away_team_id":g["away"],"home_team_id":g["home"]}
        if not all(x in teams for x in (g["away"],g["home"])):return [],False,"unknown_opponent"
        try:
            opponent=g["home"] if tid==g["away"] else g["away"]
            targets=[]
            for school in (tid,opponent):
                if len(urls[school])!=1:continue
                try:targets=kickoff_links(get(next(iter(urls[school]))),[[prior]],teams)
                except Exception:continue
                if len(targets)==1:break
            if len(targets)!=1:return [],False,"fixture_link_not_found"
            url,_=targets[0]
            # Anchor the report date to the completed game, not today's date.
            from datetime import date
            rows=parse_kickoff(get(url),prior,teams,date.fromisoformat(g["date"]),url)
            return [{**r,"previous_game_date":g["date"],
                     "previous_opponent_id":g["home"] if tid==g["away"] else g["away"]}
                    for r in rows if r["team_id"]==tid and r["status"]!="Available"],False,("reported" if any(r["team_id"]==tid for r in rows) else "no_verified_rows")
        except Exception:return [],True,"request_or_parse_error"
    with ThreadPoolExecutor(max_workers=8) as pool:results=list(pool.map(one,wanted))
    rows=[r for group,_,_ in results for r in group]
    return rows,{"requested_teams":len(wanted),"matched_teams":len({r["team_id"] for r in rows}),
                 "errors":sum(e for _,e,_ in results),
                 "team_results":{tid:{"status":result[2],"game_date":latest.get(tid,{}).get("date"),
                                      "rows":len(result[0])} for tid,result in zip(wanted,results)}}
