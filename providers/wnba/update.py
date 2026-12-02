"""WNBA-only data and models, compatible with the NBA presentation contract.

ESPN supplies schedule, team/roster identities and injuries; archived ESPN
box scores and PBP from SportsDataverse supply observed history. No NBA
scores, player IDs, priors, or sportsbook quotes enter the WNBA model.
"""
from __future__ import annotations
from collections import Counter, defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import json
import math
import os
import re
import unicodedata
import pandas as pd
import numpy as np
import requests
from dotenv import load_dotenv

ROOT=Path(__file__).resolve().parents[2]
CACHE=ROOT/'data/cache/wnba'
DATA=ROOT/'data/processed/wnba'
WEB=ROOT.parent/'alpha-wagerz-web/public/data/wnba'
BASE='https://site.api.espn.com/apis/site/v2/sports/basketball/wnba'
ARCHIVE='https://github.com/sportsdataverse/sportsdataverse-data/releases/download/'
CENTRAL=ZoneInfo('America/Chicago')
FIELDS={'min':'minutes','pts':'points','reb':'rebounds','ast':'assists','stl':'steals','blk':'blocks','tov':'turnovers','fgm':'field_goals_made','fga':'field_goals_attempted','fg3m':'three_point_field_goals_made','fg3a':'three_point_field_goals_attempted','ftm':'free_throws_made','fta':'free_throws_attempted'}
PG=('min','pts','reb','ast','stl','blk','tov','fg3m')
PERIODS={'Q1':(1,), 'Q2':(2,), 'Q3':(3,), 'Q4':(4,), '1H':(1,2), '2H':(3,4)}
BLOCKED={'OUT','DOUBTFUL','QUESTIONABLE','GAMETIMEDECISION','GTD','DAYTODAY','SUSPENDED','IR','INJUREDRESERVE'}


def norm(value):
    return ''.join(c for c in unicodedata.normalize('NFKD',str(value or '').casefold()) if c.isalnum())


def text(value):
    if isinstance(value,dict):return str(value.get('displayName') or value.get('name') or value.get('description') or value.get('abbreviation') or '')
    return str(value or '')


def uid(value):
    try:
        n=float(value)
        return str(int(n)) if math.isfinite(n) and n.is_integer() and n>0 else ''
    except (ValueError,TypeError):return ''


def now_iso():return datetime.now(timezone.utc).isoformat()


def fetch(endpoint,params=None):
    r=requests.get(BASE+'/'+endpoint,params=params,timeout=(4,12),headers={'Accept':'application/json','User-Agent':'AlphaWagerz/1.0'})
    r.raise_for_status();return r.json()


def read(path, default=None):
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else default


def save(path,payload):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix('.tmp');tmp.write_text(json.dumps(payload,ensure_ascii=False,indent=2,allow_nan=False)+'\n',encoding='utf-8');tmp.replace(path)


def archive(kind,year,refresh):
    tag,stem={'player':('espn_wnba_player_boxscores','player_box'),'team':('espn_wnba_team_boxscores','team_box'),'pbp':('espn_wnba_pbp','play_by_play')}[kind]
    filename=f'{stem}_{year}.parquet';path=CACHE/filename
    path.parent.mkdir(parents=True,exist_ok=True)
    if not path.exists() or (refresh and datetime.now(timezone.utc).timestamp()-path.stat().st_mtime>3600*18):
        try:
            r=requests.get(f'{ARCHIVE}{tag}/{filename}',timeout=(5,30));r.raise_for_status()
            tmp=path.with_suffix('.tmp');tmp.write_bytes(r.content)
            frame=pd.read_parquet(tmp)
            if not {'game_id','season_type'}<=set(frame.columns) or frame.empty:raise ValueError('Invalid WNBA archive')
            tmp.replace(path)
        except (requests.RequestException,ValueError,OSError) as exc:
            if not path.exists():raise RuntimeError(f'WNBA {kind} {year} unavailable: {type(exc).__name__}') from exc
            print(f'WNBA archive {kind} {year}: using previous validated historical snapshot',flush=True)
    frame=pd.read_parquet(path)
    frame=frame[pd.to_numeric(frame['season_type'],errors='coerce').eq(2)].copy()
    frame['game_id']=frame['game_id'].map(uid);frame['season']=year
    if 'game_date' in frame:
        frame['game_date']=pd.to_datetime(frame['game_date'],errors='coerce').dt.date
        frame=frame[frame.game_date.notna() & (frame.game_date<=datetime.now(CENTRAL).date())]
    return frame


