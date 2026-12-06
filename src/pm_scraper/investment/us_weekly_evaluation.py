"""Reproduce the US candidate in dated, fixed-budget weekly cohorts."""

from collections import Counter
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from math import ceil, prod
from random import Random
from statistics import mean
from typing import Callable

from .calendar import session_bounds
from .ecb_fx import UsdEurReferences
from .portfolio import number
from .transport import cited_source
from .us_weekly_execution import BuyOrder, ExecutionPrint, LegCosts, buy_outlay, choose_order, sale_proceeds
from .us_weekly_reversal import Candidate, DecisionWeek, decision_weeks


@dataclass(frozen=True)
class ExitTerms:
    """Verified position after corporate actions and value of entitled USD cash in EUR."""

    shares: Decimal
    cash_value_eur: Decimal
    source: str
    terminal: bool = False


@dataclass(frozen=True)
class WeekResult:
    entry: date
    exit: date
    status: str
    order: BuyOrder | None
    cash_outlay_eur: Decimal
    sale_net_eur: Decimal
    corporate_cash_value_eur: Decimal

    def factor(self, budget: Decimal) -> Decimal:
        return (budget - self.cash_outlay_eur + self.sale_net_eur + self.corporate_cash_value_eur) / budget


ZERO = Decimal(0)
ONE = Decimal(1)


def weekly_excess_interval(samples: list[Decimal]) -> tuple[Decimal, Decimal]:
    """Diagnostic interval from paired calendar weeks in four-week circular blocks."""
    count = len(samples)
    if count < 4:
        raise ValueError('Weekly block resampling requires at least four observations')
    generator = Random(0)
    drawn = []
    for _ in range(2_000):
        starts = generator.choices(range(count), k=ceil(count / 4))
        observations = [samples[(start + offset) % count] for start in starts for offset in range(4)]
        drawn.append(mean(observations[:count]))
    drawn.sort()
    return drawn[50], drawn[1949]


def simulate_week(
    week: DecisionWeek, ranked: list[Candidate], eligible: set[str] | Callable[[Candidate], bool], budget_eur: Decimal,
    references: UsdEurReferences, buy_costs: LegCosts, sell_costs: LegCosts, participation: Decimal,
    execution: Callable[[str, date, str], ExecutionPrint | None],
    covered_exit: Callable[[BuyOrder, DecisionWeek], ExitTerms],
) -> WeekResult:
    budget = number(budget_eur, above_zero=True)
    order = choose_order(ranked, eligible, budget, references.at(week.cutoff), week.entry, buy_costs)
    if order is None:
        return WeekResult(week.entry, week.exit, 'no_candidate', None, ZERO, ZERO, ZERO)

    opening = execution(order.candidate.ticker, week.entry, 'buy')
    if opening is None:
        return WeekResult(week.entry, week.exit, 'no_fill', order, ZERO, ZERO, ZERO)
    fx = references.at(session_bounds('XNYS', week.entry)[0])
    outlay = buy_outlay(order, opening, budget, fx, week.entry, buy_costs, participation)
    if outlay is None:
        return WeekResult(week.entry, week.exit, 'no_fill', order, ZERO, ZERO, ZERO)

    # Missing exit data, unresolved actions, and unsupported settlements must
    # halt the evaluation so outstanding positions cannot become cash trades.
    terms = covered_exit(order, week)
    cited_source(terms.source)
    shares = number(terms.shares)
    cash = number(terms.cash_value_eur)
    if terms.terminal != (not shares):
        raise ValueError('US exit settlement requires explicit terminal or remaining share evidence')
    proceeds = ZERO
    if shares:
        closing = execution(order.candidate.ticker, week.exit, 'sell')
        if closing is None:
            raise ValueError('US exit lacks a qualifying final regular-session minute')
        fx = references.at(session_bounds('XNYS', week.exit)[1])
        proceeds = sale_proceeds(shares, closing, fx, week.exit, sell_costs, participation)
    return WeekResult(week.entry, week.exit, 'closed', order, outlay, proceeds, cash)


def summarize_holdout(
    start: date, end: date, ledger: list[WeekResult], budget_eur: Decimal,
    benchmark_by_week: dict[date, Decimal], benchmark_continuous: Decimal,
) -> dict:
    """Apply the numeric gates while leaving review and publication outside the simulation."""
    calendar = [(week.entry, week.exit) for week in decision_weeks(start, end)]
    if (not calendar or [(row.entry, row.exit) for row in ledger] != calendar
            or set(benchmark_by_week) != {entry for entry, _ in calendar}):
        raise ValueError('US holdout must cover the entire frozen calendar exactly once')
    if any(row.status not in {'no_candidate', 'no_fill', 'closed'} for row in ledger):
        raise ValueError('US holdout has unresolved positions')
    budget = number(budget_eur, above_zero=True)
    if any(not ZERO <= row.cash_outlay_eur <= budget or row.factor(budget) < ZERO for row in ledger):
        raise ValueError('US holdout violates the cash budget')
    if any((row.cash_outlay_eur or row.sale_net_eur or row.corporate_cash_value_eur)
           for row in ledger if row.status != 'closed'):
        raise ValueError('An unfilled US research order cannot generate a cash flow')
    benchmarks = {day: number(factor, above_zero=True) for day, factor in benchmark_by_week.items()}
    continuous = number(benchmark_continuous, above_zero=True)
    closed = [row for row in ledger if row.status == 'closed']
    if any(row.order is None or row.cash_outlay_eur <= ZERO for row in closed):
        raise ValueError('A completed holdout trade needs a verified entry')
    overall = prod((row.factor(budget) for row in ledger), start=ONE)
    invested = prod((row.factor(budget) for row in closed), start=ONE)
    matched = prod((benchmarks[row.entry] for row in closed), start=ONE)
    share_counts = Counter(row.order.candidate.share_class for row in closed)
    paired_excess = [
        row.factor(budget) - benchmarks[row.entry] if row.status == 'closed' else ZERO for row in ledger
    ]
    return {
        'weeks': len(ledger),
        'closed_trades': len(closed),
        'no_order_weeks': sum(row.status == 'no_candidate' for row in ledger),
        'no_fill_weeks': sum(row.status == 'no_fill' for row in ledger),
        'strategy_total_return_eur': overall - ONE,
        'benchmark_total_return_eur': continuous - ONE,
        'matched_window_excess_eur': invested - matched,
        'continuous_excess_eur': overall - continuous,
        'distinct_traded_share_classes': len(share_counts),
        'largest_share_class_trade_count': max(share_counts.values(), default=0),
        'mean_matched_weekly_excess_eur': mean(paired_excess),
        'mean_matched_weekly_excess_block_interval_eur': (
            weekly_excess_interval(paired_excess) if len(closed) >= 20 else None
        ),
        'passes_numeric_gates': len(closed) >= 20 and overall > continuous and invested > matched,
    }
