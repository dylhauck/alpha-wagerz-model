"""Explicit settlement-aware market matching; unsupported markets stay unpriced by model."""
import re
from providers.nba.nba_live_markets import american

def probability(fight, predicate):
    rows=fight.get("outcomes")
    return sum(row["probability"] for row in rows if predicate(row)) if rows else None

def parse_market(fight,kind,row,book,norm,a_home):
    quotes=[]
    def add(type,pick,price,p):
        price=american(price)
        if price is not None and abs(price)>=100:
            quotes.append({"type":type,"pick":pick,"odds":price,"probability":p,"bookmaker":book})
    if kind in ("total","totals","totalrounds","overunder","roundtotal"):
        try: line=float(row.get("hdp",row.get("line",row.get("point"))))
        except (ValueError,TypeError):return []
        # Half-round boundaries only; exact-time and push settlement differ.
        n=fight.get("scheduled_rounds")
        if n not in (3,5) or not 0<line<n or line%1!=.5:return []
        over=probability(fight,lambda x:x["round"]-1+(1 if x["half"] else 0)>line)
        add("total","Over "+str(line)+" rounds",row.get("over"),over)
        add("total","Under "+str(line)+" rounds",row.get("under"),None if over is None else 1-over)
    elif kind in ("fightdistance","goesthedistance","fighttogothedistance"):
        p=probability(fight,lambda x:x["method"]=="Decision")
        add("distance","Goes the distance — Yes",row.get("yes"),p)
        add("distance","Goes the distance — No",row.get("no"),None if p is None else 1-p)
    elif kind in ("methodofvictory","winningmethod","methodofwin","roundbetting","winnermethod","winninground"):
        label=str(row.get("name") or row.get("label") or row.get("selection") or "")
        token=norm(label)
        price=row.get("price",row.get("odds"))
        for side in ("a","b"):
            name=fight["fighter_"+side]
            name_token=norm(name)
            if not name_token or not token.startswith(name_token):continue
            suffix=token[len(name_token):]
            method=next((m for m,aliases in (("KO/TKO",("ko","tko","kotko","knockout")),("Submission",("submission",)),("Decision",("decision",))) if suffix in aliases or suffix in tuple("by"+v for v in aliases)),None)
            if method:
                p=probability(fight,lambda x:x["side"]==side and x["method"]==method)
                add({"KO/TKO":"ko","Submission":"submission","Decision":"decision"}[method],name+" by "+method,price,p)
            match=re.fullmatch(r"(?:towinin|winin|in|by)?round([1-5])",suffix)
            if match:
                rnd=int(match[1])
                p=probability(fight,lambda x:x["side"]==side and x["round"]==rnd and x["method"]!="Decision")
                add("round",name+" wins in round "+str(rnd),price,p)
    # Generic spreads are not assigned a probability: point, round and
    # scorecard handicaps have different settlement rules. Require a
    # documented settlement-specific distribution before making a pick.
    return quotes
