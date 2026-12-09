"""Seed an immutable, verified website data snapshot into the private R2 data bucket.
No deletion, production pointer updates, or Statcast access. Run from a website checkout.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from urllib.parse import urlparse

BUCKET = 'alpha-wagerz-data'


def reject_constant(value):
    raise ValueError(f'Non-finite JSON: {value}')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def collect(root):
    root = Path(root).resolve()
    paths = subprocess.check_output(['git', '-C', str(root), 'ls-files', '-z', '--', 'public/data']).split(b'\0')
    files = []
    for raw in paths:
        if not raw:
            continue
        rel = raw.decode('utf-8')
        path = root / rel
        if path.suffix != '.json' or path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root / 'public/data'):
            raise ValueError(f'Unexpected data file: {rel}')
        key = path.relative_to(root / 'public/data').as_posix()
        content = path.read_bytes()
        json.loads(content, parse_constant=reject_constant)
        files.append((key, path, len(content), digest(content)))
    if not files:
        raise ValueError('No tracked website JSON files found')
    return sorted(files)


def verify(client, key, expected_size, expected_hash):
    result = client.get_object(Bucket=BUCKET, Key=key)
    stream = result['Body']
    h = hashlib.sha256()
    size = 0
    try:
        for chunk in stream.iter_chunks(chunk_size=1024 * 1024):
            if chunk:
                size += len(chunk)
                h.update(chunk)
    finally:
        stream.close()
    if size != expected_size or h.hexdigest() != expected_hash:
        raise ValueError(f'R2 verification failed: {key}')


def put_immutable(client, key, data):
    from botocore.exceptions import ClientError
    sha = digest(data)
    try:
        client.put_object(Bucket=BUCKET, Key=key, Body=data, ContentType='application/json',
                          Metadata={'sha256': sha}, IfNoneMatch='*')
    except ClientError as exc:
        if exc.response.get('ResponseMetadata', {}).get('HTTPStatusCode') != 412:
            raise
        # An existing object is acceptable only if its actual bytes match.
    verify(client, key, len(data), sha)


def seed(client, root, sha):
    if not re.fullmatch(r'[0-9a-f]{40}', sha):
        raise ValueError('Expected full website commit SHA')
    actual = subprocess.check_output(['git', '-C', str(root), 'rev-parse', 'HEAD'], text=True).strip()
    if actual != sha:
        raise ValueError('Website checkout changed')
    if subprocess.check_output(['git','-C',str(root),'status','--porcelain','--','public/data']):
        raise ValueError('Website data checkout is not clean')
    files = collect(root)
    prefix = f'snapshots/{sha}'
    manifest = {'version': 1, 'website_commit': sha, 'files': {}}
    for key, path, size, hash_ in files:
        data = path.read_bytes()
        if len(data) != size or digest(data) != hash_:
            raise ValueError(f'Local data changed: {key}')
        object_key = f'{prefix}/data/{key}'
        put_immutable(client, object_key, data)
        manifest['files'][key] = {'key': object_key, 'bytes': size, 'sha256': hash_}
    # Only publish the manifest once every object has been read back and verified.
    raw = json.dumps(manifest, sort_keys=True, separators=(',', ':')).encode()
    put_immutable(client, f'{prefix}/manifest.json', raw)
    print(f'Verified {len(files)} files, {sum(f[2] for f in files):,} bytes; snapshot {prefix}/manifest.json')
    return manifest


def main():
    import boto3
    from botocore.config import Config
    parser = argparse.ArgumentParser()
    parser.add_argument('website', type=Path)
    parser.add_argument('--verify-only', action='store_true', help='Validate local data without connecting to R2')
    args = parser.parse_args()
    if args.verify_only:
        files = collect(args.website)
        print(f'Validated {len(files)} tracked JSON files; {sum(f[2] for f in files):,} bytes')
        return
    endpoint = os.environ['R2_DATA_ENDPOINT_URL'].strip().rstrip('/')
    u = urlparse(endpoint)
    if u.scheme != 'https' or not re.fullmatch(r'[a-fA-F0-9]{32}\.r2\.cloudflarestorage\.com', u.netloc) or u.path or u.params or u.query or u.fragment:
        raise ValueError('Expected the account-level R2 S3 endpoint')
    client = boto3.client('s3', endpoint_url=endpoint, region_name='auto',
        aws_access_key_id=os.environ['R2_DATA_ACCESS_KEY_ID'],
        aws_secret_access_key=os.environ['R2_DATA_SECRET_ACCESS_KEY'],
        config=Config(s3={'addressing_style':'path'}, retries={'mode':'standard','max_attempts':5}, request_checksum_calculation='when_required', response_checksum_validation='when_required'))
    sha = subprocess.check_output(['git','-C',str(args.website),'rev-parse','HEAD'],text=True).strip()
    seed(client, args.website, sha)


if __name__ == '__main__':
    main()