def load_history(year, kinds=('player','team','pbp')):
    # 2002 is the earliest published ESPN player-box archive. All recent
    # active WNBA players can be aggregated over the available career span.
    # A missing completed season must not silently turn into career zeros.
    def get(task):
        kind,y=task
        try:return kind,y,archive(kind,y,y>=year-1)
        except RuntimeError:
            if y==year:return kind,y,pd.DataFrame()
            raise
    tasks=[(k,y) for k in kinds for y in range(2002 if k=='player' else year-3,year+1)]
    out=defaultdict(list)
    with ThreadPoolExecutor(max_workers=6) as pool:
        for kind,y,df in pool.map(get,tasks):
            if not df.empty:out[kind].append(df)
    if any(not out[k] for k in kinds):raise RuntimeError('Insufficient WNBA archive data')
    return {k:pd.concat(v,ignore_index=True) for k,v in out.items()}


def teams_and_rosters():
    raw=fetch('teams',{'limit':100})
    items=[entry['team'] for sport in raw.get('sports',[]) for league in sport.get('leagues',[]) for entry in league.get('teams',[]) if isinstance(entry.get('team'),dict)]
    teams={uid(t.get('id')):{'id':uid(t.get('id')),'abbr':str(t.get('abbreviation') or '').upper(),'name':t.get('displayName') or t.get('name'),'logo':next((l['href'] for l in t.get('logos',[]) if l.get('href')),None)} for t in items if uid(t.get('id')) and t.get('abbreviation') and t.get('displayName')}
    if len(teams)<10 or len({t['abbr'] for t in teams.values()})!=len(teams):raise ValueError('Incomplete WNBA team directory')
    # Conference membership is from the WNBA standings, never NBA divisions.
    try:
        r=requests.get('https://site.api.espn.com/apis/v2/sports/basketball/wnba/standings',timeout=(4,10));r.raise_for_status()
        for group in r.json().get('children',[]):
            label=text(group.get('name'))
            conf='East' if 'east' in label.lower() else 'West' if 'west' in label.lower() else None
            if conf:
                for e in group.get('standings',{}).get('entries',[]):
                    tid=uid(e.get('team',{}).get('id'))
                    if tid in teams:teams[tid]['conference']=conf
    except (requests.RequestException,ValueError,TypeError):pass
    def roster(tid):
        try:
            data=fetch(f'teams/{tid}/roster');entries=[]
            for g in data.get('athletes',[]):entries.extend(g.get('items',[]) if isinstance(g,dict) and 'items' in g else [g])
            result=[]
            for a in entries:
                if not isinstance(a,dict):continue
                pid=uid(a.get('id'));name=a.get('displayName') or a.get('fullName')
                if not pid or not name:continue
                pos=a.get('position') or {};pos=pos.get('abbreviation') if isinstance(pos,dict) else pos
                result.append({'player_id':int(pid),'player_name':name,'team_id':tid,'team':teams[tid]['abbr'],'team_name':teams[tid]['name'],'position':pos or 'N/A','position_group':pos or 'N/A','number':str(a.get('jersey') or '')})
            return tid,result if result else None
        except (requests.RequestException,ValueError,TypeError):return tid,None
    with ThreadPoolExecutor(max_workers=6) as pool:out=dict(pool.map(roster,teams))
    players=[p for rows in out.values() if rows for p in rows]
    duplicates=Counter(p['player_id'] for p in players)
    players=[p for p in players if duplicates[p['player_id']]==1]
    return teams,players,{tid for tid,rows in out.items() if rows}


def slates(teams):
    today=datetime.now(CENTRAL).date();games={}
    # ESPN rejects date ranges (HTTP 400). Query individual days in bounded
    # batches. Do not scan hundreds of offseason dates or project months ahead.
    days=[]; failed=[]
    def daily(day):
        try:
            raw=fetch('scoreboard',{'dates':day.strftime('%Y%m%d'),'limit':100})
            if not isinstance(raw.get('events'),list):raise ValueError('Invalid WNBA schedule response')
            return day,raw['events']
        except (requests.RequestException,ValueError,TypeError):return day,None
    for offset in (0,7):
        with ThreadPoolExecutor(max_workers=7) as pool: batches=list(pool.map(daily,[today+timedelta(days=i) for i in range(offset,offset+7)]))
        for day,events in batches:
            if events is None:failed.append(day.isoformat());continue
            for e in events:
                season=e.get('season',{});season_type=season.get('type')
                if str(season_type) not in ('2','3'):continue
                season_type=int(season_type)
                comps=e.get('competitions',[])
                if len(comps)!=1:continue
                c=comps[0];st=c.get('status',{}).get('type',{})
                if st.get('state')!='pre' or any(w in str(st.get('name','')).lower() for w in ('cancel','postpon','suspend')):continue
                try:dt=datetime.fromisoformat(c.get('date',e.get('date')).replace('Z','+00:00'))
                except (ValueError,AttributeError,TypeError):continue
                if not dt.tzinfo or dt<datetime.now(timezone.utc) or dt.astimezone(CENTRAL).date()!=day:continue
                by_side={x.get('homeAway'):x for x in c.get('competitors',[])}
                if set(by_side)!={'away','home'}:continue
                ids={side:uid(x.get('team',{}).get('id')) for side,x in by_side.items()}
                if any(t not in teams for t in ids.values()):continue
                gid=uid(e.get('id'));game_day=dt.astimezone(CENTRAL).date().isoformat();venue=c.get('venue') or {}
                if not gid:continue
                row={'game_id':gid,'season':str(season.get('year') or dt.year),'game_type':'REG' if season_type==2 else 'POST','game_date':game_day,'game_datetime_utc':dt.isoformat(),'status':'scheduled','status_code':1,'venue':venue.get('fullName'),'arena':venue.get('fullName'),'is_neutral':bool(c.get('neutralSite'))}
                for side,x in by_side.items():
                    row[side+'_team']=row[side+'_abbr']=teams[ids[side]]['abbr'];row[side+'_team_id']=ids[side]
                    row[side+'_record']=next((r.get('summary') for r in x.get('records',[]) if r.get('type')=='total' or r.get('name')=='overall'),None)
                games[gid]=row
        days=sorted({g['game_date'] for g in games.values()})
        if len(days)>=2:break
    if failed:raise RuntimeError('WNBA schedule verification failed for '+','.join(failed))
    return [[g for g in sorted(games.values(),key=lambda x:x['game_datetime_utc']) if g['game_date']==d] for d in (days+[None,None])[:2]]


