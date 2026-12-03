"""Compile a frozen Xetra momentum test from the archive and reviewed outcomes."""
import argparse
from datetime import date, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from .benchmark_workbook import (BENCHMARK_ISIN, BENCHMARK_SOURCE, MAX_WORKBOOK, adjusted_open,
                        read_benchmark_workbook)
from .calendar import session_bounds, sessions_between
from .corporate_actions import collect_leads
from .momentum_inputs import build_signals, decision_date
from .portfolio import number
from .research import XETRA_PILOT_SCOPE, timestamp, trading_cost

COST_FIELDS = ('half_spread', 'slippage', 'transaction_tax', 'exchange_fee_eur')


def cited_source(value):
    parsed = urlsplit(value)
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError('A reviewed HTTPS evidence source is required')
    return value


def benchmark_level(row, snapshot):
    raw = snapshot['benchmark']
    cited_source(row['source'])
    if (raw['isin'] != BENCHMARK_ISIN or row['isin'] != BENCHMARK_ISIN
            or number(row['raw_open_eur'], above_zero=True)
            != number(raw['observed_price_bar']['open_price_eur'], above_zero=True)):
        raise ValueError('Reviewed benchmark must match the archived opening observation')
    return str(number(row['total_return_level_eur'], above_zero=True))


def opening_liquidity(snapshot, symbol, regular_open, opening_limit, price, costs):
    sample = snapshot['execution_evidence']['order_book']['opening']
    book = sample['books'][symbol]
    quoted = timestamp(book['quoted_at'])
    minute = timestamp(sample['minute'])
    if (book['venue'] != snapshot['listings'][symbol]['segment']
            or not minute <= quoted < minute + timedelta(minutes=1)
            or not regular_open <= quoted <= opening_limit
            or quoted > timestamp(snapshot['price_cutoff']) - timedelta(minutes=15)):
        raise ValueError('Opening book does not match the archived session and segment')
    bid = number(book['bid_eur'], above_zero=True)
    ask = number(book['ask_eur'], above_zero=True)
    if bid >= ask:
        raise ValueError('Opening book is crossed or locked')
    half_spread = (ask - bid) / (ask + bid)
    slippage_floor = abs((bid + ask) / 2 - price) / price
    if number(costs['half_spread']) < half_spread or number(costs['slippage']) < slippage_floor:
        raise ValueError('Modeled execution costs fall below observed opening friction')
    return {'source': cited_source(sample['source']), 'quoted_at': quoted.isoformat(),
            'bid_quantity': str(number(book['bid_quantity'], above_zero=True)),
            'ask_quantity': str(number(book['ask_quantity'], above_zero=True)),
            'observed_half_spread': str(half_spread), 'observed_open_to_mid_move': str(slippage_floor)}


def execution_bar(row, symbol, day, snapshot, fees):
    source = cited_source(row['source'])
    if row['isin'] != symbol:
        raise ValueError('Execution ISIN does not match the reviewed series')
    common = {'share_factor': str(number(row['share_factor'], above_zero=True)),
              'cumulative_net_cash_eur': str(number(row['cumulative_net_cash_eur'])),
              'source': source}
    if row.get('delisting_settlement') is True:
        settled = timestamp(row['settled_at'])
        if settled.date() != day or row.get('settlement_documented') is not True:
            raise ValueError('A documented settlement is required on its exact date')
        return {**common, 'open_at': settled.isoformat(), 'delisting_settlement': True,
                'net_settlement_eur_per_share': str(number(row['net_settlement_eur_per_share']))}

    raw = snapshot['prices'][symbol]
    price = number(row['open_eur'], above_zero=True)
    opened = timestamp(raw['opened_at'])
    regular_open, regular_close = session_bounds('XETR', day)
    opening_limit = min(regular_close, regular_open + timedelta(minutes=5))
    if (price != number(raw['open_price_eur'], above_zero=True)
            or not regular_open <= opened <= opening_limit
            or type(row['liquidity_ok']) is not bool):
        raise ValueError('Reviewed execution must match the regular-session opening print and liquidity evidence')
    schedule = fees[row['fee_schedule']]
    cited_source(schedule['source'])
    if not date.fromisoformat(schedule['effective']) <= day <= date.fromisoformat(schedule['verified_through']):
        raise ValueError('Commission schedule lacks dated coverage')
    costs = {field: str(number(row['costs'][field])) for field in COST_FIELDS}
    turnover = number(row['prior_monthly_turnover_eur'])
    trading_cost(price, turnover, 'EUR', schedule, costs)
    opening_book = opening_liquidity(snapshot, symbol, regular_open, opening_limit, price, costs)
    return {**common, 'open_at': opened.isoformat(), 'open': str(price), 'fx_eur': '1',
            'liquidity_ok': row['liquidity_ok'], 'fee_schedule': row['fee_schedule'],
            'prior_monthly_turnover_eur': str(turnover), 'costs': costs, 'opening_book': opening_book}


