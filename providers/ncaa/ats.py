"""Season-specific reported men's college basketball and football ATS records.

Use the public all-games aggregate table rather than reconstructing spreads
from scores, or downloading a season of play-by-play. Never fuzzy-match schools.
"""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from html.parser import HTMLParser
import json
import re
import unicodedata

import requests

URL = "https://www.teamrankings.com/ncb/trends/ats_trends/"
FOOTBALL_URL = "https://www.teamrankings.com/ncf/trends/ats_trends/"
SOURCE = "TeamRankings (all games with reported spread)"
# Explicit provider spellings for schools whose short names are not the
# ESPN location. Do not use guessed partial string matches.
ALIASES = {
    "NC A&T": ("North Carolina A&T", "North Carolina A&T Aggies"),
    "UCSB": ("UC Santa Barbara", "UC Santa Barbara Gauchos"),
    "SF Austin": ("Stephen F. Austin", "Stephen F. Austin Lumberjacks"),
    "Mississippi": ("Ole Miss", "Ole Miss Rebels"),
    "Bethune": ("Bethune-Cookman", "Bethune-Cookman Wildcats"),
    "Texas So": ("Texas Southern", "Texas Southern Tigers"),
    "G Washington": ("George Washington", "George Washington Revolutionaries"),
    "AR-Pine Bluff": ("Arkansas-Pine Bluff", "Arkansas-Pine Bluff Golden Lions"),
    "SIU Edward": ("SIU Edwardsville", "SIU Edwardsville Cougars"),
    "Cal Baptist": ("California Baptist", "California Baptist Lancers"),
    "C Arkansas": ("Central Arkansas", "Central Arkansas Bears"),
    "Miami OH": ("Miami (OH)", "Miami (OH) RedHawks"),
    "Miami FL": ("Miami", "Miami Hurricanes"),
    "Loyola MD": ("Loyola Maryland", "Loyola Maryland Greyhounds"),
    "Loyola Chi": ("Loyola Chicago", "Loyola Chicago Ramblers"),
    "F Dickinson": ("Fairleigh Dickinson", "Fairleigh Dickinson Knights"),
    "Boston U": ("Boston University", "Boston University Terriers"),
    "Coastal Car": ("Coastal Carolina", "Coastal Carolina Chanticleers"),
    "UT Rio Grande": ("UT Rio Grande Valley", "UT Rio Grande Valley Vaqueros"),
    "NC State": ("NC State", "NC State Wolfpack"),
    "NC Greensboro": ("UNC Greensboro", "UNC Greensboro Spartans"),
    "CS Fullerton": ("Cal State Fullerton", "Cal State Fullerton Titans"),
    "CS Bakersfield": ("Cal State Bakersfield", "Cal State Bakersfield Roadrunners"),
    "Penn": ("Pennsylvania", "Pennsylvania Quakers"),
    "Georgia So": ("Georgia Southern", "Georgia Southern Eagles"),
    "J Madison": ("James Madison", "James Madison Dukes"),
    "Middle Tenn": ("Middle Tennessee", "Middle Tennessee Blue Raiders"),
    "Florida Intl": ("Florida International", "Florida International Panthers"),
    "Southern Miss": ("Southern Mississippi", "Southern Miss Golden Eagles"),
}

def norm(value):
    return "".join(c for c in unicodedata.normalize("NFKD", str(value)).casefold() if c.isalnum())

