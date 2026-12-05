"""Calendar and point-in-time ranking for the US weekly reversal candidate."""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from statistics import median
from typing import Callable
from zoneinfo import ZoneInfo

from .calendar import last_sessions, sessions_between


VERSION = 'us-weekly-reversal-v1'
MARKET = 'XNYS'
LISBON = ZoneInfo('Europe/Lisbon')
LIQUIDITY_SESSIONS = 20
LIQUID_UNIVERSE = 100


@dataclass(frozen=True)
class DecisionWeek:
    cutoff: datetime
    entry: date
    exit: date
    lookback: tuple[date, ...]
    signal_start: date


@dataclass(frozen=True)
class Close:
    price_usd: Decimal
    volume: Decimal
    turnover_usd: Decimal


@dataclass(frozen=True)
class ShareEffect:
    new_shares_per_prior_share: Decimal
    cash_usd_per_prior_share: Decimal


@dataclass(frozen=True)
class Candidate:
    ticker: str
    share_class: str
    last_close_usd: Decimal
    signal_return: Decimal


def decision_weeks(start: date, end: date):
    """Use complete US trading weeks, with scheduled sessions only."""
    monday = start - timedelta(days=start.weekday())
    while monday <= end:
        week = tuple(sessions_between(MARKET, monday, monday + timedelta(days=6)))
        if len(week) > 1 and start <= week[0] and week[-1] <= end:
            signal_day, = last_sessions(MARKET, monday - timedelta(days=1), 1)
            signal_start, = last_sessions(MARKET, monday - timedelta(days=8), 1)
            lookback = last_sessions(MARKET, signal_day, LIQUIDITY_SESSIONS)
            cutoff = datetime.combine(week[0], time(6), LISBON)
            yield DecisionWeek(cutoff, week[0], week[-1], lookback, signal_start)
        monday += timedelta(days=7)


def liquid_universe(
    week: DecisionWeek,
    closes: dict[date, dict[str, Close]],
    listing_snapshots: dict[date, dict[str, str]],
) -> list[tuple[str, str]]:
    """Return ticker and share class by median turnover using prior sessions."""
    signal_day = week.lookback[-1]
    market_days = [closes[day] for day in week.lookback]
    current_listings = listing_snapshots[signal_day]
    reference_days = {day.isocalendar()[:2]: day for day in week.lookback}
    weekly_listings = [listing_snapshots[day] for day in reference_days.values()]
    by_turnover = []
    for ticker, share_class in current_listings.items():
        observations = [bars.get(ticker) for bars in market_days]
        if (all(listings.get(ticker) == share_class for listings in weekly_listings)
                and all(bar and bar.price_usd > 0 and bar.volume > 0 and bar.turnover_usd > 0
                        for bar in observations)):
            by_turnover.append((median(bar.turnover_usd for bar in observations), share_class, ticker))
    by_turnover.sort(key=lambda row: (-row[0], row[1]))
    return [(ticker, share_class) for _, share_class, ticker in by_turnover[:LIQUID_UNIVERSE]]


def rank_candidates(
    week: DecisionWeek,
    closes: dict[date, dict[str, Close]],
    listing_snapshots: dict[date, dict[str, str]],
    effect_for: Callable[[date, date, str, str], ShareEffect | None],
    *,
    can_rank: Callable[[str, str], bool] | None = None,
) -> list[Candidate]:
    """Rank verified common shares from historical data only."""
    signal_day = week.lookback[-1]
    leaders = []
    signal_sessions = [day for day in week.lookback if week.signal_start < day <= signal_day]
    for ticker, share_class in liquid_universe(week, closes, listing_snapshots):
        if can_rank is not None and not can_rank(ticker, share_class):
            continue
        previous_day = week.signal_start
        previous = closes[previous_day][ticker].price_usd
        level = Decimal(1)
        for day in signal_sessions:
            close = closes[day][ticker].price_usd
            effect = effect_for(previous_day, day, ticker, share_class)
            if effect is None:
                level *= close / previous
            else:
                if effect.new_shares_per_prior_share <= 0 or effect.cash_usd_per_prior_share < 0:
                    raise ValueError('Unresolved or invalid share effect in reversal formation period')
                level *= (close * effect.new_shares_per_prior_share + effect.cash_usd_per_prior_share) / previous
            previous = close
            previous_day = day
        if level < 1:
            leaders.append(Candidate(ticker, share_class, previous, level - 1))
    return sorted(leaders, key=lambda candidate: (candidate.signal_return, candidate.share_class))
