"""Evaluate fixed, non-overlapping challenger cohorts on declared independent windows."""
import argparse
from datetime import date, timedelta
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
from statistics import mean, pstdev

from .portfolio import number
from .research import CHALLENGERS, HORIZONS, VERSION, scores, timestamp, trading_cost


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


def evaluate(data, *, horizon, start, end, size=Decimal(250), version=VERSION):
    if horizon not in HORIZONS or start <= date.fromisoformat(data['research_through']) or end <= start:
        raise ValueError('Test window overlaps strategy research or is invalid')
    if not data['benchmark']['total_return_eur']:
        raise ValueError('An EUR total-return benchmark is required')
    bars = data['bars']
    costs = data['fees']
    output = []
    issues = []
    free_after = start
    for event in sorted(data['signals'], key=lambda row: row['cutoff']):
        cutoff = timestamp(event['cutoff'])
        day = cutoff.date()
        if not (free_after <= day < end):
            continue
        candidates = [row for row in event['rows']
                      if row['tradable_at_cutoff'] is True and timestamp(row['available_at']) <= cutoff]
        ranked = scores(candidates, CHALLENGERS[version])
        if not ranked:
            continue
        _, row = ranked[0]
        series = bars.get(row['provider_symbol'], [])
        entry = next((point for point in series if cutoff < timestamp(point['open_at'])), None)
        if not entry:
            issues.append('Missing next session or delisting execution data')
            continue
        opened = timestamp(entry['open_at']).date()
        if opened > day + timedelta(days=7):
            issues.append('Opening price unreasonably delayed')
            continue
        deadline = opened + timedelta(days=horizon)
        exit_bar = next((point for point in series if timestamp(point['open_at']).date() >= deadline), None)
        if not exit_bar:
            if deadline <= end:
                issues.append('Missing exit, suspension or corporate action data')
            continue
        closed = timestamp(exit_bar['open_at']).date()
        if closed > end:
            continue
        # The feed must pre-reconcile split-adjusted execution units and cash distributions.
        try:
            if closed > deadline + timedelta(days=7) or not entry['liquidity_ok'] or not exit_bar['liquidity_ok']:
                raise ValueError('Execution dates or liquidity are unsupported')
            price = number(entry['open'], above_zero=True)
            entry_fx = number(entry['fx_eur'], above_zero=True)
            quantity = size / (price * entry_fx)
            gross_exit = quantity * number(exit_bar['open'], above_zero=True) * number(exit_bar['fx_eur'], above_zero=True)
            entry_cost = trading_cost(size, entry['prior_monthly_turnover_eur'], row['currency'],
                                      costs[entry['fee_schedule']], entry['costs'])
            exit_cost = trading_cost(gross_exit, exit_bar['prior_monthly_turnover_eur'], row['currency'],
                                     costs[exit_bar['fee_schedule']], exit_bar['costs'])
            distributions = number(exit_bar['cumulative_net_cash_eur']) - number(entry['cumulative_net_cash_eur'])
            pnl = gross_exit + distributions * quantity - exit_cost - size - entry_cost
            market_start = number(data['benchmark']['levels'][str(opened)], above_zero=True)
            market_end = number(data['benchmark']['levels'][str(closed)], above_zero=True)
        except (ValueError, KeyError, TypeError, ArithmeticError):
            issues.append('Execution price, corporate action, costs or benchmark missing')
            continue
        output.append({'entry': opened, 'exit': closed, 'return': float(pnl / (size + entry_cost)),
                       'benchmark': float(market_end / market_start - 1)})
        free_after = closed
    return {'version': version, 'horizon_days': horizon, 'test_start': start.isoformat(),
            'test_end': end.isoformat(), 'issues': issues,
            'metrics': statistics(output, data['benchmark']['name']),
            'eligible_for_promotion': False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset', type=Path)
    parser.add_argument('--start', type=date.fromisoformat, required=True)
    parser.add_argument('--end', type=date.fromisoformat, required=True)
    args = parser.parse_args()
    raw = args.dataset.read_bytes()
    data = json.loads(raw)
    print(json.dumps({'dataset_sha256': sha256(raw).hexdigest(),
                      'results': [evaluate(data, horizon=h, start=args.start, end=args.end, version=version)
                                  for version in CHALLENGERS for h in HORIZONS]},
                     indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
