"""Read date-specific TWSE intraday odd-lot reports for private research."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
import re

from .portfolio import number


_FIELDS = ('Security Code', 'Trade Volume', 'Transaction', 'The first Price', 'The last Price')
_WHOLE_NUMBER = r'(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)'
_COUNT = re.compile(_WHOLE_NUMBER)
_PRICE = re.compile(_WHOLE_NUMBER + r'(?:\.[0-9]+)?')


@dataclass(frozen=True)
class OddLotTrades:
    first_price_twd: Decimal
    last_price_twd: Decimal
    volume: int
    transactions: int


def _count(value: str) -> int:
    if not _COUNT.fullmatch(value):
        raise ValueError('Malformed TWSE odd-lot count')
    return int(value.replace(',', ''))


def _price(value: str) -> Decimal:
    if not _PRICE.fullmatch(value):
        raise ValueError('Malformed TWSE odd-lot price')
    return number(value.replace(',', ''), above_zero=True)


def read_intraday_odd_lots(report: dict, session: date) -> dict[str, OddLotTrades | None]:
    """Keep inactive rows as None. A security code alone does not establish eligibility."""
    if report.get('stat') != 'OK' or report.get('date') != session.strftime('%Y%m%d'):
        raise ValueError('TWSE odd-lot report does not match the requested session')
    fields = report.get('fields')
    if (not isinstance(fields, list) or not all(isinstance(field, str) for field in fields)
            or not set(_FIELDS) <= set(fields) or len(fields) != len(set(fields))):
        raise ValueError('Unexpected TWSE intraday odd-lot fields')
    rows = report.get('data')
    if not isinstance(rows, list) or not rows or report.get('total') != len(rows):
        raise ValueError('TWSE odd-lot report has missing rows')
    columns = [fields.index(field) for field in _FIELDS]
    trades = {}
    for line, row in enumerate(rows, start=1):
        if (not isinstance(row, list) or len(row) != len(fields)
                or not all(isinstance(row[column], str) for column in columns)):
            raise ValueError('Malformed TWSE odd-lot row')
        code, share_count, trade_count, first, last = (row[column].strip() for column in columns)
        volume, transactions = _count(share_count), _count(trade_count)
        if code == 'Total':
            active = [trade for trade in trades.values() if trade is not None]
            if (line != len(rows) or not trades or volume != sum(trade.volume for trade in active)
                    or transactions != sum(trade.transactions for trade in active)):
                raise ValueError('TWSE odd-lot report total does not match trade rows')
            continue
        if not re.fullmatch(r'[A-Z0-9]{4,12}', code) or code in trades:
            raise ValueError('Invalid or duplicate TWSE security code')
        if not transactions and not volume and {first, last} <= {'', '-', '--', '---'}:
            trades[code] = None
        elif 0 < transactions <= volume:
            trades[code] = OddLotTrades(_price(first), _price(last), volume, transactions)
        else:
            raise ValueError('Inconsistent TWSE odd-lot volume or prices')
    return trades
