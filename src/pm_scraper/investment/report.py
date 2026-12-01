"""Render private investment monitoring within the existing daily draft."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import date
from decimal import Decimal
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlencode, urlsplit
from zoneinfo import ZoneInfo

from pm_scraper.daily import clean
from .benchmark import compare
from .calendar import next_session
from .catalog import fetch_catalog
from .fees import confirmed_terms
from .paper import simulate
from .portfolio import exits, number, replay, ZERO
from .research import promotion_valid, quote, recommendations, timestamp, trading_cost
from .transport import read_url


def private_ledger():
    origin = os.environ.get('INVESTMENT_SUPABASE_URL', '').rstrip('/')
    key = os.environ.get('INVESTMENT_SUPABASE_SERVICE_KEY', '')
    owner = os.environ.get('INVESTMENT_OWNER_ID', '')
    if not all((origin, key, owner)):
        return [], None, 'Portfolio connection is not configured.', [], [], None
    params = urlencode({'owner': 'eq.' + owner, 'order': 'occurred_at.asc,id.asc'})
    headers = {'apikey': key, 'Authorization': 'Bearer ' + key}
    host = urlsplit(origin).hostname
    if not host or not host.endswith('.supabase.co'):
        raise ValueError('Expected a Supabase project HTTPS address')
    ledger = []
    for start in range(0, 100000, 500):
        rows = json.loads(read_url(
            origin + '/rest/v1/investment_ledger?' + params,
            hosts={host}, headers={**headers, 'Range': f'{start}-{start+499}'},
        ), parse_float=Decimal)
        ledger.extend(rows)
        if len(rows) < 500:
            break
    else:
        raise ValueError('Portfolio history exceeds retrieval limit')
    batch_query = urlencode({'owner': 'eq.' + owner, 'kind': 'neq.manual',
                             'as_of': 'not.is.null', 'reversed_at': 'is.null',
                             'order': 'as_of.desc,confirmed_at.desc', 'select': 'as_of,kind,reconciliation', 'limit': 30})
    confirmed = json.loads(read_url(origin + '/rest/v1/investment_batches?' + batch_query,
                                    hosts={host}, headers=headers))
    reconciled = next((b['as_of'] for b in confirmed if b['kind'] != 'partial_snapshot'
                       and not b['reconciliation'].get('discrepancies')), None)
    discrepancies = next((b['reconciliation'].get('discrepancies', [])
                          for b in confirmed if b['kind'] in {'complete_snapshot', 'partial_snapshot'}), [])
    daily_query = urlencode({'owner': 'eq.' + owner, 'order': 'report_date.desc', 'limit': 366,
                             'select': 'report_date,buys:report->buys'})
    archived = json.loads(read_url(origin + '/rest/v1/investment_daily?' + daily_query,
                                    hosts={host}, headers=headers, limit=8_000_000))
    preferences_query = urlencode({'owner': 'eq.' + owner, 'select': 'reconciliation_days', 'limit': 1})
    preferences = json.loads(read_url(origin + '/rest/v1/investment_preferences?' + preferences_query,
                                        hosts={host}, headers=headers))
    plan_query = urlencode({'owner': 'eq.' + owner, 'order': 'id.desc', 'limit': 1000})
    revisions = json.loads(read_url(origin + '/rest/v1/investment_plan_revisions?' + plan_query,
                                    hosts={host}, headers=headers))
    latest_revisions = {}
    for revision in revisions:
        latest_revisions.setdefault(str(revision['purchase_id']), revision)
    for row in ledger:
        revision = latest_revisions.get(str(row['id']))
        if revision:
            row['original_exit_on'] = row.get('exit_on')
            row['revision_reason'] = revision['reason']
            row.update({name: revision[name] for name in ('exit_on', 'thesis', 'target', 'stop')})
    reminder = preferences[0]['reconciliation_days'] if preferences else None
    return ledger, reconciled, None, discrepancies, archived, reminder


def market_rows():
    url = os.environ.get('INVESTMENT_MARKET_DATA_URL')
    if not url:
        return {'rows': [], 'paper_bars': {}}
    token = os.environ.get('INVESTMENT_MARKET_DATA_TOKEN')
    headers = {'Authorization': 'Bearer ' + token} if token else None
    data = json.loads(read_url(url, hosts={urlsplit(url).hostname}, headers=headers, limit=16_000_000), parse_float=Decimal)
    if not isinstance(data.get('rows'), list):
        raise ValueError('Market data schema is invalid')
    return data


def collect(source, started):
    policy = json.loads((Path(source) / 'config/investment.json').read_text())
    cutoff = timestamp(started)
    today = cutoff.astimezone(ZoneInfo('Europe/Lisbon')).date()
    messages = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(call) for call in (lambda: fetch_catalog(today), private_ledger, market_rows,
                                                  lambda: confirmed_terms(policy['fees'], today))]
        results = []
        for task, name in zip(futures, ('XTB catalogue', 'Private portfolio', 'Market data', 'XTB fees')):
            try:
                results.append(task.result())
            except Exception:
                messages.append(name + ' unavailable.')
                results.append(None)
    catalog, ledger, market, verified_fees = results
    rows = market['rows'] if market else []
    if catalog and catalog['excluded']:
        messages.append(f"XTB catalogue quarantined {len(catalog['excluded'])} ambiguous entries.")
    instruments = catalog['instruments'] if catalog else {}
    marks = {}
    seen = set()
    for row in rows or []:
        try:
            symbol = row['xtb_symbol']
            if symbol in seen:
                marks.pop(symbol, None)
                continue
            seen.add(symbol)
            marks[symbol] = quote(row, instruments[symbol], cutoff)
        except (KeyError, ValueError, TypeError, ArithmeticError):
            continue
    buys = recommendations(list(marks.values()), instruments, cutoff, policy, policy['max_buys']) if verified_fees else []
    if not verified_fees:
        messages.append('The public XTB fee terms could not be reconciled with the dated EUR policy.')
    if not promotion_valid(policy['promotion'], cutoff):
        messages.append('Buy strategy is in research. Independent validation and promotion are pending.')
    if not rows:
        messages.append('No verified market feed was available.')
    portfolio = latest = None
    sells, upcoming = [], []
    paper = benchmark = None
    value = None
    if ledger is not None:
        transactions, latest, warning, discrepancies, archived, reminder = ledger
        if warning:
            messages.append(warning)
        else:
            portfolio = replay(transactions, today)
            if market and market.get('benchmark'):
                try:
                    benchmark = compare(transactions, today, market['benchmark'])
                except (KeyError, ValueError, TypeError, ArithmeticError):
                    messages.append('The EUR benchmark could not be matched to the confirmed holding periods.')
            if market and market.get('paper_bars'):
                try:
                    paper = simulate([(b['report_date'], b['buys']) for b in archived
                                      if b.get('buys') and b['report_date'] < str(today)],
                                     market['paper_bars'], cutoff, policy['order_size_eur'])
                except (KeyError, ValueError, TypeError, ArithmeticError):
                    messages.append('Paper portfolio data could not be reconciled.')
            if not latest or (today - date.fromisoformat(latest)).days >= (reminder or policy['reconciliation_days']):
                messages.append('Portfolio reconciliation is due.')
            def calendar(symbol, day):
                mark = marks.get(symbol)
                return next_session(mark['exchange'], day) if mark else None

            sells, upcoming = exits(portfolio, today, marks, calendar)
            if discrepancies:
                uncertain = {row['symbol'] for row in discrepancies}
                for row in sells:
                    if row['lot'].symbol in uncertain and row['due']:
                        messages.append(f"{row['lot'].symbol} reached its planned exit date. Reconcile its quantity.")
                sells = [row for row in sells if row['lot'].symbol not in uncertain]
                messages.append('Statement and ledger quantities differ. Sell quantities are withheld for those instruments.')
            open_lots = [lot for lots in portfolio.lots.values() for lot in lots]
            for symbol in sorted({lot.symbol for lot in open_lots}):
                if catalog and symbol not in instruments:
                    messages.append(f'{symbol} is absent from the current verified XTB share table.')
                elif catalog and instruments[symbol].close_only:
                    messages.append(f'{symbol} has a close-only or unavailable XTB listing.')
            for lot in open_lots:
                if lot.original_exit_on and lot.original_exit_on <= today < lot.exit_on:
                    messages.append(f'{lot.symbol} reached its original exit date {lot.original_exit_on}. '
                                    f'Revised exit {lot.exit_on}. {lot.revision_reason}')
            if all(lot.symbol in marks and marks[lot.symbol]['currency'] == lot.currency for lot in open_lots):
                value = sum((lot.quantity * number(marks[lot.symbol]['price'])
                             * number(marks[lot.symbol]['fx_eur']) for lot in open_lots), ZERO)
            else:
                messages.append('Some confirmed holdings have no verified valuation.')
    for row in sells:
        lot = row['lot']
        mark = marks.get(lot.symbol)
        row['as_of'] = today
        row['urgency'] = 'Exit review today' if row['due'] else 'Review at the next session'
        row['gross_eur'] = row['proceeds_eur'] = row['return_pct'] = None
        if row['price'] is not None and mark:
            row['gross_eur'] = lot.quantity * row['price'] * number(mark['fx_eur'])
            fees = policy['fees']
            try:
                if verified_fees and mark['expense_verified'] is True:
                    expense = trading_cost(row['gross_eur'], mark['monthly_turnover_eur'],
                                           lot.currency, fees, mark['sell_costs'])
                    row['proceeds_eur'] = row['gross_eur'] - expense
                    row['return_pct'] = (row['proceeds_eur'] / lot.basis_eur - 1) * 100
            except (KeyError, ValueError, TypeError, ArithmeticError):
                pass
    return buys, sells, upcoming, portfolio, value, latest, messages, paper, benchmark


def markdown(snapshot):
    buys, sells, upcoming, portfolio, value, latest, messages, paper, benchmark = snapshot
    lines = ['# Daily Investment Report', '', '## Sell recommendations', '']
    for row in sells:
        lot = row['lot']
        market_note = ''
        if row['next_session'] is None:
            market_note = ' · session unverified'
        elif row['next_session'] > row['as_of']:
            market_note = f" · next exchange session {row['next_session']}"
        proceeds = f"€{row['proceeds_eur']:,.2f}" if row['proceeds_eur'] is not None else 'unavailable'
        change = f"{row['return_pct']:.2f}%" if row['return_pct'] is not None else 'unavailable'
        lines.append(f"- **{clean(lot.symbol)}** · {lot.quantity} · {clean(row['reason'])} · "
                     f"{row['urgency']} · planned {lot.exit_on or 'unrecorded'} · "
                     f"estimated net proceeds {proceeds} · estimated return {change}{market_note}.")
    if not sells:
        lines.append('No confirmed sell signals.')
    lines.extend(['', '## Today’s buy recommendations', ''])
    if buys:
        lines.extend(['| Rank | Symbol | Company | Score | Entry range | Target | Net upside EUR | Days | Exit |',
                      '| --- | --- | --- | --- | --- | --- | --- | --- | --- |'])
        for row in buys:
            fields = (row['rank'], row['symbol'], row['name'], row['score'],
                      row['entry_low'] + '–' + row['entry_high'] + ' ' + row['currency'], row['target'],
                      row['net_eur'], row['holding_days'], row['exit_on'])
            lines.append('| ' + ' | '.join(clean(str(v)).replace('|', ' ') for v in fields) + ' |')
        lines.append('')
        lines.extend(f"- **{clean(row['symbol'])}** · {clean(row['thesis'])} Risks · {clean(row['risks'])}" for row in buys)
    else:
        lines.append('No verified buy recommendations.')
    lines.extend(['', 'Estimated returns exclude personal income tax.', '', '## Portfolio overview', ''])
    if portfolio is None:
        lines.append('Portfolio overview unavailable.')
    else:
        positions = sum(bool(lots) for lots in portfolio.lots.values())
        lines.extend([f'- Invested €{portfolio.invested:,.2f}',
                      f'- Realised profit or loss €{portfolio.realised:,.2f}',
                      f'- Net confirmed dividends €{portfolio.dividends:,.2f}',
                      f'- Open positions {positions}',
                      f'- Latest confirmed reconciliation {latest or "unavailable"}'])
        if value is not None:
            basis = sum((lot.basis_eur for lots in portfolio.lots.values() for lot in lots), ZERO)
            unrealised = value - basis
            lines.extend([f'- Portfolio value €{value:,.2f}', f'- Unrealised profit or loss €{unrealised:,.2f}'])
            if portfolio.invested:
                simple = (portfolio.realised + portfolio.dividends + unrealised) / portfolio.invested * 100
                lines.append(f'- Net P/L on gross purchases {simple:.2f}%')
        if benchmark:
            lines.append(f"- {clean(benchmark['name'])} shadow return on matched holding periods "
                         f"{benchmark['gross_purchase_return_pct']:.2f}% through {benchmark['as_of']}")
        else:
            lines.append('- Comparable EUR benchmark return unavailable.')
    lines.extend(['', '## Upcoming exits', ''])
    lines.extend([f"- **{clean(row['lot'].symbol)}** · {row['lot'].exit_on} · {row['lot'].quantity}"
                  for row in upcoming] or ['No scheduled exits in the next seven days.'])
    lines.extend(['', '## System status', ''])
    lines.extend(f'- {clean(note)}' for note in messages)
    lines.extend(['', '[Investment dashboard](https://corrida-repos.github.io/tiny-job-scraper/investment/)', ''])
    return '\n'.join(lines)


def save_daily(snapshot, started):
    origin = os.environ.get('INVESTMENT_SUPABASE_URL', '').rstrip('/')
    key = os.environ.get('INVESTMENT_SUPABASE_SERVICE_KEY', '')
    owner = os.environ.get('INVESTMENT_OWNER_ID', '')
    if not all((origin, key, owner)):
        return
    host = urlsplit(origin).hostname
    if not host or not host.endswith('.supabase.co'):
        raise ValueError('Expected a Supabase project HTTPS address')
    buys, sells, upcoming, portfolio, value, latest, messages, paper, benchmark = snapshot
    lots = [asdict(lot) for group in portfolio.lots.values() for lot in group] if portfolio else []
    report = {
        'paper': paper, 'buys': buys, 'benchmark': benchmark,
        'strategy': ({'version': buys[0]['strategy'], 'evidence': buys[0]['confidence']} if buys else None), 'sells': [{**row, 'lot': asdict(row['lot'])} for row in sells],
        'upcoming': [{**row, 'lot': asdict(row['lot'])} for row in upcoming],
        'lots': lots, 'value_eur': value, 'reconciled_through': latest,
        'actual': ({'invested_eur': portfolio.invested, 'realised_eur': portfolio.realised,
                    'dividends_eur': portfolio.dividends,
                    'open_basis_eur': sum((lot.basis_eur for group in portfolio.lots.values() for lot in group), ZERO)}
                   if portfolio else None),
        'status': ' '.join(messages),
    }
    day = timestamp(started).astimezone(ZoneInfo('Europe/Lisbon')).date()
    body = json.dumps({'owner': owner, 'report_date': day, 'report': report}, default=str).encode()
    read_url(origin + '/rest/v1/investment_daily', hosts={host}, payload=body,
             headers={'apikey': key, 'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json',
                      'Prefer': 'resolution=ignore-duplicates,return=minimal'})


def attach(draft, source, started, *, save=False):
    if not (Path(source) / 'config/investment.json').is_file():
        return
    try:
        command = [sys.executable, '-m', 'pm_scraper.investment.report', str(Path(source).resolve()), started]
        if save:
            command.append('--save')
        result = subprocess.run(command, cwd=source, capture_output=True, text=True, timeout=48, check=True)
        content = result.stdout
        if not content.startswith('# Daily Investment Report\n'):
            raise ValueError('Investment section is missing')
    except Exception:
        # Keep the draft deliverable and avoid serializing sensitive provider errors.
        content = '# Daily Investment Report\n\nInvestment analysis was unavailable for this run.\n'
    before, marker, after = draft['body_markdown'].partition('\n# Run notes\n')
    draft['body_markdown'] = before.rstrip() + '\n\n---\n\n' + content + '\n' + marker + after


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source')
    parser.add_argument('started')
    parser.add_argument('--save', action='store_true')
    args = parser.parse_args()
    snapshot = collect(args.source, args.started)
    if args.save:
        try:
            save_daily(snapshot, args.started)
        except Exception:
            snapshot[-3].append('Private dashboard snapshot could not be saved.')
    print(markdown(snapshot))


if __name__ == '__main__':
    main()
