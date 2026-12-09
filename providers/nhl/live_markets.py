"""Fetch verified NHL sportsbook lines for current and next slate.

Odds-API.io is the market source; Alpha projections are computed separately.
Never fabricate a missing market or overwrite a populated market file with an empty response.
"""
from __future__ import annotations

import json
import os
from providers.bookmakers import configured_books
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from dotenv import load_dotenv
from providers.nba.nba_live_markets import api_get, bookmaker_items, parse_team, merge_market, norm
from providers.odds_bulk import fetch_many

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")
DATA = ROOT / "data" / "processed" / "nhl"
WEB = ROOT.parent / "alpha-wagerz-web" / "public" / "data" / "nhl"
NAMES = {
"ANA":"Anaheim Ducks","BOS":"Boston Bruins","BUF":"Buffalo Sabres",
"CAR":"Carolina Hurricanes","CBJ":"Columbus Blue Jackets","CGY":"Calgary Flames",
"CHI":"Chicago Blackhawks","COL":"Colorado Avalanche","DAL":"Dallas Stars",
"DET":"Detroit Red Wings","EDM":"Edmonton Oilers","FLA":"Florida Panthers",
"LAK":"Los Angeles Kings","MIN":"Minnesota Wild","MTL":"Montreal Canadiens",
"NJD":"New Jersey Devils","NSH":"Nashville Predators","NYI":"New York Islanders",
"NYR":"New York Rangers","OTT":"Ottawa Senators","PHI":"Philadelphia Flyers",
"PIT":"Pittsburgh Penguins","SEA":"Seattle Kraken","SJS":"San Jose Sharks",
"STL":"St. Louis Blues","TBL":"Tampa Bay Lightning","TOR":"Toronto Maple Leafs",
"UTA":"Utah Mammoth","VAN":"Vancouver Canucks","VGK":"Vegas Golden Knights",
"WPG":"Winnipeg Jets","WSH":"Washington Capitals",
}
ALIASES = {norm(name): abbr for abbr, name in NAMES.items()}
ALIASES.update({norm(abbr): abbr for abbr in NAMES})
ALIASES.update({"utahhockeyclub":"UTA","utahhockey":"UTA","utahmammoth":"UTA",
"losangeleskings":"LAK","lakings":"LAK","columbusbluejackets":"CBJ",
"montrealcanadiens":"MTL","tampabaylightning":"TBL","sanjosesharks":"SJS"})

def team(value):
    if isinstance(value, dict):
        value = value.get("name") or value.get("team") or value.get("abbreviation")
    return ALIASES.get(norm(value))

def event_teams(event):
    return team(event.get("away") or event.get("awayTeam") or event.get("away_team")), team(event.get("home") or event.get("homeTeam") or event.get("home_team"))

def get_events(key, league):
    now = datetime.now(timezone.utc)
    result = api_get("events", {"apiKey": key, "sport": "ice-hockey", "league": league,
        "status": "pending", "from": (now-timedelta(hours=3)).isoformat(),
        "to": (now+timedelta(days=3)).isoformat()})
    return result.get("events", []) if isinstance(result, dict) else result

