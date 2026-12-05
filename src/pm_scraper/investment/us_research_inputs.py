"""Load verified encrypted US prices and security identities for a dated test."""

from collections import Counter
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
import json
from pathlib import Path
import re
from typing import Callable

from .massive_audit import verify_coverage
from .portfolio import number
from .us_action_history import ActionHistory
from .us_benchmark import BenchmarkBar
from .us_weekly_reversal import Candidate, Close, DecisionWeek, rank_candidates


@dataclass(frozen=True)
class UsResearchInputs:
    closes: dict[date, dict[str, Close]]
    common_shares: dict[date, dict[str, str]]
    benchmark: dict[date, BenchmarkBar]
    issuers: dict[date, dict[str, str]]
    primary_exchanges: dict[date, dict[str, str]]

    def candidates(self, week: DecisionWeek, actions: ActionHistory,
                   *, can_rank: Callable[[str, str], bool] | None = None) -> list[Candidate]:
        def action_between(previous, current, ticker, _share_class):
            return actions.close_interval(previous, current, ticker)

        return rank_candidates(week, self.closes, self.common_shares, action_between, can_rank=can_rank)


def read_closes(body: bytes, *, benchmark: dict | None = None, session: date | None = None) -> dict[str, Close]:
    result = {}
    for row in json.loads(body, parse_float=Decimal)['results']:
        if benchmark is not None and row['T'] == 'SPY':
            benchmark[session] = BenchmarkBar(number(row['o'], above_zero=True), number(row['c'], above_zero=True))
        if not {'vw', 'v', 'c'} <= row.keys():
            continue
        volume = number(row['v'])
        vwap = number(row['vw'])
        price = number(row['c'])
        if volume and vwap and price:
            result[row['T']] = Close(price, volume, vwap * volume)
    if not result:
        raise ValueError('US price archive has no usable close or turnover observations')
    return result


def read_common_shares(rows: list[dict]) -> dict[str, str]:
    shares = {
        row['ticker']: row['share_class_figi'] for row in rows
        if str(row.get('currency_name') or '').lower() == 'usd'
        and re.fullmatch(r'[A-Z0-9]{4}', str(row.get('primary_exchange') or ''))
        and re.fullmatch(r'[A-Z0-9]{12}', str(row.get('share_class_figi') or ''))
    }
    counts = Counter(shares.values())
    unique = {ticker: share_class for ticker, share_class in shares.items() if counts[share_class] == 1}
    if not unique:
        raise ValueError('US listing snapshot has no unambiguous USD common-share identity')
    return unique


def load_inputs(
    prices: list[Path], listings: list[Path], key: bytes,
    required_prices: set[date], required_listings: set[date],
) -> UsResearchInputs:
    closes = {}
    shares = {}
    benchmark = {}
    issuers = {}
    exchanges = {}

    def store_prices(session, body):
        closes[session] = read_closes(body, benchmark=benchmark, session=session)

    def store_listings(session, rows):
        shares[session] = read_common_shares(rows)
        issuers[session] = {row['ticker']: row['cik'] for row in rows
                            if row['ticker'] in shares[session] and re.fullmatch(r'[0-9]{10}', str(row.get('cik')))}
        exchanges[session] = {row['ticker']: row['primary_exchange'] for row in rows
                              if row['ticker'] in shares[session]}

    verify_coverage(prices, key, required_prices, listings=False, consume=store_prices)
    verify_coverage(listings, key, required_listings, listings=True, consume=store_listings)
    if set(benchmark) != required_prices:
        raise ValueError('US benchmark daily prices do not cover the requested sessions')
    return UsResearchInputs(closes, shares, benchmark, issuers, exchanges)
