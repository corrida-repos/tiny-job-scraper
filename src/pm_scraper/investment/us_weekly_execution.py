"""Cash-only order sizing and execution for the US reversal research candidate."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Callable

from .portfolio import number
from .research import cash_quantity, entry_price_range
from .transport import cited_source
from .us_weekly_reversal import Candidate


@dataclass(frozen=True)
class LegCosts:
    effective: date
    valid_through: date
    source: str
    price_penalty: Decimal
    commission_min_usd: Decimal
    commission_per_share_usd: Decimal
    regulatory_per_share_usd: Decimal
    transaction_value_rate: Decimal
    conversion_rate: Decimal
    conversion_min_usd: Decimal
    conversion_spread: Decimal = Decimal(0)

    def __post_init__(self):
        cited_source(self.source)
        if self.effective > self.valid_through:
            raise ValueError('US cost schedule dates are inverted')
        for rate in (self.price_penalty, self.transaction_value_rate, self.conversion_rate, self.conversion_spread):
            if number(rate) >= 1:
                raise ValueError('US modeled costs must be below 100 percent')
        for amount in (self.commission_min_usd, self.commission_per_share_usd,
                       self.regulatory_per_share_usd, self.conversion_min_usd):
            number(amount)

    def charge_usd(self, day: date, quantity: Decimal, gross_usd: Decimal) -> Decimal:
        if not self.effective <= day <= self.valid_through:
            raise ValueError('No verified US execution costs for the session')
        return (
            max(self.commission_min_usd, quantity * self.commission_per_share_usd)
            + quantity * self.regulatory_per_share_usd + gross_usd * self.transaction_value_rate
            + max(self.conversion_min_usd, gross_usd * self.conversion_rate)
            + gross_usd * self.conversion_spread
        )


@dataclass(frozen=True)
class BuyOrder:
    candidate: Candidate
    quantity: Decimal
    limit_usd: Decimal

    def __post_init__(self):
        if number(self.quantity, above_zero=True) != self.quantity.to_integral_value():
            raise ValueError('US entry requires whole common shares')
        number(self.limit_usd, above_zero=True)


@dataclass(frozen=True)
class ExecutionPrint:
    """Verified regular-session price and volume at the modeled execution point."""

    price_usd: Decimal
    available_volume: Decimal


def size_cash_entry(last_close_usd: Decimal, cash_eur: Decimal, usd_per_eur: Decimal,
                    session: date, costs: LegCosts) -> tuple[Decimal, Decimal]:
    _, limit = entry_price_range(last_close_usd)
    limit_eur = limit / usd_per_eur

    def entry_cost(notional_eur):
        quantity = (notional_eur / limit_eur).to_integral_value()
        return costs.charge_usd(session, quantity, quantity * limit) / usd_per_eur

    return cash_quantity(cash_eur, limit_eur, Decimal(1), entry_cost), limit


def choose_order(
    ranked: list[Candidate], eligibility: set[str] | Callable[[Candidate], bool], cash_eur: Decimal,
    reference_usd_per_eur: Decimal, session: date, costs: LegCosts,
) -> BuyOrder | None:
    """Choose one order before observing the opening print."""
    cash = number(cash_eur)
    fx = number(reference_usd_per_eur, above_zero=True)
    can_buy = eligibility if callable(eligibility) else lambda candidate: candidate.share_class in eligibility
    for candidate in ranked:
        quantity, limit = size_cash_entry(candidate.last_close_usd, cash, fx, session, costs)
        if quantity and can_buy(candidate):
            return BuyOrder(candidate, quantity, limit)
    return None


def buy_outlay(
    order: BuyOrder, opening: ExecutionPrint, cash_eur: Decimal, usd_per_eur: Decimal,
    session: date, costs: LegCosts, participation: Decimal,
) -> Decimal | None:
    """Price a single opening order. A valid no-fill returns None."""
    print_price = number(opening.price_usd, above_zero=True)
    volume = number(opening.available_volume)
    fx = number(usd_per_eur, above_zero=True)
    max_fraction = _participation(participation)
    price = print_price * (1 + costs.price_penalty)
    if price > order.limit_usd or order.quantity > volume * max_fraction:
        return None
    gross = order.quantity * price
    outlay = (gross + costs.charge_usd(session, order.quantity, gross)) / fx
    return outlay if outlay <= number(cash_eur) else None


def sale_proceeds(
    quantity: Decimal, closing: ExecutionPrint, usd_per_eur: Decimal,
    session: date, costs: LegCosts, participation: Decimal,
) -> Decimal:
    """Use only the verified executable position quantity after any share effects."""
    shares = number(quantity, above_zero=True)
    volume = number(closing.available_volume)
    raw_price = number(closing.price_usd, above_zero=True)
    fx = number(usd_per_eur, above_zero=True)
    if shares != shares.to_integral_value() or shares > volume * _participation(participation):
        raise ValueError('US exit requires review of available volume or share settlement')
    gross = shares * raw_price * (1 - costs.price_penalty)
    proceeds = gross - costs.charge_usd(session, shares, gross)
    if proceeds < 0:
        raise ValueError('US exit costs exceed verified gross proceeds')
    return proceeds / fx


def _participation(value: Decimal) -> Decimal:
    fraction = number(value, above_zero=True)
    if fraction > 1:
        raise ValueError('US order volume cannot exceed the verified volume')
    return fraction