def hockey_markets(markets):
    """Translate NHL market names to the shared two-way parser's vocabulary.

    Never reinterpret a three-way period result as a two-way moneyline.
    Keep source odds untouched and exclude alternate markets from primary lines.
    """
    converted = []
    period_patterns = (
        (r"\b(?:1st|first|1)\s*(?:period|per|prd|p)\b|\b(?:period|per|prd)\s*(?:1st|first|1)\b|\b(?:p1|1p)\b", "Q1"),
        (r"\b(?:2nd|second|2)\s*(?:period|per|prd)\b|\b(?:period|per|prd)\s*(?:2nd|second|2)\b|\b(?:p2|2p)\b", "Q2"),
        (r"\b(?:3rd|third|3)\s*(?:period|per|prd)\b|\b(?:period|per|prd)\s*(?:3rd|third|3)\b|\b(?:p3|3p)\b", "Q3"),
    )
    for market in markets:
        if not isinstance(market, dict):
            continue
        row = dict(market)
        original = str(row.get("name") or row.get("market") or row.get("type") or row.get("key") or "")
        name = re.sub(r"[_-]+", " ", original).strip()
        period = None
        for expression, label in period_patterns:
            if re.search(expression, name, re.IGNORECASE):
                period = label
                name = re.sub(expression, " ", name, flags=re.IGNORECASE).strip()
                break
        normalized = name.lower()
        if any(token in normalized for token in ("alternate", "alternative", "alt line", "alt total", "alt spread", "player", "race to", "odd/even")):
            continue
        if any(re.search(pattern, normalized) for pattern in (r"\b3\s*way\b", r"\bthree\s*way\b", r"\b1x2\b", r"\bdraw\b", r"\btie\b")):
            continue
        if any(token in normalized for token in ("team total", "team goals", "teamtotal")):
            kind = "Team Total"
        elif any(token in normalized for token in ("puck line", "puckline", "spread", "handicap")):
            kind = "Spread"
        elif any(token in normalized for token in ("total", "over/under", "over under")):
            kind = "Total"
        elif normalized.strip()=="ml" or any(token in normalized for token in ("moneyline", "money line", "match winner", "winner", "to win", "2 way", "2-way", "two way", "result")):
            kind = "Moneyline"
        else:
            # Unknown names must not be silently treated as full-game markets.
            if period:
                continue
            converted.append(row)
            continue
        # Shared parser understands Q1/Q2/Q3 and spread/total/moneyline.
        # Keep home/away in the team-total name for side identification.
        side = " Home" if re.search(r"\bhome\b", normalized) else " Away" if re.search(r"\baway\b", normalized) else ""
        row["name"] = (period + " " if period else "") + kind + (side if kind == "Team Total" else "")
        if not isinstance(row.get("odds"), list):
            selections = row.get("outcomes") or row.get("selections")
            if isinstance(selections, list):
                row["odds"] = selections
        converted.append(row)
    return converted


def validate_nhl_market(market, period=False):
    """Reject impossible and clearly alternate NHL main lines."""
    if not isinstance(market, dict):
        return market
    spread = market.get("spread")
    if isinstance(spread, dict):
        home = spread.get("home_line")
        away = spread.get("away_line")
        # NHL primary puck lines are +/-1.5; do not promote alternate lines.
        if (not isinstance(home, (int, float)) or
                not isinstance(away, (int, float)) or
                (not period and abs(abs(home) - 1.5) > 0.001) or
                (period and (abs(home) > 5.5 or abs(home) % 1 != 0.5)) or
                abs(home + away) > 0.001):
            market["spread"] = None
    total = market.get("total")
    if isinstance(total, dict):
        line = total.get("line")
        if not isinstance(line, (int, float)) or not 0.5 <= line <= (8.5 if period else 15.5):
            market["total"] = None
    return market

