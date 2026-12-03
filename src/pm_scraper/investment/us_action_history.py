"""Verify encrypted US corporate records and preserve unresolved share effects."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from zipfile import ZipFile

from .envelope import decrypt_payload, envelope_limit
from .massive_actions import DOMAIN, EVENT_DATES, MAX_PAGES
from .massive_archive import MAX_PACKET_BYTES, MAX_SESSION_BYTES, page_cursor
from .portfolio import number
from .us_weekly_reversal import ShareEffect


@dataclass(frozen=True)
class ActionHistory:
    start: date
    end: date
    events: dict[tuple[date, str], list[dict]]

    def close_interval(self, previous: date, current: date, ticker: str) -> ShareEffect:
        if not self.start <= previous < current <= self.end:
            raise ValueError('US corporate-action coverage is missing for the close interval')
        day = previous + timedelta(days=1)
        while day < current:
            if self.events.get((day, ticker)):
                raise ValueError('Non-session corporate event needs an effective trading-date review')
            day += timedelta(days=1)
        return self.effect(current, ticker)

    def effect(self, day: date, ticker: str) -> ShareEffect:
        if not self.start <= day <= self.end:
            raise ValueError('US corporate-action coverage is missing for the requested day')
        rows = self.events.get((day, ticker), [])
        splits = [row for row in rows if 'execution_date' in row]
        cash = [row for row in rows if 'ex_dividend_date' in row]
        if len(splits) > 1 or (splits and cash):
            raise ValueError('Overlapping share and cash effects need issuer review')
        if splits:
            row, = splits
            ratio = number(row['split_to'], above_zero=True) / number(row['split_from'], above_zero=True)
            return ShareEffect(ratio, Decimal(0))
        total = Decimal(0)
        for row in cash:
            declared = row.get('declaration_date')
            paid = row.get('pay_date')
            if (row.get('currency') != 'USD' or not declared or not paid
                    or not date.fromisoformat(declared) < day <= date.fromisoformat(paid)):
                raise ValueError('Unverified currency, declaration or payment date for US cash distribution')
            total += number(row['cash_amount'])
        return ShareEffect(Decimal(1), total)


def load_actions(path: Path, key: bytes, start: date, end: date) -> ActionHistory:
    with path.open('rb') as stream:
        encrypted = stream.read(envelope_limit(DOMAIN, MAX_PACKET_BYTES) + 1)
    with ZipFile(BytesIO(decrypt_payload(encrypted, key, DOMAIN, MAX_PACKET_BYTES))) as archive:
        members = archive.infolist()
        names = {member.filename for member in members}
        if (len(members) != len(names) or len(members) > 2 * MAX_PAGES + 1
                or any(member.file_size > MAX_SESSION_BYTES for member in members)):
            raise ValueError('Malformed corporate action archive')
        manifest = json.loads(archive.read('manifest.json'))
        first, last = (date.fromisoformat(manifest[field]) for field in ('from', 'through'))
        if not first <= start <= end <= last:
            raise ValueError('Corporate archive does not cover the requested date range')
        sources = manifest['sources']
        if (len(sources) + 1 != len(names)
                or {source['file'] for source in sources} | {'manifest.json'} != names):
            raise ValueError('Corporate action archive does not match its manifest')
        events = defaultdict(list)
        for kind, field in EVENT_DATES.items():
            path = f'/stocks/v1/{kind}'
            pages = [source for source in sources if source['path'] == path]
            if not 1 <= len(pages) <= MAX_PAGES:
                raise ValueError('Missing corporate action source or page')
            for day, row in reviewed_pages(archive, pages, kind, field, first, last):
                events[(day, row['ticker'])].append(row)
        if any(source['path'] not in {f'/stocks/v1/{kind}' for kind in EVENT_DATES} for source in sources):
            raise ValueError('Unexpected corporate action source')
    return ActionHistory(first, last, dict(events))


def reviewed_pages(archive, pages, kind, field, first, last):
    seen, cursors = set(), set()
    filters = {f'{field}.gte': str(first), f'{field}.lte': str(last),
               'sort': f'{field}.asc', 'limit': '5000'}
    for index, record in enumerate(pages, start=1):
        body = archive.read(record['file'])
        observed = datetime.fromisoformat(record['fetched_at'])
        if (record['file'] != f'{kind}-{index:02d}.json' or record['filters'] != filters
                or observed.utcoffset() is None or observed.date() < last
                or sha256(body).hexdigest() != record['sha256']):
            raise ValueError('Corporate action page does not match its capture evidence')
        report = json.loads(body, parse_float=Decimal)
        rows = report['results']
        if report['status'] != 'OK' or not isinstance(rows, list) or not rows:
            raise ValueError('Empty or malformed corporate action page')
        for row in rows:
            day = date.fromisoformat(row[field])
            if not first <= day <= last or not row.get('id') or row['id'] in seen or not row.get('ticker'):
                raise ValueError('Invalid or overlapping corporate event')
            seen.add(row['id'])
            yield day, row
        url = report.get('next_url')
        if bool(url) != (index < len(pages)):
            raise ValueError('Corporate action source pagination is incomplete')
        if url:
            cursor = page_cursor(url, record['path'])
            if cursor in cursors:
                raise ValueError('Corporate action source repeats a page cursor')
            cursors.add(cursor)
