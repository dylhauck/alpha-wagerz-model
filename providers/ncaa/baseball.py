"""NCAA baseball archive bootstrap. No MLB player or team data is used."""
from __future__ import annotations
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import json
import math
import re
import statistics
import unicodedata
import requests
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
CACHE = ROOT / 'data/cache/ncaa/baseball'
ARCHIVE = 'https://github.com/sportsdataverse/sportsdataverse-data/releases/download'
ESPN = 'https://site.api.espn.com/apis/site/v2/sports/baseball/college-baseball'
from zoneinfo import ZoneInfo
CT = ZoneInfo('America/Chicago')


def key(x):
    return ''.join(c for c in unicodedata.normalize('NFKD', str(x or '')).casefold() if c.isalnum())


def text(x):
    return '' if x is None or pd.isna(x) else str(x).strip()


def number(x):
    try:
        n = float(x)
        return n if math.isfinite(n) else None
    except (TypeError, ValueError):
        return None


def outs(x):
    m = re.fullmatch(r'(\d+)(?:\.([012]))?', text(x))
    return 3 * int(m[1]) + int(m[2] or 0) if m else None


def day(x):
    s = text(x)
    for pattern, fmt in [(r'^\d{4}-\d\d-\d\d', '%Y-%m-%d'), (r'^\d{1,2}/\d{1,2}/\d{4}', '%m/%d/%Y')]:
        m = re.match(pattern, s)
        if m:
            try: return datetime.strptime(m[0], fmt).date().isoformat()
            except ValueError: return None
    return None


def archive(tag, stem, year, required):
    CACHE.mkdir(parents=True, exist_ok=True)
    path = CACHE / f'{stem}_{year}.csv.gz'
    if not path.exists() or datetime.now().timestamp() - path.stat().st_mtime > 7 * 86400:
        tmp = path.with_suffix('.tmp')
        try:
            with requests.get(f'{ARCHIVE}/{tag}/{path.name}', stream=True, timeout=(5, 60)) as r:
                r.raise_for_status()
                with tmp.open('wb') as f:
                    for chunk in r.iter_content(1024 * 1024): f.write(chunk)
            frame = pd.read_csv(tmp, compression='gzip', dtype=str, low_memory=False)
            if not required <= set(frame.columns) or frame.empty: raise ValueError('Archive schema or coverage')
            tmp.replace(path)
            return frame.fillna('').to_dict('records')
        finally:
            tmp.unlink(missing_ok=True)
    frame = pd.read_csv(path, compression='gzip', dtype=str, low_memory=False)
    if not required <= set(frame.columns) or frame.empty: raise ValueError('Archive schema or coverage')
    return frame.fillna('').to_dict('records')


def api(endpoint, params):
    r = requests.get(f'{ESPN}/{endpoint}', params=params, timeout=(5, 15))
    r.raise_for_status()
    return r.json()


def directory():
    payload = api('teams', {'limit': 1000})
    out = {}
    for sport in payload.get('sports', []):
        for league in sport.get('leagues', []):
            for row in league.get('teams', []):
                t = row.get('team', {})
                if not t.get('id') or not t.get('displayName'): continue
                tid = str(t['id'])
                out[tid] = dict(id=tid, name=t['displayName'], abbr=t.get('abbreviation', tid),
                                logo=next((x.get('href') for x in t.get('logos', []) if x.get('href')), None),
                                aliases=[t.get(k) for k in ('displayName','shortDisplayName','location') if t.get(k)])
    if len(out) < 100: raise ValueError('Incomplete ESPN baseball directory')
    return out


def unique_index(teams):
    index = defaultdict(set)
    for tid, t in teams.items():
        for n in [t['name'], *t.get('aliases', [])]:
            if key(n): index[key(n)].add(tid)
    return {n: next(iter(ids)) for n, ids in index.items() if len(ids) == 1}