def injuries(teams):
    try:
        data=fetch('injuries',{'limit':1000});groups=data['injuries']
        if not isinstance(groups,list):raise ValueError('invalid injuries list')
        rows=[]
        for g in groups:
            tid=uid((g.get('team') or {}).get('id') or g.get('id'))
            if tid not in teams:
                if g.get('injuries'):raise ValueError('Unresolved WNBA injury team')
                continue
            for entry in g.get('injuries',[]):
                a=entry.get('athlete') or {};name=a.get('displayName') or a.get('fullName');status=text(entry.get('status'));detail=entry.get('details') or {}
                if not name or not status:continue
                pos=a.get('position') or {};typ=detail.get('type') if isinstance(detail,dict) else None
                rows.append({'player_id':uid(a.get('id')),'player_name':name,'team':teams[tid]['abbr'],'position':text(pos),'status':status,'injury':text(typ),'detail':entry.get('longComment') or entry.get('shortComment'),'estimated_return_date':detail.get('returnDate') if isinstance(detail,dict) else None,'reported_date':entry.get('date'),'source':'ESPN WNBA injuries'})
        return rows,True
    except (requests.RequestException,ValueError,KeyError,TypeError):return [],False


def prepare_players(df):
    df=df.copy();required={'athlete_id','team_id','opponent_team_id','did_not_play','minutes','game_id','season',*FIELDS.values()}
    if not required<=set(df.columns):raise ValueError('WNBA player archive missing '+str(required-set(df.columns)))
    df=df[df.did_not_play.eq(False)].copy()
    df['athlete_id']=df.athlete_id.map(uid);df['team_id']=df.team_id.map(uid);df['opponent_team_id']=df.opponent_team_id.map(uid)
    for k,v in FIELDS.items():df[k]=pd.to_numeric(df[v],errors='coerce')
    return df[df.athlete_id.ne('')&df.game_id.ne('')&df['min'].gt(0)].drop_duplicates(['game_id','athlete_id'],keep='last')


def stats_block(frame,season=None):
    n=len(frame)
    totals={k:round(float(frame[k].sum()),2) for k in FIELDS if k in frame and n and frame[k].notna().all()}
    pg={k:round(totals[k]/n,2) for k in PG if k in totals}
    percentages={key:round(totals[made]/totals[attempted],4) for key,made,attempted in [('fg_pct','fgm','fga'),('fg3_pct','fg3m','fg3a'),('ft_pct','ftm','fta')] if totals.get(attempted,0)>0 and made in totals}
    return {'season':str(season) if season is not None else None,'games':n,'totals':totals,'per_game':pg,'percentages':percentages}


def player_directory(roster,history,year):
    grouped={pid:g for pid,g in history.groupby('athlete_id')};out=[]
    for p in roster:
        f=grouped.get(str(p['player_id']),history.iloc[0:0])
        out.append({**p,'current_season':stats_block(f[f.season.eq(year)],year),'last_season':stats_block(f[f.season.eq(year-1)],year-1),'career':stats_block(f)})
    return out,grouped


def matchup_split(f):
    block=stats_block(f)
    return {'games':block['games'],**{k+'_per_game':v for k,v in block['per_game'].items()},**block['percentages']}