def parse_shots_props(markets, game_id, book):
    """Accept only explicitly priced, two-sided NHL shots-on-goal player markets."""
    rows = []
    for market in markets:
        if not isinstance(market, dict):
            continue
        name = str(market.get("name") or market.get("market") or "")
        generic=norm(name)=="playerprops"
        if not generic and not re.search(r"(?:player\s+)?shots\s+on\s+goal|player\s+shots\b", name, re.I):
            continue
        if re.search(r"alternate|alternative|\balt\b|period", name, re.I):
            continue
        outcomes = market.get("odds") or market.get("outcomes") or market.get("selections") or []
        if not isinstance(outcomes, list):
            continue
        grouped = {}
        for outcome in outcomes:
            if not isinstance(outcome, dict):
                continue
            label = str(outcome.get("name") or outcome.get("label") or outcome.get("selection") or "")
            match=re.fullmatch(r"\s*(.*?)\s*\((Shots on Goal|Shots|SOG)\)\s*",label,re.I)
            if match:
                from providers.nba.nba_live_markets import american, first
                line=first(outcome,"hdp","line","point")
                over,under=american(outcome.get("over")),american(outcome.get("under"))
                if line is not None and 0.5<=line<=12.5 and line%1==0.5 and over is not None and under is not None:
                    grouped[(norm(match[1]),line)]={"player_name":match[1].strip(),"game_id":game_id,"prop_type":"shots_on_goal","line":line,"bookmaker":book,"over_odds":over,"under_odds":under}
                continue
            if generic:continue
            direction = re.search(r"\b(over|under)\b", label, re.I)
            if not direction:
                continue
            player = str(outcome.get("player") or outcome.get("playerName") or outcome.get("participant") or "").strip()
            if isinstance(outcome.get("player"), dict):
                player = str(outcome["player"].get("name") or "")
            if not player:
                player = re.sub(r"\b(?:over|under)\b.*", "", label, flags=re.I).strip(" -:")
            line = outcome.get("line", outcome.get("point", outcome.get("handicap")))
            if line is None:
                match = re.search(r"\b(?:over|under)\s*([0-9]+(?:\.[0-9]+)?)", label, re.I)
                line = match.group(1) if match else None
            try:
                line = float(line)
            except (ValueError, TypeError):
                continue
            price = outcome.get("price", outcome.get("odds"))
            from providers.nba.nba_live_markets import american
            price = american(price)
            if not player or not 0.5 <= line <= 12.5 or line % 1 != 0.5 or price is None:
                continue
            grouped.setdefault((norm(player), line), {"player_name": player, "game_id": game_id,
                "prop_type": "shots_on_goal", "line": line, "bookmaker": book})[direction.group(1).lower() + "_odds"] = price
        rows.extend(row for row in grouped.values() if row.get("over_odds") is not None and row.get("under_odds") is not None)
    return rows


def parse_goal_props(markets, game_id, book):
    """Accept explicit anytime scorer or over 0.5 player goals only."""
    from providers.nba.nba_live_markets import american
    grouped = {}
    for market in markets:
        if not isinstance(market, dict):
            continue
        name = norm(market.get("name") or market.get("market"))
        if name not in ("anytimegoalscorer", "anytimegoalscorers", "anytimegoal", "playergoals", "playerprops"):
            continue
        for row in market.get("odds") or market.get("outcomes") or market.get("selections") or []:
            if not isinstance(row, dict):
                continue
            label = str(row.get("label") or row.get("name") or "").strip()
            line = row.get("hdp", row.get("line", row.get("point")))
            try:
                line = float(line) if line is not None else None
            except (ValueError, TypeError):
                continue
            if name in ("playerprops", "playergoals"):
                match = re.fullmatch(r"(.*?)\s*\((?:Goals|Player Goals)\)", label, re.I)
                if line != .5 or (name == "playerprops" and not match):
                    continue
                if match:
                    label = match[1].strip()
                price = american(row.get("over"))
            else:
                if line is not None and line != .5:
                    continue
                price = american(row.get("over", row.get("yes", row.get("odds", row.get("price")))))
            if not label or price is None or abs(price) < 100:
                continue
            grouped.setdefault(norm(label), []).append({"game_id": game_id, "player_name": label,
                "prop_type": "anytime_goal", "line": .5, "yes_odds": price, "bookmaker": book})
    return [rows[0] for rows in grouped.values() if len({r["yes_odds"] for r in rows}) == 1]


