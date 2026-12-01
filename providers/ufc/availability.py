"""Explicit source-backed fight changes. Never infer injury from card removal.

An optional reviewed report file is maintained at config/ufc_availability.json.
Rows must cite an official UFC event/news announcement and identify a specific
event and fighter. Expired reports cannot disable a fighter on another slate.
"""
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse
from providers.ufc.collect import read

REPORTS=Path("config/ufc_availability.json")
STATUSES={"withdrawn","injured","cancelled","replaced"}

def verified_reports(cards):
    events={e["id"]:e for e in cards}
    raw=read(REPORTS,[])
    if not isinstance(raw,list):raise ValueError("UFC availability reports must be an array")
    valid=[]
    now=datetime.now(timezone.utc)
    for row in raw:
        if not isinstance(row,dict):continue
        url=urlparse(str(row.get("source","")))
        if url.scheme!="https" or url.hostname not in ("ufc.com","www.ufc.com") or not url.path.startswith(("/news/","/event/")):continue
        if row.get("status") not in STATUSES or row.get("event_id") not in events or not row.get("fighter_id") or not row.get("reason"):continue
        try:
            stamp=datetime.fromisoformat(row["confirmed_at"].replace("Z","+00:00"))
            if stamp.tzinfo is None or stamp>now:continue
        except (TypeError,ValueError,KeyError,AttributeError):continue
        valid.append(row)
    return valid

def apply_reports(cards,reports):
    for event in cards:
        for f in event["fights"]:
            for row in reports:
                if row["event_id"]==event["id"] and row["fighter_id"] in (f["fighter_a_id"],f["fighter_b_id"]):
                    f["status"]=row["status"]
                    f["availability_report"]=row
                    f["win_probability_a"]=f["win_probability_b"]=None
                    f.pop("method_probabilities",None)
                    f.pop("outcomes",None)
                    f["markets"]=[]
    return cards
