"""Evaluate fixed, non-overlapping challenger cohorts on declared independent windows."""
import argparse
from datetime import date, timedelta
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
from statistics import mean, median, pstdev

from .calendar import last_sessions, next_session, session_bounds, sessions_between
from .execution_evidence import OPENING_COST_LOOKBACK
from .holdout_registration import plan_digest
from .momentum_inputs import decision_date
from .portfolio import number
from .research import (
    CHALLENGERS, EVALUATION_VERSION, HORIZONS, VERSION, XETRA_PILOT_SCOPE,
    cash_equity, cash_quantity, entry_price_range, research_digest, scores, timestamp, trading_cost,
    validate_xetra_forecast, xetra_forecast_quantity,
)


def statistics(positions, benchmark, elapsed, benchmark_wealth):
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
    annualise = lambda wealth: wealth ** (365 / elapsed) - 1
    periods = len(returns) * 365 / elapsed
    vol = pstdev(returns)
    downside = mean(min(0, r) ** 2 for r in returns) ** .5
    positive, negative = sum(r for r in returns if r > 0), -sum(r for r in returns if r < 0)
    market = 1.0
    for change in benchmark_returns:
        market *= 1 + change
    annual = annualise(equity)
    annual_market = annualise(benchmark_wealth) if benchmark_wealth is not None else None
    return {
        'observations': len(positions), 'annualised_return': annual,
        'benchmark': benchmark, 'benchmark_annualised_return': annual_market,
        'benchmark_annualised_return_during_cohort_holds': annualise(market),
        'excess_return': annual - annual_market if annual_market is not None else None,
        'sharpe_zero_risk_free': mean(returns) / vol * periods ** .5 if vol else None,
        'sortino_zero_target': mean(returns) / downside * periods ** .5 if downside else None,
        'max_drawdown_at_cohort_exits': drawdown, 'annualised_volatility': vol * periods ** .5,
        'win_rate': sum(r > 0 for r in returns) / len(returns),
        'profit_factor': positive / negative if negative else None,
        'gross_notional_turnover_in_cohorts': sum(row['turnover'] for row in positions),
        'modeled_execution_costs_eur': sum(row['cost_eur'] for row in positions),
        'average_holding_days': mean((r['exit'] - r['entry']).days for r in positions),
        'mean_return_in_up_markets': mean(r for r, b in zip(returns, benchmark_returns) if b >= 0)
        if any(b >= 0 for b in benchmark_returns) else None,
        'mean_return_in_down_markets': mean(r for r, b in zip(returns, benchmark_returns) if b < 0)
        if any(b < 0 for b in benchmark_returns) else None,
    }


def xetra_benchmark_window(levels, start, end):
    first = next_session('XETR', start)
    last = last_sessions('XETR', end, 1)[-1]
    if first is None or first >= last:
        raise ValueError('Xetra evaluation needs two regular opening sessions')
    return float(number(levels[str(last)], above_zero=True) / number(levels[str(first)], above_zero=True))


def benchmark_window(levels, start, end):
    observations = {date.fromisoformat(day): level for day, level in levels.items()}
    start_day = max((day for day in observations if start - timedelta(days=7) <= day < start), default=None)
    end_day = max((day for day in observations if end - timedelta(days=7) <= day <= end), default=None)
    if start_day is None or end_day is None or end_day < start:
        raise ValueError('Missing benchmark levels at test window boundaries')
    return float(number(observations[end_day], above_zero=True) / number(observations[start_day], above_zero=True))


def xetra_decisions(data, start, end):
    by_day = {}
    for event in data['signals']:
        day = decision_date(timestamp(event['cutoff']))
        if day is not None:
            by_day.setdefault(str(day), []).append(event)
    for day in sessions_between('XETR', start, end):
        key = str(day)
        review = data.get('decision_days', {}).get(key)
        events = by_day.get(key, [])
        if review and len(events) <= 1:
            cutoff = timestamp(review['cutoff'])
            event = events[0] if events else {'cutoff': review['cutoff'], 'rows': []}
            if (decision_date(cutoff) == day and timestamp(event['cutoff']) == cutoff
                    and sorted(row['provider_symbol'] for row in event['rows']) == sorted(review['eligible_isins'])):
                yield day, event
                continue
        yield day, None


