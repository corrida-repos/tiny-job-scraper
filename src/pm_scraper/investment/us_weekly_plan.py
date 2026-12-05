"""Read the documented US holdout dates, scenarios, and dated cost assumptions."""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
import json
from pathlib import Path

from .portfolio import number
from .research import research_digest
from .transport import cited_source
from .us_weekly_execution import LegCosts
from .us_weekly_reversal import VERSION

OPENING_MINUTE_VERSION = 'us-weekly-reversal-opening-minute-v1'
VERIFIED_UNIVERSE_VERSION = 'us-weekly-reversal-verified-universe-v1'


@dataclass(frozen=True)
class UsPlan:
    config: dict
    start: date
    end: date
    warmup: date
    digest: str

    @property
    def budget_eur(self):
        return number(self.config['budget_eur'], above_zero=True)

    @property
    def participation(self):
        return number(self.config['execution']['participation'], above_zero=True)

    def costs(self, day: date, side: str, scenario: str) -> LegCosts:
        if side not in {'buy', 'sell'} or not self.start <= day <= self.end:
            raise ValueError('US modeled order falls outside the declared cost scenario')
        setup = self.config['execution']
        fee = next(row for row in self.config['sell_fees']
                   if date.fromisoformat(row['effective']) <= day <= date.fromisoformat(row['through']))
        return LegCosts(
            effective=date.fromisoformat(fee['effective']),
            valid_through=date.fromisoformat(fee['through']),
            source=setup['broker_source'],
            price_penalty=number(setup['price_penalties'][scenario]),
            commission_min_usd=number(setup['commission_min_usd']),
            commission_per_share_usd=number(setup['commission_usd_per_share']),
            regulatory_per_share_usd=number(fee['finra_usd_per_share']) if side == 'sell' else Decimal(0),
            transaction_value_rate=number(fee['sec_rate']) if side == 'sell' else Decimal(0),
            conversion_rate=number(setup['conversion_commission_rate']),
            conversion_min_usd=number(setup['conversion_min_usd']),
            conversion_spread=number(setup['conversion_spread_rate']),
        )


def load_plan(path: Path) -> UsPlan:
    config = json.loads(path.read_bytes())
    expected_policy = {
        VERSION: (None, None),
        OPENING_MINUTE_VERSION: ('observed_opening_minute', None),
        VERIFIED_UNIVERSE_VERSION: ('observed_opening_minute', 'verified_before_ranking'),
    }
    version = config.get('version')
    if (version not in expected_policy
            or (config.get('entry_policy'), config.get('universe_policy')) != expected_policy[version]
            or config.get('benchmark') != 'SPY'):
        raise ValueError('Unexpected US holdout strategy or benchmark')
    development_start, development_end, warmup, start, end, recorded = (
        date.fromisoformat(config[field]) for field in
        ('development_start', 'development_end', 'warmup_start', 'holdout_start', 'holdout_end', 'recorded_on')
    )
    if not development_start <= development_end < start <= end < recorded or not warmup < start:
        raise ValueError('US strategy development, warm-up, and holdout dates are inconsistent')
    setup = config['execution']
    for field in ('broker_source', 'currency_source', 'currency_spread_source', 'tax_source'):
        cited_source(setup[field])
    if (set(setup['price_penalties']) != {'base', 'stress'}
            or not number(setup['price_penalties']['base']) < number(setup['price_penalties']['stress']) < 1
            or number(setup['dividend_withholding']) > 1):
        raise ValueError('Invalid US scenario assumptions')
    through = None
    for row in config['sell_fees']:
        first = date.fromisoformat(row['effective'])
        last = date.fromisoformat(row['through'])
        cited_source(row['sec_source'])
        cited_source(row['finra_source'])
        if last < first or (through is None and first > start) or (through and first != through + timedelta(days=1)):
            raise ValueError('US sell fee periods overlap or leave gaps')
        through = last
    if through is None or through < end:
        raise ValueError('US sell fees do not cover the full holdout')
    plan = UsPlan(config, start, end, warmup, research_digest(config))
    if not plan.budget_eur or plan.participation > 1:
        raise ValueError('Invalid US budget or participation cap')
    return plan
