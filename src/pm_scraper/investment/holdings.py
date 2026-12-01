"""Sell planning from Tiny and Cucu's confirmed XTB holdings."""
from datetime import date
from dataclasses import dataclass
from decimal import Decimal
from collections import defaultdict

from .portfolio import Portfolio, exits, number

MEMBERS = ('tiny', 'cucu')


@dataclass
class Holding:
    symbol: str
    quantity: Decimal
    currency: str | None
    as_of: date
    member: str
    upload_id: str
    exit_on: date | None
    target: Decimal | None
    stop: Decimal | None


def review(accounts, today, marks, calendar, reminder_days):
    portfolio = Portfolio(defaultdict(list))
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
            notes.append(f'{member.title()} has partial holdings only. The account total is incomplete.')
        if (today - latest).days >= reminder_days:
            notes.append(f'{member.title()} portfolio upload is due.')
        for row in account['holdings']:
            as_of = date.fromisoformat(row['as_of'])
            if as_of > latest:
                raise ValueError('Invalid holding date')
            holding = Holding(
                row['symbol'], number(row['quantity'], above_zero=True), row.get('currency'), as_of, member, row['upload_id'],
                date.fromisoformat(row['exit_on']) if row.get('exit_on') else None,
                number(row['target']) if row.get('target') is not None else None,
                number(row['stop']) if row.get('stop') is not None else None,
            )
            portfolio.lots[holding.symbol].append(holding)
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
