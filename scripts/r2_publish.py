"""Phase 3 transport primitives; activation is separate from workflow migration."""
import argparse
import json
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import urlparse
from scripts.r2_seed import BUCKET, digest, put_immutable, reject_constant

SPORTS = ("nba", "nfl", "nhl", "mlb", "ufc", "wnba", "mls",
          "ncaa-basketball", "ncaa-football", "ncaa-baseball",
          "international-baseball", "international-soccer", "international-basketball", "international-boxing", "international-hockey")
MLB = {"all_games.json", "weather.json", "rankings.json", "hr_targets.json",
       "game_projections.json", "market_lines.json", "injury_report.json"}
MLB |= {"tomorrow/" + x for x in ("all_games.json", "weather.json",
          "rankings.json", "game_projections.json", "market_lines.json")}


def owns(sport, key):
    if sport not in SPORTS or not re.fullmatch(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*\.json", key):
        return False
    if any(p in (".", "..") for p in key.split("/")):
        return False
    if key.startswith("previous/" + sport + "/"):
        return True
    if sport == "mlb":
        return key in MLB
    prefix = sport.replace("-", "/", 1) if sport.startswith(("ncaa-", "international-")) else sport
    return key.startswith(prefix + "/")


def read(client, key):
    body = client.get_object(Bucket=BUCKET, Key=key)["Body"]
    try:
        return body.read()
    finally:
        body.close()


def current(client, sport):
    from botocore.exceptions import ClientError
    try:
        response = client.get_object(Bucket=BUCKET, Key=f"live/{sport}/manifest.json")
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in ("NoSuchKey", "404"):
            return None, None
        raise
    body = response["Body"]
    try:
        manifest = json.loads(body.read(), parse_constant=reject_constant)
    finally:
        body.close()
    if manifest["version"] != 1 or manifest["sport"] != sport or not manifest["files"]:
        raise ValueError("Invalid live manifest")
    for key, entry in manifest["files"].items():
        if not owns(sport, key) or not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"]):
            raise ValueError("Invalid manifest entry")
        if entry["key"] != f"objects/{sport}/{entry['sha256']}/{key}" or type(entry["bytes"]) is not int or entry["bytes"] <= 0:
            raise ValueError("Invalid object reference")
    return manifest, response["ETag"]


def restore(client, root, sport):
    manifest, etag = current(client, sport)
    if manifest is None:
        return
    root = Path(root).resolve()
    with tempfile.TemporaryDirectory(dir=root.parent) as tmp:
        stage = Path(tmp)
        for key, entry in manifest["files"].items():
            data = read(client, entry["key"])
            if len(data) != entry["bytes"] or digest(data) != entry["sha256"]:
                raise ValueError("Corrupt R2 object: " + key)
            json.loads(data, parse_constant=reject_constant)
            target = stage / key
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        for key in manifest["files"]:
            target = root / key
            if not target.resolve().is_relative_to(root):
                raise ValueError("Unsafe restoration path")
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(stage / key, target)


def publish(client, root, sport):
    root = Path(root).resolve()
    previous, etag = current(client, sport)
    files = {}
    for path in sorted(root.rglob("*.json")):
        key = path.relative_to(root).as_posix()
        if not owns(sport, key):
            continue
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise ValueError("Unsafe data path")
        data = path.read_bytes()
        json.loads(data, parse_constant=reject_constant)
        sha = digest(data)
        files[key] = {"key": f"objects/{sport}/{sha}/{key}", "bytes": len(data), "sha256": sha}
    if not files or not any(not k.startswith("previous/") for k in files):
        raise ValueError("Missing sport feeds")
    if previous and not set(previous["files"]).issubset(files):
        raise ValueError("Refusing to remove previously published files")
    for key, entry in files.items():
        data = (root / key).read_bytes()
        if digest(data) != entry["sha256"]:
            raise ValueError("Data changed during publication")
        if not previous or previous["files"].get(key) != entry:
            put_immutable(client, entry["key"], data)
    manifest = {"version": 1, "sport": sport, "files": files}
    raw = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    put_immutable(client, f"manifests/{sport}/{digest(raw)}.json", raw)
    condition = {"IfMatch": etag} if etag else {"IfNoneMatch": "*"}
    client.put_object(Bucket=BUCKET, Key=f"live/{sport}/manifest.json", Body=raw,
                      ContentType="application/json", **condition)
    print(f"Published {sport}: {len(files)} verified files")


def main():
    import boto3
    from botocore.config import Config
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("restore", "publish"))
    parser.add_argument("sport", choices=SPORTS)
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    endpoint = os.environ["R2_DATA_ENDPOINT_URL"].strip().rstrip("/")
    if not re.fullmatch(r"https://[a-fA-F0-9]{32}\.r2\.cloudflarestorage\.com", endpoint):
        raise ValueError("Invalid R2 endpoint")
    client = boto3.client("s3", endpoint_url=endpoint, region_name="auto",
        aws_access_key_id=os.environ["R2_DATA_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["R2_DATA_SECRET_ACCESS_KEY"],
        config=Config(s3={"addressing_style": "path"}, retries={"mode": "standard", "max_attempts": 5},
                      request_checksum_calculation="when_required", response_checksum_validation="when_required"))
    (restore if args.action == "restore" else publish)(client, args.root, args.sport)


if __name__ == "__main__":
    main()
