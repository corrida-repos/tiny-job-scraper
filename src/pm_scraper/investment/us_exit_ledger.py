"""Reconcile ordinary US share exits against archived identity and action evidence."""

from decimal import Decimal

from .calendar import session_bounds, sessions_between
from .ecb_fx import UsdEurReferences
from .portfolio import number
from .us_action_history import ActionHistory
from .us_weekly_evaluation import ExitTerms
from .us_weekly_execution import BuyOrder
from .us_weekly_reversal import DecisionWeek


SOURCE = 'https://massive.com/docs/rest/stocks/corporate-actions/dividends'


class ExitEvidenceRequired(ValueError):
    """A modeled position requires documented exit or corporate-action terms."""


def ordinary_exit(
    order: BuyOrder, week: DecisionWeek, end_listings: dict[str, str], actions: ActionHistory,
    references: UsdEurReferences, dividend_withholding: Decimal, *, ordinary_us_source: bool,
) -> ExitTerms:
    ticker = order.candidate.ticker
    if end_listings.get(ticker) != order.candidate.share_class:
        raise ExitEvidenceRequired('US exit identity changed or delisted and needs verified settlement.')
    if not actions.start <= week.entry <= week.exit <= actions.end:
        raise ExitEvidenceRequired('US holding interval lacks corporate action coverage.')
    if any('execution_date' in row for row in actions.events.get((week.entry, ticker), [])):
        raise ExitEvidenceRequired('Entry session split requires an explicit order and identity review.')

    withholding = number(dividend_withholding)
    if withholding > 1:
        raise ValueError('US dividend withholding must be at most 100 percent')
    shares, cash = order.quantity, Decimal(0)
    previous_day = week.entry
    for day in sessions_between('XNYS', week.entry, week.exit):
        if day == week.entry:
            continue
        effect = actions.close_interval(previous_day, day, ticker)
        if effect.cash_usd_per_prior_share:
            rows = actions.events[(day, ticker)]
            if not ordinary_us_source or any(row.get('distribution_type') != 'recurring' for row in rows):
                raise ExitEvidenceRequired('US dividend source or special distribution requires settlement review.')
            cash += shares * effect.cash_usd_per_prior_share * (1 - withholding)
        shares *= effect.new_shares_per_prior_share
        previous_day = day
    if shares != shares.to_integral_value():
        raise ExitEvidenceRequired('Fractional US exit shares need a verified cash-in-lieu settlement.')
    if not cash:
        return ExitTerms(shares, cash, SOURCE)
    closing = session_bounds('XNYS', week.exit)[1]
    return ExitTerms(shares, cash / references.at(closing), SOURCE)
