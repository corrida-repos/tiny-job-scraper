"""Build point-in-time Xetra momentum signals from reviewed return observations."""
import argparse
from datetime import date, time
import json
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .calendar import last_sessions
from .execution_evidence import decision_order_terms
from .firds import verified_classification
from .observations import MOMENTUM_LOOKBACK
from .portfolio import number
from .research import timestamp


LISBON = ZoneInfo('Europe/Lisbon')
REPORT_DEADLINE = time(6)


def decision_date(cutoff):
    local = cutoff.astimezone(LISBON)
    return local.date() if local.time() <= REPORT_DEADLINE else None


def reviewed_observation(row, raw_price, cutoff):
    """Match independently sourced return data to the saved execution observation."""
    if (urlsplit(row['source']).scheme != 'https' or not urlsplit(row['source']).hostname
            or not timestamp(raw_price['quoted_at']) <= timestamp(row['available_at']) <= cutoff
            or number(row['close_eur'], above_zero=True) != number(raw_price['price_eur'], above_zero=True)):
        raise ValueError('Momentum observation has unverified provenance or price')
    return number(row['total_return_level'], above_zero=True)


def build_signals(snapshots, reviews):
    """Build input rows for the existing backtest; no default actions or costs."""
    sessions = {}
    for snapshot in snapshots:
        if snapshot.get('schema_version') != 2 or snapshot.get('exchange') != 'XETR':
            continue
        day = date.fromisoformat(snapshot['price_session'])
        if day in sessions:
            raise ValueError('Duplicate Xetra session')
        sessions[day] = snapshot

    events = []
    for day, current in sorted(sessions.items()):
        required = last_sessions('XETR', day, MOMENTUM_LOOKBACK + 1)
        if required[-1] != day or not all(session in sessions for session in required):
            continue
        cutoff = timestamp(current['recorded_at'])
        # Reference data fetched after the last trade cannot be used at that trade.
        if (cutoff < timestamp(current['listing_observed_at'])
                or cutoff <= timestamp(current['regular_session'][1])):
            raise ValueError('Xetra snapshot timestamps are inconsistent')
        rows = []
        for isin, listing in current['listings'].items():
            if not listing['active'] or listing['instrument_type'] != 'CS':
                continue
            try:
                bundle = current['execution_evidence']['classifications']
                identity = verified_classification(bundle, isin, listing['segment'], cutoff)
                history = reviews[isin]
                classification = history[day.isoformat()]
                sector = classification.get('sector')
                if (classification.get('common_stock') is not True or classification.get('issuer_country') != 'DE'
                        or classification.get('fully_paid_cash_equity') is not True
                        or classification.get('additional_liability') is not False
                        or classification.get('issuer_lei') != identity['issuer_lei']
                        or not isinstance(sector, str) or not sector.strip()):
                    continue
                levels = []
                for session in required:
                    archived = sessions[session]
                    if timestamp(archived['recorded_at']) > cutoff:
                        raise ValueError('An archive row was observed after the signal cutoff')
                    raw = archived['prices'][isin]
                    if not raw.get('venue') or raw['venue'] != archived['listings'][isin]['segment']:
                        raise ValueError('Momentum close does not match the listing segment')
                    levels.append(reviewed_observation(history[session.isoformat()], raw, cutoff))
                minimum = number(classification['minimum_notional_eur'], above_zero=True)
            except (KeyError, ValueError, TypeError, ArithmeticError, AttributeError):
                continue
            terms = None
            if classification.get('order_terms'):
                try:
                    terms = decision_order_terms(classification['order_terms'], sessions, isin, cutoff.astimezone(LISBON))
                except (KeyError, ValueError, TypeError, ArithmeticError, AttributeError):
                    # Keep candidate membership intact so missing costs cannot improve another rank.
                    pass
            rows.append({'market_symbol': f"XETR:{listing['ticker']}", 'provider_symbol': isin, 'isin': isin,
                         'tradable_at_cutoff': True, 'available_at': cutoff.isoformat(),
                         'execution_type': 'fully_paid_cash_equity', 'additional_liability': False,
                         'firds_cfi': identity['cfi'], 'issuer_lei': identity['issuer_lei'],
                         'firds_observed_at': bundle['observed_at'],
                         'sector': sector, 'region': 'Germany', 'currency': 'EUR',
                         'quantity_step': '1', 'minimum': str(minimum),
                         **({'order_terms': terms} if terms else {}),
                         'reference_price_eur': str(number(current['prices'][isin]['price_eur'], above_zero=True)),
                         'momentum_126': str(levels[-1] / levels[0] - 1)})
        if rows:
            events.append({'cutoff': cutoff.isoformat(), 'rows': rows})
    return events


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('observations', type=Path, help='Private Xetra JSONL archive export')
    parser.add_argument('--reviews', type=Path, required=True, help='Reviewed return observations by ISIN and session')
    parser.add_argument('--output', type=Path, required=True, help='Private JSON signals export')
    args = parser.parse_args()
    with args.observations.open() as stream:
        events = build_signals((json.loads(line) for line in stream), json.loads(args.reviews.read_text()))
    with args.output.open('x') as output:
        args.output.chmod(0o600)
        json.dump({'universe': 'market', 'signals': events}, output, indent=2)
        output.write('\n')


if __name__ == '__main__':
    main()
