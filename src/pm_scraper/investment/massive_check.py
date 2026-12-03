"""Verify access to a dated Massive stock bar without emitting market data."""

import argparse
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import json
import os
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from .portfolio import number
from .transport import read_url


HOST = 'api.massive.com'
HISTORY_SESSION = date(2024, 12, 13)
NEW_YORK = ZoneInfo('America/New_York')


def request_payload(api_key: str, path: str, params: dict, *, limit=32_768) -> bytes:
    return read_url(
        f'https://{HOST}{path}?{urlencode(params)}',
        hosts={HOST},
        headers={'Authorization': f'Bearer {api_key}', 'Accept': 'application/json'},
        limit=limit,
    )


def request_json(api_key: str, path: str, params: dict, *, limit=32_768) -> dict:
    payload = request_payload(api_key, path, params, limit=limit)
    response = json.loads(payload, parse_float=Decimal)
    if not isinstance(response, dict) or response.get('status') != 'OK':
        raise ValueError('Unsuccessful Massive response')
    return response


def verify_daily_bar(api_key: str, session: date) -> None:
    bar = request_json(api_key, f'/v1/open-close/AAPL/{session}', {'adjusted': 'false'})
    if bar.get('from') != session.isoformat() or bar.get('symbol') != 'AAPL':
        raise ValueError('Unexpected stock bar')
    low, opening, closing, high = (number(bar[field], above_zero=True)
                                   for field in ('low', 'open', 'close', 'high'))
    if not (low <= opening <= high and low <= closing <= high):
        raise ValueError('Inconsistent stock bar')
    number(bar['volume'], above_zero=True)


def results(response: dict) -> list:
    rows = response.get('results')
    if not isinstance(rows, list) or not rows or response.get('next_url'):
        raise ValueError('Missing or paginated Massive sample')
    return rows


def verify_grouped_history(api_key: str) -> None:
    response = request_json(api_key, f'/v2/aggs/grouped/locale/us/market/stocks/{HISTORY_SESSION}',
                            {'adjusted': 'false', 'include_otc': 'false'}, limit=4_000_000)
    rows = results(response)
    if response.get('adjusted') is not False or response.get('resultsCount') != len(rows):
        raise ValueError('Unexpected Massive grouped response')
    for symbol in ('AAPL', 'DFS'):
        matches = [row for row in rows if row['T'] == symbol]
        if len(matches) != 1:
            raise ValueError('Missing or duplicate Massive stock sample')
        row = matches[0]
        observed = datetime.fromtimestamp(row['t'] / 1000, tz=NEW_YORK).date()
        if observed != HISTORY_SESSION or row.get('otc'):
            raise ValueError('Unexpected grouped bar session')
        for field in ('o', 'c', 'v'):
            number(row[field], above_zero=True)


def verify_listing_history(api_key: str, session: date) -> None:
    def discover(day, active):
        rows = results(request_json(api_key, '/v3/reference/tickers', {
            'ticker': 'DFS', 'date': str(day), 'active': str(active).lower(),
            'market': 'stocks', 'locale': 'us', 'type': 'CS',
        }))
        if len(rows) != 1:
            raise ValueError('Ambiguous historical listing')
        row = rows[0]
        if (row.get('ticker') != 'DFS' or row.get('type') != 'CS' or row.get('active') is not active
                or row.get('cik') != '0001393612' or not row.get('share_class_figi')):
            raise ValueError('Unexpected historical listing identity')
        return row

    before = discover(HISTORY_SESSION, True)
    after = discover(session, False)
    delisted = datetime.fromisoformat(after['delisted_utc'])
    if (before['share_class_figi'] != after['share_class_figi'] or delisted.tzinfo is None
            or not date(2025, 5, 16) <= delisted.astimezone(timezone.utc).date() <= date(2025, 5, 30)):
        raise ValueError('Unexpected historical delisting identity or date')


def verify_dividend(api_key: str) -> None:
    rows = results(request_json(api_key, '/stocks/v1/dividends', {
        'ticker': 'AAPL', 'ex_dividend_date': '2025-11-10',
    }))
    if not any(row.get('ticker') == 'AAPL' and row.get('currency') == 'USD'
               and row.get('declaration_date') == '2025-10-30'
               and row.get('ex_dividend_date') == '2025-11-10'
               and row.get('pay_date') == '2025-11-13'
               and number(row['cash_amount']) == Decimal('0.26') for row in rows):
        raise ValueError('Historical dividend differs from the issuer record')


def verify_split(api_key: str) -> None:
    rows = results(request_json(api_key, '/stocks/v1/splits', {
        'ticker': 'NFLX', 'execution_date': '2025-11-17',
    }))
    if not any(row.get('ticker') == 'NFLX' and row.get('execution_date') == '2025-11-17'
               and number(row['split_from'], above_zero=True) * 10 == number(row['split_to'])
               for row in rows):
        raise ValueError('Historical split differs from the issuer record')


def report_check(label, verify, *args) -> bool:
    try:
        verify(*args)
    except HTTPError as error:
        print(f'{label}: Massive returned HTTP {error.code}. Check the key, plan, and US trading date.')
    except (TimeoutError, URLError):
        print(f'{label}: Massive could not be reached.')
    except (InvalidOperation, KeyError, TypeError, ValueError, OverflowError):
        print(f'{label}: Massive response did not match the sample.')
    else:
        print(f'{label}: verified.')
        return True
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    checks_mode = parser.add_mutually_exclusive_group()
    checks_mode.add_argument('--history', action='store_true', help='Check coverage with fixed historical samples')
    checks_mode.add_argument('--execution', action='store_true', help='Check availability of a US opening minute')
    parser.add_argument('session', type=date.fromisoformat, help='Completed US trading session in YYYY-MM-DD format')
    args = parser.parse_args()
    key = os.environ.get('MASSIVE_API_KEY', '').strip()
    if not key:
        print('Set the MASSIVE_API_KEY environment variable or GitHub Actions secret.')
        return 1
    if args.execution:
        from .us_session_bars import read_boundary
        return 0 if report_check('US regular-session opening minute', read_boundary, key, 'AAPL',
                                 args.session, 'buy') else 1
    if not args.history:
        return 0 if report_check('Dated daily stock bar', verify_daily_bar, key, args.session) else 1
    checks = [
        report_check('Unadjusted grouped daily archive', verify_grouped_history, key),
        report_check('Dated common-share listing and delisting', verify_listing_history, key, args.session),
        report_check('Historical cash dividend', verify_dividend, key),
        report_check('Historical stock split', verify_split, key),
    ]
    return 0 if all(checks) else 1


if __name__ == '__main__':
    raise SystemExit(main())