def team_stats(teams,frame,year,players=None):
    frame=frame.copy();frame['team_id']=frame.team_id.map(uid);frame['opponent_team_id']=frame.opponent_team_id.map(uid)
    frame=frame.drop_duplicates(['game_id','team_id'],keep='last')
    for k,v in {**FIELDS,'pts':'team_score','reb':'total_rebounds','tov':'total_turnovers','pts_allowed':'opponent_team_score'}.items():
        frame[k]=pd.to_numeric(frame[v],errors='coerce') if v in frame else np.nan
    # Team minutes are the sum of measured player minutes. Require a
    # plausible complete game (200 regulation, +25 per overtime).
    if players is not None:
        measured=players.groupby(['game_id','team_id'])['min'].sum()
        def minutes(row):
            v=measured.get((row.game_id,row.team_id),np.nan)
            if not math.isfinite(v) or v<197:return np.nan
            nearest=200+25*max(0,round((v-200)/25))
            return float(v) if abs(v-nearest)<=3 else np.nan
        frame['min']=frame.apply(minutes,axis=1)
    frame['point_diff']=frame.pts-frame.pts_allowed
    frame=frame[frame.pts.notna()&frame.pts_allowed.notna()&frame.pts.ne(frame.pts_allowed)]
    rows=[]
    for tid,t in teams.items():
        blocks={}
        for key,y in [('current_season',year),('last_season',year-1)]:
            f=frame[frame.team_id.eq(tid)&frame.season.eq(y)];b=stats_block(f,y);n=len(f)
            for k in ('pts_allowed','point_diff'):
                if n and f[k].notna().all():b['totals'][k]=round(float(f[k].sum()),2);b['per_game'][k]=round(float(f[k].mean()),2)
            w=int(f.pts.gt(f.pts_allowed).sum());b['record']={'wins':w,'losses':n-w,'win_pct':w/n if n else None};b.update(ats=None,over_under=None)
            blocks[key]=b
        rows.append({'team':t['abbr'],'team_name':t['name'],'conference':t.get('conference'),**blocks})
    return rows,frame


def period_games(pbp,team_frame):
    """Derive quarters only from complete score-reconciled play-by-play."""
    required={'game_id','team_id','period_number','scoring_play','score_value','home_team_id','away_team_id'}
    if not required<=set(pbp):return {}
    p=pbp[pbp.scoring_play.eq(True)].copy();p['team_id']=p.team_id.map(uid);p['score_value']=pd.to_numeric(p.score_value,errors='coerce')
    p['period_number']=pd.to_numeric(p.period_number,errors='coerce');p=p.dropna(subset=['score_value','period_number'])
    final={(x.game_id,x.team_id):float(x.pts) for x in team_frame.itertuples()}
    result={}
    for gid,g in p.groupby('game_id'):
        h,a=uid(g.iloc[0].home_team_id),uid(g.iloc[0].away_team_id)
        if not h or not a or h==a:continue
        if any(abs(float(g.loc[g.team_id.eq(t),'score_value'].sum())-final.get((gid,t),-1000))>.01 for t in (h,a)):continue
        sums=g.groupby(['team_id','period_number']).score_value.sum()
        result[gid]={name:(float(sum(sums.get((a,q),0) for q in qs)),float(sum(sums.get((h,q),0) for q in qs))) for name,qs in PERIODS.items()}
    return result


def train_scores(frame,periods):
    """Chronological WNBA scoring baseline with empirical forecast errors.

    Recent team scoring/defense is shrunk toward the observed league average.
    Dispersion comes from prior forecast residuals, not NBA constants.
    """
    history=defaultdict(lambda:defaultdict(lambda:deque(maxlen=25)))
    league=defaultdict(list);errors=defaultdict(list)
    def predict(a,h,market,neutral=False):
        data=league[market];ar=history[market][a];hr=history[market][h]
        if len(data)<30 or min(len(ar),len(hr))<5:return None
        mean=float(np.mean([x for row in data for x in row[:2]]));adv=0.0 if neutral else float(np.mean([x[1]-x[0] for x in data if not x[2]])) if any(not x[2] for x in data) else 0.0
        def shrunk(r,i):return (sum(x[i] for x in r)+5*mean)/(len(r)+5)
        away=(shrunk(ar,0)+shrunk(hr,1))/2-adv/2
        home=(shrunk(hr,0)+shrunk(ar,1))/2+adv/2
        return away,home
    order=frame.sort_values(['game_date','game_id'])
    for gid,g in order.groupby('game_id',sort=False):
        if len(g)!=2 or 'team_home_away' not in g:continue
        a=g[g.team_home_away.eq('away')];h=g[g.team_home_away.eq('home')]
        if len(a)!=1 or len(h)!=1:continue
        ai,hi=a.iloc[0].team_id,h.iloc[0].team_id
        scores={'Full Game':(float(a.iloc[0].pts),float(h.iloc[0].pts)),**periods.get(gid,{})}
        for market,(av,hv) in scores.items():
            p=predict(ai,hi,market)
            if p:errors[market].append((hv-av-(p[1]-p[0]),hv+av-sum(p)))
            history[market][ai].append((av,hv));history[market][hi].append((hv,av));league[market].append((av,hv,False))
    def forecast(a,h,market,neutral=False):
        p=predict(a,h,market,neutral);res=errors[market]
        if not p or len(res)<50:return None
        ms,ts=np.std(np.asarray(res),axis=0,ddof=1)
        if min(ms,ts)<=0:return None
        aw,ho=p;margin=ho-aw;prob=.5*(1+math.erf(margin/(float(ms)*math.sqrt(2))))
        return {'away_score':round(aw,2),'home_score':round(ho,2),'projected_total':round(aw+ho,2),'home_margin':round(margin,2),'away_margin':round(-margin,2),'home_win_probability':round(prob*100,3),'away_win_probability':round((1-prob)*100,3),'margin_sd':float(ms),'total_sd':float(ts),'validation_samples':len(res)}
    return forecast,{k:{'residual_samples':len(v),'margin_rmse':float(np.sqrt(np.mean(np.asarray(v)[:,0]**2))),'total_rmse':float(np.sqrt(np.mean(np.asarray(v)[:,1]**2)))} for k,v in errors.items() if v}


