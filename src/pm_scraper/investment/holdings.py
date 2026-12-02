"""Sell planning from Tiny and Cucu's confirmed XTB holdings."""
from datetime import date
from dataclasses import dataclass
from decimal import Decimal
from collections import defaultdict
from operator import itemgetter

from .portfolio import Portfolio, exits, number

MEMBERS = ('tiny', 'cucu')


@dataclass
class Holding:
    symbol: str
    quantity: Decimal
    currency: str | None
    as_of: date
    upload_ids: tuple[str, ...]
    exit_on: date | None
    target: Decimal | None
    stop: Decimal | None


def review(accounts, today, marks, calendar, reminder_days):
    portfolio = Portfolio({})
    positions = defaultdict(list)
    notes = []
    coverage = {}
    seen_members = set()
    for account in accounts:
        member = account['portfolio_member']
        if member not in MEMBERS or member in seen_members:
            raise ValueError('Invalid portfolio member')
        seen_members.add(member)
        latest = date.fromisoformat(account['latest_as_of'])
        complete = account['complete_as_of']
        if latest > today:
            raise ValueError('Future portfolio upload')
        coverage[member] = {'latest_as_of': str(latest), 'complete_as_of': complete}
        if not complete:
            notes.append(f'{member.title()} has no complete account upload. Holdings coverage may be incomplete.')
        if (today - latest).days >= reminder_days:
            notes.append(f'{member.title()} portfolio upload is due.')
        for row in account['holdings']:
            as_of = date.fromisoformat(row['as_of'])
            if as_of > latest:
                raise ValueError('Invalid holding date')
            positions[row['symbol']].append({
                **row, 'as_of': as_of, 'quantity': number(row['quantity'], above_zero=True),
                'exit_on': date.fromisoformat(row['exit_on']) if row.get('exit_on') else None,
                'target': number(row['target']) if row.get('target') is not None else None,
                'stop': number(row['stop']) if row.get('stop') is not None else None,
            })
    for symbol, holdings in sorted(positions.items()):
        plan = {}
        for field in ('currency', 'exit_on', 'target', 'stop'):
            values = {row[field] for row in holdings if row.get(field) is not None}
            plan[field] = next(iter(values)) if len(values) == 1 else None
            if len(values) > 1:
                notes.append(f"{symbol} has conflicting {field.replace('_', ' ')} values in its uploads.")
        if plan['target'] is not None and plan['stop'] is not None and plan['stop'] >= plan['target']:
            plan.update(target=None, stop=None)
            notes.append(f'{symbol} has overlapping price triggers. Review the combined exit plan.')
        holding = Holding(
            symbol, sum(map(itemgetter('quantity'), holdings), Decimal(0)), plan['currency'],
            min(map(itemgetter('as_of'), holdings)),
            tuple(sorted({row['upload_id'] for row in holdings})),
            plan['exit_on'], plan['target'], plan['stop'],
        )
        portfolio.lots[symbol] = [holding]
    for member in MEMBERS:
        if member not in coverage:
            notes.append(f'{member.title()} has no confirmed portfolio upload.')
    if any((today - lot.as_of).days >= reminder_days for lots in portfolio.lots.values() for lot in lots):
        notes.append('Some holdings come from an older upload. Check the position date before acting.')
    sells, upcoming = exits(portfolio, today, marks, calendar)
    return portfolio, coverage, sells, upcoming, notes


def totals(portfolio):
    return {
        symbol: sum((holding.quantity for holding in holdings), Decimal(0))
        for symbol, holdings in portfolio.lots.items()
    }
