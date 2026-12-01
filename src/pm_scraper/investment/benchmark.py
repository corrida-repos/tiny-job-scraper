"""Match a EUR total-return benchmark to the confirmed FIFO holding periods."""
from collections import defaultdict, deque
from datetime import date
from .portfolio import ZERO, number


def compare(transactions, today, benchmark):
    if not benchmark['total_return_eur'] or not benchmark['name'] or not benchmark['source']:
        raise ValueError('A documented EUR total-return benchmark is required')
    levels = benchmark['levels']
    end_mark = date.fromisoformat(benchmark['as_of'])
    if end_mark > today or (today - end_mark).days > 4:
        raise ValueError('The benchmark valuation is stale')
    last = number(levels[str(end_mark)], above_zero=True)
    lots = defaultdict(deque)
    invested = realised = ZERO
    for row in sorted(transactions, key=lambda x: (x['occurred_at'], int(x['id']))):
        kind = row['kind']
        day = row['occurred_at'][:10]
        if kind not in ('buy', 'sell') or day > str(today):
            continue
        if day > str(end_mark):
            raise ValueError('Benchmark has no matching session for a confirmed trade')
        quantity = number(row['quantity'], above_zero=True)
        level = number(levels[day], above_zero=True)
        symbol = row['symbol']
        if kind == 'buy':
            cost = quantity * number(row['price'], above_zero=True) * number(row['fx_eur'], above_zero=True)
            cost += number(row['fee_eur'])
            invested += cost
            lots[symbol].append([quantity, cost, cost / level])
            continue
        while quantity:
            if not lots[symbol]:
                raise ValueError('Benchmark sell exceeds matched holdings')
            lot = lots[symbol][0]
            taken = min(lot[0], quantity)
            part = taken / lot[0]
            cost, units = lot[1] * part, lot[2] * part
            realised += units * level - cost
            quantity -= taken
            lot[0] -= taken
            lot[1] -= cost
            lot[2] -= units
            if not lot[0]:
                lots[symbol].popleft()
    if not invested:
        return None
    unrealised = sum((lot[2] * last - lot[1] for group in lots.values() for lot in group), ZERO)
    pnl = realised + unrealised
    return {'name': benchmark['name'], 'source': benchmark['source'], 'as_of': str(end_mark),
            'pnl_eur': pnl, 'gross_purchase_return_pct': pnl / invested * 100}