def batting(rows):
    def total(k):
        a = [number(r.get(k)) for r in rows]
        return sum(a) if a and all(x is not None for x in a) else None
    totals = {k:total(k) for k in ('ab','h','r','2b','3b','hr','rbi','bb','hbp','sf','sb','tb')}
    ab,h,bb,hbp,sf,tb = (totals[k] for k in ('ab','h','bb','hbp','sf','tb'))
    def ratio(a,b): return a/b if a is not None and b is not None and b>0 else None
    obp = ratio(h+bb+hbp,ab+bb+hbp+sf) if None not in (ab,h,bb,hbp,sf) else None
    slg = ratio(tb,ab)
    return {'games':len(rows), **totals, 'avg':ratio(h,ab),'obp':obp,'slg':slg,
            'ops':obp+slg if obp is not None and slg is not None else None,
            'hr_g':ratio(totals['hr'],len(rows)),
            'hr_game_pct':100*sum(number(r['hr'])>0 for r in rows)/len(rows) if rows and all(number(r.get('hr')) is not None for r in rows) else None}


def pitching(rows):
    def total(k, parse=number):
        a=[parse(r.get(k)) for r in rows]
        return sum(a) if a and all(x is not None for x in a) else None
    o=total('ip',outs); er=total('er'); h=total('h'); bb=total('bb'); so=total('so'); hr=total('hr_a')
    def rate(n,d): return n/d if n is not None and d is not None and d>0 else None
    return {'games':len(rows),'outs':o,'ip':f'{o//3}.{o%3}' if o is not None else None,'h':h,'bb':bb,'so':so,'hr':hr,'er':er,
            'era':rate(27*er if er is not None else None,o),
            'whip':rate(3*(h+bb) if h is not None and bb is not None else None,o),
            'k9':rate(27*so if so is not None else None,o),'hr9':rate(27*hr if hr is not None else None,o), 'so_g':rate(so,len(rows))}


def team_block(rows, tid):
    scores=[(g['away_runs'],g['home_runs']) if g['away_id']==tid else (g['home_runs'],g['away_runs']) for g in rows if tid in (g['away_id'],g['home_id'])]
    n=len(scores); w=sum(a>b for a,b in scores); l=sum(a<b for a,b in scores)
    rs=sum(a for a,b in scores); ra=sum(b for a,b in scores)
    return dict(games=n,wins=w,losses=l,ties=n-w-l,win_pct=(w+.5*(n-w-l))/n if n else None,runs=rs if n else None,allowed=ra if n else None,rs_g=rs/n if n else None,ra_g=ra/n if n else None,diff_g=(rs-ra)/n if n else None)