def first_history(pbp,players):
    # The first made field goal is not the first point. Only verified first
    # field goals among historical starters contribute to player rates.
    needed={'game_id','sequence_number','period_number','shooting_play','scoring_play','score_value','athlete_id_1','team_id'}
    if not needed<=set(pbp) or 'starter' not in players:return {},{},0
    p=pbp[pbp.period_number.eq(1)&pbp.shooting_play.eq(True)].copy()
    p=p[~p.get('type_text',pd.Series('',index=p.index)).fillna('').str.contains('free throw',case=False)]
    p=p.sort_values(['game_id','sequence_number']);p['pid']=p.athlete_id_1.map(uid)
    made=p[p.scoring_play.eq(True)&pd.to_numeric(p.score_value,errors='coerce').isin([2,3])]
    first=made.drop_duplicates('game_id');shots=p.drop_duplicates('game_id')
    starters=players[players.starter.eq(True)].copy();by_game={gid:g for gid,g in starters.groupby('game_id')};starts=Counter();baskets=Counter();attempts=Counter();count=0
    valid_games=set()
    for x in first.itertuples():
        g=by_game.get(x.game_id)
        if g is None or len(g)!=10 or g.team_id.nunique()!=2 or x.pid not in set(g.athlete_id):continue
        starts.update(g.athlete_id);baskets[x.pid]+=1;count+=1;valid_games.add(x.game_id)
    for x in shots.itertuples():
        if x.game_id in valid_games and x.pid in set(by_game[x.game_id].athlete_id):attempts[x.pid]+=1
    last={}
    for tid,g in starters.sort_values('game_date').groupby('team_id'):
        latest=g[g.game_id.eq(g.iloc[-1].game_id)]
        if len(latest)==5:last[tid]=(str(latest.iloc[0].game_id),list(latest.athlete_id))
    return {'starts':starts,'baskets':baskets,'attempts':attempts},last,count


def player_projection(p,logs,opponent):
    recent=logs.sort_values('game_date').tail(25)
    if len(recent)<5:return None
    matchup=logs[logs.opponent_team_id.eq(opponent)].sort_values('game_date').tail(10)
    weight=min(.2,len(matchup)/50)
    values={}
    for k in PG:
        if not recent[k].notna().all():continue
        avg=float(recent[k].mean())
        if len(matchup) and matchup[k].notna().all():avg=avg*(1-weight)+float(matchup[k].mean())*weight
        values[k]=round(avg,2)
        if len(recent)>=15:
            sd=float(recent[k].std(ddof=1))
            if sd>0:values[k+'_sd']=round(sd,3)
    if values.get('min',0)<4:return None
    for k,cols in {'pra':('pts','reb','ast'),'pr':('pts','reb'),'pa':('pts','ast'),'ra':('reb','ast')}.items():
        if all(x in values for x in cols):
            values[k]=round(sum(values[x] for x in cols),2)
            if len(recent)>=15 and recent[list(cols)].notna().all().all():
                sd=float(recent[list(cols)].sum(axis=1).std(ddof=1))
                if sd>0:values[k+'_sd']=round(sd,3)
    return {k:p[k] for k in ('player_id','player_name','team','position','position_group','number')}|{'projection':values}


