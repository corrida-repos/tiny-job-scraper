"""Seal the ECB reference observations needed by the US holdout calendar."""

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
from urllib.error import HTTPError, URLError
from zipfile import BadZipFile

from pm_scraper.actions_runner import key_bytes
from .calendar import session_bounds, sessions_between
from .ecb_fx import (
    MAX_AGE, SERIES, fetch_published_history, fetch_reference_csv, parse_published_history, parse_references,
)
from .envelope import decrypt_payload, encrypt_payload, envelope_limit, write_private
from .us_weekly_plan import load_plan


DOMAIN = b'corrida-us-holdout-ecb-fx-v1'
MAX_PACKET_BYTES = 4_000_000


def verify_sessions(references, first, last) -> int:
    sessions = tuple(sessions_between('XNYS', first, last))
    if not sessions:
        raise ValueError('No US sessions found for FX coverage')
    for day in sessions:
        opening, closing = session_bounds('XNYS', day)
        references.at(opening)
        references.at(closing)
    return len(sessions)


def collect_fx(plan, key: bytes, path: Path) -> int:
    start = plan.warmup - MAX_AGE
    try:
        raw = fetch_reference_csv(start, plan.end)
        source = 'ecb-data-api'
        references = parse_references(raw, start, plan.end)
    except (TimeoutError, URLError) as error:
        detail = f'HTTP {error.code}' if isinstance(error, HTTPError) else 'transport error'
        print(f'ECB Data API returned {detail}; trying the published ECB history.')
        raw = fetch_published_history()
        source = 'ecb-published-history'
        references = parse_published_history(raw, start, plan.end)
    covered = verify_sessions(references, plan.warmup, plan.end)
    packet = {
        'series': f'EXR.{SERIES}', 'source': source, 'start': str(start), 'through': str(plan.end),
        'plan_sha256': plan.digest, 'fetched_at': datetime.now(timezone.utc).isoformat(),
        'sha256': sha256(raw).hexdigest(), 'csv': raw.decode('utf-8'),
    }
    write_private(path, encrypt_payload(json.dumps(packet, ensure_ascii=False).encode(), key, DOMAIN, MAX_PACKET_BYTES))
    return covered


def load_fx(plan, key: bytes, path: Path):
    with path.open('rb') as stream:
        encrypted = stream.read(envelope_limit(DOMAIN, MAX_PACKET_BYTES) + 1)
    packet = json.loads(decrypt_payload(encrypted, key, DOMAIN, MAX_PACKET_BYTES))
    start = plan.warmup - MAX_AGE
    raw = packet['csv'].encode('utf-8')
    captured = datetime.fromisoformat(packet['fetched_at'])
    if (packet['series'] != f'EXR.{SERIES}' or packet['start'] != str(start)
            or packet['through'] != str(plan.end) or packet['plan_sha256'] != plan.digest
            or packet['sha256'] != sha256(raw).hexdigest()
            or captured.utcoffset() is None or captured.date() <= plan.end):
        raise ValueError('ECB FX evidence does not match the declared US holdout')
    parsers = {'ecb-data-api': parse_references, 'ecb-published-history': parse_published_history}
    references = parsers[packet['source']](raw, start, plan.end)
    verify_sessions(references, plan.warmup, plan.end)
    return references


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try:
        key = key_bytes(os.environ['STATE_ENCRYPTION_KEY'])
        plan = load_plan(args.plan)
        count = collect_fx(plan, key, args.output)
        load_fx(plan, key, args.output)
    except HTTPError as error:
        print(f'ECB reference download returned HTTP {error.code}.')
        return 1
    except (ArithmeticError, BadZipFile, KeyError, OSError, TypeError, ValueError) as error:
        print('Could not validate or seal the US holdout FX references.')
        print(f'Error category: {type(error).__name__}.')
        return 1
    print(f'Verified and sealed ECB FX references for {count} US sessions.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
