"""Evaluate fixed, non-overlapping challenger cohorts on declared independent windows."""
import argparse
from datetime import date, timedelta
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
from statistics import mean, pstdev

from .portfolio import number
from .research import CHALLENGERS, HORIZONS, VERSION, cash_equity, cash_quantity, scores, timestamp, trading_cost


def statistics(positions, benchmark):
    returns = [row['return'] for row in positions]
    if not returns:
        return {'observations': 0}
    benchmark_returns = [row['benchmark'] for row in positions]
    equity = peak = 1.0
    drawdown = 0.0
    for change in returns:
        equity *= 1 + change
        peak = max(peak, equity)
        drawdown = min(drawdown, equity / peak - 1)
    elapsed = (positions[-1]['exit'] - positions[0]['entry']).days
    annualise = lambda wealth: wealth ** (365 / elapsed) - 1 if elapsed > 0 else None
    periods = len(returns) * 365 / elapsed if elapsed > 0 else 0
    vol = pstdev(returns)
    downside = mean(min(0, r) ** 2 for r in returns) ** .5
    positive, negative = sum(r for r in returns if r > 0), -sum(r for r in returns if r < 0)
    market = 1.0
    for change in benchmark_returns:
        market *= 1 + change
    annual, annual_market = annualise(equity), annualise(market)
    return {
        'observations': len(positions), 'annualised_return': annual,
        'benchmark': benchmark, 'benchmark_annualised_return': annual_market,
        'excess_return': annual - annual_market if annual is not None else None,
        'sharpe_zero_risk_free': mean(returns) / vol * periods ** .5 if vol else None,
        'sortino_zero_target': mean(returns) / downside * periods ** .5 if downside else None,
        'max_drawdown_at_cohort_exits': drawdown, 'annualised_volatility': vol * periods ** .5,
        'win_rate': sum(r > 0 for r in returns) / len(returns),
        'profit_factor': positive / negative if negative else None,
        'gross_notional_turnover_in_cohorts': len(returns) * 2,
        'average_holding_days': mean((r['exit'] - r['entry']).days for r in positions),
        'mean_return_in_up_markets': mean(r for r, b in zip(returns, benchmark_returns) if b >= 0)
        if any(b >= 0 for b in benchmark_returns) else None,
        'mean_return_in_down_markets': mean(r for r, b in zip(returns, benchmark_returns) if b < 0)
        if any(b < 0 for b in benchmark_returns) else None,
    }