def game_products(game,roster,grouped,year,forecast,injury_rows,injury_ok,verified,opening,last_lineup,history_count):
    away,home=game['away_team_id'],game['home_team_id'];g=dict(game);match={**game,'away_players':[],'home_players':[]};projections={'away':[],'home':[]};starters=[];sources={};basket=[]
    unavailable={norm(r['player_name']) for r in injury_rows if norm(r['status']).upper() in BLOCKED}
    near_term=(datetime.fromisoformat(game['game_date']).date()-datetime.now(CENTRAL).date()).days<=7
    for side,tid,opp in [('away',away,home),('home',home,away)]:
        candidates=[]
        for p in [p for p in roster if p['team_id']==tid]:
            logs=grouped.get(str(p['player_id']))
            if logs is None:
                match[side+'_players'].append({**p,'opponent':game[('home' if side=='away' else 'away')+'_team'],'splits':{k:{'games':0} for k in ('current_season','last_season','last_3_seasons')}})
                continue
            against=logs[logs.opponent_team_id.eq(opp)]
            split={'current_season':matchup_split(against[against.season.eq(year)]),'last_season':matchup_split(against[against.season.eq(year-1)]),'last_3_seasons':matchup_split(against[against.season.between(year-3,year-1)])}
            match[side+'_players'].append({**p,'opponent':game[('home' if side=='away' else 'away')+'_team'],'splits':split})
            if tid not in verified or not injury_ok or not near_term or norm(p['player_name']) in unavailable:continue
            proj=player_projection(p,logs,opp)
            if proj:
                projections[side].append(proj);candidates.append((p,proj['projection']['min']))
        byid={str(p['player_id']):p for p,m in candidates}
        prev=last_lineup.get(tid)
        if prev and all(x in byid for x in prev[1]):
            five=[byid[x] for x in prev[1]];sources[side]='previous_confirmed_lineup';sources[side+'_previous_game_id']=prev[0]
        else:
            five=[p for p,m in sorted(candidates,key=lambda x:x[1],reverse=True)[:5]];sources[side]='projected_by_minutes'
        if len(five)==5:starters.extend({**p,'side':side} for p in five)
    # A team model is independent of player props; no speculative injury
    # adjustment. With both rosters verified, props and first basket exclude
    # unavailable/uncertain players from the same injury report.
    model=forecast(away,home,'Full Game',game.get('is_neutral',False))
    if model:model['projected_winner']=game['home_team'] if model['home_margin']>=0 else game['away_team']
    g['model']=model or {};g['player_projections']=projections
    g['periods']={k:v for k in PERIODS if (v:=forecast(away,home,k,game.get('is_neutral',False))) is not None}
    if len(starters)==10 and history_count>=30:
        # Smoothed observed first-basket rates, conditional on projected ten.
        # No NBA frequencies. Prior 1/10 per starter and 10 pseudo starts.
        weights=[]
        for p in starters:
            pid=str(p['player_id']);n=opening['starts'][pid];made=opening['baskets'][pid]
            weights.append((made+1)/(n+10))
        for p,w in zip(starters,weights):
            pid=str(p['player_id']);n=opening['starts'][pid];made=opening['baskets'][pid]
            basket.append({'player_id':p['player_id'],'player_name':p['player_name'],'team':p['team'],'probability':round(100*w/sum(weights),6),'first_basket_rate':round(100*made/n,2) if n else None,'first_shot_rate':round(100*opening['attempts'][pid]/n,2) if n else None,'starts_sample':n,'estimate_source':'WNBA historical starter rates','lineup_status':sources[p['side']]})
    basket_game={'game_id':game['game_id'],'away_team':game['away_team'],'home_team':game['home_team'],'status':'ok' if basket else 'unavailable','reason':None if basket else 'Verified starters, injury report or sufficient WNBA opening-play history unavailable','history_games':history_count,'lineup_status':'projected' if basket else 'unavailable','lineup_sources':sources,'projected_starters':starters,'players':basket,'source':'ESPN WNBA historical play-by-play'}
    return g,match,basket_game


