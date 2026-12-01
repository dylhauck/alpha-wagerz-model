"""Daily UFC feed generation. No previous prices are reused as live quotes."""
from datetime import datetime, timezone
from pathlib import Path
from providers.ufc.collect import CACHE, ROOT, WEB, collect_history, collect_upcoming, reconcile, read, write, repair_comparison_history
from providers.ufc.model import fit, fighter_rows, project, resolve_profiles, bout_gender
from providers.ufc.feed import publish_verified_feed


def run():
    # Historical outages must not prevent publishing a verified upcoming card.
    history_available = True
    try:
        history, collected, total = collect_history()
    except Exception as exc:
        print(f"UFC history unavailable: {type(exc).__name__}: {exc}",flush=True)
        history=read(ROOT / "history.json", [])
        collected=len({f["event_id"] for f in history})
        total=None
        history_available = bool(history)
    from providers.ufc.schedule import fetch_cards, enrich, fallback_cards
    espn=[]
    try:
        espn=fetch_cards()
    except Exception as exc:
        print("UFC schedule cross-check unavailable:",type(exc).__name__,flush=True)
    try:
        cards=collect_upcoming()
    except Exception as exc:
        print("UFCStats schedule unavailable:",type(exc).__name__,flush=True)
        cards=[]
    if cards:
        enrich(cards,espn)
    elif espn:
        cards=fallback_cards(espn,history)
    else:
        raise RuntimeError("No verified UFC upcoming schedule source available")
    if not cards:
        raise RuntimeError("No parseable upcoming UFC cards from either provider")
    cards.sort(key=lambda e:e["date"])
    previous = read(WEB / "events.json", {}).get("events", [])
    # Publish schedule independently before optional model or market work.
    # Never attach old probabilities to a newly collected matchup.
    write(ROOT / "events.json", {"events":cards})
    publish_verified_feed(ROOT / "events.json", WEB)
    print(f"UFC schedule published: {len(cards)} cards, first {cards[0]['date']}",flush=True)
    from providers.ufc.attributes import physical, official_rankings
    from providers.ufc.outcomes import fit_outcomes, project_outcomes
    attributes = physical()
    repair_status = {}
    try:
        repair_status = repair_comparison_history(history, cards)
        print('UFC historical comparison repair:', repair_status, flush=True)
    except Exception as exc:
        print('UFC comparison backfill unavailable:', type(exc).__name__, str(exc), flush=True)
    fighters, weights, diagnostics = fit(history, attributes)
    diagnostics['comparison_history_repair'] = repair_status
    from providers.ufc.methods import fit_methods, project_methods
    method_state, method_status = fit_methods(history)
    diagnostics["method_model"] = method_status
    resolve_profiles(cards, fighters, attributes)
    outcome_state, outcome_status = fit_outcomes(history)
    diagnostics["finish_model"] = outcome_status
    diagnostics.update(history_events=collected, source_events=total)
    changes = reconcile(previous, cards)
    all_rows = fighter_rows(fighters)
    rows = [p for p in all_rows if p["last_fight"] is not None]
    lookup = {p["id"]:p for p in all_rows}
    for p in all_rows:
        if p["last_fight"] is None:
            p.update(wins=0, losses=0, other=0, rating=None, initial_rating=1500.0)
    # Enrich the public comparison rows without altering the training histories.
    from providers.ufc.career_profiles import enrich_profiles
    try:
        diagnostics["profile_coverage"] = enrich_profiles(cards, espn, lookup)
        print("UFC fighter profile coverage:", diagnostics["profile_coverage"], flush=True)
    except Exception as exc:
        print("UFC fighter profile enrichment unavailable:", type(exc).__name__, str(exc), flush=True)
    # New ESPN identities need the same division metadata as UFCStats identities.
    for event in cards:
        for fight in event["fights"]:
            for side in ("a","b"):
                fid=fight["fighter_"+side+"_id"]
                row=lookup.setdefault(fid,{"id":fid,"name":fight["fighter_"+side],
                    "wins":0,"losses":0,"other":0,"rating":None,"stats":{},"physical":{}})
                if not row.get("last_fight"):
                    row["weight_class"]=row.get("weight_class") or fight.get("weight_class")
                    row["gender"]=bout_gender(row["weight_class"])
    from providers.ufc.professional import refresh, project_career, project_career_methods
    career_state = None
    try:
        career_state, diagnostics["professional_mma"] = refresh(cards, history, lookup)
        print("UFC professional MMA coverage:", diagnostics["professional_mma"], flush=True)
    except Exception as exc:
        print("UFC professional history unavailable:", type(exc).__name__, str(exc), flush=True)
    # Even when a full fight-history page is temporarily unavailable, a
    # verified professional record supplies real display metrics. A
    # record-only estimate is not a validated probability or UFC Elo.
    from math import log
    for row in lookup.values():
        rec=row.get("career_record")
        if not rec:continue
        w,l,d=(rec.get(k,0) for k in ("wins","losses","draws"))
        stats=row.setdefault("career_stats",{})
        if w+l+d:
            stats.setdefault("win_rate",w/(w+l+d))
        if row.get("career_rating") is None and w+l:
            p=(w+2)/(w+l+4)
            p=max(.1,min(.9,p))
            row["career_rating"]=round(1500+100*log(p/(1-p)),1)
            row["career_rating_source"]="Verified career record; record-only estimate"
        if row.get("career_rating") is not None:
            row.pop("initial_rating",None)
    from providers.ufc.scopes import attach_ufc_summaries, scope_projections
    scheduled_ids={f["fighter_"+side+"_id"] for e in cards for f in e["fights"]
                   if f["status"]=="scheduled" for side in ("a","b")}
    attach_ufc_summaries(lookup, history, scheduled_ids, history_available and bool(history))
    for event in cards:
        for fight in event["fights"]:
            if fight["status"] == "scheduled":
                project(fight, fighters, weights)
                project_career(fight, career_state, lookup)
                project_methods(fight, method_state)
                project_outcomes(fight, outcome_state)
                project_career_methods(fight, career_state, lookup)
            fight["comparison"] = [lookup.get(fight["fighter_"+side+"_id"]) for side in ("a","b")]
    from providers.ufc.availability import verified_reports, apply_reports
    reports = verified_reports(cards)
    apply_reports(cards,reports)
    try:
        from providers.ufc.markets import markets
        diagnostics["market_coverage"] = {}
        quotes = markets(cards, outcome_state, diagnostics["market_coverage"])
    except Exception as exc:
        diagnostics.setdefault("market_coverage", {})["status"] = "provider_error"
        print("UFC live odds unavailable:", type(exc).__name__, flush=True)
        quotes = {}
    # Independent source: selected Odds-API.io bookmakers may list the UFC
    # fixtures but return no prices. Use ESPN's separate bout-odds feed
    # for missing moneyline/total markets, not historical or guessed odds.
    try:
        from providers.ufc.espn_odds import supplement, supplement_methods
        coverage = diagnostics.setdefault("market_coverage", {})
        quotes = supplement(cards, espn, quotes, coverage)
        quotes = supplement_methods(cards, espn, quotes, coverage)
    except Exception as exc:
        diagnostics.setdefault("market_coverage", {})["espn_fallback_error"] = type(exc).__name__
        print("UFC ESPN odds fallback unavailable:", type(exc).__name__, flush=True)
    market_coverage=diagnostics.setdefault("market_coverage", {})
    market_coverage["combined_quoted_fights"]=sum(bool(q) for q in quotes.values())
    market_coverage["combined_quotes"]=sum(map(len,quotes.values()))
    market_coverage["combined_status"]="ok" if market_coverage["combined_quotes"] else "no_quotes"
    print("UFC combined odds:",market_coverage["combined_quoted_fights"],"fights,",market_coverage["combined_quotes"],"quotes",flush=True)
    # Include current debutants in the fighter directory while retaining the
    # established UFC-only rankings contract.
    directory_rows = rows + [p for p in lookup.values() if not p.get("last_fight") and p.get("career_record")]
    now = datetime.now(timezone.utc).isoformat()
    for event in cards:
        for fight in event["fights"]:
            fight["markets"] = quotes.get(fight["id"], []) if fight["status"] == "scheduled" else []
            if fight["status"] == "scheduled":
                fight["analysis_scopes"] = scope_projections(fight, fighters, weights,
                    method_state, outcome_state, career_state, lookup)
    for index, directory in ((0, WEB), (1, WEB / "next")):
        slate = cards[index]["fights"] if len(cards) > index else []
        games = [{"game_id": f["id"], "away_team": f["fighter_a"], "home_team": f["fighter_b"],
                  "date": f["date"], "status": f["status"]} for f in slate]
        market_rows = [{"game_id": f["id"], "away_team": f["fighter_a"], "home_team": f["fighter_b"],
                        "quotes": f["markets"]} for f in slate]
        write(directory / "game_projections.json", {"updated_at":now,"games":games})
        write(directory / "market.json", {"updated_at":now,"games":market_rows})
    diagnostics["slates"] = [{"event": e["name"], "scheduled": sum(f["status"] == "scheduled" for f in e["fights"]),
        "win_projections": sum(f.get("win_probability_a") is not None for f in e["fights"]),
        "method_projections": sum(bool(f.get("method_probabilities")) for f in e["fights"])} for e in cards]
    payload = {"updated_at":now,"events":cards,"model":diagnostics}
    write(ROOT / "events.json", payload)
    # Validate before publishing any of the new slate files.
    publish_verified_feed(ROOT / "events.json", WEB)
    write(WEB / "fighters.json", {"updated_at":now,"fighters":directory_rows})
    write(WEB / "rankings.json", {"updated_at":now,"rankings":[p for p in rows if p["wins"]+p["losses"]>=3],
          "source":"Alpha Elo ratings; not official UFC rankings"})
    try:
        write(WEB / "official_rankings.json", official_rankings())
    except Exception as exc:
        print("Official UFC rankings unavailable:", type(exc).__name__, flush=True)
    write(WEB / "changes.json", {"updated_at":now,"changes":changes,"confirmed_reports":reports})
    # UFC availability is represented by fight-card changes, not a separate injury feed.
    write(WEB / "model_status.json", diagnostics)
    print("UFC updated:",collected,"of",total,"historical events;",len(cards),"upcoming events;",diagnostics,flush=True)


if __name__ == "__main__":
    run()
