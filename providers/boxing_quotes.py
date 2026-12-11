"""Parse explicitly identified boxing sportsbook selections without guessing settlement."""
import math
import re


def parse_quotes(f, item, books, *, american, bookmaker_items, market_name, market_rows, norm):
    out = []
    if (not isinstance(item, dict) or str(item.get('id', item.get('eventId', ''))) != f['id']
            or item.get('status') not in (None, 'pending')):
        return out
    n = f.get('scheduled_rounds')
    for book, markets in bookmaker_items(item, books):
        for market in markets:
            if not isinstance(market, dict):
                continue
            kind = norm(market_name(market))
            for row in market_rows(market):
                if not isinstance(row, dict):
                    continue
                def add(typ, pick, value, p=None, status=None):
                    price = american(value)
                    if price is not None and math.isfinite(price) and abs(price) >= 100:
                        q = {'type':typ,'pick':pick,'odds':price,'probability':p,'bookmaker':book}
                        if status:
                            q['model_status'] = status
                        out.append(q)
                def single_price():
                    # A named selection can have a single explicit price. Do
                    # not take a participant's price from a paired row.
                    vals = [row[k] for k in ('price','odds','home','away','over','under','yes','no') if row.get(k) not in (None,'')]
                    if len(vals) == 1:
                        return vals[0]
                    explicit = [row[k] for k in ('price','odds') if row.get(k) not in (None,'')]
                    if explicit and len(vals)==len(explicit) and len({american(v) for v in explicit}) == 1:
                        return explicit[0]
                    return None
                def line_value():
                    try:
                        v = float(row.get('hdp',row.get('line',row.get('point'))))
                        return v if math.isfinite(v) else None
                    except (TypeError,ValueError):
                        return None
                label = str(row.get('label') or row.get('name') or row.get('selection') or '')
                token = norm(label)
                if kind in ('ml','moneyline','fightwinner','matchwinner'):
                    draw = american(row.get('draw'))
                    three_way = draw is not None and abs(draw) >= 100
                    for side,key in (('a','home'),('b','away')):
                        pick = f['fighter_'+side]+' ML'+('' if three_way else ' (2-way)')
                        p = f.get('win_probability_'+side) if three_way and f.get('draw_probability') is not None else None
                        add('moneyline',pick,row.get(key),p)
                    if three_way:
                        add('moneyline','Draw',row.get('draw'),f.get('draw_probability'))
                elif kind in ('spread','handicap','fightspread','pointspread','pointhandicap','roundhandicap','roundspread'):
                    line = line_value()
                    if line is None:
                        continue
                    # A generic spread does not establish points vs rounds,
                    # KO grading, or judges' score aggregation. Keep the line
                    # but do not invent a cover probability.
                    unit = ' rounds' if kind in ('roundhandicap','roundspread') else ' points' if kind in ('pointspread','pointhandicap') else ''
                    for side,key,handicap in (('a','home',line),('b','away',-line)):
                        add('spread',f['fighter_'+side]+' '+format(handicap,'+g')+unit,row.get(key),status='Handicap settlement model unavailable')
                elif kind in ('totalrounds','roundtotal','total','totals','overunder'):
                    line = line_value()
                    if line is None or not 0 < line <= 12 or (n is not None and line >= n):
                        continue
                    p = f.get('round_totals',{}).get(str(line))
                    under = f.get('round_totals_under',{}).get(str(line))
                    add('total','Over '+str(line)+' rounds',row.get('over'),p)
                    add('total','Under '+str(line)+' rounds',row.get('under'),under)
                elif kind in ('fightdistance','goesthedistance','fightgoesthedistance','fighttogothedistance','distance'):
                    p = f.get('distance_probability')
                    no = None if p is None else 1-p
                    if token in ('yes','goesthedistanceyes','fightgoesthedistanceyes','fighttogothedistanceyes'):
                        add('distance','Goes the distance — Yes',single_price(),p)
                    elif token in ('no','goesthedistanceno','fightgoesthedistanceno','fighttogothedistanceno'):
                        add('distance','Goes the distance — No',single_price(),no)
                    else:
                        add('distance','Goes the distance — Yes',row.get('yes'),p)
                        add('distance','Goes the distance — No',row.get('no'),no)
                elif kind in ('methodofvictory','winningmethod','winnermethod','methodofwin','roundbetting','winninground','roundofvictory','roundwinner'):
                    price = single_price()
                    if price is None:
                        continue
                    # Exact participant names only, with longest match first.
                    # Numbered participants require separately verified mapping.
                    names = sorted([(norm(f['fighter_'+s]),f['fighter_'+s]) for s in ('a','b')],key=lambda x:-len(x[0]))
                    matched = [(k,name) for k,name in names if k and token.startswith(k)]
                    name,suffix = (matched[0][1],token[len(matched[0][0]):]) if matched and (len(matched)==1 or len(matched[0][0])>len(matched[1][0])) else (None,'')
                    if name:
                        method = re.sub(r'^(?:towinby|winsby|winby|by)', '', suffix)
                        if method in ('kotko','tkoko','knockouttechnicalknockout'):
                            pick = name+' by KO/TKO'
                            add('ko',pick,price,f.get('method_probabilities',{}).get(pick))
                        elif method in ('decision','points','decisionpoints','pointsdecision'):
                            pick = name+' by Decision'
                            add('decision',pick,price,f.get('method_probabilities',{}).get(pick))
                        elif method in ('ko','tko','knockout','technicalknockout','kotkodq','kotkoordq','decisionortechnicaldecision'):
                            # A narrower or broader settlement set is not the
                            # exact modeled KO/TKO or decision selection.
                            add('decision' if 'decision' in method else 'ko',label,price)
                    if kind not in ('roundbetting','winninground','roundofvictory','roundwinner'):
                        continue
                    match = re.fullmatch(r'(?:towinin|winsin|winin|in|by)?round(\d{1,2})',suffix)
                    if not name:
                        match = re.fullmatch(r'(?:eitherfighterwinsinround|eitherfighterround|round)(\d{1,2})(?:either)?',token)
                        if match and ('either' in token):
                            name = 'Either fighter'
                    if name and match:
                        rnd = int(match[1])
                        if 1 <= rnd <= 12 and (n is None or rnd <= n):
                            pick = name+' wins in round '+str(rnd)
                            add('round',pick,price,f.get('round_probabilities',{}).get(pick))
    return out
