"""Find exchange notices and reference changes that require outcome review."""
from datetime import date, datetime, timedelta
from hashlib import sha256
import re
from zoneinfo import ZoneInfo

from .calendar import next_session
from .execution_evidence import NEWS_HOST
from .research import timestamp

ISIN = re.compile(r'\b[A-Z]{2}[A-Z0-9]{9}\d\b')
DATE = re.compile(r'\b\d{2}\.\d{2}\.\d{4}\b')
ACTION = re.compile(
    r'dividend|distribution|split|merger|spin[ -]?off|rights issue|capital (?:reduction|increase)'
    r'|delet(?:ion|ing)|delist|suspension|aussetzung|wiederaufnahme|resumption',
    re.IGNORECASE,
)
BERLIN = ZoneInfo('Europe/Berlin')


def collect_leads(snapshots, symbols):
    leads = {}

    def add(day, symbol, kind, source, title):
        identity = '\n'.join((day.isoformat(), symbol or '', kind, source))
        key = sha256(identity.encode()).hexdigest()
        leads[key] = {'id': key, 'date': str(day), 'isin': symbol,
                      'kind': kind, 'source': source, 'title': title}

    previous_date = None
    previous_listings = {}
    for _, snapshot in sorted(snapshots.items()):
        bundle = (snapshot.get('execution_evidence') or {}).get('notices')
        if bundle:
            observed = timestamp(bundle['observed_at'])
            for notice in bundle['notices']:
                title = notice['title']
                source = notice['source']
                published = timestamp(notice['published_at'])
                if (published > observed or not title.startswith('XETR:') or not ACTION.search(title)
                        or not source.startswith(f'https://{NEWS_HOST}/cash-en/Stay-Informed/newsroom/')):
                    continue
                identifiers = set(ISIN.findall(title))
                dates = DATE.findall(title)
                day = published.astimezone(BERLIN).date()
                if len(dates) == 1:
                    try:
                        day = datetime.strptime(dates[0], '%d.%m.%Y').date()
                    except ValueError:
                        pass
                for symbol in sorted(identifiers & symbols) if identifiers else [None]:
                    add(day, symbol, 'notice', source, title)

        source = snapshot.get('listing_source')
        if not source or not snapshot.get('listing_effective_date'):
            continue
        effective = date.fromisoformat(snapshot['listing_effective_date'])
        if previous_date is not None and effective <= previous_date:
            continue
        listings = snapshot['listings']
        for symbol in symbols:
            current = listings.get(symbol)
            previous = previous_listings.get(symbol)
            if previous and previous['active'] and (not current or not current['active']):
                add(effective, symbol, 'listing_change', source, 'Previously active listing is missing or inactive')
            indicator = current.get('cum_ex_indicator') if current else None
            if indicator in {'C', 'E'}:
                expected = next_session('XETR', effective + timedelta(days=indicator == 'C'))
                if expected is not None:
                    add(expected, symbol, 'cum_ex', source, 'Xetra reference flags a capital adjustment or distribution')
            if current and current.get('last_trading_day'):
                last_day = date.fromisoformat(current['last_trading_day'])
                add(last_day, symbol, 'last_trading_day', source, 'Exchange reference lists a final trading date')
        previous_date, previous_listings = effective, listings

    return sorted(leads.values(), key=lambda row: (row['date'], row['id']))
