"""Reconstruct EUR total-return levels from archived closes and reviewed actions."""
import argparse
from datetime import date
from decimal import Decimal
import json
from pathlib import Path

from .calendar import session_bounds, sessions_between
from .corporate_actions import collect_leads
from .envelope import write_private
from .portfolio import number
from .research import timestamp
from .transport import cited_source


def coverage_days(rows, start, end):
    covered = {}
    for review in rows:
        first = date.fromisoformat(review['start'])
        last = date.fromisoformat(review['through'])
        available = timestamp(review['available_at'])
        cited_source(review['source'])
        if first > last:
            raise ValueError('Corporate-action coverage interval is inverted')
        for day in sessions_between('XETR', max(start, first), min(end, last)):
            if day in covered:
                raise ValueError('Corporate-action coverage overlaps')
            if available < session_bounds('XETR', day)[1]:
                raise ValueError('Corporate-action coverage predates the session close')
            covered[day] = review
    return covered


def adjustment(day, review, action, leads):
    known = timestamp(review['available_at'])
    sources = [cited_source(review['source'])]
    multiplier, cash = Decimal(1), Decimal(0)
    if action is not None:
        known = max(known, timestamp(action['available_at']))
        sources.append(cited_source(action['source']))
        multiplier = number(action['share_multiplier'], above_zero=True)
        cash = number(action['cash_eur_per_prior_share'])
    for lead in leads:
        resolution = review.get('resolved_leads', {}).get(lead['id'])
        if not resolution or resolution['outcome'] not in {'no_position_effect', 'reflected_in_execution'}:
            raise ValueError(f'Unresolved corporate-action evidence for {day}')
        if resolution['outcome'] == 'reflected_in_execution' and action is None:
            raise ValueError(f'Corporate-action terms are missing for {day}')
        known = max(known, timestamp(resolution['available_at']))
        sources.append(cited_source(resolution['source']))
    return multiplier, cash, known, sources


def reviewed_series(snapshots, plans):
    indexed = {}
    for row in snapshots:
        if row.get('schema_version') == 2 and row.get('exchange') == 'XETR':
            day = date.fromisoformat(row['price_session'])
            if day in indexed:
                raise ValueError('Duplicate Xetra session in the adjustment archive')
            indexed[day] = row
    leads = {}
    for lead in collect_leads(indexed, set(plans)):
        if lead['isin']:
            leads.setdefault((lead['isin'], lead['date']), []).append(lead)

    output = {}
    for symbol, plan in sorted(plans.items()):
        start = date.fromisoformat(plan['start'])
        end = date.fromisoformat(plan['through'])
        if start >= end:
            raise ValueError('Return series must have two distinct dates')
        coverage = coverage_days(plan['coverage'], start, end)
        actions = plan.get('actions', {})
        days = list(sessions_between('XETR', start, end))
        if len(days) < 2:
            raise ValueError('Return series must have two regular Xetra sessions')
        if set(actions) - {str(day) for day in days}:
            raise ValueError('Corporate-action effective date is outside the reviewed session series')
        classification = plan['classification']
        fields = ('common_stock', 'issuer_country', 'fully_paid_cash_equity', 'additional_liability',
                  'issuer_lei', 'sector', 'minimum_notional_eur')
        identity = {field: classification[field] for field in fields}
        known = timestamp(classification['available_at'])
        identity_source = cited_source(classification['source'])
        series = output[symbol] = {}
        previous = None
        level = Decimal(100)
        for day in days:
            key = str(day)
            if day not in coverage or day not in indexed:
                raise ValueError(f'Missing archived close or corporate-action review for {symbol} on {day}')
            snapshot = indexed[day]
            raw = snapshot['prices'][symbol]
            listing = snapshot['listings'][symbol]
            if not raw.get('venue') or raw['venue'] != listing['segment']:
                raise ValueError(f'Archived close has an unmatched segment for {symbol} on {day}')
            close = number(raw['price_eur'], above_zero=True)
            ratio, cash, action_known, sources = adjustment(day, coverage[day], actions.get(key),
                                                            leads.get((symbol, key), ()))
            known = max(known, action_known, timestamp(snapshot['recorded_at']), timestamp(raw['quoted_at']))
            if previous is not None:
                level *= (ratio * close + cash) / previous
            previous = close
            series[key] = {**identity, 'source': coverage[day]['source'], 'available_at': known.isoformat(),
                           'close_eur': str(close), 'total_return_level': str(level),
                           'sources': list(dict.fromkeys([identity_source, snapshot['price_source'], *sources]))}
            if key in plan.get('order_terms', {}):
                series[key]['order_terms'] = plan['order_terms'][key]
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('observations', type=Path, help='Private Xetra JSONL archive export')
    parser.add_argument('--series', type=Path, required=True, help='Reviewed corporate-action series inputs')
    parser.add_argument('--output', type=Path, required=True, help='Private reviewed returns output')
    args = parser.parse_args()
    with args.observations.open() as stream:
        result = reviewed_series((json.loads(row) for row in stream), json.loads(args.series.read_bytes()))
    write_private(args.output, (json.dumps(result, indent=2, allow_nan=False) + '\n').encode())


if __name__ == '__main__':
    main()
