"""Read reviewed Xetra screening inputs from the encrypted report checkpoint."""
import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import zlib

from .calendar import last_sessions
from .momentum_inputs import build_signals, decision_date
from .observations import MOMENTUM_LOOKBACK
from .pilot_dataset import cited_source, review_decision_days
from .research import timestamp, trading_cost

MAX_REVIEW_BYTES = 16_000_000


def store_review(database, payload):
    if not payload or len(payload) > MAX_REVIEW_BYTES:
        raise ValueError('Xetra screen review exceeds its size limit')
    evidence = json.loads(payload)
    review = evidence['decision']
    day = decision_date(timestamp(review['cutoff']))
    if day is None:
        raise ValueError('Screening review cutoff falls after the Lisbon report')
    cited_source(review['source'])
    if any(not isinstance(evidence[key], dict) for key in ('returns', 'fees')):
        raise ValueError('Expected reviewed return observations and fee schedules')
    if not isinstance(review['eligible_isins'], list):
        raise ValueError('Expected the complete reviewed set of ISINs')
    saved = datetime.now(timezone.utc)
    digest = sha256(payload).hexdigest()
    with closing(sqlite3.connect(Path(database).resolve().as_uri() + '?mode=rw', uri=True)) as db, db:
        db.execute('''CREATE TABLE IF NOT EXISTS research_xetra_screens (
            session_date TEXT PRIMARY KEY, sha256 TEXT NOT NULL, received_at TEXT NOT NULL, payload BLOB NOT NULL
        )''')
        prior = db.execute('SELECT sha256 FROM research_xetra_screens WHERE session_date = ?', (str(day),)).fetchone()
        if prior is not None:
            if prior != (digest,):
                raise ValueError('A different review is already recorded for this Xetra decision date')
            return day
        db.execute('INSERT INTO research_xetra_screens VALUES (?, ?, ?, ?)',
                   (str(day), digest, saved.isoformat(), zlib.compress(payload)))
    return day


def build_market_rows(snapshots, evidence, cutoff, order_size):
    day = decision_date(cutoff)
    if day is None:
        raise ValueError('The Xetra decision deadline has passed')
    review = evidence['decision']
    reviewed_at = timestamp(review['cutoff'])
    if reviewed_at > cutoff:
        raise ValueError('The Xetra review was unavailable at the report cutoff')

    required = last_sessions('XETR', day - timedelta(days=1), MOMENTUM_LOOKBACK + 1)
    if [snapshot['price_session'] for snapshot in snapshots] != [str(session) for session in required]:
        raise ValueError('Xetra review is missing consecutive exchange observations')
    events = [event for event in build_signals(snapshots, evidence['returns'])
              if decision_date(timestamp(event['cutoff'])) == day]
    if not review_decision_days(events, {str(day): review}, [day]):
        raise ValueError('The reconstructed Xetra screen differs from the reviewed candidates')
    if not events:
        return []

    current = snapshots[-1]
    result = []
    for row in events[0]['rows']:
        isin = row['provider_symbol']
        price = current['prices'][isin]
        listing = current['listings'][isin]
        terms = row['order_terms']
        fee = evidence['fees'][terms['fee_schedule']]
        from_date = datetime.fromisoformat(fee['effective']).date()
        through_date = datetime.fromisoformat(fee['verified_through']).date()
        if timestamp(terms['available_at']) > reviewed_at or not from_date <= day <= through_date:
            raise ValueError('Xetra trading costs were not verified at the decision cutoff')
        for side in ('buy_costs', 'sell_costs'):
            trading_cost(order_size, terms['monthly_turnover_eur'], 'EUR', fee, terms[side])
        sources = list(dict.fromkeys(cited_source(source) for source in (
            current['listing_source'], current['price_source'], review['source'], fee['source'], terms['source'],
        )))
        result.append({
            **row, 'ticker': listing['ticker'], 'name': listing['name'], 'exchange': 'XETR',
            'issuer_country': 'DE', 'security_type': 'common_stock', 'listing_status': 'active',
            'listing_checked_at': current['listing_observed_at'], 'quoted_at': price['quoted_at'],
            'signal_available_at': reviewed_at.isoformat(), 'price': str(price['price_eur']),
            'fx_eur': '1', 'exit_fx_scenario': '1', 'lot_size': '1', 'minimum_notional': row['minimum'],
            'expense_verified': True, 'fee_schedule': fee, 'monthly_turnover_eur': terms['monthly_turnover_eur'],
            'buy_costs': terms['buy_costs'], 'sell_costs': terms['sell_costs'], 'sources': sources,
            'thesis': 'The stock ranks on verified 126-session total-return momentum among comparable shares.',
            'early_exit': 'Review the position if trading is halted or the verified instrument identity changes.',
            'downside': 'The share price can fall to zero, with the invested amount and applicable costs at risk.',
            'risks': 'Momentum can reverse. Price gaps and thin liquidity can worsen entry and exit prices.',
        })
    return result


def reviewed_market_rows(database, cutoff, order_size):
    day = decision_date(cutoff)
    if day is None:
        return None
    with closing(sqlite3.connect(Path(database).resolve().as_uri() + '?mode=ro', uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'research_xetra_screens'").fetchone():
            return None
        stored = db.execute('SELECT payload, received_at FROM research_xetra_screens WHERE session_date = ?',
                            (str(day),)).fetchone()
        if stored is None or timestamp(stored[1]) > cutoff:
            return None
        payload = stored[0]
        rows = db.execute(
            "SELECT payload FROM research_market_observations WHERE exchange = 'XETR' AND session_date < ? "
            "ORDER BY session_date DESC LIMIT ?", (str(day), MOMENTUM_LOOKBACK + 1)
        ).fetchall()
    try:
        evidence = json.loads(zlib.decompress(payload))
        snapshots = [json.loads(zlib.decompress(row[0])) for row in reversed(rows)]
    except zlib.error:
        raise ValueError('Stored Xetra screen or observation could not be decoded') from None
    return build_market_rows(snapshots, evidence, cutoff, order_size)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('database', type=Path, help='Private, decrypted runtime-state SQLite file')
    parser.add_argument('--review', type=Path, required=True, help='Private JSON screening and cost evidence')
    args = parser.parse_args()
    with args.review.open('rb') as stream:
        day = store_review(args.database, stream.read(MAX_REVIEW_BYTES + 1))
    print(f'Recorded private Xetra screen for {day}.')


if __name__ == '__main__':
    main()