def evaluate(data, *, horizon, start, end, size=Decimal(250), version=VERSION, minimum_score=Decimal(0)):
    if horizon not in HORIZONS or start <= date.fromisoformat(data['research_through']) or end <= start:
        raise ValueError('Test window overlaps strategy research or is invalid')
    if not data['benchmark']['total_return_eur']:
        raise ValueError('An EUR total-return benchmark is required')
    size = number(size, above_zero=True)
    threshold = number(minimum_score)
    if threshold > 1:
        raise ValueError('Score threshold must be between zero and one')
    bars = {}
    for symbol, series in data['bars'].items():
        ordered = sorted(((timestamp(point['open_at']), point) for point in series), key=lambda bar: bar[0])
        if len(ordered) != len({time for time, _ in ordered}) or any(
            point.get('delisting_settlement') is True for _, point in ordered[:-1]
        ):
            raise ValueError('Historical series has duplicate or post-delisting events')
        bars[symbol] = ordered
    costs = data['fees']
    output = []
    issues = []
    free_after = None
    for event in sorted(data['signals'], key=lambda row: timestamp(row['cutoff'])):
        cutoff = timestamp(event['cutoff'])
        day = cutoff.date()
        if not (start <= day < end) or (free_after is not None and cutoff < free_after):
            continue
        candidates = [row for row in event['rows']
                      if row['tradable_at_cutoff'] is True and cash_equity(row)
                      and timestamp(row['available_at']) <= cutoff]
        ranked = scores(candidates, CHALLENGERS[version])
        if not ranked or ranked[0][0] < threshold:
            continue
        _, row = ranked[0]
        series = bars.get(row['provider_symbol'], [])
        future = [(time, point) for time, point in series if cutoff < time]
        if not future or future[0][1].get('delisting_settlement') is True:
            issues.append('Missing next session or delisting execution data')
            continue
        entry_time, entry = future[0]
        opened = entry_time.date()
        if opened > day + timedelta(days=7):
            issues.append('Opening price unreasonably delayed')
            continue
        deadline = opened + timedelta(days=horizon)
        exit_event = next(((time, point) for time, point in future[1:]
                           if time.date() >= deadline or point.get('delisting_settlement') is True), None)
        if not exit_event:
            if deadline <= end:
                issues.append('Missing exit, suspension or corporate action data')
            continue
        closed_time, exit_bar = exit_event
        closed = closed_time.date()
        if closed > end:
            continue
        # The feed must pre-reconcile split-adjusted execution units and cash distributions.
        try:
            settlement = exit_bar.get('delisting_settlement') is True
            if (not entry['liquidity_ok'] or (not settlement and
                    (closed > deadline + timedelta(days=7) or not exit_bar['liquidity_ok']))):
                raise ValueError('Execution dates or liquidity are unsupported')
            price = number(entry['open'], above_zero=True)
            entry_fx = number(entry['fx_eur'], above_zero=True)
            step = number(row['quantity_step'], above_zero=True)

            def cost(gross):
                return trading_cost(gross, entry['prior_monthly_turnover_eur'], row['currency'],
                                    costs[entry['fee_schedule']], entry['costs'])

            quantity = cash_quantity(size, price * entry_fx, step, cost)
            if not quantity or quantity * price < number(row['minimum'], above_zero=True):
                issues.append('Cash budget did not support the historical order minimum')
                continue
            entry_gross = quantity * price * entry_fx
            invested = entry_gross + cost(entry_gross)
            if settlement:
                # The verified settlement value is net EUR per split-adjusted share.
                exit_value = quantity * number(exit_bar['net_settlement_eur_per_share'])
            else:
                gross_exit = quantity * number(exit_bar['open'], above_zero=True) * number(exit_bar['fx_eur'], above_zero=True)
                exit_value = gross_exit - trading_cost(gross_exit, exit_bar['prior_monthly_turnover_eur'],
                                                       row['currency'], costs[exit_bar['fee_schedule']], exit_bar['costs'])
            distributions = number(exit_bar['cumulative_net_cash_eur']) - number(entry['cumulative_net_cash_eur'])
            if exit_value < 0 or distributions < 0:
                raise ValueError('Execution would require additional cash')
            pnl = exit_value + distributions * quantity - invested
            market_start = number(data['benchmark']['levels'][str(opened)], above_zero=True)
            market_end = number(data['benchmark']['levels'][str(closed)], above_zero=True)
        except (ValueError, KeyError, TypeError, ArithmeticError):
            issues.append('Execution price, corporate action, costs or benchmark missing')
            continue
        # Include cash left idle when the budget cannot buy another increment.
        output.append({'entry': opened, 'exit': closed, 'return': float(pnl / size),
                       'benchmark': float(market_end / market_start - 1)})
        free_after = closed_time
    return {'version': version, 'horizon_days': horizon, 'test_start': start.isoformat(),
            'test_end': end.isoformat(), 'issues': issues,
            'metrics': statistics(output, data['benchmark']['name']),
            'eligible_for_promotion': False}


def evaluate_frozen(raw, *, expected_sha256, start, end):
    """Run only the candidate recorded in the verified holdout dataset."""
    digest = sha256(raw).hexdigest()
    if digest != expected_sha256:
        raise ValueError('Frozen dataset digest mismatch')
    data = json.loads(raw, parse_float=Decimal)
    plan = data['holdout_plan']
    if plan['test_start'] != start.isoformat() or plan['test_end'] != end.isoformat():
        raise ValueError('Holdout dates differ from the frozen plan')
    if plan['version'] not in CHALLENGERS or type(plan['horizon_days']) is not int:
        raise ValueError('Invalid frozen challenger')
    budget = number(plan['budget_eur'], above_zero=True)
    threshold = number(plan['minimum_score'])
    result = evaluate(data, horizon=plan['horizon_days'], start=start, end=end,
                      size=budget, version=plan['version'], minimum_score=threshold)
    return {
        'mode': 'frozen_holdout', 'dataset_sha256': digest,
        'budget_eur': str(budget), 'minimum_score': str(threshold), **result,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset', type=Path)
    parser.add_argument('--start', type=date.fromisoformat, required=True)
    parser.add_argument('--end', type=date.fromisoformat, required=True)
    parser.add_argument('--frozen-sha256', help='Evaluate only the candidate recorded in the frozen holdout')
    args = parser.parse_args()
    raw = args.dataset.read_bytes()
    if args.frozen_sha256:
        print(json.dumps(evaluate_frozen(raw, expected_sha256=args.frozen_sha256, start=args.start, end=args.end),
                         indent=2, allow_nan=False))
        return
    data = json.loads(raw, parse_float=Decimal)
    print(json.dumps({'mode': 'research', 'dataset_sha256': sha256(raw).hexdigest(),
                      'results': [evaluate(data, horizon=h, start=args.start, end=args.end, version=version)
                                  for version in CHALLENGERS for h in HORIZONS]},
                     indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
