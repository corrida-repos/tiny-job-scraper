"""Seal provider execution minutes for an explicit, fixed set of research orders."""

import argparse
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from time import sleep
from urllib.error import HTTPError

from pm_scraper.actions_runner import key_bytes
from .envelope import decrypt_payload, encrypt_payload, envelope_limit, write_private
from .massive_archive import fetch_session
from .us_session_bars import PARAMS, boundary_path, boundary_start, conservative_print
from .us_weekly_execution import ExecutionPrint
from .us_weekly_plan import load_plan


REQUESTS = b'corrida-us-execution-request-v1'
EXECUTIONS = b'corrida-us-execution-evidence-v1'
MAX_PACKET_BYTES = 8_000_000
MAX_REQUESTS = 130


@dataclass(frozen=True, order=True)
class Window:
    date: date
    ticker: str
    side: str

    def __post_init__(self):
        if not re.fullmatch(r'[A-Z][A-Z0-9.-]{0,15}', self.ticker) or self.side not in {'buy', 'sell'}:
            raise ValueError('Invalid US execution window symbol or side')

    def as_record(self):
        return {'date': str(self.date), 'ticker': self.ticker, 'side': self.side}


def read_private_packet(path: Path, key: bytes, domain: bytes, plan_digest: str) -> dict:
    with path.open('rb') as stream:
        body = stream.read(envelope_limit(domain, MAX_PACKET_BYTES) + 1)
    packet = json.loads(decrypt_payload(body, key, domain, MAX_PACKET_BYTES))
    if packet.get('plan_sha256') != plan_digest or not isinstance(packet.get('rows'), list):
        raise ValueError('US execution packet is not bound to the holdout plan')
    return packet


def window_from(row):
    return Window(date.fromisoformat(row['date']), row['ticker'], row['side'])


def seal_order_windows(plan, windows: set[Window], key: bytes, output: Path) -> None:
    rows = [window.as_record() for window in sorted(windows)]
    if not 1 <= len(rows) <= MAX_REQUESTS or any(not plan.start <= item.date <= plan.end for item in windows):
        raise ValueError('US execution windows exceed the holdout or quota range')
    packet = json.dumps({'plan_sha256': plan.digest, 'rows': rows}).encode()
    write_private(output, encrypt_payload(packet, key, REQUESTS, MAX_PACKET_BYTES))


def observation(window: Window, raw: bytes) -> ExecutionPrint | None:
    report = json.loads(raw, parse_float=Decimal)
    if report.get('status') != 'OK' or report.get('ticker') != window.ticker:
        raise ValueError('US execution evidence is not a successful symbol response')
    if report.get('resultsCount') == 0 and not report.get('results') and not report.get('next_url'):
        return None
    return conservative_print(report, window.ticker, boundary_start(window.date, window.side), window.side)


def archive_execution(plan, request: Path, key: bytes, api_key: str, output: Path) -> int:
    packet = read_private_packet(request, key, REQUESTS, plan.digest)
    windows = [window_from(row) for row in packet['rows']]
    if (not 1 <= len(windows) <= MAX_REQUESTS or sorted(set(windows)) != windows
            or any(not plan.start <= item.date <= plan.end for item in windows)):
        raise ValueError('US execution request windows must be unique, sorted and inside the holdout')
    rows = []
    for window in windows:
        if rows:
            sleep(13)
        path = boundary_path(window.ticker, window.date, window.side)
        raw = fetch_session(api_key, path, PARAMS)
        observation(window, raw)
        rows.append({
            **window.as_record(), 'path': path, 'fetched_at': datetime.now(timezone.utc).isoformat(),
            'sha256': sha256(raw).hexdigest(), 'response': raw.decode('utf-8'),
        })
    payload = json.dumps({'plan_sha256': plan.digest, 'rows': rows}).encode()
    write_private(output, encrypt_payload(payload, key, EXECUTIONS, MAX_PACKET_BYTES))
    return len(rows)


def load_execution(plan, path: Path, key: bytes) -> dict[Window, ExecutionPrint | None]:
    packet = read_private_packet(path, key, EXECUTIONS, plan.digest)
    result = {}
    if not 1 <= len(packet['rows']) <= MAX_REQUESTS:
        raise ValueError('US archived executions exceed packet limits')
    for row in packet['rows']:
        window = window_from(row)
        raw = row['response'].encode('utf-8')
        fetched = datetime.fromisoformat(row['fetched_at'])
        if (window in result or not plan.start <= window.date <= plan.end
                or fetched.utcoffset() is None or fetched.date() <= window.date
                or row['path'] != boundary_path(window.ticker, window.date, window.side)
                or row['sha256'] != sha256(raw).hexdigest()):
            raise ValueError('US execution evidence conflicts with its archived request')
        result[window] = observation(window, raw)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--request', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try:
        plan = load_plan(args.plan)
        key = key_bytes(os.environ['STATE_ENCRYPTION_KEY'])
        count = archive_execution(plan, args.request, key, os.environ['MASSIVE_API_KEY'], args.output)
        load_execution(plan, args.output, key)
    except HTTPError as error:
        print(f'US execution evidence request returned HTTP {error.code}.')
        return 1
    except (ArithmeticError, KeyError, OSError, TypeError, ValueError):
        print('Could not validate or write the US execution evidence archive.')
        return 1
    print(f'Verified and sealed {count} requested US execution windows.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
