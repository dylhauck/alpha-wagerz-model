"""Discover senior international ice hockey competitions from the provider."""
import re
from providers.international_baseball import get, rows
from providers.international_competitions import excluded_age_or_amateur, competition_name

def eligible(row):
    if not isinstance(row, dict) or not row.get("slug") or not row.get("name"):
        return False
    for key in ("slug", "name"):
        value = str(row[key]).lower()
        if excluded_age_or_amateur(re.sub(r"[_-]", " ", value)):
            return False
        compact = re.sub(r"[^a-z0-9]", "", value)
        if any(x in compact for x in ("virtual", "esport", "simulated", "ehockey", "fieldhockey", "rollerhockey", "floorball")):
            return False
        if re.search(r"(?:^|[^a-z0-9])(?:nhl|ahl|echl|pwhl|ncaa)(?:$|[^a-z0-9])", value):
            return False
    return True

def discover_leagues():
    catalog = rows(get("leagues", sport="hockey", all="true"))
    leagues = {r["slug"]: {"name": competition_name(r["name"])} for r in catalog if eligible(r)}
    if not leagues:
        raise RuntimeError("No eligible international hockey competitions in provider catalog")
    return leagues

if __name__ == "__main__":
    for slug, meta in sorted(discover_leagues().items()):
        print(slug, meta["name"], flush=True)