def evaluate(data, *, horizon, start, end, size=Decimal(250), version=VERSION, minimum_score=Decimal(0),
             forecast=None, audit=False):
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
        parsed = ((timestamp(point['open_at']), point) for point in series)
        ordered = sorted((bar for bar in parsed if bar[0].date() <= end), key=lambda bar: bar[0])
        if len(ordered) != len({time for time, _ in ordered}) or any(
            point.get('delisting_settlement') is True for _, point in ordered[:-1]
        ):
            raise ValueError('Historical series has duplicate or post-delisting events')
        bars[symbol] = ordered
    costs = data['fees']
    output = []
    ledger = []
    issues = []
    xetra_pilot = data.get('dataset_scope') == XETRA_PILOT_SCOPE
    if xetra_pilot:
        if version != 'momentum-v1':
            raise ValueError('The Xetra pilot supplies momentum inputs only')
        if data.get('equity_reference') != 'esma-firds' or data.get('trade_reference') != 'xetra-exact-segment':
            raise ValueError('The Xetra pilot requires dated ESMA classification and segment-matched trade evidence')
        if not date.fromisoformat(data['coverage_start']) < start <= end <= date.fromisoformat(data['coverage_end']):
            raise ValueError('Evaluation is outside the reviewed Xetra evidence window')
        issues.extend(f"{gap['date']} · {gap['message']}" for gap in data['evidence_issues']
                      if start - timedelta(days=7) <= date.fromisoformat(gap['date']) <= end)
    levels = data['benchmark']['levels']
    try:
        compare_window = xetra_benchmark_window if xetra_pilot else benchmark_window
        benchmark_wealth = compare_window(levels, start, end)
    except (ValueError, KeyError, TypeError, ArithmeticError):
        issues.append('Missing benchmark levels at test window boundaries')
        benchmark_wealth = None
    free_after = None
    events = (xetra_decisions(data, start, end) if xetra_pilot else
              ((timestamp(event['cutoff']).date(), event)
               for event in sorted(data['signals'], key=lambda row: timestamp(row['cutoff']))))
    for day, event in events:
        if not start <= day < end:
            continue
        scheduled_exit = None
        if xetra_pilot:
            scheduled_exit = next_session('XETR', day + timedelta(days=horizon))
            if scheduled_exit is None:
                issues.append('Missing the scheduled Xetra exit session')
                break
            if scheduled_exit > end or (free_after is not None and session_bounds('XETR', day)[0] <= free_after):
                continue
            if event is None:
                issues.append(f'{day} · Missing reviewed Xetra screening results')
                break
        cutoff = timestamp(event['cutoff'])
        if free_after is not None and cutoff < free_after:
            continue
        candidates = [row for row in event['rows']
                      if row['tradable_at_cutoff'] is True and cash_equity(row)
                      and timestamp(row['available_at']) <= cutoff]
        ranked = scores(candidates, CHALLENGERS[version])
        if not ranked or ranked[0][0] < threshold:
            continue
        score, row = ranked[0]
        planned_quantity = None
        if forecast is not None:
            try:
                reference = number(row['reference_price_eur'], above_zero=True)
                terms = row['order_terms']
                fee = costs[terms['fee_schedule']]
                prior = last_sessions('XETR', day - timedelta(days=1), OPENING_COST_LOOKBACK)
                if (timestamp(terms['available_at']) > cutoff
                        or terms['opening_cost_sessions'] != [str(session) for session in prior]
                        or not date.fromisoformat(fee['effective']) <= day <= date.fromisoformat(fee['verified_through'])):
                    raise ValueError('Missing cost model at the signal cutoff')
                planned_quantity = xetra_forecast_quantity(reference, forecast, size, terms, fee,
                                                           number(row['minimum'], above_zero=True))
            except (ValueError, KeyError, TypeError, ArithmeticError):
                issues.append('Missing verified Xetra order terms at the decision cutoff')
                break
            if not planned_quantity:
                continue
        series = bars.get(row['provider_symbol'], [])
        future = [(time, point) for time, point in series if cutoff < time]
        if xetra_pilot and (not future or future[0][0].date() != day
                            or future[0][1].get('delisting_settlement') is True):
            issues.append('Missing the scheduled Xetra entry session')
            break
        if not future:
            if day + timedelta(days=7) <= end:
                issues.append('Missing next session or delisting execution data')
            continue
        if future[0][1].get('delisting_settlement') is True:
            issues.append('Missing next session or delisting execution data')
            continue
        entry_time, entry = future[0]
        opened = entry_time.date()
        if opened > day + timedelta(days=7):
            issues.append('Opening price unreasonably delayed')
            continue
        deadline = opened + timedelta(days=horizon)
        # Check the opening against the predeclared order before looking for any exit.
        try:
            if not entry['liquidity_ok']:
                raise ValueError('Entry liquidity is unsupported')
            price = number(entry['open'], above_zero=True)
            if forecast is not None:
                low, high = entry_price_range(reference)
                impact = number(entry['costs']['half_spread']) + number(entry['costs']['slippage'])
                if not low <= price * (1 + impact) <= high:
                    continue
            entry_fx = number(entry['fx_eur'], above_zero=True)
            step = number(row['quantity_step'], above_zero=True)

            def cost(gross):
                return trading_cost(gross, entry['prior_monthly_turnover_eur'], row['currency'],
                                    costs[entry['fee_schedule']], entry['costs'])

            quantity = (planned_quantity if planned_quantity is not None else
                        cash_quantity(size, price * entry_fx, step, cost))
            if not quantity or quantity * price < number(row['minimum'], above_zero=True):
                issues.append('Cash budget did not support the historical order minimum')
                continue
            if xetra_pilot and quantity > number(entry['opening_book']['ask_quantity'], above_zero=True):
                continue
            entry_gross = quantity * price * entry_fx
            entry_cost = cost(entry_gross)
            invested = entry_gross + entry_cost
            if invested > size:
                continue
            exit_event = next(((time, point) for time, point in future[1:]
                               if time.date() >= deadline or point.get('delisting_settlement') is True), None)
            if not exit_event:
                if xetra_pilot:
                    issues.append('Missing the scheduled Xetra exit session')
                    break
                if deadline + timedelta(days=7) <= end:
                    issues.append('Missing exit, suspension or corporate action data')
                continue
            closed_time, exit_bar = exit_event
            closed = closed_time.date()
            settlement = exit_bar.get('delisting_settlement') is True
            if not settlement and (closed > deadline + timedelta(days=7) or not exit_bar['liquidity_ok']):
                raise ValueError('Exit date or liquidity is unsupported')
            if xetra_pilot and (closed > scheduled_exit if settlement else closed != scheduled_exit):
                issues.append('Missing the scheduled Xetra exit session')
                break
            entry_factor = number(entry['share_factor'], above_zero=True) if xetra_pilot else Decimal(1)
            exit_factor = number(exit_bar['share_factor'], above_zero=True) if xetra_pilot else Decimal(1)
            exit_quantity = quantity * exit_factor / entry_factor
            if xetra_pilot and exit_quantity != exit_quantity.to_integral_value():
                raise ValueError('Fractional corporate-action proceeds are unreconciled')
            if settlement:
                exit_value = exit_quantity * number(exit_bar['net_settlement_eur_per_share'])
                gross_exit = exit_cost = Decimal(0)
            else:
                if xetra_pilot and exit_quantity > number(exit_bar['opening_book']['bid_quantity'], above_zero=True):
                    issues.append('The sampled opening bid could not cover the planned exit')
                    break
                gross_exit = exit_quantity * number(exit_bar['open'], above_zero=True) * number(exit_bar['fx_eur'], above_zero=True)
                exit_cost = trading_cost(gross_exit, exit_bar['prior_monthly_turnover_eur'], row['currency'],
                                         costs[exit_bar['fee_schedule']], exit_bar['costs'])
                exit_value = gross_exit - exit_cost
            distributions = number(exit_bar['cumulative_net_cash_eur']) - number(entry['cumulative_net_cash_eur'])
            if exit_value < 0 or distributions < 0:
                raise ValueError('Execution would require additional cash')
            dividend_cash = distributions * quantity / entry_factor
            pnl = exit_value + dividend_cash - invested
            market_start = number(levels[str(opened)], above_zero=True)
            market_end = number(levels[str(closed)], above_zero=True)
        except (ValueError, KeyError, TypeError, ArithmeticError):
            issues.append('Execution price, corporate action, costs or benchmark missing')
            if xetra_pilot:
                break
            continue
        # Include cash left idle when the budget cannot buy another increment.
        output.append({'entry': opened, 'exit': closed, 'return': float(pnl / size),
                       'turnover': float((entry_gross + gross_exit) / size), 'cost_eur': float(entry_cost + exit_cost),
                       'benchmark': float(market_end / market_start - 1),
                       'gross_price_return': (exit_value + exit_cost) / entry_gross - 1})
        if audit:
            ledger.append({
                'instrument': row['provider_symbol'], 'symbol': row.get('market_symbol'),
                'decision_at': cutoff.isoformat(), 'score': str(score), 'currency': row['currency'],
                'entry_at': entry_time.isoformat(), 'exit_at': closed_time.isoformat(),
                'scheduled_exit': str(scheduled_exit) if scheduled_exit else None,
                'entry_quantity': str(quantity), 'exit_quantity': str(exit_quantity),
                'raw_entry_price': str(price), 'raw_exit_price': None if settlement else str(exit_bar['open']),
                'entry_fx_eur': str(entry_fx), 'exit_fx_eur': None if settlement else str(exit_bar['fx_eur']),
                'entry_cost_eur': str(entry_cost), 'exit_cost_eur': str(exit_cost),
                'entry_notional_eur': str(entry_gross), 'idle_cash_eur': str(size - invested),
                'net_exit_proceeds_eur': str(exit_value), 'net_dividend_eur': str(dividend_cash),
                'outcome': 'delisting_settlement' if settlement else 'scheduled_sale',
                'net_pnl_eur': str(pnl), 'benchmark_return': str(market_end / market_start - 1),
                'entry_evidence_source': entry.get('source'), 'exit_evidence_source': exit_bar.get('source'),
            })
        free_after = closed_time
    metrics = statistics(output, data['benchmark']['name'], (end - start).days, benchmark_wealth)
    if xetra_pilot and output:
        metrics['median_gross_price_return'] = str(median(row['gross_price_return'] for row in output))
    result = {'version': version, 'horizon_days': horizon, 'test_start': start.isoformat(),
              'test_end': end.isoformat(), 'issues': issues, 'metrics': metrics,
              'eligible_for_promotion': False}
    if audit:
        result.update(execution_ledger=ledger, execution_ledger_sha256=research_digest(ledger))
    return result


