"""Public availability fallbacks. Team/date joins are exact; unofficial game notes are excluded."""
from collections import defaultdict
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
        for name in (t["name"],*t.get("aliases",[])):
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
    page=Page();page.feed(html);index=index_teams(teams);games=defaultdict(list)
    for slate in slates:
        for g in slate:games[(g["game_date"],frozenset((g["away_team_id"],g["home_team_id"])))].append(g)
    matched={}
    for href in page.links:
        url=urljoin("https://kickoffstatus.com/",href);p=urlparse(url)
        if p.scheme!="https" or p.netloc!="kickoffstatus.com":continue
        m=re.fullmatch(r"/games/(\d{4}-\d{2}-\d{2})-(.+)-at-(.+)/?",p.path)
        if not m:continue
        a,h=team_id(index,m[2]),team_id(index,m[3])
        if not a or not h or a==h:continue
        candidates=games[(m[1],frozenset((a,h)))]
        if len(candidates)==1:
            g=candidates[0];matched[str(g["game_id"])]=(url,g)
    return list(matched.values())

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
    return [r for rows,_ in results for r in rows],{"matched_games":len(targets),"errors":sum(e for _,e in results)}
