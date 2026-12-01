"""UFC feed validation and publishing utilities.

No probabilities are generated without a fitted, validated model.
The feed contract deliberately distinguishes missing markets from zero prices.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path("data/processed/ufc")
WEB = Path("../alpha-wagerz-web/public/data/ufc")

def validate_probabilities(fight):
    for field in ("win_probability_a", "win_probability_b"):
        p = fight.get(field)
        if p is not None and (not isinstance(p, (int, float)) or isinstance(p, bool) or not 0 <= p <= 1):
            raise ValueError(f"Invalid {field}")
    a, b = (fight.get("win_probability_a"), fight.get("win_probability_b"))
    if a is not None and b is not None and abs(a + b - 1) > 0.001:
        raise ValueError("Win probabilities must sum to one")
    if (a is None) != (b is None):
        raise ValueError("Win probabilities require both sides")
    methods = fight.get("method_probabilities")
    if methods:
        if a is None or b is None or not isinstance(methods, dict):
            raise ValueError("Methods require paired win probabilities")
        expected = {fight["fighter_"+side]+" by "+method
                    for side in ("a","b") for method in ("KO/TKO","Submission","Decision")}
        if set(methods) != expected:
            raise ValueError("UFC method probabilities require all six fight outcomes")
        if any(not isinstance(p,(int,float)) or isinstance(p,bool) or not 0<=p<=1 for p in methods.values()):
            raise ValueError("Invalid UFC method probability")
        for side, probability in (("a",a),("b",b)):
            total=sum(methods[fight["fighter_"+side]+" by "+m] for m in ("KO/TKO","Submission","Decision"))
            if abs(total-probability)>0.001:
                raise ValueError("UFC method probabilities must sum to fighter win probability")
    if fight.get("status") in ("cancelled", "withdrawn") and (a is not None or b is not None):
        raise ValueError("Withdrawn/cancelled fights cannot carry active projections")

def publish_verified_feed(source: Path, destination: Path = WEB) -> None:
    """Validate externally collected fight data before making it public."""
    payload = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("events"), list):
        raise ValueError("UFC feed must contain an events array")
    ids = set()
    for event in payload["events"]:
        if not isinstance(event, dict) or not event.get("id") or not event.get("date"):
            raise ValueError("UFC event requires id and date")
        datetime.fromisoformat(str(event["date"]).replace("Z", "+00:00"))
        for fight in event.get("fights", []):
            if not isinstance(fight, dict) or not fight.get("id"):
                raise ValueError("UFC fight requires stable id")
            if fight["id"] in ids:
                raise ValueError("Duplicate UFC fight id")
            ids.add(fight["id"])
            if not fight.get("fighter_a") or not fight.get("fighter_b"):
                raise ValueError("UFC fight requires both confirmed fighters")
            validate_probabilities(fight)
            scopes = fight.get("analysis_scopes")
            if scopes is not None:
                if not isinstance(scopes,dict) or set(scopes)!={"career","ufc"}:
                    raise ValueError("UFC analysis must include both scopes")
                for scope in scopes.values():
                    if not isinstance(scope,dict):
                        raise ValueError("Invalid UFC analysis scope")
                    validate_probabilities({**scope, "fighter_a":fight["fighter_a"],
                                            "fighter_b":fight["fighter_b"], "status":fight.get("status")})
    destination.mkdir(parents=True, exist_ok=True)
    output = destination / "events.json"
    output.write_text(json.dumps({"updated_at": datetime.now(timezone.utc).isoformat(), "events": payload["events"]}, indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("verified_feed", type=Path)
    args = parser.parse_args()
    publish_verified_feed(args.verified_feed)
