"""Rebuild actual positions from confirmed transactions, using FIFO attribution."""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from collections import defaultdict, deque

ZERO = Decimal(0)


def number(value, *, above_zero=False):
    result = Decimal(str(value))
    if not result.is_finite() or result < 0 or above_zero and result == 0:
        raise ValueError('Invalid portfolio amount')
    return result


@dataclass
class Lot:
    symbol: str
    quantity: Decimal
    basis_eur: Decimal
    opened: date
    currency: str
    price: Decimal
    exit_on: date | None
    target: Decimal | None
    stop: Decimal | None
    thesis: str
    original_exit_on: date | None = None
    revision_reason: str | None = None


@dataclass
class Portfolio:
    lots: dict
    realised: Decimal = ZERO
    dividends: Decimal = ZERO
    fees: Decimal = ZERO
    invested: Decimal = ZERO


def replay(transactions, as_of):
    result = Portfolio(defaultdict(deque))
    # Sequence is assigned by the database and breaks same-timestamp ties.
    for row in sorted(transactions, key=lambda x: (x['occurred_at'], int(x['id']))):
        occurred = date.fromisoformat(row['occurred_at'][:10])
        if occurred > as_of:
            continue
        kind = row['kind']
        fee = number(row['fee_eur'])
        fx = number(row['fx_eur'], above_zero=True)
        result.fees += fee
        if kind == 'dividend':
            result.dividends += number(row['cash']) * fx - fee
            continue
        if kind == 'fee':
            result.realised -= number(row['cash']) * fx + fee
            continue
        symbol = row['symbol']
        quantity = number(row['quantity'], above_zero=True)
        price = number(row['price'], above_zero=True)
        gross = quantity * price * fx
        lots = result.lots[symbol]
        if kind == 'buy':
            cost = gross + fee
            result.invested += cost
            lots.append(Lot(symbol, quantity, cost, occurred, row['currency'], price,
                            date.fromisoformat(row['exit_on']) if row.get('exit_on') else None,
                            number(row['target']) if row.get('target') else None,
                            number(row['stop']) if row.get('stop') else None, row.get('thesis') or '',
                            date.fromisoformat(row['original_exit_on']) if row.get('original_exit_on') else None,
                            row.get('revision_reason')))
        elif kind == 'sell':
            if sum((lot.quantity for lot in lots), ZERO) < quantity:
                raise ValueError('Confirmed sales exceed confirmed holdings')
            remaining = quantity
            basis = ZERO
            while remaining:
                lot = lots[0]
                taken = min(lot.quantity, remaining)
                allocated = lot.basis_eur * taken / lot.quantity
                basis += allocated
                lot.quantity -= taken
                lot.basis_eur -= allocated
                remaining -= taken
                if not lot.quantity:
                    lots.popleft()
            result.realised += gross - fee - basis
        else:
            raise ValueError('Unrecognized transaction kind')
    return result


def exits(portfolio, today, marks, calendar=None):
    """Emit date reminders even when quotes or exchange calendars are unavailable."""
    output = []
    upcoming = []
    for symbol, lots in portfolio.lots.items():
        mark = marks.get(symbol)
        price = number(mark['price'], above_zero=True) if mark else None
        for lot in lots:
            comparable = price if mark and mark['currency'] == lot.currency else None
            reason = None
            due = bool(lot.exit_on and lot.exit_on <= today)
            if due:
                reason = 'Planned exit date reached'
            elif comparable is not None and lot.stop is not None and comparable <= lot.stop:
                reason = 'Recorded stop reached'
            elif comparable is not None and lot.target is not None and comparable >= lot.target:
                reason = 'Recorded target reached'
            row = {'lot': lot, 'price': comparable, 'reason': reason, 'due': due,
                   'next_session': calendar(symbol, today) if calendar and reason else None}
            if reason:
                output.append(row)
            elif lot.exit_on and (lot.exit_on - today).days <= 7:
                upcoming.append(row)
    return output, upcoming
