"""Build timestamped research references from privately reviewed congressional disclosures."""
import argparse
from datetime import date, timedelta
from hashlib import sha256
import json
from pathlib import Path
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .calendar import next_session
from .envelope import write_private
from .research import timestamp

EASTERN = ZoneInfo('America/New_York')
LEADERSHIP = {
    'house': {'speaker', 'majority_leader', 'minority_leader', 'majority_whip', 'minority_whip'},
    'senate': {'majority_leader', 'minority_leader', 'majority_whip', 'minority_whip'},
}
FILING_HOSTS = {
    'house': {'disclosures-clerk.house.gov'},
    'senate': {'efdsearch.senate.gov'},
}
ROSTER_HOSTS = {
    'house': {'history.house.gov', 'www.house.gov', 'clerk.house.gov'},
    'senate': {'www.senate.gov', 'senate.gov'},
}
US_LISTINGS = {'XNYS', 'XNAS', 'XASE'}
OWNERS = {'self', 'spouse', 'dependent', 'joint', 'undisclosed'}


def source_url(value, hosts=None):
    url = urlsplit(value)
    if (url.scheme != 'https' or not url.hostname or url.username or url.password
            or url.port not in (443, None) or (hosts is not None and url.hostname not in hosts)):
        raise ValueError('A verified HTTPS source is required')
    return value


def reference_events(trades, leadership, cutoff):
    """Emit only reviewed purchases known at cutoff, retaining amendment timing."""
    leaders = {}
    for term in leadership:
        chamber = term['chamber']
        if term['role'] not in LEADERSHIP[chamber]:
            raise ValueError('Unexpected congressional leadership office')
        source_url(term['source'], ROSTER_HOSTS[chamber])
        start = date.fromisoformat(term['start'])
        end = date.fromisoformat(term['end_exclusive'])
        if start >= end:
            raise ValueError('Invalid congressional leadership term')
        leaders.setdefault((chamber, term['bioguide_id']), []).append((start, end, term['role'], term['source']))

    known = {}
    seen = set()
    for row in trades:
        chamber = row['chamber']
        disclosed = timestamp(row['public_at'])
        observed = timestamp(row['observed_at'])
        trade_day = date.fromisoformat(row['trade_date'])
        if row.get('owner') not in OWNERS:
            raise ValueError('Disclosure ownership category is missing or unsupported')
        if trade_day > disclosed.astimezone(EASTERN).date() or observed < disclosed:
            raise ValueError('Disclosure timestamps are inconsistent')
        source_url(row['filing_url'], FILING_HOSTS[chamber])
        if observed > cutoff:
            continue
        key = (chamber, row['bioguide_id'], row['trade_id'])
        revision = (key, disclosed)
        if revision in seen:
            raise ValueError('Ambiguous versions of a disclosed transaction')
        seen.add(revision)
        if key not in known or disclosed > known[key][0]:
            known[key] = (disclosed, observed, trade_day, row)

    events = []
    for (chamber, bioguide_id, trade_id), (disclosed, observed, trade_day, row) in known.items():
        if (row['action'] != 'purchase' or row['asset_type'] != 'common_stock'
                or row.get('fully_paid_cash_equity') is not True or row.get('additional_liability') is not False
                or row['currency'] != 'USD' or row['exchange'] not in US_LISTINGS
                or not re.fullmatch(r'US[A-Z0-9]{9}\d', row['isin'])
                or not re.fullmatch(r'[A-Z][A-Z0-9.-]{0,15}', row['ticker'])):
            continue
        source_url(row['security_source'])
        roles = [(role, source) for start, end, role, source in leaders.get((chamber, bioguide_id), ())
                 if start <= trade_day < end]
        if len(roles) != 1:
            continue
        first = next_session(row['exchange'], observed.astimezone(EASTERN).date() + timedelta(days=1))
        if first is None:
            continue
        role, roster_source = roles[0]
        events.append({'symbol': f"{row['exchange']}:{row['ticker']}", 'isin': row['isin'],
                       'chamber': chamber, 'role': role, 'bioguide_id': bioguide_id, 'trade_id': trade_id,
                       'owner': row['owner'],
                       'filed_trade_date': str(trade_day), 'public_at': disclosed.isoformat(),
                       'known_at': observed.isoformat(), 'first_test_session': str(first),
                       'sources': [roster_source, row['filing_url'], row['security_source']]})
    return sorted(events, key=lambda row: (timestamp(row['known_at']), row['chamber'], row['bioguide_id'], row['trade_id']))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('reviews', type=Path, help='Private JSON with reviewed trades and leadership terms')
    parser.add_argument('--cutoff', required=True, type=timestamp)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    raw = args.reviews.read_bytes()
    data = json.loads(raw)
    events = reference_events(data['trades'], data['leadership'], args.cutoff)
    output = {'purpose': 'research_only', 'cutoff': args.cutoff.isoformat(),
              'input_sha256': sha256(raw).hexdigest(), 'events': events}
    write_private(args.output, (json.dumps(output, indent=2, allow_nan=False) + '\n').encode())


if __name__ == '__main__':
    main()