def load_year(year, teams, as_of):
    ids=unique_index(teams)
    games=archive('ncaa_baseball_games','ncaa_baseball_games',year,{'game_key','away_team','home_team','away_final','home_final'})
    boxes=archive('ncaa_baseball_player_stats','ncaa_baseball_player_stats',year,{'game_key','game_date','team_id','name','category','number','ab','hr','ip','er','so'})
    rosters=archive('ncaa_baseball_rosters','ncaa_baseball_rosters',year,{'team_id','team_name','player_id','player_name','jersey'})
    # Archive names/IDs must resolve uniquely; never infer an identity by fuzzy name.
    roster_index=defaultdict(set); roster_meta={}; roster_teams=defaultdict(set)
    for r in rosters:
        tid=ids.get(key(r['team_name'])); pid=text(r['player_id']); n=key(r['player_name'])
        if not tid or not pid or not n: continue
        roster_meta[(tid,pid)]=r
        roster_index[(tid,n)].add(pid)
        if text(r['team_id']):roster_teams[text(r['team_id'])].add(tid)
    dates=defaultdict(set)
    for b in boxes:
        d=day(b['game_date'])
        if d: dates[text(b['game_key'])].add(d)
    finals={}
    for g in games:
        gid=text(g['game_key']); a=ids.get(key(g['away_team'])); h=ids.get(key(g['home_team']))
        ar,hr=number(g['away_final']),number(g['home_final']); ds=dates[gid]
        if not gid or not a or not h or a==h or None in (ar,hr) or min(ar,hr)<0 or len(ds)!=1:continue
        d=next(iter(ds))
        if d>=as_of or not d.startswith(str(year)):continue
        finals[gid]=dict(game_id=gid,date=d,away_id=a,home_id=h,away_runs=ar,home_runs=hr)
    if len(finals)<100:raise ValueError('Insufficient matched NCAA finals')
    logs=defaultdict(dict); ambiguous=0; conflicts=set()
    for r in boxes:
        gid=text(r['game_key']); game=finals.get(gid); cat=text(r['category']).lower(); name=key(r['name'])
        if not game or cat not in ('batting','pitching') or not name:continue
        sides={game['away_id'],game['home_id']}; source_teams=roster_teams.get(text(r['team_id']),set())
        eligible=sides & source_teams if source_teams else sides
        candidates=[]
        for t in eligible:
            for pid in roster_index.get((t,name),set()):
                jersey=text(r['number']); actual=text(roster_meta[(t,pid)].get('jersey'))
                if jersey and actual and jersey.lstrip('0')!=actual.lstrip('0'):continue
                candidates.append((t,pid))
        if len(candidates)!=1:ambiguous+=1;continue
        t,pid=candidates[0]; k=(t,pid,cat); old=logs[k].get(gid)
        if old is not None and old!=r:conflicts.add((k,gid))
        else:logs[k][gid]=r
    for k,gid in conflicts:logs[k].pop(gid,None)
    out={'hitters':[],'pitchers':[]}
    for (tid,pid,cat), appearances in logs.items():
        if not appearances:continue
        stats=(batting if cat=='batting' else pitching)(list(appearances.values()))
        if cat=='batting' and not stats['ab']:continue
        if cat=='pitching' and stats['outs'] is None:continue
        r=roster_meta[(tid,pid)]
        out['hitters' if cat=='batting' else 'pitchers'].append({'player_id':pid,'player_name':r['player_name'],'team_id':tid,'team':teams[tid]['abbr'],'team_name':teams[tid]['name'],'position':r.get('position'),'season':year,**stats})
    if not out['hitters'] or not out['pitchers']: raise ValueError('No verified player box-score matches')
    return list(finals.values()),out,{'finals':len(finals),'unmatched_box_rows':ambiguous,'conflicting_rows':len(conflicts),'hitters':len(out['hitters']),'pitchers':len(out['pitchers'])}


def schedule(teams, now):
    from concurrent.futures import ThreadPoolExecutor
    today=now.date()
    def fetch(d):
        data=api('scoreboard',{'dates':d.strftime('%Y%m%d'),'limit':1000})
        rows=data.get('events')
        if not isinstance(rows,list) or len(rows)>=1000:raise ValueError('Unverified NCAA scoreboard')
        return rows
    days=[today+timedelta(days=i) for i in range(15)]
    with ThreadPoolExecutor(max_workers=5) as pool: responses=list(pool.map(fetch,days))
    games={}
    for rows in responses:
        for e in rows:
            comps=e.get('competitions',[])
            if len(comps)!=1:continue
            c=comps[0]; status=c.get('status',{}).get('type',{})
            if status.get('state')!='pre' or any(k in str(status.get('name','')).lower() for k in ('cancel','postpon','suspend')):continue
            try: dt=datetime.fromisoformat(c.get('date',e.get('date')).replace('Z','+00:00')).astimezone(CT)
            except (AttributeError,ValueError,TypeError):continue
            if dt<now:continue
            by={x.get('homeAway'):x for x in c.get('competitors',[])}
            if set(by)!={'away','home'}:continue
            a,h=(str(by[s].get('team',{}).get('id','')) for s in ('away','home'))
            if a not in teams or h not in teams or a==h or not e.get('id'):continue
            game={'game_id':str(e['id']),'game_date':dt.date().isoformat(),'game_datetime_utc':dt.astimezone(timezone.utc).isoformat(),'time_tbd':c.get('timeValid') is False or e.get('timeValid') is False,'season':str(dt.year),'status':'scheduled','is_neutral':c.get('neutralSite') is True,'venue':(c.get('venue') or {}).get('fullName')}
            for s,t in [('away',a),('home',h)]:game.update({s+'_team_id':t,s+'_team':teams[t]['abbr'],s+'_name':teams[t]['name'],s+'_logo':teams[t]['logo']})
            games[game['game_id']]=game
    ordered=sorted(games.values(),key=lambda g:g['game_datetime_utc'])
    following=next((g['game_date'] for g in ordered if g['game_date']>today.isoformat()),None)
    return [[g for g in ordered if g['game_date']==today.isoformat()],[g for g in ordered if g['game_date']==following]],days[-1].isoformat()


