"""Sell planning from Corrida's confirmed XTB holdings."""
from datetime import date
from dataclasses import dataclass, replace
from decimal import Decimal
from collections import defaultdict
from operator import itemgetter
import re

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
    original_exit_dates: tuple[date, ...] = ()
    reported_on: date | None = None
    reported_value_eur: Decimal | None = None
    reported_open_profit_eur: Decimal | None = None
    xetra_price_eur: Decimal | None = None
    xetra_quoted_at: str | None = None


def total_reported_amount(holdings, field):
    amounts = [row.get(field) for row in holdings]
    sign = '' if field == 'market_value_eur' else '-?'
    if not all(amount is not None and re.fullmatch(rf'{sign}\d{{1,12}}(?:\.\d{{1,2}})?', str(amount))
               for amount in amounts):
        return None
    return sum((Decimal(str(amount)) for amount in amounts), Decimal(0))


def review(accounts, today, marks, calendar, reminder_days):
    portfolio = Portfolio({})
    positions = defaultdict(list)
    notes = []
    coverage = {}
    seen_members = set()
    members = ('corrida',) if not accounts or any(account['portfolio_member'] == 'corrida' for account in accounts) else MEMBERS
    for account in accounts:
        member = account['portfolio_member']
        if member not in members or member in seen_members:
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
                'original_exit_on': date.fromisoformat(row['original_exit_on']) if row.get('original_exit_on') else None,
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
        original_dates = tuple(sorted({row['original_exit_on'] or row['exit_on'] for row in holdings
                                       if row['original_exit_on'] or row['exit_on']}))
        revised_dates = [original for original in original_dates if original != plan['exit_on']]
        if plan['exit_on'] and revised_dates:
            for original in revised_dates:
                status = 'Original exit date reached' if original == today else 'Original exit date'
                notes.append(f"{symbol} · {status} {original}. Current planned exit {plan['exit_on']}.")
        elif not plan['exit_on'] and today in revised_dates:
            notes.append(f'{symbol} · Original exit date reached {today}. Review the conflicting planned dates.')
        upload_dates = {row['as_of'] for row in holdings}
        reported_value = reported_profit = reported_on = None
        if len(upload_dates) == 1:
            reported_value = total_reported_amount(holdings, 'market_value_eur')
            reported_profit = total_reported_amount(holdings, 'open_profit_eur')
            if reported_value is not None or reported_profit is not None:
                reported_on = next(iter(upload_dates))
        holding = Holding(
            symbol, sum(map(itemgetter('quantity'), holdings), Decimal(0)), plan['currency'],
            min(map(itemgetter('as_of'), holdings)),
            tuple(sorted({row['upload_id'] for row in holdings})),
            plan['exit_on'], plan['target'], plan['stop'], original_dates,
            reported_on, reported_value, reported_profit,
        )
        portfolio.lots[symbol] = [holding]
    for member in members:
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


def keep_open_price_alerts(portfolio, fresh, previous, marks, calendar, today):
    """Recheck unresolved price alerts against current confirmed positions."""
    price_rules = {'Recorded target reached': 'target', 'Recorded stop reached': 'stop'}
    fresh_by_symbol = {row['lot'].symbol: row for row in fresh}
    for row in fresh:
        row['triggered_on'] = today
    for alert in previous:
        try:
            old = alert['lot']
            symbol = old['symbol']
            rule = price_rules.get(alert['reason'])
            if not rule or symbol not in portfolio.lots:
                continue
            lot, = portfolio.lots[symbol]
            old_qty = number(old['quantity'], above_zero=True)
            if lot.currency != old['currency'] or getattr(lot, rule) != number(old[rule], above_zero=True):
                continue
            # An unrelated increase after all sources changed needs a new price trigger.
            if lot.quantity > old_qty and not set(lot.upload_ids).intersection(old['upload_ids']):
                continue
            triggered = date.fromisoformat(alert['triggered_on'])
            if triggered >= today:
                continue
            current = fresh_by_symbol.get(symbol)
            if current:
                if current['reason'] == alert['reason']:
                    current['triggered_on'] = triggered
                continue
            mark = marks.get(symbol)
            price = number(mark['price'], above_zero=True) if mark and mark['currency'] == lot.currency else None
            carried = {'lot': replace(lot, quantity=min(lot.quantity, old_qty)), 'price': price,
                       'reason': alert['reason'], 'due': False, 'triggered_on': triggered, 'carried': True,
                       'next_session': calendar(symbol, today)}
            fresh.append(carried)
            fresh_by_symbol[symbol] = carried
        except (KeyError, ValueError, TypeError, ArithmeticError):
            continue
    return fresh
