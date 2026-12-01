"""Daily UFC feed generation. No previous prices are reused as live quotes."""
from datetime import datetime, timezone
from pathlib import Path
from providers.ufc.collect import CACHE, ROOT, WEB, collect_history, collect_upcoming, reconcile, read, write
from providers.ufc.model import fit, fighter_rows, project
from providers.ufc.feed import publish_verified_feed


def run():
    history, collected, total = collect_history()
    cards = collect_upcoming()
    fighters, weights, diagnostics = fit(history)
    diagnostics.update(history_events=collected, source_events=total)
    previous = read(WEB / "events.json", {}).get("events", [])
    changes = reconcile(previous, cards)
    rows = fighter_rows(fighters)
    lookup = {p["id"]:p for p in rows}
    for event in cards:
        for fight in event["fights"]:
            project(fight, fighters, weights)
            fight["comparison"] = [lookup.get(fight["fighter_"+side+"_id"]) for side in ("a","b")]
    from providers.ufc.markets import markets
    try:
        quotes = markets(cards)
    except Exception as exc:
        print("UFC live odds unavailable:", type(exc).__name__, flush=True)
        quotes = {}
    now = datetime.now(timezone.utc).isoformat()
    for event in cards:
        for fight in event["fights"]:
            fight["markets"] = quotes.get(fight["id"], [])
    for index, directory in ((0, WEB), (1, WEB / "next")):
        slate = cards[index]["fights"] if len(cards) > index else []
        games = [{"game_id": f["id"], "away_team": f["fighter_a"], "home_team": f["fighter_b"],
                  "date": f["date"], "status": f["status"]} for f in slate]
        market_rows = [{"game_id": f["id"], "away_team": f["fighter_a"], "home_team": f["fighter_b"],
                        "quotes": f["markets"]} for f in slate]
        write(directory / "game_projections.json", {"updated_at":now,"games":games})
        write(directory / "market.json", {"updated_at":now,"games":market_rows})
    payload = {"updated_at":now,"events":cards,"model":diagnostics}
    write(ROOT / "events.json", payload)
    # Validate before publishing any of the new slate files.
    publish_verified_feed(ROOT / "events.json", WEB)
    write(WEB / "fighters.json", {"updated_at":now,"fighters":rows})
    write(WEB / "rankings.json", {"updated_at":now,"rankings":[p for p in rows if p["wins"]+p["losses"]>=3],
          "source":"Alpha Elo ratings; not official UFC rankings"})
    write(WEB / "changes.json", {"updated_at":now,"changes":changes})
    write(WEB / "model_status.json", diagnostics)
    print("UFC updated:",collected,"of",total,"historical events;",len(cards),"upcoming events;",diagnostics,flush=True)


if __name__ == "__main__":
    run()
