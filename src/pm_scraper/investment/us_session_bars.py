"""Verify unadjusted regular-session boundary minutes for execution research."""

from datetime import date, datetime, timedelta, timezone
from math import floor
from urllib.parse import quote

from .calendar import session_bounds
from .massive_check import request_json
from .portfolio import number
from .us_weekly_execution import ExecutionPrint


MINUTE = timedelta(minutes=1)


def boundary_start(day: date, side: str) -> datetime:
    opening, closing = session_bounds('XNYS', day)
    if side == 'buy':
        return opening
    if side == 'sell':
        return closing - MINUTE
    raise ValueError('Expected a buy or sell execution boundary')


def conservative_print(report: dict, ticker: str, expected: datetime, side: str) -> ExecutionPrint:
    """Bound a modeled fill using the adverse end of an observed minute range."""
    if side not in {'buy', 'sell'} or expected.utcoffset() is None:
        raise ValueError('A valid execution side and regular-session boundary are required')
    if report.get('adjusted') is not False or report.get('ticker') != ticker:
        raise ValueError('Missing unadjusted execution-minute evidence')
    bars = report.get('results')
    if not isinstance(bars, list) or not bars or report.get('next_url'):
        raise ValueError('Missing or incomplete execution-minute evidence')
    matching = [bar for bar in bars if type(bar['t']) is int
                and datetime.fromtimestamp(bar['t'] / 1000, tz=timezone.utc) == expected]
    if len(matching) != 1:
        raise ValueError('Missing or duplicate regular-session boundary minute')
    bar = matching[0]
    low, opening, closing, high = (number(bar[field], above_zero=True) for field in ('l', 'o', 'c', 'h'))
    if not (low <= opening <= high and low <= closing <= high):
        raise ValueError('Invalid regular-session boundary prices')
    return ExecutionPrint(high if side == 'buy' else low, number(bar['v'], above_zero=True))


def boundary_path(ticker: str, day: date, side: str) -> str:
    expected = boundary_start(day, side)
    start = floor(expected.timestamp()) * 1000
    ticker_path = quote(ticker, safe='')
    return f'/v2/aggs/ticker/{ticker_path}/range/1/minute/{start}/{start + 59_999}'


PARAMS = {'adjusted': 'false', 'limit': '10'}


def read_boundary(api_key: str, ticker: str, day: date, side: str) -> ExecutionPrint:
    report = request_json(api_key, boundary_path(ticker, day, side), PARAMS)
    return conservative_print(report, ticker, boundary_start(day, side), side)