def live_markets(games,teams,roster):
    if not games:return [],[],[],{'status':'no_scheduled_games'}
    from providers.nba import nba_live_markets as shared
    from providers.odds_bulk import fetch_many
    # Existing adapter's date and participant helpers are league-neutral.
    from providers.ufc.markets import event_participants,event_stamp
    key=os.getenv('ODDS_API_IO_KEY');books=[b.strip() for b in os.getenv('WNBA_ODDS_BOOKMAKERS','FanDuel,DraftKings').split(',') if b.strip()]
    if not key:return [],[],[],{'status':'missing_api_key'}
    events=shared.api_get('events',{'apiKey':key,'sport':'basketball','status':'pending','from':datetime.now(timezone.utc).isoformat(),'to':(datetime.fromisoformat(games[-1]['game_datetime_utc'])+timedelta(days=1)).isoformat(),'limit':1000})
    if isinstance(events,dict):events=events.get('events',events.get('data',[]))
    def wnba(e):
        lg=e.get('league') or {};v=norm((lg.get('slug','')+' '+lg.get('name','')) if isinstance(lg,dict) else lg)
        return 'wnba' in v or 'womensnationalbasketballassociation' in v
    events=[e for e in events if isinstance(e,dict) and wnba(e)] if isinstance(events,list) else []
    teamnames={t['id']:{norm(t['name']),norm(t['abbr'])} for t in teams.values()}
    targets={}
    for g in games:
        matches=[]
        for e in events:
            h,a=event_participants(e);stamp=event_stamp(e);eid=e.get('id') or e.get('eventId')
            if not eid or stamp is None or stamp.astimezone(CENTRAL).date().isoformat()!=g['game_date']:continue
            if norm(h) in teamnames[g['home_team_id']] and norm(a) in teamnames[g['away_team_id']]:matches.append(str(eid))
        if len(set(matches))==1:targets[matches[0]]=g
    snapshots=fetch_many(targets,lambda eid:shared.api_get('odds',{'apiKey':key,'eventId':eid,'bookmakers':','.join(books)}),lambda ids:shared.api_get('odds/multi',{'apiKey':key,'eventIds':','.join(ids),'bookmakers':','.join(books)}),workers=3)
    team_rows=[];props=[];baskets=[]
    for eid,g in targets.items():
        raw=snapshots.get(eid,{})
        if not isinstance(raw,dict):continue
        raw=raw.get('data',raw) if 'bookmakers' not in raw else raw
        entries=raw.get('bookmakers',{}) if isinstance(raw,dict) else {}
        if isinstance(entries,list):entries={x.get('name') or x.get('title') or x.get('key'):x.get('markets') or x.get('odds') or [] for x in entries if isinstance(x,dict)}
        if not isinstance(entries,dict):continue
        row={'game_id':g['game_id'],'event_id':eid,'away_team':g['away_team'],'home_team':g['home_team'],'full_game':{},'periods':{}}
        names=defaultdict(list)
        for p in roster:
            if p['team_id'] in (g['away_team_id'],g['home_team_id']):names[norm(p['player_name'])].append(p)
        for book,items in entries.items():
            if norm(book) not in {norm(b) for b in books}:continue
            if isinstance(items,dict):items=[dict(v,name=v.get('name') or k) for k,v in items.items() if isinstance(v,dict)]
            if not isinstance(items,list):continue
            full,period=shared.parse_team(book,items);row['full_game']=shared.merge_market(row['full_game'],full)
            for k,m in period.items():row['periods'][k]=shared.merge_market(row['periods'].get(k),m)
            for parsed,dest in [(shared.parse_props(book,items,eid,g['game_id']),props),(shared.parse_first_basket(book,items,eid,g['game_id']),baskets)]:
                for q in parsed:
                    valid=names[norm(q['player_name'])]
                    if len(valid)==1:dest.append({**q,'player_id':valid[0]['player_id'],'player_name':valid[0]['player_name'],'team':valid[0]['team']})
        team_rows.append(row)
    return team_rows,props,baskets,{'status':'ok' if any(any(v for k,v in r['full_game'].items() if k!='bookmaker') for r in team_rows) or props or baskets else 'no_quotes','events':len(events),'matched':len(targets),'snapshots':len(snapshots),'player_props':len(props),'first_basket_quotes':len(baskets)}


def historical_directory(roster, players, teams, year):
    """Keep actual recent season participants visible even when offseason rosters
    are empty. Historical identities are never treated as verified live rosters."""
    directory={str(p['player_id']):{**p,'roster_source':'ESPN current roster'} for p in roster}
    recent=players[players.season.ge(year-1)].sort_values(['season','game_date','game_id'])
    for _,row in recent.drop_duplicates('athlete_id',keep='last').iterrows():
        pid=row['athlete_id'];tid=row['team_id'];name=row.get('athlete_display_name')
        if pid in directory or tid not in teams or not isinstance(name,str) or not name.strip():continue
        def field(key):
            v=row.get(key)
            return str(v) if pd.notna(v) else ''
        pos=field('athlete_position_abbreviation')
        directory[pid]={'player_id':int(pid),'player_name':name,'team_id':tid,
                        'team':teams[tid]['abbr'],'team_name':teams[tid]['name'],
                        'position':pos or 'N/A','position_group':pos or 'N/A',
                        'number':field('athlete_jersey'),'roster_source':'Most recent regular-season appearance',
                        'last_played_season':int(row['season'])}
    return list(directory.values())


