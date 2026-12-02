"""One configured Odds-API.io bookmaker list for every sport.
Sport-specific overrides are retained for local development. No account writes.
"""
import os
import re

DEFAULT_BOOKS=("FanDuel","DraftKings","bet365 NJ","BetRivers","Fanatics")

def book_key(value):
    return re.sub(r"[^a-z0-9]","",str(value).lower())

def configured_books(sport_env=None):
    raw=(os.getenv(sport_env,"") if sport_env else "") or os.getenv("ODDS_API_IO_BOOKMAKERS","") or ",".join(DEFAULT_BOOKS)
    known={book_key(b):b for b in DEFAULT_BOOKS}
    values={}
    for b in raw.split(","):
        if b.strip():
            key=book_key(b)
            values.setdefault(key,known.get(key,b.strip()))
    return list(values.values())
