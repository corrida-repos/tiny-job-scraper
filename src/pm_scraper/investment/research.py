"""Deterministic challenger scoring and explicit production promotion."""
from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
import json
from statistics import median
import re

from .calendar import next_session, session_bounds
from .portfolio import number

VERSION = 'quality-value-momentum-v1'
EVALUATION_VERSION = 12
XETRA_PILOT_SCOPE = 'xetra-momentum-v1'
HORIZONS = (7, 30, 90, 180, 365)
FACTORS = ('fcf_yield', 'roic', 'momentum_126', 'revenue_growth', 'interest_coverage')
SKIP_SECTORS = {'Financials', 'Real Estate'}
CHALLENGERS = {
    VERSION: FACTORS,
    'value-v1': ('fcf_yield',),
    'quality-v1': ('roic', 'interest_coverage'),
    'momentum-v1': ('momentum_126',),
    'garp-v1': ('revenue_growth', 'fcf_yield'),
}


def timestamp(value):
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        raise ValueError('A source timestamp must include a time zone')
    return dt


def broker_status(row, instrument, cutoff):
    """Verify the broker check by exact instrument identity and time."""
    if (row['isin'] != instrument.isin or row['currency'] != instrument.currency
            or row['xtb_symbol'] != instrument.symbol or not row['exchange']
            or not row['provider_symbol'] or row['broker_status'] not in ('active', 'close_only', 'suspended', 'delisted')):
        raise ValueError('Instrument mapping or availability is unverified')
    verified = timestamp(row['broker_checked_at'])
    if not cutoff - timedelta(hours=24) <= verified <= cutoff:
        raise ValueError('Broker availability is stale')
    return row['broker_status']


def quote(row, instrument, cutoff, *, allow_close_only=False):
    """Match by identifiers and currency, never by display name or bare ticker."""
    allowed = ('active', 'close_only') if allow_close_only else ('active',)
    if broker_status(row, instrument, cutoff) not in allowed:
        raise ValueError('The broker feed marks the instrument as restricted')
    time = timestamp(row['quoted_at'])
    if not cutoff - timedelta(days=4) <= time <= cutoff:
        raise ValueError('Market price or broker availability is stale')
    number(row['price'], above_zero=True)
    number(row['fx_eur'], above_zero=True)
    return row


def scores(rows, factors=FACTORS):
    groups = {}
    for row in rows:
        sector, region = row.get('sector'), row.get('region')
        if not isinstance(sector, str) or not isinstance(region, str) or not sector or not region or sector in SKIP_SECTORS:
            continue
        try:
            values = [Decimal(str(row[name])) for name in factors]
        except (KeyError, ArithmeticError, ValueError):
            continue
        if all(value.is_finite() for value in values):
            groups.setdefault((sector, region), []).append((row, values))
    result = []
    for group in groups.values():
        if len(group) < 5:
            continue
        columns = list(zip(*(values for _, values in group)))
        for row, values in group:
            percentiles = [
                Decimal(sum(other < value for other in col) * 2 + sum(other == value for other in col))
                / (2 * len(col))
                for value, col in zip(values, columns)
            ]
            result.append((median(percentiles), row))
    return sorted(result, key=lambda pair: (-pair[0], (pair[1].get('market_symbol') or pair[1]['xtb_symbol'])))


def trading_cost(notional, turnover, currency, fee, execution):
    """Estimate EUR costs for one leg, using the configured dated cost schedule."""
    gross = number(notional)
    excess = gross + number(turnover) - number(fee['zero_turnover_eur'])
    basis = fee['commission_basis']
    if basis not in ('excess_only', 'full_order'):
        raise ValueError('Commission basis is unavailable')
    taxable = min(gross, excess) if basis == 'excess_only' else gross
    commission = max(taxable * number(fee['commission']), number(fee['minimum_eur'])) if excess > 0 else Decimal(0)
    conversion = gross * number(fee['conversion']) if currency != 'EUR' else Decimal(0)
    friction = sum(number(execution[field]) for field in ('half_spread', 'slippage', 'transaction_tax'))
    return commission + conversion + gross * friction + number(execution['exchange_fee_eur'])


def cash_equity(row):
    return row.get('execution_type') == 'fully_paid_cash_equity' and row.get('additional_liability') is False


