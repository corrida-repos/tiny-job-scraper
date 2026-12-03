"""Use dated ECB USD/EUR references without using a rate before its release."""

from bisect import bisect_right
import csv
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from io import BytesIO, StringIO
from urllib.parse import urlencode
from zoneinfo import ZoneInfo
from zipfile import ZipFile

from .portfolio import number
from .transport import read_url


HOST = 'data-api.ecb.europa.eu'
SERIES = 'D.USD.EUR.SP00.A'
HISTORY_HOST = 'www.ecb.europa.eu'
HISTORY_PATH = '/stats/eurofxref/eurofxref-hist.zip'
CENTRAL_EUROPE = ZoneInfo('Europe/Berlin')
# Publication is typically around 16:00 local time. This is a conservative
# eligibility cutoff for a dated reference; it is not an observed timestamp.
REFERENCE_CUTOFF = time(17)
MAX_AGE = timedelta(days=7)


@dataclass(frozen=True)
class UsdEurReferences:
    dates: tuple[date, ...]
    usd_per_eur: tuple[Decimal, ...]

    def at(self, cutoff: datetime) -> Decimal:
        if cutoff.tzinfo is None or cutoff.utcoffset() is None:
            raise ValueError('A timezone-aware ECB rate cutoff is required')
        local = cutoff.astimezone(CENTRAL_EUROPE)
        day = local.date()
        eligible = day if local.time() >= REFERENCE_CUTOFF else day - timedelta(days=1)
        index = bisect_right(self.dates, eligible) - 1
        if index < 0 or day - self.dates[index] > MAX_AGE:
            raise ValueError('Missing or stale published ECB reference rate')
        return self.usd_per_eur[index]


def parse_references(payload: bytes, start: date, end: date) -> UsdEurReferences:
    rows = csv.DictReader(StringIO(payload.decode('utf-8-sig')))
    required = {'KEY', 'TIME_PERIOD', 'OBS_VALUE', 'OBS_STATUS'}
    if not required <= set(rows.fieldnames or []):
        raise ValueError('Unexpected ECB USD/EUR CSV fields')
    rates = {}
    for row in rows:
        day = date.fromisoformat(row['TIME_PERIOD'])
        if (row['KEY'] != f'EXR.{SERIES}' or row['OBS_STATUS'] != 'A'
                or not start <= day <= end or day in rates):
            raise ValueError('Unexpected, duplicate or unverified ECB reference observation')
        rates[day] = number(row['OBS_VALUE'], above_zero=True)
    if not rates:
        raise ValueError('ECB returned no USD/EUR reference observations')
    dates = tuple(sorted(rates))
    return UsdEurReferences(dates, tuple(rates[day] for day in dates))


def fetch_reference_csv(start: date, end: date) -> bytes:
    params = urlencode({'startPeriod': str(start), 'endPeriod': str(end), 'format': 'csvdata'})
    return read_url(f'https://{HOST}/service/data/EXR/{SERIES}?{params}', hosts={HOST}, limit=750_000)


def fetch_references(start: date, end: date) -> UsdEurReferences:
    return parse_references(fetch_reference_csv(start, end), start, end)


def fetch_published_history() -> bytes:
    packet = read_url(f'https://{HISTORY_HOST}{HISTORY_PATH}', hosts={HISTORY_HOST}, limit=1_000_000)
    with ZipFile(BytesIO(packet)) as archive:
        targets = archive.infolist()
        if (len(targets) != 1 or targets[0].filename != 'eurofxref-hist.csv'
                or targets[0].file_size > 3_000_000):
            raise ValueError('Unexpected ECB historical archive contents')
        return archive.read(targets[0])


def parse_published_history(payload: bytes, start: date, end: date) -> UsdEurReferences:
    rows = csv.DictReader(StringIO(payload.decode('utf-8-sig')))
    if not {'Date', 'USD'} <= set(rows.fieldnames or []):
        raise ValueError('Unexpected ECB historical download columns')
    rates = {}
    for row in rows:
        day = date.fromisoformat(row['Date'])
        if start <= day <= end and row['USD'] not in {'', 'N/A'}:
            if day in rates:
                raise ValueError('Duplicate ECB historical USD/EUR observation')
            rates[day] = number(row['USD'], above_zero=True)
    if not rates:
        raise ValueError('ECB historical download has no USD/EUR observations in range')
    dates = tuple(sorted(rates))
    return UsdEurReferences(dates, tuple(rates[day] for day in dates))