def run():
    load_dotenv();year=datetime.now(CENTRAL).year
    teams,roster,verified=teams_and_rosters()
    # Historical tables are independent of schedule, injury and market services.
    sources=load_history(year,('player','team'));players=prepare_players(sources['player'])
    if players[players.season.eq(year)].empty:year=int(players.season.max())
    directory=historical_directory(roster,players,teams,year)
    player_rows,groups=player_directory(directory,players,year)
    team_rows,team_frame=team_stats(teams,sources['team'],year,players)
    if not any(p['current_season']['games'] for p in player_rows) or not any(t['current_season']['games'] for t in team_rows):
        raise RuntimeError('WNBA historical tables contain no observed current-season games')
    meta={'generated_at':now_iso(),'league':'WNBA','current_season':str(year),'last_season':str(year-1),'season_type':'Regular Season','history_source':'SportsDataverse ESPN WNBA archive','career_archive_start':2002}
    common={'teams.json':list(teams.values()),'players.json':{**meta,'players':directory},'player_stats.json':{**meta,'players':player_rows,'player_count':len(player_rows),'verified_roster_teams':len(verified)},'team_stats.json':{**meta,'teams':team_rows,'completed_games':{'current':int(team_frame[team_frame.season.eq(year)].game_id.nunique()),'last':int(team_frame[team_frame.season.eq(year-1)].game_id.nunique())}}}
    for payload in common.values():json.dumps(payload,allow_nan=False)
    for destination in (DATA,WEB):
        for file,payload in common.items():save(destination/file,payload)
    print(f'WNBA historical tables published: {len(player_rows)} players, {len(team_rows)} teams, season {year}',flush=True)
    try:slate_rows=slates(teams)
    except (requests.RequestException,ValueError,RuntimeError) as exc:
        print(f'WARNING: WNBA schedule unavailable; preserving existing slate feeds: {exc}',flush=True)
        return
    injury_rows,injury_ok=injuries(teams)
    all_games=[g for slate in slate_rows for g in slate]
    periods={};validation={};opening={};last_lineup={};history_count=0
    forecast=lambda *_:None
    if all_games:
        try:
            pbp=load_history(datetime.now(CENTRAL).year,('pbp',))['pbp']
            periods=period_games(pbp,team_frame)
            forecast,validation=train_scores(team_frame,periods)
            opening,last_lineup,history_count=first_history(pbp[pbp.game_id.isin(periods)],players)
        except Exception as exc:
            print(f'WARNING: WNBA game model unavailable; preserving prior projection feeds: {type(exc).__name__}: {exc}',flush=True)
            for i,slate in enumerate(slate_rows):
                folder=Path('next') if i else Path('.')
                sm={**meta,'slate_type':'current' if i==0 else 'next','slate_date':slate[0]['game_date'] if slate else None,'game_count':len(slate),'schedule_status':'ok'}
                for destination in (DATA,WEB):save(destination/folder/'slate.json',{**sm,'games':slate})
            return
    try:markets,props,baskets,coverage=live_markets(all_games,teams,roster)
    except Exception as exc:
        markets,props,baskets,coverage=[],[],[],{'status':'provider_error','error':type(exc).__name__}
    feeds={}
    for i,slate in enumerate(slate_rows):
        outputs=[game_products(g,roster,groups,year,forecast,injury_rows,injury_ok,verified,opening,last_lineup,history_count) for g in slate]
        forecasts=[x[0] for x in outputs];matchups=[x[1] for x in outputs];first=[x[2] for x in outputs];ids={g['game_id'] for g in slate}
        sm={**meta,'slate_type':'current' if i==0 else 'next','slate_date':slate[0]['game_date'] if slate else None,'game_count':len(slate),'schedule_status':'ok'}
        folder=Path('next') if i else Path('.')
        products={'slate.json':{**sm,'games':slate},'betting_projections.json':{**sm,'games':forecasts,'model_version':'wnba-scoring-v1'},'team_projections.json':{**sm,'games':forecasts,'period_methodology':'WNBA score-reconciled historical quarters, WNBA empirical forecast residuals'},'player_matchups.json':{**sm,'games':matchups},'first_basket.json':{**sm,'games':first},'injuries.json':{**sm,'source':'ESPN WNBA','status':'ok' if injury_ok else 'unavailable','injuries':injury_rows,'injury_count':len(injury_rows),'games':slate},'live_team_markets.json':{**sm,'games':[r for r in markets if str(r['game_id']) in ids]},'player_prop_markets.json':{**sm,'props':[r for r in props if str(r['game_id']) in ids]},'first_basket_markets.json':{**sm,'props':[r for r in baskets if str(r['game_id']) in ids]}}
        for filename,payload in products.items():feeds[folder/filename]=payload
    feeds[Path('model_status.json')]={**meta,'roster_teams':len(verified),'historical_players':len(groups),'verified_period_games':len(periods),'first_basket_history_games':history_count,'injury_source_ok':injury_ok,'score_model':validation,'market_coverage':coverage,'slate_games':[len(x) for x in slate_rows]}
    # Serialize every file before publishing; reject NaN/Inf and mixed leagues.
    for payload in feeds.values():json.dumps(payload,allow_nan=False)
    for destination in (DATA,WEB):
        for file,payload in feeds.items():save(destination/file,payload)
    print('WNBA data published:',feeds[Path('model_status.json')],flush=True)

if __name__=='__main__':run()