class ATSTable(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables=[]; self.table=None; self.row=None; self.cell=None
        self.in_heading=False; self.heading=[]

    def handle_starttag(self, tag, attrs):
        if tag=="h1": self.in_heading=True
        elif tag=="table": self.table=[]
        elif tag=="tr" and self.table is not None: self.row=[]
        elif tag in ("td","th") and self.row is not None: self.cell=[]

    def handle_data(self, data):
        if self.in_heading:self.heading.append(data)
        if self.cell is not None:self.cell.append(data)

    def handle_endtag(self, tag):
        if tag=="h1":self.in_heading=False
        elif tag in ("td","th") and self.cell is not None:
            self.row.append(" ".join("".join(self.cell).split()));self.cell=None
        elif tag=="tr" and self.row is not None:
            if self.table is not None:self.table.append(self.row)
            self.row=None
        elif tag=="table" and self.table is not None:
            self.tables.append(self.table);self.table=None

def parse_table(html, year, sport="basketball"):
    parser=ATSTable();parser.feed(html)
    heading=norm(" ".join(parser.heading))
    if sport=="football":
        # Football uses the starting calendar year, unlike basketball.
        expected=norm(f"College Football Team ATS Trends - All Games, {year}")
        valid=heading==expected
    elif sport=="basketball":
        valid=("basketball" in heading and norm(f"{year-1}-{year}") in heading
               and "allgames" in heading and "atstrends" in heading)
    else:
        raise ValueError("Unsupported ATS sport")
    if not valid:
        raise ValueError("Unexpected ATS sport, season or filter")
    candidates=[rows for rows in parser.tables if rows and
                {"team","atsrecord","cover"}.issubset({norm(x) for x in rows[0]})]
    if len(candidates)!=1:raise ValueError("ATS table missing or ambiguous")
    rows=candidates[0];headers=[norm(x) for x in rows[0]]
    name_idx,rec_idx,pct_idx=map(headers.index,("team","atsrecord","cover"))
    result={}
    for row in rows[1:]:
        if len(row)!=len(headers):continue
        name=row[name_idx];match=re.fullmatch(r"(\d+)\s*-\s*(\d+)\s*-\s*(\d+)",row[rec_idx])
        if not name or not match:continue
        wins,losses,pushes=map(int,match.groups());n=wins+losses+pushes
        if not n or n>(20 if sport=="football" else 50):continue
        pct=100*wins/(wins+losses) if wins+losses else None
        if pct is not None:
            shown=re.fullmatch(r"(\d+(?:\.\d+)?)%",row[pct_idx])
            if not shown or abs(float(shown[1])-pct)>.11:continue
        if name in result:raise ValueError("Duplicate ATS school")
        result[name]={"wins":wins,"losses":losses,"pushes":pushes,
                      "record":f"{wins}-{losses}-{pushes}","games_with_line":n,
                      "ats_pct":round(pct,2) if pct is not None else None}
    if len(result)<100:raise ValueError("Incomplete ATS table")
    return result

def names_for(name):
    # Expand only unambiguous conventional tokens, retaining the exact original.
    words=name.split()
    translations={"St":"State","N":"North","S":"South","E":"Eastern","W":"Western","C":"Central"}
    expanded=" ".join(translations.get(w,w) for w in words)
    return (name, expanded, *ALIASES.get(name,()))

def match_records(records, teams, eligible):
    index=defaultdict(set)
    for tid,t in teams.items():
        if tid not in eligible:continue
        for name in (t["name"], *t.get("aliases",[])):
            if name:index[norm(name)].add(tid)
    found=defaultdict(list);unmatched=[]
    for name,rec in records.items():
        ids=set()
        for alias in names_for(name):ids.update(index.get(norm(alias),set()))
        # A collision in either direction is not a valid identity join.
        if len(ids)==1:found[next(iter(ids))].append((name,rec))
        else:unmatched.append(name)
    mapped={}
    for tid,values in found.items():
        if len(values)==1:mapped[tid]=values[0][1]
        else:unmatched.extend(name for name,_ in values)
    return mapped,sorted(unmatched)

def load_ats(year, cache, teams, historical, sport="basketball"):
    cache.mkdir(parents=True,exist_ok=True)
    eligible=defaultdict(set)
    for game in historical.values():
        eligible[game["season"]].update((game["away"],game["home"]))
    def get(season):
        path=cache/(f"ats-teamrankings-football-{season}.json" if sport=="football" else f"ats-teamrankings-{season}.json")
        saved=None
        try:
            saved=json.loads(path.read_text(encoding="utf-8"))
            if saved.get("season")!=season or not isinstance(saved.get("records"),dict) or len(saved["records"])<100:saved=None
        except (OSError,ValueError,AttributeError):pass
        status="cached"
        if not saved or season==year:
            try:
                url=FOOTBALL_URL if sport=="football" else URL
                season_range=f"yearly_{season}" if sport=="football" else f"yearly_{season-1}_{season}"
                response=requests.get(url,params={"range":season_range},
                    headers={"User-Agent":"AlphaWagerz/1.0","Accept":"text/html"},timeout=(4,8))
                response.raise_for_status()
                records=parse_table(response.text,season,sport)
                saved={"season":season,"as_of":datetime.now(timezone.utc).isoformat(),"records":records}
                tmp=path.with_suffix(".tmp")
                tmp.write_text(json.dumps(saved,allow_nan=False),encoding="utf-8");tmp.replace(path)
                status="ok"
            except Exception as exc:
                status="stale" if saved else "unavailable"
                print("NCAA ATS source",season,status,type(exc).__name__,flush=True)
        mapped,unmatched=match_records(saved["records"],teams,eligible[season]) if saved else ({},[])
        out={tid:{**rec,"source":SOURCE,"as_of":saved["as_of"],"status":status} for tid,rec in mapped.items()}
        return season,out,{"status":status,"matched_teams":len(out),"source_teams":len(saved["records"]) if saved else 0,
            "as_of":saved["as_of"] if saved else None,"unmatched":unmatched}
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(get,(year-1,year)))
    return {season:rows for season,rows,_ in results},{str(season):diag for season,_,diag in results}