def verify_action_review(row, start, day, leads, previous, bar):
    review = row['corporate_action_review']
    cited_source(review['source'])
    if date.fromisoformat(review['start']) > start or date.fromisoformat(review['through']) != day:
        raise ValueError('Corporate-action review does not cover the execution interval')

    resolved = review['resolved_leads']
    for lead in leads:
        if start.isoformat() <= lead['date'] <= day.isoformat():
            resolution = resolved[lead['id']]
            cited_source(resolution['source'])
            if resolution['outcome'] not in {'no_position_effect', 'reflected_in_execution'}:
                raise ValueError('Unresolved listing or corporate-action notice')

    changed = previous and any(number(bar[field]) != number(previous[field])
                               for field in ('share_factor', 'cumulative_net_cash_eur'))
    if changed or bar.get('delisting_settlement'):
        cited_source(review['outcome_source'])
    return review


def required_sessions(start, end):
    return list(sessions_between('XETR', start, end))


def review_decision_days(signals, evidence, sessions):
    """Distinguish a complete no-trade screen from a missing daily screen."""
    by_day = {}
    for event in signals:
        cutoff = timestamp(event['cutoff'])
        local_day = decision_date(cutoff)
        if local_day is not None:
            by_day.setdefault(str(local_day), []).append(event)
    verified = {}
    for day in sessions:
        key = str(day)
        try:
            review = evidence[key]
            cutoff = timestamp(review['cutoff'])
            cited_source(review['source'])
            eligible = review['eligible_isins']
            if (decision_date(cutoff) != day or not isinstance(eligible, list)
                    or any(not isinstance(isin, str) or not isin for isin in eligible)
                    or len(eligible) != len(set(eligible))):
                continue
            events = by_day.get(key, [])
            if len(events) > 1:
                continue
            if events:
                event, = events
                actual = [row['provider_symbol'] for row in event['rows']]
                if sorted(eligible) != sorted(actual) or timestamp(event['cutoff']) != cutoff:
                    continue
            elif eligible:
                continue
            verified[key] = review
        except (KeyError, TypeError, ValueError):
            continue
    return verified


def issuer_benchmark_level(snapshot, day, observations):
    raw = snapshot['benchmark']
    bar = raw['observed_price_bar']
    opened = timestamp(bar['opened_at'])
    regular_open, regular_close = session_bounds('XETR', day)
    if raw['isin'] != BENCHMARK_ISIN or not regular_open <= opened <= min(
            regular_close, regular_open + timedelta(minutes=5)):
        raise ValueError('Issuer-adjusted benchmark requires a matching regular opening print')
    nav, total_return = observations[str(day)]
    raw_open = number(bar['open_price_eur'], above_zero=True)
    return str(adjusted_open(raw_open, nav, total_return))


