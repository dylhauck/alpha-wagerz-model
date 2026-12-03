"""Historical football quarter scores from ESPN via SportsDataverse."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import pandas as pd
import requests

def attach_linescores(historical,frame,year):
    from providers.ncaa.update import uid,number,period_scores,CONFIG
    groups=defaultdict(dict);invalid=set()
    for row in frame.to_dict("records"):
        gid,tid=uid(row.get("game_id")),uid(row.get("team_id"))
        g=historical.get(gid)
        if not g or g["season"]!=year or number(row.get("season"))!=year or tid not in (g["away"],g["home"]):continue
        p,v=number(row.get("period")),number(row.get("value"))
        k=(gid,tid)
        if p is None or not p.is_integer() or p<1 or v is None or v<0 or not v.is_integer():
            invalid.add(k);continue
        p=int(p);v=int(v)
        if p in groups[k] and groups[k][p]!=v:invalid.add(k)
        groups[k][p]=v
    matched=0
    for gid,g in historical.items():
        if g["season"]!=year:continue
        sides=[]
        for tid in (g["away"],g["home"]):
            k=(gid,tid);values=groups.get(k,{})
            if k in invalid or not values or sorted(values)!=list(range(1,max(values)+1)):break
            sides.append([values[p] for p in sorted(values)])
        if len(sides)!=2:continue
        scores=period_scores(CONFIG["football"],*sides,*g["scores"]["Full Game"])
        if not scores:continue
        g["scores"]={**scores,**g["scores"]}
        matched+=1
    return matched

def enrich_football_history(historical,year,cache):
    from providers.ncaa.update import ARCHIVE,now
    columns=["game_id","team_id","period","value","season"]
    def load(season):
        path=cache/f"football-linescores-{season}.parquet"
        try:
            status="cached"
            if not path.exists() or (season==year and now().timestamp()-path.stat().st_mtime>18*3600):
                tmp=path.with_suffix(".tmp")
                try:
                    with requests.get(f"{ARCHIVE}espn_cfb_linescores/linescores_{season}.parquet",stream=True,timeout=(5,30)) as r:
                        r.raise_for_status()
                        with tmp.open("wb") as f:
                            for chunk in r.iter_content(65536):f.write(chunk)
                    frame=pd.read_parquet(tmp,columns=columns)
                    if frame.empty:raise ValueError("Empty linescores archive")
                    tmp.replace(path);status="ok"
                except Exception:
                    tmp.unlink(missing_ok=True)
                    if not path.exists():raise
                    status="stale"
            frame=pd.read_parquet(path,columns=columns)
            return season,frame,{"status":status,"rows":len(frame)}
        except Exception as e:return season,None,{"status":"unavailable","error":type(e).__name__}
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(load,(year-1,year)))
    coverage={}
    for season,frame,diag in results:
        coverage[str(season)]={**diag,"matched_games":attach_linescores(historical,frame,season) if frame is not None else 0}
    return coverage
