"""Use dated ECB USD/EUR references without using a rate before its release."""

from bisect import bisect_right
import csv
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from io import StringIO
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from .portfolio import number
from .transport import read_url


HOST = 'data-api.ecb.europa.eu'
SERIES = 'D.USD.EUR.SP00.A'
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