def run():
    from providers.ncaa import update as shared
    now=datetime.now(CT); year=now.year; teams=directory()
    # Keep aliases distinct even where school abbreviations collide.
    counts=Counter(t['abbr'] for t in teams.values())
    for tid,t in teams.items():
        if counts[t['abbr']]>1:t['abbr']+=f'-{tid}'
    histories={}; tables={}; coverage={}
    for y in (year-1,year):
        try: histories[y],tables[y],coverage[y]=load_year(y,teams,now.date().isoformat())
        except Exception as e:coverage[y]={'error':type(e).__name__,'detail':str(e)}
    if not histories:raise RuntimeError('No verified NCAA baseball history; existing feeds preserved')
    slates,through=schedule(teams,now)
    all_history=[g for games in histories.values() for g in games]
    # Reuse the chronological, residual-tested college scoring baseline; no MLB constants.
    shared.CONFIG['baseball']={'window':25,'periods':{},'odds_sport':'baseball','league_tokens':('ncaabaseball','collegebaseball')}
    forecast,validation=shared.train('baseball',[{'date':g['date'],'away':g['away_id'],'home':g['home_id'],'neutral':True,'scores':{'Full Game':[g['away_runs'],g['home_runs']]}} for g in all_history])
    # Doubleheaders cannot be matched by school/date alone; exclude them from sportsbook joins.
    pending=[g for s in slates for g in s]; counts=Counter((g['away_team_id'],g['home_team_id'],g['game_date']) for g in pending)
    markets,market_status=shared.market_rows('baseball',[g for g in pending if counts[(g['away_team_id'],g['home_team_id'],g['game_date'])]==1],teams)
    meta={'league':'NCAA Baseball','generated_at':now.astimezone(timezone.utc).isoformat(),'current_season':str(year),'last_season':str(year-1),'available_seasons':sorted(histories),'calibrated':False,'source':'SportsDataverse NCAA game and roster archives; ESPN schedule'}
    feeds={'teams.json':[{k:v for k,v in t.items() if k!='aliases'} for t in teams.values()],
           'model_status.json':{**meta,'history_games':len(all_history),'coverage':coverage,'validation':validation,'market_coverage':market_status},
           'team_stats.json':{**meta,'teams':[{'team_id':tid,'team_name':t['name'],'team':t['abbr'],'logo':t['logo'],'seasons':{str(y):team_block(rows,tid) for y,rows in histories.items() if any(tid in (g['away_id'],g['home_id']) for g in rows)}} for tid,t in teams.items()]}}
    for k in ('hitters','pitchers'): feeds[k+'.json']={**meta,'players':[p for v in tables.values() for p in v[k]]}
    for i,slate in enumerate(slates):
        prefix='next/' if i else ''; ids={g['game_id'] for g in slate}; sm={**meta,'slate_date':slate[0]['game_date'] if slate else None,'checked_through':through}
        projections=[]
        for g in slate:
            m=forecast(g['away_team_id'],g['home_team_id'],'Full Game',True)
            projections.append({**g,'model':m or {},'periods':{}})
        for name,payload in {'slate.json':{'games':slate},'betting_projections.json':{'games':projections},'live_team_markets.json':{'games':[m for m in markets if m['game_id'] in ids]},'injuries.json':{'status':'unavailable','injuries':[]},'weather.json':{'status':'unavailable','games':[]}}.items():feeds[prefix+name]={**sm,**payload}
    for p in feeds.values():json.dumps(p,allow_nan=False)
    for dest in (ROOT/'data/processed/ncaa/baseball',ROOT.parent/'alpha-wagerz-web/public/data/ncaa/baseball'):
        for filename,payload in feeds.items():
            path=dest/filename;path.parent.mkdir(parents=True,exist_ok=True);tmp=path.with_suffix('.tmp');tmp.write_text(json.dumps(payload,ensure_ascii=False,allow_nan=False),encoding='utf-8');tmp.replace(path)
    print(json.dumps(feeds['model_status.json'],indent=2),flush=True)

if __name__=='__main__':run()
