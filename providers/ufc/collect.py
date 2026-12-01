"""Collect UFCStats completed results and upcoming cards, with a persistent cache.

Historical snapshots contain source fight IDs and are refreshed by event rather
than re-downloading all completed fights on every daily run.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

BASE = "http://ufcstats.com/statistics/events/"
CACHE = Path("data/cache/ufc")
ROOT = Path("data/processed/ufc")
WEB = Path("../alpha-wagerz-web/public/data/ufc")


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def read(path, default):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def soup(url):
    response = requests.get(url, timeout=(4, 8),
                            headers={"User-Agent": "AlphaWagerz/1.0"})
    response.raise_for_status()
    return BeautifulSoup(response.text, "html.parser")


def identifier(url):
    return url.rstrip("/").rsplit("/", 1)[-1]


def event_index(kind):
    page = soup(BASE + kind + "?page=all")
    if not page.select_one("table.b-statistics__table"):
        raise ValueError("UFCStats event table unavailable")
    result = []
    for row in page.select("tr.b-statistics__table-row"):
        link = row.select_one("a[href*='event-details/']")
        date = row.select_one(".b-statistics__date")
        if not link or not date:
            continue
        parsed = datetime.strptime(date.get_text(strip=True), "%B %d, %Y")
        result.append({"id": identifier(link["href"]), "name": link.get_text(strip=True),
                       "date": parsed.date().isoformat(), "url": link["href"]})
    if kind == "completed" and not result:
        raise ValueError("Empty completed UFC event index")
    return result


def event_fights(event, completed=False):
    page = soup(event["url"])
    table = page.select_one("table.b-fight-details__table")
    if table is None:
        raise ValueError("UFCStats fight table unavailable")
    result = []
    for row in table.select("tr.b-fight-details__table-row"):
        fighters = row.select("a[href*='fighter-details/']")
        cells = row.find_all("td", recursive=False)
        if len(fighters) != 2 or len(cells) < 2:
            continue
        url = row.get("data-link")
        if not url:
            link = row.select_one("a[href*='fight-details/']")
            url = link["href"] if link else None
        names = [f.get_text(strip=True) for f in fighters]
        ids = [identifier(f["href"]) for f in fighters]
        # Upcoming pages may omit a result-detail URL; pair IDs stay stable.
        fight_id = identifier(url) if url and completed else event["id"] + "-" + "-".join(sorted(ids))
        item = {"id": fight_id, "fighter_a": names[0], "fighter_b": names[1],
                "fighter_a_id": ids[0], "fighter_b_id": ids[1],
                "event_id": event["id"], "date": event["date"],
                "status": "completed" if completed else "scheduled"}
        if completed and len(cells) >= 10:
            status = cells[0].get_text(" ", strip=True).lower().split()
            item.update(weight_class=cells[6].get_text(" ", strip=True),
                        method=cells[7].get_text(" ", strip=True),
                        round=cells[8].get_text(strip=True), time=cells[9].get_text(strip=True),
                        winner_id=ids[0] if status in (["win"], ["w"], ["win", "loss"], ["w", "l"]) else None)
            for idx, field in [(2, "knockdowns"), (3, "strikes"), (4, "takedowns"), (5, "submission_attempts")]:
                values = [p.get_text(strip=True) for p in cells[idx].select("p")]
                if len(values) == 2 and all(v.isdigit() for v in values):
                    item[field] = [int(v) for v in values]
        elif not completed and len(cells) >= 7:
            item["weight_class"] = cells[6].get_text(" ", strip=True)
        result.append(item)
    if not result:
        raise ValueError("No parseable fights for " + event["name"])
    return result


def collect_history(limit=24):
    """Bound initial backfill per run; prioritize recent events and resume."""
    cache_path = CACHE / "completed_events.json"
    cached = read(cache_path, {})
    from providers.ufc.bootstrap import bulk_history
    bulk = bulk_history()
    cached = {**cached, **bulk}
    try:
        events = event_index("completed")
    except (requests.RequestException, ValueError):
        if not cached: raise
        events = [{"id": eid} for eid in cached]
    missing = [e for e in events if e["id"] not in cached][:limit]

    def fetch(event):
        try:
            return event["id"], event_fights(event, completed=True)
        except (requests.RequestException, ValueError) as exc:
            print("UFC history unavailable:", event["name"], str(exc), flush=True)
            return event["id"], None

    with ThreadPoolExecutor(max_workers=4) as pool:
        for event_id, fights in pool.map(fetch, missing):
            if fights:
                cached[event_id] = fights
    write(cache_path, cached)
    history = sorted((f for fights in cached.values() for f in fights),
                     key=lambda f: (f["date"], f["id"]))
    write(ROOT / "history.json", history)
    return history, len(cached), len(events)


def collect_upcoming():
    """Reconcile cards from the current source; removed pairs are not active."""
    cards = []
    for event in sorted(event_index("upcoming"), key=lambda e: e["date"])[:4]:
        fights = event_fights(event)
        # UFCStats provides calendar dates, not verified start times.
        cards.append({**event, "date_only": True, "fights": fights})
    return cards


def reconcile(previous, current):
    old = {f["id"]: f for e in previous for f in e.get("fights", [])}
    active = {f["id"] for e in current for f in e["fights"]}
    event_ids = {e["id"] for e in current}
    return [{**f, "status": "removed_from_card", "observed_at": datetime.now(timezone.utc).isoformat()}
            for fid, f in old.items() if fid not in active and f["event_id"] in event_ids]
