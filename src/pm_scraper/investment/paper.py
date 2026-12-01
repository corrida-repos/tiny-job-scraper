"""Research-only paper performance from archived recommendations and verified bars."""
from datetime import date
from decimal import Decimal
from .portfolio import ZERO, number
from .research import timestamp


def simulate(archive, series, cutoff, order_eur):
    fills = []
    issues = set()
    for signal_date, recommendations in archive:
        for recommendation in recommendations:
            symbol = recommendation['symbol']
            signal_time = timestamp(recommendation['cutoff'])
            bars = sorted(series.get(symbol, []), key=lambda bar: timestamp(bar['open_at']))
            future = [bar for bar in bars if signal_time < timestamp(bar['open_at']) <= cutoff]
            if not future:
                issues.add(symbol)
                continue
            entry = future[0]
            opening_price = number(entry['price'], above_zero=True)
            if (not entry['liquidity_ok'] or entry['currency'] != recommendation['currency']
                    or entry.get('isin') != recommendation.get('isin')
                    or not Decimal(recommendation['entry_low']) <= opening_price <= Decimal(recommendation['entry_high'])):
                continue
            budget = number(order_eur, above_zero=True)
            basis_per_share = opening_price * number(entry['fx_eur'], above_zero=True)
            step = number(recommendation['quantity_step'], above_zero=True)
            opening_fees = number(entry['buy_cost_eur'])
            if opening_fees >= budget:
                continue
            quantity = ((budget - opening_fees) / basis_per_share // step) * step
            if 'quantity' in recommendation:
                quantity = min(quantity, number(recommendation['quantity'], above_zero=True))
            if not quantity or quantity * opening_price < number(recommendation['minimum']):
                continue
            basis = quantity * basis_per_share
            closed = date.fromisoformat(recommendation['exit_on'])
            exit_bar = next((bar for bar in future[1:] if timestamp(bar['open_at']).date() >= closed
                             and bar['liquidity_ok']), None)
            mark = exit_bar or future[-1]
            if mark['currency'] != entry['currency'] or mark.get('isin') != entry.get('isin'):
                issues.add(symbol)
                continue
            value = quantity * number(mark['price'], above_zero=True) * number(mark['fx_eur'], above_zero=True)
            if exit_bar:
                value -= number(exit_bar['sell_cost_eur'])
            dividends = quantity * (number(mark['net_distributions_eur_per_share'])
                                     - number(entry['net_distributions_eur_per_share']))
            pnl = value + dividends - basis - opening_fees
            fills.append({'symbol': symbol, 'signal_date': signal_date,
                          'filled_at': entry['open_at'], 'closed_at': exit_bar['open_at'] if exit_bar else None,
                          'quantity': str(quantity), 'cost_eur': str(basis + opening_fees),
                          'pnl_eur': str(pnl)})
    return {'positions': fills, 'missing_bars': sorted(issues),
            'pnl_eur': str(sum((Decimal(fill['pnl_eur']) for fill in fills), ZERO)),
            'method': 'Independent fixed-size lots, first eligible open, hold through the scheduled exit'}
