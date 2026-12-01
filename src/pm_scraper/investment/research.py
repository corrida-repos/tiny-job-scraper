"""Deterministic challenger scoring and explicit production promotion."""
from datetime import datetime, timedelta
from decimal import Decimal
from statistics import median
import re

from .calendar import next_session
from .portfolio import number

VERSION = 'quality-value-momentum-v1'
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


def quote(row, instrument, cutoff):
    """Match by identifiers and currency, never by display name or bare ticker."""
    if (row['isin'] != instrument.isin or row['currency'] != instrument.currency
            or row['xtb_symbol'] != instrument.symbol or not row['exchange']
            or not row['provider_symbol'] or row['broker_status'] != 'active'):
        raise ValueError('Instrument mapping or availability is unverified')
    time = timestamp(row['quoted_at'])
    verified = timestamp(row['broker_checked_at'])
    if not (cutoff - timedelta(days=4) <= time <= cutoff
            and cutoff - timedelta(hours=24) <= verified <= cutoff):
        raise ValueError('Market price or broker availability is stale')
    number(row['price'], above_zero=True)
    number(row['fx_eur'], above_zero=True)
    return row


def scores(rows, factors=FACTORS):
    groups = {}
    for row in rows:
        if row.get('sector') in SKIP_SECTORS or not row.get('sector') or not row.get('region'):
            continue
        if not all(name in row for name in factors):
            continue
        values = [Decimal(str(row[name])) for name in factors]
        if all(value.is_finite() for value in values):
            groups.setdefault((row['sector'], row['region']), []).append((row, values))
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
    return sorted(result, key=lambda pair: (-pair[0], pair[1]['xtb_symbol']))


def trading_cost(notional, turnover, currency, fee, execution):
    """Estimate EUR costs for one leg, using the configured dated cost schedule."""
    gross = number(notional)
    crossed = gross + number(turnover) > number(fee['zero_turnover_eur'])
    # Charge on the entire crossing order as a conservative estimate.
    commission = max(gross * number(fee['commission']), number(fee['minimum_eur'])) if crossed else Decimal(0)
    conversion = gross * number(fee['conversion']) if currency != 'EUR' else Decimal(0)
    friction = sum(number(execution[field]) for field in ('half_spread', 'slippage', 'transaction_tax'))
    return commission + conversion + gross * friction + number(execution['exchange_fee_eur'])


def promotion_valid(promotion, cutoff):
    if not promotion or promotion.get('version') not in CHALLENGERS or promotion.get('holding_days') not in HORIZONS:
        return False
    try:
        evidence = promotion['evidence']
        if not re.fullmatch('[a-f0-9]{64}', evidence['dataset_sha256']):
            return False
        return (timestamp(evidence['research_cutoff']) < timestamp(evidence['holdout_start'])
                < timestamp(evidence['holdout_end']) < cutoff
                and evidence['point_in_time'] is True and evidence['survivorship_controlled'] is True
                and evidence['execution_costs_validated'] is True and evidence['independently_reviewed'] is True
                and evidence['cohorts'] >= 20 and number(evidence['net_excess_return'], above_zero=True) > 0
                and bool(promotion['independent_test_report']))
    except (ValueError, KeyError, TypeError, ArithmeticError):
        return False


def recommendations(rows, instruments, cutoff, policy, limit=10):
    """An unpromoted challenger must emit zero production buys."""
    promotion = policy.get('promotion')
    if limit < 1 or not promotion_valid(promotion, cutoff):
        return []
    version = promotion['version']
    fee = policy['fees']
    if not fee.get('source') or not (fee['effective'] <= cutoff.date().isoformat() <= fee['review_by']):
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
                    or row.get('execution_type') != 'fully_paid_cash_equity'
                    or row.get('additional_liability') is not False):
                continue
            eligible.append(row)
        except (ValueError, KeyError, TypeError, ArithmeticError):
            continue
    output = []
    for score, row in scores(eligible, CHALLENGERS[version]):
        try:
            price = number(row['price'], above_zero=True)
            instrument = instruments[row['xtb_symbol']]
            fx = number(row['fx_eur'], above_zero=True)
            size = number(policy['order_size_eur'], above_zero=True)
            minimum = instrument.minimum * fx
            if instrument.minimum_currency != instrument.currency or size < minimum:
                continue
            fraction = instrument.fraction_step or Decimal(1)
            high = price * Decimal('1.01')
            target = number(row['estimated_fair_value'], above_zero=True)
            turnover = row['monthly_turnover_eur']
            # Find the largest allowed lot with the high-end entry and all
            # estimated entry costs inside the cash budget. Costs are monotone.
            step_cost = fraction * high * fx
            low_steps, high_steps = 0, int(size // step_cost)
            while low_steps < high_steps:
                mid = (low_steps + high_steps + 1) // 2
                gross = mid * step_cost
                if gross + trading_cost(gross, turnover, instrument.currency, fee, row['buy_costs']) <= size:
                    low_steps = mid
                else:
                    high_steps = mid - 1
            quantity = low_steps * fraction
            if not quantity or quantity * price < (instrument.fraction_minimum or instrument.minimum):
                continue
            entry = quantity * high * fx
            entry_fees = trading_cost(entry, turnover, instrument.currency, fee, row['buy_costs'])
            proceeds = quantity * target * number(row['exit_fx_scenario'], above_zero=True)
            net = proceeds - entry - entry_fees
            net -= trading_cost(proceeds, turnover + entry, instrument.currency, fee, row['sell_costs'])
            if net <= 0 or score < Decimal(str(promotion['minimum_score'])):
                continue
            days = promotion['holding_days']
            planned = cutoff.date() + timedelta(days=days)
            session = next_session(row['exchange'], planned)
            if session is None:
                continue
            output.append(dict(
                rank=len(output)+1, symbol=instrument.symbol, name=instrument.name,
                isin=instrument.isin, cutoff=cutoff.isoformat(), quantity_step=str(fraction),
                minimum=str(instrument.fraction_minimum or instrument.minimum),
                quantity=str(quantity), max_entry_cost_eur=str((entry + entry_fees).quantize(Decimal('.01'))),
                exchange=row['exchange'], currency=instrument.currency, quote_timestamp=row['quoted_at'],
                price=str(price), entry_low=str(price * Decimal('0.99')), entry_high=str(high),
                target=str(target), net_eur=str(net.quantize(Decimal('.01'))), holding_days=days,
                exit_on=session.isoformat(),
                early_exit=row['early_exit'], downside=row['downside'], score=str(round(score, 4)),
                capital_at_risk='The entire purchase amount and applicable costs can be lost.',
                strategy=version, thesis=row['thesis'], catalysts=row.get('catalysts', []),
                risks=row['risks'], confidence=promotion['independent_test_report'], sources=row['sources'],
            ))
        except (ValueError, KeyError, ArithmeticError, TypeError):
            continue
        if len(output) >= min(10, limit):
            break
    return output
