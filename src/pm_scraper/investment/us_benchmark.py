"""Reconstruct a US total-return benchmark over the same EUR valuation window."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from .calendar import session_bounds, sessions_between
from .ecb_fx import UsdEurReferences
from .portfolio import number
from .us_action_history import ActionHistory


@dataclass(frozen=True)
class BenchmarkBar:
    opening_usd: Decimal
    closing_usd: Decimal


def total_return_factor(
    bars: dict[date, BenchmarkBar], actions: ActionHistory, references: UsdEurReferences,
    start: date, end: date, *, ticker: str = 'SPY',
) -> Decimal:
    """Value dividends reinvested in the benchmark, gross of personal tax."""
    sessions = tuple(sessions_between('XNYS', start, end))
    if not sessions or sessions[0] != start or sessions[-1] != end:
        raise ValueError('Benchmark requires exact regular-session valuation endpoints')
    if not actions.start <= start <= end <= actions.end:
        raise ValueError('Benchmark corporate-action history is incomplete')
    first = bars[start]
    previous_close = number(first.closing_usd, above_zero=True)
    growth = previous_close / number(first.opening_usd, above_zero=True)
    previous_day = start
    for day in sessions[1:]:
        close = number(bars[day].closing_usd, above_zero=True)
        effect = actions.close_interval(previous_day, day, ticker)
        growth *= (close * effect.new_shares_per_prior_share + effect.cash_usd_per_prior_share) / previous_close
        previous_day, previous_close = day, close
    opening_fx = references.at(session_bounds('XNYS', start)[0])
    closing_fx = references.at(session_bounds('XNYS', end)[1])
    return growth * opening_fx / closing_fx