def cash_quantity(budget, unit_cost, step, cost):
    """Find the largest whole number of steps including monotone entry fees."""
    step_cost = step * unit_cost
    low, high = 0, int(budget // step_cost)
    while low < high:
        middle = (low + high + 1) // 2
        gross = middle * step_cost
        if gross + cost(gross) <= budget:
            low = middle
        else:
            high = middle - 1
    return low * step


def entry_price_range(reference):
    return reference * Decimal('0.99'), reference * Decimal('1.01')


def xetra_forecast_quantity(reference, forecast, budget, terms, fee, minimum):
    """Apply the same EUR cash-only profit and budget checks to pilot orders."""
    target = reference * (1 + number(forecast['gross_price_return'], above_zero=True))
    _, high = entry_price_range(reference)
    turnover = number(terms['monthly_turnover_eur'])
    def entry_cost(gross):
        return trading_cost(gross, turnover, 'EUR', fee, terms['buy_costs'])

    quantity = cash_quantity(budget, high, Decimal(1), entry_cost)
    if not quantity or quantity * reference < minimum:
        return Decimal(0)
    entry, exit_ = quantity * high, quantity * target
    net = exit_ - entry - entry_cost(entry) - trading_cost(
        exit_, turnover + entry, 'EUR', fee, terms['sell_costs'])
    return quantity if net > 0 else Decimal(0)


def research_digest(payload):
    return sha256(json.dumps(payload, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def validate_xetra_forecast(forecast, evaluation, research_cutoff, holdout_start):
    return (forecast['method'] == 'median-gross-price-return-v1'
            and forecast['strategy'] == 'momentum-v1'
            and type(forecast['observations']) is int and forecast['observations'] >= 20
            and date.fromisoformat(forecast['training_start']) < date.fromisoformat(forecast['training_end'])
            <= research_cutoff.date() < holdout_start.date()
            and re.fullmatch('[a-f0-9]{64}', forecast['training_sha256'])
            and forecast['holding_days'] == evaluation['horizon_days']
            and number(forecast['budget_eur'], above_zero=True) == number(evaluation['budget_eur'], above_zero=True)
            and number(forecast['minimum_score']) == number(evaluation['minimum_score'])
            and number(forecast['gross_price_return'], above_zero=True) > 0
            and research_digest(forecast) == evaluation['forecast_sha256'])


def promotion_valid(promotion, cutoff, order_size_eur, *, universe='xtb'):
    if not promotion or promotion.get('version') not in CHALLENGERS or promotion.get('holding_days') not in HORIZONS:
        return False
    try:
        evidence = promotion['evidence']
        evaluation = evidence['evaluation']
        metrics = evaluation['metrics']
        if (evaluation['mode'] != 'frozen_holdout' or evaluation.get('evaluation_version') != EVALUATION_VERSION
                or evaluation.get('universe', 'xtb') != universe
                or evaluation['version'] != promotion['version']
                or evaluation['horizon_days'] != promotion['holding_days']
                or not re.fullmatch('[a-f0-9]{64}', evaluation['dataset_sha256'])
                or not re.fullmatch('[a-f0-9]{40}', evaluation['evaluator_commit'])
                or evaluation['issues'] != []
                or number(evaluation['budget_eur'], above_zero=True) != number(order_size_eur, above_zero=True)
                or number(evaluation['minimum_score']) != number(promotion['minimum_score'])):
            return False
        holdout_start = timestamp(evidence['holdout_start'])
        holdout_end = timestamp(evidence['holdout_end'])
        research_cutoff = timestamp(evidence['research_cutoff'])
        if evaluation.get('dataset_scope') == XETRA_PILOT_SCOPE:
            registration = evaluation['registration']
            if (not validate_xetra_forecast(promotion['forecast'], evaluation, research_cutoff, holdout_start)
                    or registration['plan_sha256'] != evaluation['holdout_plan_sha256']
                    or not re.fullmatch(r'[a-f0-9]{64}', registration['plan_sha256'])
                    or not re.fullmatch(r'[a-f0-9]{64}', evaluation['execution_ledger_sha256'])
                    or not re.fullmatch(r'[1-9]\d*', registration['run_id'])
                    or not research_cutoff <= timestamp(registration['registered_at']) < holdout_start):
                return False
        return (research_cutoff < holdout_start < holdout_end < cutoff
                and evaluation['test_start'] == holdout_start.date().isoformat()
                and evaluation['test_end'] == holdout_end.date().isoformat()
                and evidence['point_in_time'] is True and evidence['survivorship_controlled'] is True
                and evidence['execution_costs_validated'] is True and evidence['independently_reviewed'] is True
                and type(metrics['observations']) is int and metrics['observations'] >= 20
                and number(metrics['excess_return'], above_zero=True) > 0
                and bool(promotion['independent_test_report']))
    except (ValueError, KeyError, TypeError, ArithmeticError):
        return False


def recommendations(rows, instruments, cutoff, policy, limit=10):
    """An unpromoted challenger must emit zero production buys."""
    promotion = policy.get('promotion')
    if limit < 1 or not promotion_valid(promotion, cutoff, policy.get('order_size_eur')):
        return []
    fee = policy.get('fees', {})
    if not fee.get('source') or not fee.get('effective') or fee['effective'] > cutoff.date().isoformat():
        return []
    eligible = []
    for row in rows:
        instrument = instruments.get(row.get('xtb_symbol'))
        if not instrument or instrument.close_only:
            continue
        try:
            quote(row, instrument, cutoff)
            if timestamp(row['fundamentals_available_at']) > cutoff:
                continue
            if (row['expense_verified'] is not True or not row['sources'] or not row['thesis']
                    or not cash_equity(row)):
                continue
            eligible.append({**row, 'market_symbol': instrument.symbol, 'name': instrument.name,
                             'minimum': instrument.minimum, 'minimum_currency': instrument.minimum_currency,
                             'quantity_step': instrument.fraction_step or Decimal(1),
                             'execution_minimum': instrument.fraction_minimum or instrument.minimum,
                             'fee_schedule': fee})
        except (ValueError, KeyError, TypeError, ArithmeticError):
            continue
    return rank_recommendations(eligible, cutoff, policy, limit)


def market_recommendations(rows, cutoff, policy, limit=10):
    """Rank verified common-stock listings without broker identifiers or terms."""
    if limit < 1 or not promotion_valid(policy.get('promotion'), cutoff, policy.get('order_size_eur'), universe='market'):
        return []
    xetra_pilot = policy['promotion']['evidence']['evaluation'].get('dataset_scope') == XETRA_PILOT_SCOPE
    if xetra_pilot:
        day = cutoff.date()
        if next_session('XETR', day) != day or cutoff >= session_bounds('XETR', day)[0]:
            return []
    eligible = []
    for row in rows:
        try:
            ticker, exchange, isin = row['ticker'], row['exchange'], row['isin']
            currency = row['currency']
            if (not re.fullmatch(r'[A-Z0-9][A-Z0-9._&-]{0,31}', ticker)
                    or not re.fullmatch(r'[A-Z0-9]{4}', exchange)
                    or not re.fullmatch(r'[A-Z]{2}[A-Z0-9]{9}\d', isin)
                    or not re.fullmatch(r'[A-Z]{3}', currency)
                    or next_session(exchange, cutoff.date()) is None):
                continue
            symbol = f'{exchange}:{ticker}'
            identity_checked = timestamp(row['listing_checked_at'])
            quoted = timestamp(row['quoted_at'])
            signal_at = timestamp(row['signal_available_at' if xetra_pilot else 'fundamentals_available_at'])
            if xetra_pilot and (exchange, currency, row.get('issuer_country'), row.get('region')) != (
                    'XETR', 'EUR', 'DE', 'Germany'):
                continue
            if (row['security_type'] != 'common_stock' or row['listing_status'] != 'active'
                    or not cutoff - timedelta(days=4) <= quoted <= cutoff
                    or not cutoff - timedelta(days=4) <= identity_checked <= cutoff
                    or signal_at > cutoff
                    or (xetra_pilot and not quoted <= signal_at <= cutoff)
                    or not all(row[key] for key in ('provider_symbol', 'name', 'sources', 'thesis'))
                    or row['expense_verified'] is not True or not cash_equity(row)):
                continue
            fee = row['fee_schedule']
            if not fee['source'] or date.fromisoformat(fee['effective']) > cutoff.date():
                continue
            number(row['price'], above_zero=True)
            number(row['fx_eur'], above_zero=True)
            step = number(row['lot_size'], above_zero=True)
            if (xetra_pilot and (step != 1 or number(row['fx_eur']) != 1 or number(row['exit_fx_scenario']) != 1)
                    or step != step.to_integral_value()):
                continue
            minimum = number(row['minimum_notional'])
            # Validate input costs before letting the row affect peer rankings.
            for leg in ('buy_costs', 'sell_costs'):
                trading_cost(policy['order_size_eur'], row['monthly_turnover_eur'], currency, fee, row[leg])
        except (ValueError, KeyError, TypeError, ArithmeticError, AttributeError):
            continue
        eligible.append({**row, 'market_symbol': symbol, 'minimum': minimum, 'execution_minimum': minimum,
                         'minimum_currency': currency, 'quantity_step': step})
    symbols = Counter(row['market_symbol'] for row in eligible)
    listings = Counter((row['exchange'], row['isin']) for row in eligible)
    unique = [row for row in eligible if symbols[row['market_symbol']] == 1
              and listings[row['exchange'], row['isin']] == 1]
    return rank_recommendations(unique, cutoff, policy, limit, xetra_pilot=xetra_pilot)


def rank_recommendations(eligible, cutoff, policy, limit, *, xetra_pilot=False):
    promotion = policy['promotion']
    version = promotion['version']
    output = []
    ranked = scores(eligible, CHALLENGERS[version])
    for score, row in ranked[:1] if xetra_pilot else ranked:
        try:
            price = number(row['price'], above_zero=True)
            fee = row['fee_schedule']
            fx = number(row['fx_eur'], above_zero=True)
            size = number(policy['order_size_eur'], above_zero=True)
            minimum = row['minimum'] * fx
            if row['minimum_currency'] != row['currency'] or size < minimum:
                continue
            fraction = row['quantity_step']
            low, high = entry_price_range(price)
            quantity = None
            if xetra_pilot:
                quantity = xetra_forecast_quantity(price, promotion['forecast'], size, row, fee, row['execution_minimum'])
                if not quantity:
                    continue
                target = price * (1 + number(promotion['forecast']['gross_price_return'], above_zero=True))
            else:
                target = number(row['estimated_fair_value'], above_zero=True)
            turnover = number(row['monthly_turnover_eur'])
            def entry_cost(gross):
                return trading_cost(gross, turnover, row['currency'], fee, row['buy_costs'])

            if quantity is None:
                quantity = cash_quantity(size, high * fx, fraction, entry_cost)
            if not quantity or quantity * price < row['execution_minimum']:
                continue
            entry = quantity * high * fx
            entry_fees = entry_cost(entry)
            exit_fx = number(row['exit_fx_scenario'], above_zero=True)
            proceeds = quantity * target * exit_fx
            exit_fees = trading_cost(proceeds, turnover + entry, row['currency'], fee, row['sell_costs'])
            net = proceeds - entry - entry_fees - exit_fees
            if net <= 0 or score < Decimal(str(promotion['minimum_score'])):
                continue
            days = promotion['holding_days']
            planned = cutoff.date() + timedelta(days=days)
            session = next_session(row['exchange'], planned)
            if session is None:
                continue
            output.append(dict(
                rank=len(output)+1, symbol=row['market_symbol'], name=row['name'],
                isin=row['isin'], cutoff=cutoff.isoformat(), quantity_step=str(fraction),
                minimum=str(row['execution_minimum']),
                quantity=str(quantity), max_entry_cost_eur=str((entry + entry_fees).quantize(Decimal('.01'))),
                entry_fees_eur=str(entry_fees.quantize(Decimal('.01'))),
                exit_fees_eur=str(exit_fees.quantize(Decimal('.01'))),
                entry_fx_eur=str(fx), exit_fx_eur=str(exit_fx),
                exchange=row['exchange'], currency=row['currency'], quote_timestamp=row['quoted_at'],
                price=str(price), entry_low=str(low), entry_high=str(high),
                target=str(target), net_eur=str(net.quantize(Decimal('.01'))), holding_days=days,
                exit_on=session.isoformat(),
                early_exit=row['early_exit'], downside=row['downside'], score=str(round(score, 4)),
                capital_at_risk='The entire purchase amount and applicable costs can be lost.',
                strategy=version, thesis=row['thesis'], catalysts=row.get('catalysts', []),
                risks=row['risks'], confidence=promotion['independent_test_report'], sources=row['sources'],
                valuation_method=('Frozen momentum price forecast' if xetra_pilot else row.get('valuation_method')),
                **({'signal_available_at': row['signal_available_at'], 'forecast_only': True}
                   if xetra_pilot else {'fundamentals_available_at': row['fundamentals_available_at']}),
                financial_metrics={factor: str(Decimal(str(row[factor]))) for factor in CHALLENGERS[version]},
                fee_source=fee['source'], fees_effective=fee['effective'],
                fee_document_sha256=fee.get('source_sha256'),
            ))
        except (ValueError, KeyError, ArithmeticError, TypeError):
            continue
        if len(output) >= min(10, limit):
            break
    return output
