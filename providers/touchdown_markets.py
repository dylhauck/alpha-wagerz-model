"""Extract full-game anytime touchdown YES quotes from Odds-API.io.

The provider documents Player Props labels as Player (Stat), with Anytime
TD priced in the over column. Never accept first/last/period or passing TDs.
"""
import math
import re
import unicodedata

def name_key(value):
    return "".join(c for c in unicodedata.normalize("NFKD",str(value or "")).casefold() if c.isalnum())

ANYTIME={"anytimetd","anytimetouchdown","anytimetouchdownscorer","anytimetdscorer",
         "playeranytimetd","playeranytimetouchdownscorer"}

def parse_anytime(book,markets):
    from providers.nba.nba_live_markets import market_name, rows
    result=[]
    for market in markets:
        kind=name_key(market_name(market))
        if kind not in ANYTIME and kind!="playerprops":continue
        for row in rows(market):
            label=str(row.get("label") or row.get("player_name") or row.get("playerName") or row.get("name") or "").strip()
            match=re.fullmatch(r"(.+?)\s*\(([^()]+)\)",label)
            if match:
                if name_key(match[2]) not in ANYTIME:continue
                player=match[1].strip()
            elif kind in ANYTIME:
                player=label
            else:continue
            if len(player.split())<2 or name_key(player) in ("noteamscore","notouchdown","anyplayer","noone"):continue
            line=row.get("hdp",row.get("line",row.get("point")))
            try:
                if line not in (None,"") and float(line)!=.5:continue
                values=[float(row[k]) for k in ("yes","yesOdds","yes_odds","over","overOdds","over_odds","odds","price","value") if row.get(k) not in (None,"")]
            except (ValueError,TypeError):continue
            if not values or any(not math.isfinite(v) or not 1<v<=1001 for v in values) or max(values)-min(values)>1e-8:continue
            d=values[0];price=round((d-1)*100 if d>=2 else -100/(d-1))
            if not 100<=abs(price)<=100000:continue
            result.append({"player_name":player,"prop_type":"anytime_touchdown","market_name":"Anytime TD",
                           "line":.5,"yes_odds":price,"sportsbook":book,"source":"odds_api_io"})
    return result

def college_td_baseline(rows,year,team_id):
    # Use actual game-level rushing/receiving scores, not passing TDs or
    # averages conditional on a player having scored. Explicitly observed
    # offensive appearances only. Beta(1,1) smoothing; uncalibrated.
    games=[r for r in rows if r["season"]==year and r.get("team_id")==team_id
           and any(k in r["stats"] for k in ("rush_tds","receiving_tds"))]
    scored=sum(any(r["stats"].get(k,0)>0 for k in ("rush_tds","receiving_tds")) for r in games)
    if len(games)<5 or not scored:return None
    rush=sum(r["stats"].get("rush_tds",0)>0 for r in games)
    rec=sum(r["stats"].get("receiving_tds",0)>0 for r in games)
    return {"sample_games":len(games),"games_with_td":scored,
            "observed_rush_td_pct":round(100*rush/len(games),6),
            "observed_rec_td_pct":round(100*rec/len(games),6),
            "touchdown_probability":round(100*(scored+1)/(len(games)+2),6),
            "model_status":"smoothed observed offensive scoring frequency (uncalibrated)"}

def college_rosters(cfg,slates,fetch):
    """Fetch each scheduled school once. Position comes from the current roster."""
    from concurrent.futures import ThreadPoolExecutor
    tids={g[s+"_team_id"] for slate in slates for g in slate for s in ("away","home")}
    def roster(tid):
        try:
            data=fetch(cfg,f"teams/{tid}/roster",{"limit":1000})
            team=data.get("team") or {}
            if team.get("id") is not None and str(team["id"])!=tid:return tid,{}
            ids={}
            def visit(value):
                if isinstance(value,list):
                    for x in value:visit(x)
                elif isinstance(value,dict):
                    name=value.get("displayName") or value.get("fullName")
                    if value.get("id") and name:
                        pos=value.get("position") or {}
                        pos=pos.get("abbreviation") if isinstance(pos,dict) else pos
                        pos=str(pos or "").upper()
                        pos={"FB":"RB","HB":"RB"}.get(pos,pos)
                        ids[str(value["id"])]={"name":name,"position":pos}
                    for k in ("items","athletes"):visit(value.get(k))
            visit(data.get("athletes"))
            return tid,ids
        except Exception:return tid,{}
    with ThreadPoolExecutor(max_workers=8) as pool:return dict(pool.map(roster,sorted(tids)))

def college_td_quotes(cfg,slates,market_rows,players,teams,injuries,fetch,rosters=None):
    from collections import defaultdict
    games={str(g["game_id"]):g for slate in slates for g in slate}
    priced=[(games[str(m["game_id"])],q) for m in market_rows if str(m["game_id"]) in games for q in m.get("anytime_td_quotes",[])]
    if rosters is None:rosters=college_rosters(cfg,slates,fetch)
    # Require unambiguous current roster membership, not just a past box score.
    owners=defaultdict(set)
    for tid,roster in rosters.items():
        for pid in roster:owners[pid].add(tid)
    blocked={(str(r.get("team_id")),name_key(r.get("player_name"))) for r in injuries
             if name_key(r.get("status")) not in ("available","healthy","active","probable")}
    by_team=defaultdict(list)
    for p in players:by_team[p.get("team_id")].append(p)
    models={};by_game_name=defaultdict(list);quotes=[]
    for gid,g in games.items():
        for side,other in (("away","home"),("home","away")):
            tid=g[side+"_team_id"]
            for p in by_team[tid]:
                pid=str(p["player_id"]);r=rosters.get(tid,{}).get(pid)
                if not r or owners[pid]!={tid} or not p.get("td_baseline"):continue
                name=r["name"]
                if (tid,name_key(name)) in blocked or (tid,name_key(p["player_name"])) in blocked:continue
                if r["position"] not in ("QB","RB","WR","TE"):continue
                row={"game_id":gid,"game_date":g["game_date"],"player_id":pid,
                     "player_name":name,"player":name,"team":teams[tid]["abbr"],"team_id":tid,
                     "opponent":g[other+"_team"],"position":r["position"],"roster_verified":True,**p["td_baseline"]}
                models[(gid,pid)]=row
                for alias in {name_key(name),name_key(p["player_name"])}:by_game_name[(gid,alias)].append(row)
    for g,q in priced:
        gid=str(g["game_id"]);matches=by_game_name[(gid,name_key(q["player_name"]))]
        if len(matches)!=1:continue
        p=matches[0]
        quotes.append({**q,"game_id":gid,"game_date":g["game_date"],"team":p["team"],
                       "player_id":p["player_id"],"player_name":p["player_name"]})
    return list(models.values()),quotes,{"raw_quotes":len(priced),"rosters_requested":len(rosters),
        "rosters_loaded":sum(bool(v) for v in rosters.values()),"matched_quotes":len(quotes),"modeled_players":len(models)}