def fit_xetra_forecast(raw, *, expected_sha256, start, end, horizon, budget, minimum_score):
    """Learn a price-return estimate on research data before an independent holdout."""
    digest = sha256(raw).hexdigest()
    if digest != expected_sha256:
        raise ValueError('Forecast training dataset digest mismatch')
    data = json.loads(raw, parse_float=Decimal)
    if data.get('dataset_scope') != XETRA_PILOT_SCOPE:
        raise ValueError('Forecast needs a reviewed Xetra pilot dataset')
    if 'holdout_plan' in data and end >= date.fromisoformat(data['holdout_plan']['test_start']):
        raise ValueError('Forecast training overlaps the frozen holdout')
    result = evaluate(data, horizon=horizon, start=start, end=end, size=budget,
                      version='momentum-v1', minimum_score=minimum_score)
    metrics = result['metrics']
    if (result['issues'] or metrics['observations'] < 20
            or number(metrics['excess_return'], above_zero=True) <= 0):
        raise ValueError('Forecast training did not pass the evidence and performance checks')
    price_return = number(metrics['median_gross_price_return'], above_zero=True)
    return {'method': 'median-gross-price-return-v1', 'strategy': 'momentum-v1', 'training_sha256': digest,
            'training_start': start.isoformat(), 'training_end': end.isoformat(), 'holding_days': horizon,
            'budget_eur': str(number(budget, above_zero=True)), 'minimum_score': str(number(minimum_score)),
            'observations': metrics['observations'], 'gross_price_return': str(price_return)}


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
    universe = plan.get('universe', 'xtb')
    if universe not in ('xtb', 'market') or data.get('universe', 'xtb') != universe:
        raise ValueError('Holdout universe differs from the frozen plan')
    budget = number(plan['budget_eur'], above_zero=True)
    threshold = number(plan['minimum_score'])
    forecast = None
    forecast_metadata = {}
    if data.get('dataset_scope') == XETRA_PILOT_SCOPE:
        forecast_metadata.update(holdout_plan_sha256=plan_digest(plan),
                                 research_through=data['research_through'])
    if data.get('dataset_scope') == XETRA_PILOT_SCOPE and 'forecast' in plan:
        forecast = plan['forecast']
        forecast_metadata['forecast_sha256'] = research_digest(forecast)
        evaluation = {**forecast_metadata, 'horizon_days': plan['horizon_days'],
                      'budget_eur': str(budget), 'minimum_score': str(threshold)}
        research_end = timestamp(data['research_through'] + 'T23:59:59Z')
        if not validate_xetra_forecast(forecast, evaluation, research_end,
                                      timestamp(start.isoformat() + 'T00:00:00Z')):
            raise ValueError('Forecast evidence differs from the frozen holdout plan')
    result = evaluate(data, horizon=plan['horizon_days'], start=start, end=end,
                      size=budget, version=plan['version'], minimum_score=threshold, forecast=forecast,
                      audit=data.get('dataset_scope') == XETRA_PILOT_SCOPE)
    return {
        'mode': 'frozen_holdout', 'dataset_sha256': digest, 'evaluation_version': EVALUATION_VERSION,
        'budget_eur': str(budget), 'minimum_score': str(threshold), 'universe': universe,
        **({'dataset_scope': XETRA_PILOT_SCOPE} if data.get('dataset_scope') == XETRA_PILOT_SCOPE else {}), **forecast_metadata, **result,
    }


