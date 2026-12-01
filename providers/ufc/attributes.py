"""UFC physical attributes and official ranking snapshots. No inferred injury labels."""
import csv
import io
import re
from datetime import datetime, timezone
from urllib.parse import urljoin
from providers.ufc.collect import CACHE, read, write, soup, identifier
import requests

ATTR_URL = "https://raw.githubusercontent.com/Greco1899/scrape_ufc_stats/main/ufc_fighter_tott.csv"
RANK_URL = "https://www.ufc.com/rankings"

def physical():
    path = CACHE / "physical_v2.json"
    old = read(path, {})
    fallback = old or read(CACHE / "physical.json", {})
    try:
        stamp = datetime.fromisoformat(old.get("updated_at", ""))
        if (datetime.now(timezone.utc)-stamp).days < 7:
            return old["fighters"]
    except (ValueError, KeyError, TypeError):
        pass
    try:
        response = requests.get(ATTR_URL, timeout=(4, 10))
        response.raise_for_status()
        result = {}
        for row in csv.DictReader(io.StringIO(response.text)):
            if not row.get("URL") or not row.get("FIGHTER"):
                continue
            h = re.fullmatch(r"(\d+)'\s*(\d+)\s*\"?", row.get("HEIGHT","").strip())
            reach = re.match(r"^(\d+(?:\.\d+)?)\s*\"", row.get("REACH",""))
            try:
                dob = datetime.strptime(row.get("DOB",""), "%b %d, %Y").date().isoformat()
            except ValueError:
                dob = None
            result[identifier(row["URL"])] = {
                "name": row["FIGHTER"].strip(),
                "height_in": int(h[1])*12+int(h[2]) if h else None,
                "reach_in": float(reach[1]) if reach else None,
                "dob":dob, "stance":row.get("STANCE") or None,
            }
        if len(result)<500:
            raise ValueError("Incomplete physical attribute snapshot")
        write(path, {"updated_at":datetime.now(timezone.utc).isoformat(),"fighters":result,"source":ATTR_URL})
        return result
    except (requests.RequestException, ValueError, KeyError) as exc:
        print("UFC physical data unavailable:",type(exc).__name__,flush=True)
        return fallback.get("fighters",{})

def official_rankings():
    """Read official division tables. Never substitute Alpha ratings."""
    page = soup(RANK_URL)
    result = []
    for group in page.select(".view-grouping"):
        title = group.select_one(".view-grouping-header")
        if not title:
            continue
        division = title.get_text(" ",strip=True)
        if not division:
            continue
        champion = group.select_one(".rankings--athlete--champion h5 a, .rankings--athlete--champion a[href*='/athlete/']")
        if champion:
            result.append({"division":division,"rank":0,"name":champion.get_text(" ",strip=True),
                           "url":urljoin(RANK_URL,champion["href"])})
        for tr in group.select("table tbody tr"):
            cells = tr.find_all("td")
            link = tr.select_one("a[href*='/athlete/']")
            if not cells or not link:
                continue
            match = re.match(r"^\s*(\d+)\b",cells[0].get_text(" ",strip=True))
            if match:
                result.append({"division":division,"rank":int(match[1]),"name":link.get_text(" ",strip=True),
                               "url":urljoin(RANK_URL,link["href"])})
    unique = {(r["division"],r["rank"],r["name"]):r for r in result if r["name"]}
    if len(unique)<30 or len({r["division"] for r in unique.values()})<4:
        raise ValueError("Official UFC ranking markup incomplete")
    return {"updated_at":datetime.now(timezone.utc).isoformat(),"source":RANK_URL,"rankings":list(unique.values())}
