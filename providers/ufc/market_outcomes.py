"""Explicit settlement-aware market matching; unsupported markets stay unpriced by model."""
import re
from providers.nba.nba_live_markets import american, rows, market_name

def probability(fight, predicate):
    rows=fight.get("outcomes")
    return sum(row["probability"] for row in rows if predicate(row)) if rows else None

# Only these exact market aliases have compatible settlement meanings.
METHOD_KINDS=("methodofvictory","winningmethod","methodofwin","winnermethod")
ROUND_KINDS=("roundbetting","winninground")
BET365_NAMES=("bet365","bet365nj")

def labeled_price(row, book, kind, norm):
    """One price per labelled outcome; never borrow another side's price."""
    keys=("price","odds")
    if kind in ("fightdistance","goesthedistance","fighttogothedistance"):
        # Actual bet365 NJ and BetRivers yes/no rows use the under column.
        if norm(book) in (*BET365_NAMES,"betrivers"):
            keys+=("under",)
    elif norm(book) in BET365_NAMES and kind in (*METHOD_KINDS,*ROUND_KINDS):
        # Actual bet365 NJ numbered method/round selections use home as
        # a single price field, not as the participant identity.
        keys+=("home",)
    prices=[american(row.get(k)) for k in keys if row.get(k) not in (None,"")]
    if not prices or any(p is None or abs(p)<100 for p in prices):
        return None
    return row[next(k for k in keys if row.get(k) not in (None,""))] if len(set(prices))==1 else None

def method_label(token):
    aliases={
        "KO/TKO":("ko","tko","kotko","tkoko","knockout","knockouttechnicalknockout","kotkodq","tkokodq","kotkoordq","kotkoordisqualification"),
        "Submission":("submission",),
        "Decision":("decision","points","decisionpoints","pointsdecision","decisionortechnicaldecision","decisiontechnicaldecision"),
    }
    return next((method for method,values in aliases.items()
                 if token in values or token in tuple("by"+v for v in values)),None)

def implied_price(value):
    p=american(value)
    if p is None or abs(p)<100:return None
    return -p/(-p+100) if p<0 else 100/(p+100)

def numbered_orientation(items,book,norm):
    """Cross-check numbered bet365 labels against same-book named ML.

    The API's public schema does not explicitly document 1/2 ordering for
    these selections. Infer only when the complete six method prices agree
    clearly with a single orientation. Never infer from Alpha probabilities,
    fighter order on the website, or a single price. Ambiguous rows stay out.
    Returns True for 1=provider home, False for 1=provider away, None otherwise.
    """
    if norm(book) not in BET365_NAMES:return None
    moneyline=[]
    method_prices={}
    for market in items:
        if not isinstance(market,dict):continue
        kind=norm(market_name(market))
        for row in rows(market):
            if kind in ("ml","moneyline","matchwinner","fightwinner"):
                h,a=implied_price(row.get("home")),implied_price(row.get("away"))
                if h is not None and a is not None and american(row.get("draw")) is None:
                    moneyline.append(h/(h+a))
            elif kind in METHOD_KINDS:
                label=str(row.get("label") or row.get("name") or "")
                match=re.fullmatch(r"(.+?)\s*\(([12])\)\s*",label)
                if not match:continue
                method=method_label(norm(match[1]))
                price=implied_price(labeled_price(row,book,kind,norm))
                if method is None or price is None:continue
                key=(int(match[2]),method)
                if key in method_prices and abs(method_prices[key]-price)>1e-8:return None
                method_prices[key]=price
    if len(method_prices)!=6 or not moneyline:return None
    if max(moneyline)-min(moneyline)>.02:return None
    ml=sum(moneyline)/len(moneyline)
    p1=sum(p for (side,_),p in method_prices.items() if side==1)
    p2=sum(p for (side,_),p in method_prices.items() if side==2)
    if p1+p2<=0:return None
    share=p1/(p1+p2)
    direct,reverse=abs(share-ml),abs(1-share-ml)
    if min(direct,reverse)>.12 or abs(direct-reverse)<.10:return None
    return direct<reverse

def parse_market(fight,kind,row,book,norm,a_home,provider_names=None,numbered_home=None):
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
        # DraftKings and bet365 NJ: finish winner covers either side; decisions use combined judges' scores.
        try: line=float(row.get("hdp",row.get("line",row.get("point"))))
        except (TypeError,ValueError):return []
        if abs(line)%1!=.5:return []
        dist=fight.get("decision_margin_distribution")
        for side,handicap,price in (("a",line if a_home else -line,row.get("home") if a_home else row.get("away")),("b",-line if a_home else line,row.get("away") if a_home else row.get("home"))):
            p=None
            if norm(book) in ("draftkings",*BET365_NAMES) and dist and fight.get("outcomes"):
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
            add("distance","Goes the distance — Yes",labeled_price(row,book,kind,norm),p)
        elif label in ("no","goesthedistanceno","fighttogothedistanceno"):
            add("distance","Goes the distance — No",labeled_price(row,book,kind,norm),None if p is None else 1-p)
        else:
            add("distance","Goes the distance — Yes",row.get("yes"),p)
            add("distance","Goes the distance — No",row.get("no"),None if p is None else 1-p)
    elif kind in (*METHOD_KINDS,*ROUND_KINDS):
        label=str(row.get("label") or row.get("name") or row.get("selection") or "")
        token=norm(label)
        price=labeled_price(row,book,kind,norm)
        if price is None:return []
        # Numbered participant labels occur on bet365's live response.
        # They are only usable with an independently cross-checked orientation.
        numbered=re.fullmatch(r"(.+?)\s*\(([12]|Either)\)\s*",label,re.I)
        if numbered and norm(book) in BET365_NAMES:
            selection=norm(numbered[1])
            number=numbered[2].lower()
            if number=="either":
                match=re.fullmatch(r"round([1-5])",selection)
                if kind in ROUND_KINDS and match:
                    rnd=int(match[1])
                    if fight.get("scheduled_rounds") not in (3,5) or rnd>fight["scheduled_rounds"]:return []
                    p=probability(fight,lambda x:x["round"]==rnd and x["method"]!="Decision")
                    add("round","Either fighter wins in round "+str(rnd),price,p)
                return quotes
            if numbered_home is None:return []
            is_home=(number=="1")==numbered_home
            side="a" if is_home==a_home else "b"
            name=fight["fighter_"+side]
            method=method_label(selection)
            if method and (kind in METHOD_KINDS or (kind in ROUND_KINDS and method=="Decision")):
                p=probability(fight,lambda x:x["side"]==side and x["method"]==method)
                if p is None:p=(fight.get("method_probabilities") or {}).get(name+" by "+method)
                add({"KO/TKO":"ko","Submission":"submission","Decision":"decision"}[method],name+" by "+method,price,p)
            elif kind in ROUND_KINDS:
                match=re.fullmatch(r"round([1-5])",selection)
                if match:
                    rnd=int(match[1])
                    if fight.get("scheduled_rounds") not in (3,5) or rnd>fight["scheduled_rounds"]:return []
                    p=probability(fight,lambda x:x["side"]==side and x["round"]==rnd and x["method"]!="Decision")
                    add("round",name+" wins in round "+str(rnd),price,p)
            return quotes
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
            method=method_label(suffix)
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