def research_results(data, start, end):
    holdout = data.get('holdout_plan')
    if holdout is not None and end >= date.fromisoformat(holdout['test_start']):
        raise ValueError('Research must finish before the frozen holdout starts')
    versions = ('momentum-v1',) if data.get('dataset_scope') == XETRA_PILOT_SCOPE else CHALLENGERS
    return [evaluate(data, horizon=h, start=start, end=end, version=version)
            for version in versions for h in HORIZONS]


def evaluate_walk_forward(data, *, start, end):
    plan = data['walk_forward']
    minimum = plan['minimum_train_observations']
    folds = []
    previous_test_end = None
    for fold in plan['folds']:
        train_start, train_end, test_start, test_end = (
            date.fromisoformat(fold[key]) for key in ('train_start', 'train_end', 'test_start', 'test_end')
        )
        if not (start <= train_start < train_end < test_start < test_end <= end):
            raise ValueError('Walk-forward fold is outside research bounds or training overlaps the test')
        if previous_test_end is not None and previous_test_end >= test_start:
            raise ValueError('Walk-forward test periods must be ordered and disjoint')
        previous_test_end = test_end
        folds.append((train_start, train_end, test_start, test_end))
    if not folds or type(minimum) is not int or minimum < 2:
        raise ValueError('Walk-forward research needs folds and a minimum of two training observations')
    holdout = data.get('holdout_plan')
    if holdout is not None and end >= date.fromisoformat(holdout['test_start']):
        raise ValueError('Walk-forward research must finish before the frozen holdout starts')
    results = []
    for train_start, train_end, test_start, test_end in folds:
        training = research_results(data, train_start, train_end)
        eligible = [row for row in training if not row['issues']
                    and row['metrics']['observations'] >= minimum
                    and row['metrics'].get('sharpe_zero_risk_free') is not None
                    and row['metrics'].get('excess_return') is not None
                    and row['metrics']['excess_return'] > 0]
        selected = max(eligible, key=lambda row: (row['metrics']['sharpe_zero_risk_free'],
                                                  row['metrics']['excess_return']), default=None)
        test = (evaluate(data, horizon=selected['horizon_days'], start=test_start, end=test_end,
                         version=selected['version']) if selected else None)
        results.append({'train_start': str(train_start), 'train_end': str(train_end),
                        'test_start': str(test_start), 'test_end': str(test_end),
                        'training': training, 'out_of_sample': test})
    return {'mode': 'walk_forward_research', 'minimum_train_observations': minimum,
            'folds': results, 'eligible_for_promotion': False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset', type=Path)
    parser.add_argument('--start', type=date.fromisoformat, required=True)
    parser.add_argument('--end', type=date.fromisoformat, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--frozen-sha256', help='Evaluate only the candidate recorded in the frozen holdout')
    mode.add_argument('--walk-forward', action='store_true', help='Run the predeclared research folds')
    mode.add_argument('--fit-forecast-sha256', help='Fit the Xetra forecast on a pinned research dataset')
    parser.add_argument('--horizon', type=int, choices=HORIZONS)
    parser.add_argument('--budget-eur', type=Decimal, default=Decimal(250))
    parser.add_argument('--minimum-score', type=Decimal, default=Decimal(0))
    args = parser.parse_args()
    raw = args.dataset.read_bytes()
    if args.fit_forecast_sha256:
        if args.horizon is None:
            parser.error('--fit-forecast-sha256 requires --horizon')
        model = fit_xetra_forecast(raw, expected_sha256=args.fit_forecast_sha256,
                                  start=args.start, end=args.end, horizon=args.horizon,
                                  budget=args.budget_eur, minimum_score=args.minimum_score)
        print(json.dumps(model, indent=2, allow_nan=False))
        return
    if args.frozen_sha256:
        print(json.dumps(evaluate_frozen(raw, expected_sha256=args.frozen_sha256, start=args.start, end=args.end),
                         indent=2, allow_nan=False))
        return
    data = json.loads(raw, parse_float=Decimal)
    result = (evaluate_walk_forward(data, start=args.start, end=args.end) if args.walk_forward else
              {'mode': 'research', 'results': research_results(data, args.start, args.end)})
    print(json.dumps({**result, 'dataset_sha256': sha256(raw).hexdigest()}, indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