def build_nhl_live_markets():
    key = os.getenv("ODDS_API_IO_KEY")
    if not key:
        print("NHL sportsbook markets: ODDS_API_IO_KEY missing; retaining previous files", flush=True)
        return
    books = configured_books("NHL_ODDS_BOOKMAKERS")
    # Provider's canonical NHL league is usa-nhl. Do not silently substitute another league.
    try:
        events = get_events(key, os.getenv("NHL_ODDS_LEAGUE", "usa-nhl"))
        if not isinstance(events, list):
            raise ValueError("Invalid NHL event response")
    except Exception as exc:
        print(f"NHL sportsbook events unavailable: {exc}", flush=True)
        return
    for subdir in ("", "next"):
        slate_file = DATA / subdir / "slate.json"
        if not slate_file.exists():
            print(f"NHL sportsbook slate missing: {slate_file}", flush=True)
            continue
        slate = json.loads(slate_file.read_text(encoding="utf-8"))
        games = slate.get("games", [])
        matched = {(g["away"],g["home"]):g for g in games}
        targets = []
        for event in events:
            if not isinstance(event,dict):
                continue
            away,home = event_teams(event)
            eid = event.get("id") or event.get("eventId")
            if eid and (away,home) in matched:
                targets.append((eid,matched[(away,home)]))
        if not targets:
            print(f"NHL {subdir or 'current'}: no matching pending sportsbook events; retaining existing file", flush=True)
            continue
        def single(event_id):
            return api_get("odds", {"apiKey":key,"eventId":event_id,"bookmakers":",".join(books)})
        def multi(event_ids):
            return api_get("odds/multi", {"apiKey":key,"eventIds":",".join(event_ids),"bookmakers":",".join(books)})
        try:
            odds = fetch_many([eid for eid,_ in targets],single,multi,workers=3)
        except Exception as exc:
            print(f"NHL odds fetch failed: {exc}",flush=True)
            continue
        output = []
        player_props = []
        for eid, game in targets:
            raw = odds.get(str(eid))
            if not isinstance(raw,dict):
                continue
            if "bookmakers" not in raw and isinstance(raw.get("data"),dict):
                raw=raw["data"]
            entries=bookmaker_items(raw, books)
            full={}
            periods={}
            for book in books:
                found=next(((name, markets) for name,markets in entries if norm(name)==norm(book)),None)
                if found:
                    player_props.extend(parse_shots_props(found[1], game["game_id"], found[0]))
                    player_props.extend(parse_goal_props(found[1], game["game_id"], found[0]))
                    converted=hockey_markets(found[1])
                    parsed,partial=parse_team(found[0],converted)
                    recognized=[m.get("name") for m in converted if isinstance(m,dict) and re.match(r"^Q[123] ",str(m.get("name","")))]
                    print(f"NHL period markets {game['away']} @ {game['home']} {book}: {len(recognized)} recognized, parsed {list(partial)}",flush=True)
                    full=merge_market(full,validate_nhl_market(parsed))
                    for label,market in partial.items():
                        label={"Q1":"1st Period","Q2":"2nd Period","Q3":"3rd Period"}.get(label,label)
                        periods[label]=merge_market(periods.get(label),validate_nhl_market(market, period=True))
            if any(full.get(k) for k in ("moneyline","spread","total","team_totals")) or any(any(m.get(k) for k in ("moneyline","spread","total","team_totals")) for m in periods.values()):
                print(f"NHL {game['away']} @ {game['home']}: parsed periods {list(periods)}",flush=True)
                output.append({"game_id":game["game_id"],"away_team":game["away"],"home_team":game["home"],
                    "event_id":eid,"full_game":full,"periods":periods})
        if not output:
            print(f"NHL {subdir or 'current'}: provider returned no recognized markets; retaining existing file",flush=True)
            continue
        payload={"generated_at":datetime.now(timezone.utc).isoformat(),"games":output}
        for folder in (DATA / subdir,WEB / subdir):
            folder.mkdir(parents=True,exist_ok=True)
            (folder/"live_team_markets.json").write_text(json.dumps(payload,indent=2),encoding="utf-8")
        # Publish only genuine two-sided sportsbook quotes. An empty result
        # explicitly represents unavailable player markets for this slate.
        prop_payload = {"generated_at": payload["generated_at"], "props": player_props}
        for folder in (DATA / subdir, WEB / subdir):
            (folder / "player_prop_markets.json").write_text(json.dumps(prop_payload, indent=2), encoding="utf-8")
        print(f"NHL {subdir or 'current'} sportsbook markets: {len(output)} games matched",flush=True)

if __name__=="__main__":
    build_nhl_live_markets()
