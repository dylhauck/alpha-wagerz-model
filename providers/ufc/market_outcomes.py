"""Explicit settlement-aware market matching; unsupported markets stay unpriced by model."""
import re
from providers.nba.nba_live_markets import american

def probability(fight, predicate):
    rows=fight.get("outcomes")
    return sum(row["probability"] for row in rows if predicate(row)) if rows else None

def parse_market(fight,kind,row,book,norm,a_home,provider_names=None):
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
    elif kind in ("pointspread","fightspread","spread","handicap"):
        # DraftKings: finish winner covers either side; decisions use combined judges' scores.
        try: line=float(row.get("hdp",row.get("line",row.get("point"))))
        except (TypeError,ValueError):return []
        if abs(line)%1!=.5:return []
        dist=fight.get("decision_margin_distribution")
        for side,handicap,price in (("a",line if a_home else -line,row.get("home") if a_home else row.get("away")),("b",-line if a_home else line,row.get("away") if a_home else row.get("home"))):
            p=None
            if norm(book)=="draftkings" and dist and fight.get("outcomes"):
                finish=probability(fight,lambda x:x["side"]==side and x["method"]!="Decision")
                win_dec=probability(fight,lambda x:x["side"]==side and x["method"]=="Decision")
                lose_dec=probability(fight,lambda x:x["side"]!=side and x["method"]=="Decision")
                p=finish+sum(v*(win_dec*(float(k)+handicap>0)+lose_dec*(-float(k)+handicap>0)) for k,v in dist.items())
            add("spread",fight["fighter_"+side]+" "+format(handicap,"+g")+" points",price,p)
        for quote in quotes:
            quote["model_status"]="Pooled scorecard baseline; not independently calibrated" if quote["probability"] is not None else "Spread settlement model unavailable"
    elif kind in ("fightdistance","goesthedistance","fighttogothedistance"):
        p=probability(fight,lambda x:x["method"]=="Decision")
        if p is None:
            methods=fight.get("method_probabilities") or {}
            keys=[fight["fighter_"+side]+" by Decision" for side in ("a","b")]
            if all(k in methods for k in keys):p=sum(methods[k] for k in keys)
        label=norm(row.get("label") or row.get("name") or "")
        if label in ("yes","goesthedistanceyes","fighttogothedistanceyes"):
            add("distance","Goes the distance — Yes",row.get("odds",row.get("price")),p)
        elif label in ("no","goesthedistanceno","fighttogothedistanceno"):
            add("distance","Goes the distance — No",row.get("odds",row.get("price")),None if p is None else 1-p)
        else:
            add("distance","Goes the distance — Yes",row.get("yes"),p)
            add("distance","Goes the distance — No",row.get("no"),None if p is None else 1-p)
    elif kind in ("methodofvictory","winningmethod","methodofwin","roundbetting","winnermethod","winninground"):
        label=str(row.get("label") or row.get("name") or row.get("selection") or "")
        token=norm(label)
        price=row.get("price",row.get("odds"))
        # The provider may use surname-first spelling in a selection label.
        # Only use aliases from the already verified two-fighter event.
        prefixes={}
        for side in ("a","b"):
            name=fight["fighter_"+side]
            aliases={norm(name)}
            if provider_names:aliases.add(norm(provider_names.get(side)))
            for alias in aliases:
                if alias:prefixes.setdefault(alias,set()).add(side)
        matched=[(alias,next(iter(sides))) for alias,sides in prefixes.items()
                 if len(sides)==1 and token.startswith(alias)]
        if not matched:return []
        longest=max(len(alias) for alias,_ in matched)
        matched=[(alias,side) for alias,side in matched if len(alias)==longest]
        if len(matched)!=1:return []
        for name_token,side in matched:
            name=fight["fighter_"+side]
            suffix=token[len(name_token):]
            for prefix in ("towinby","winsby","winby"):
                if suffix.startswith(prefix):
                    suffix="by"+suffix[len(prefix):]
                    break
            method=next((m for m,aliases in (("KO/TKO",("ko","tko","kotko","tkoko","knockout","knockouttechnicalknockout","kotkodq","tkokodq")),("Submission",("submission",)),("Decision",("decision","points","decisionpoints","pointsdecision"))) if suffix in aliases or suffix in tuple("by"+v for v in aliases)),None)
            if method:
                p=probability(fight,lambda x:x["side"]==side and x["method"]==method)
                if p is None:p=(fight.get("method_probabilities") or {}).get(name+" by "+method)
                add({"KO/TKO":"ko","Submission":"submission","Decision":"decision"}[method],name+" by "+method,price,p)
            match=re.fullmatch(r"(?:towinin|winsin|winin|in|by)?round([1-5])",suffix)
            if match:
                rnd=int(match[1])
                if fight.get("scheduled_rounds") in (3,5) and rnd>fight["scheduled_rounds"]:continue
                p=probability(fight,lambda x:x["side"]==side and x["round"]==rnd and x["method"]!="Decision")
                add("round",name+" wins in round "+str(rnd),price,p)
    # Other bookmakers and unrecognized handicaps stay unavailable.
    return quotes