def compile_dataset(snapshots, reviews, evidence, *, benchmark_workbook=None):
    """Emit evaluator inputs and explicit gaps, without assuming returns or fills."""
    start = date.fromisoformat(evidence['coverage_start'])
    end = date.fromisoformat(evidence['coverage_end'])
    if start >= end:
        raise ValueError('Invalid evidence window')
    through = date.fromisoformat(evidence['research_through'])
    indexed = {}
    for snapshot in snapshots:
        if snapshot.get('schema_version') != 2 or snapshot.get('exchange') != 'XETR':
            continue
        day = date.fromisoformat(snapshot['price_session'])
        if day in indexed:
            raise ValueError('Duplicate Xetra session')
        indexed[day] = snapshot
    sessions = required_sessions(start, end)
    issues = []
    levels = {}
    benchmark_sources = {}
    issuer_levels = read_benchmark_workbook(benchmark_workbook) if benchmark_workbook is not None else None
    for day in sessions:
        if day not in indexed:
            issues.append({'date': str(day), 'message': 'Missing regular Xetra session observation'})
            continue
        try:
            if issuer_levels is None:
                review = evidence['benchmark'][str(day)]
                levels[str(day)] = benchmark_level(review, indexed[day])
                benchmark_sources[str(day)] = review['source']
            else:
                levels[str(day)] = issuer_benchmark_level(indexed[day], day, issuer_levels)
                benchmark_sources[str(day)] = BENCHMARK_SOURCE
        except (KeyError, TypeError, ValueError, ArithmeticError):
            issues.append({'date': str(day), 'message': 'Missing or unmatched EUR total-return benchmark level'})
    signals = [event for event in build_signals(indexed.values(), reviews)
               if (day := decision_date(timestamp(event['cutoff']))) is not None and start <= day <= end]
    decisions = review_decision_days(signals, evidence.get('decision_days', {}), sessions)
    symbols = {row['provider_symbol'] for event in signals for row in event['rows']}
    leads = collect_leads(indexed, symbols)
    scoped = {symbol: [] for symbol in symbols}
    for lead in leads:
        if lead['isin']:
            scoped[lead['isin']].append(lead)
    bars = {}
    for symbol in sorted(symbols):
        series = bars.setdefault(symbol, [])
        checked_from = start
        for day_key, row in sorted(evidence['executions'].get(symbol, {}).items()):
            day = date.fromisoformat(day_key)
            if not start <= day <= end:
                continue
            try:
                bar = execution_bar(row, symbol, day, indexed.get(day), evidence['fees'])
            except (KeyError, TypeError, ValueError, ArithmeticError):
                issues.append({'date': day_key, 'message': f'Unverified execution evidence for {symbol}'})
                continue
            try:
                bar['corporate_action_review'] = verify_action_review(
                    row, checked_from, day, scoped[symbol], series[-1] if series else None, bar)
            except (KeyError, TypeError, ValueError, ArithmeticError):
                issues.append({'date': day_key, 'message': f'Incomplete corporate-action review for {symbol}'})
                continue
            series.append(bar)
            checked_from = day + timedelta(days=1)
    dataset = {'universe': 'market', 'dataset_scope': XETRA_PILOT_SCOPE, 'research_through': str(through),
               'coverage_start': str(start), 'coverage_end': str(end), 'evidence_issues': issues,
               'corporate_action_leads': leads, 'equity_reference': 'esma-firds',
               'benchmark': {'name': 'iShares Core DAX EUR accumulating fund proxy',
                             'total_return_eur': True, 'levels': levels, 'sources': benchmark_sources},
               'signals': signals, 'decision_days': decisions, 'bars': bars, 'fees': evidence['fees']}
    if issuer_levels is not None:
        dataset['benchmark'].update(name='iShares Core DAX EUR fund, issuer-adjusted Xetra open',
                                    method='issuer-fund-total-return-to-nav-ratio',
                                    workbook_sha256=sha256(benchmark_workbook).hexdigest())
    for field in ('holdout_plan', 'walk_forward'):
        if field in evidence:
            dataset[field] = evidence[field]
    return dataset


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('observations', type=Path)
    parser.add_argument('--reviews', type=Path, required=True)
    parser.add_argument('--execution-evidence', type=Path, required=True)
    parser.add_argument('--benchmark-workbook', type=Path, help='Private iShares fund SpreadsheetML export')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    workbook = None
    if args.benchmark_workbook is not None:
        with args.benchmark_workbook.open('rb') as stream:
            workbook = stream.read(MAX_WORKBOOK + 1)
    with args.observations.open() as stream:
        dataset = compile_dataset((json.loads(line) for line in stream), json.loads(args.reviews.read_text()),
                                  json.loads(args.execution_evidence.read_text()), benchmark_workbook=workbook)
    payload = (json.dumps(dataset, indent=2, sort_keys=True, allow_nan=False) + '\n').encode()
    descriptor = os.open(args.output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, 'wb') as stream:
        stream.write(payload)
    print(f'Dataset SHA-256 {sha256(payload).hexdigest()} · {len(dataset["evidence_issues"])} dated gaps')


if __name__ == '__main__':
    main()
