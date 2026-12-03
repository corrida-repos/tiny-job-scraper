"""Verify access to a dated Massive stock bar without emitting market data."""

import argparse
from datetime import date
from decimal import Decimal, InvalidOperation
import json
import os
from urllib.error import HTTPError, URLError

from .portfolio import number
from .transport import read_url


HOST = 'api.massive.com'


def verify_daily_bar(api_key: str, session: date) -> None:
    payload = read_url(
        f'https://{HOST}/v1/open-close/AAPL/{session.isoformat()}?adjusted=false',
        hosts={HOST},
        headers={'Authorization': f'Bearer {api_key}', 'Accept': 'application/json'},
        limit=32_768,
    )
    bar = json.loads(payload, parse_float=Decimal)
    if (not isinstance(bar, dict) or bar.get('status') != 'OK'
            or bar.get('from') != session.isoformat() or bar.get('symbol') != 'AAPL'):
        raise ValueError('Unexpected stock bar')
    low, opening, closing, high = (number(bar[field], above_zero=True)
                                   for field in ('low', 'open', 'close', 'high'))
    if not (low <= opening <= high and low <= closing <= high):
        raise ValueError('Inconsistent stock bar')
    number(bar['volume'], above_zero=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('session', type=date.fromisoformat, help='Completed US trading session in YYYY-MM-DD format')
    args = parser.parse_args()
    key = os.environ.get('MASSIVE_API_KEY', '').strip()
    if not key:
        print('Set the MASSIVE_API_KEY environment variable or GitHub Actions secret.')
        return 1
    try:
        verify_daily_bar(key, args.session)
    except HTTPError as error:
        print(f'Massive returned HTTP {error.code}. Check the key, plan, and US trading date.')
    except (TimeoutError, URLError):
        print('Massive could not be reached.')
    except (InvalidOperation, KeyError, TypeError, ValueError):
        print('Massive did not return a valid bar for the requested session.')
    else:
        print('Massive authenticated and returned a valid dated daily stock bar.')
        return 0
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
