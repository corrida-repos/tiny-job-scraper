"""Render private investment monitoring within the existing daily draft."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import date
from decimal import Decimal
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from zoneinfo import ZoneInfo

from pm_scraper.daily import clean
from .calendar import next_session
from .catalog import catalogue_changes, fetch_catalog, listings
from .fees import confirmed_terms
from .observations import archive_coverage, archive_session
from .momentum_inputs import decision_date
from .paper import simulate
from .holdings import MEMBERS, keep_open_price_alerts, review, totals
from .portfolio import number, ZERO
from .preview import PREVIEW_FAILED, protect_buy_preview
from .research import XETRA_PILOT_SCOPE, broker_status, market_recommendations, promotion_valid, quote, timestamp, trading_cost
from .transport import read_url
from .xetra import fetch_references
from .xetra_live import reviewed_market_rows

BUY_STRATEGY_PENDING = 'Buy strategy is in research. Independent validation and promotion are pending.'
BUY_ELIGIBILITY_PENDING = 'No buy picks today. Historical trading eligibility is unverified, so the strategy has not passed its held-out test.'
BUY_FEED_MISSING = 'No market data feed for buy recommendations is configured.'
BUY_OPEN_COHORT = 'The pilot is waiting for its prior signal to reach the planned exit.'
BUY_HISTORY_MISSING = 'The pilot could not confirm whether a prior signal is still open.'
BUY_XETRA_REVIEW_MISSING = 'The prior Xetra session or the reviewed screen and trading costs are unavailable.'
BUY_XETRA_CLOSED = 'There is no eligible pre-open Xetra decision for this report.'
BUY_NO_MATCH = 'No listed common stock met the strategy, data quality and net-upside requirements.'

PORTFOLIO_ACCESS = {
    'portfolio-read-ok': 'The configured reporter could read the portfolio.',
    'portfolio-read-unconfigured': 'The portfolio connection is not configured.',
    'portfolio-read-failed': 'The portfolio read failed. Check the Supabase credentials and reporter mapping.',
}


INPUT_STATUS = {
    'catalogue-ok': 'The current official XTB catalogue passed validation.',
    'catalogue-unavailable': 'The current official XTB catalogue is unavailable.',
    'fees-ok': 'The current official XTB fee table passed validation.',
    'fees-unavailable': 'The current official XTB fee table is unavailable.',
    'feed-unconfigured': 'No verified market feed is configured.',
    'feed-unavailable': 'The configured market feed could not be loaded.',
    'feed-empty': 'The configured market feed provided no market data rows.',
    'feed-ok': 'The market feed provided rows for validation.',
    'strategy-pending': 'Independent buy-strategy validation and promotion are pending.',
    'strategy-ready': 'A validated buy strategy is configured.',
    'xetra-ok': 'The delayed Xetra reference feed loaded.',
    'xetra-unavailable': 'The delayed Xetra reference feed could not be loaded.',
    'research-market-ok': 'The Xetra research observation is archived in the encrypted checkpoint.',
    'research-execution-ok': 'The research snapshot includes order-book, commission and newsboard observations.',
    'research-execution-partial': 'Some execution evidence is missing from the research snapshot.',
    'research-classification-ok': 'The research snapshot includes dated ESMA share-class evidence.',
    'research-classification-missing': 'The research snapshot lacks dated ESMA share-class evidence.',
    'research-market-unavailable': 'The Xetra research observation could not be collected.',
    'xetra-no-match': 'The Xetra file had no usable trades for the applicable holdings.',
}
XTB_INPUTS = {'XTB catalogue', 'XTB fees'}


def xtb_failure_reason(error):
    # Provider exceptions can contain URLs or response text. Use fixed strings.
    if isinstance(error, FileNotFoundError):
        return 'the PDF reader is unavailable'
    if isinstance(error, HTTPError):
        return f'the official site returned HTTP {error.code}'
    if isinstance(error, (TimeoutError, subprocess.TimeoutExpired)):
        return 'retrieval or PDF extraction timed out'
    if isinstance(error, URLError):
        return 'the official site could not be reached'
    if isinstance(error, (ValueError, subprocess.CalledProcessError)):
        return 'the official document did not pass validation'
    return 'the retrieval process failed'


@lru_cache(maxsize=1)
def reporter_session(origin, public_key, email, password):
    headers = {'apikey': public_key, 'Content-Type': 'application/json'}
    body = json.dumps({'email': email, 'password': password}).encode()
    session = json.loads(read_url(origin + '/auth/v1/token?grant_type=password',
                                  hosts={urlsplit(origin).hostname}, headers=headers, payload=body, limit=64_000))
    token = session['access_token']
    if not isinstance(token, str) or not re.fullmatch(r'[A-Za-z0-9._-]+', token):
        raise ValueError('Invalid portfolio reporter session')
    return {**headers, 'Authorization': 'Bearer ' + token}


def reporter_rpc(name, params=None):
    email = os.environ.get('INVESTMENT_REPORTER_EMAIL', '')
    password = os.environ.get('INVESTMENT_REPORTER_PASSWORD', '')
    if not (email or password):
        return None
    origin = os.environ.get('INVESTMENT_SUPABASE_URL', '').rstrip('/')
    public_key = os.environ.get('INVESTMENT_SUPABASE_PUBLISHABLE_KEY', '')
    if (not email or not password or not re.fullmatch(r'https://[a-z0-9]+\.supabase\.co', origin)
            or not re.fullmatch(r'sb_publishable_[A-Za-z0-9_-]+', public_key)):
        raise ValueError('Incomplete portfolio reporter configuration')
    headers = reporter_session(origin, public_key, email, password)
    return read_url(origin + '/rest/v1/rpc/' + name, hosts={urlsplit(origin).hostname}, headers=headers,
                    payload=json.dumps(params or {}, default=str).encode(), limit=12_000_000)


def private_portfolio(today):
    response = reporter_rpc('read_corrida_daily_inputs', {'p_before': today})
    if response is not None:
        inputs = json.loads(response, parse_float=Decimal)
        return inputs['accounts'], inputs['archived'], inputs['reminder'], inputs['previous_sells'], None
    origin = os.environ.get('INVESTMENT_SUPABASE_URL', '').rstrip('/')
    key = os.environ.get('INVESTMENT_SUPABASE_SERVICE_KEY', '')
    owner = os.environ.get('INVESTMENT_OWNER_ID', '')
    if not all((origin, key, owner)):
        return [], [], None, [], 'Portfolio connection is not configured.'
    params = urlencode({'owner': 'eq.' + owner})
    headers = {'apikey': key, 'Authorization': 'Bearer ' + key}
    host = urlsplit(origin).hostname
    if not host or not host.endswith('.supabase.co'):
        raise ValueError('Expected a Supabase project HTTPS address')
    accounts = json.loads(read_url(origin + '/rest/v1/investment_corrida_accounts?' + params,
                                    hosts={host}, headers=headers, limit=4_000_000), parse_float=Decimal)
    previous_dates = {'owner': 'eq.' + owner, 'report_date': 'lt.' + str(today), 'order': 'report_date.desc'}
    daily_query = urlencode({**previous_dates, 'limit': 366,
                             'select': 'report_date,buys:report->buys'})
    archived = json.loads(read_url(origin + '/rest/v1/investment_daily?' + daily_query,
                                    hosts={host}, headers=headers, limit=8_000_000))
    preferences = json.loads(read_url(origin + '/rest/v1/investment_preferences?' + params,
                                        hosts={host}, headers=headers))
    reminder = preferences[0]['reconciliation_days'] if preferences else None
    return accounts, archived, reminder, [], None


def market_rows():
    url = os.environ.get('INVESTMENT_MARKET_DATA_URL')
    if not url:
        return None
    token = os.environ.get('INVESTMENT_MARKET_DATA_TOKEN')
    headers = {'Authorization': 'Bearer ' + token} if token else None
    data = json.loads(read_url(url, hosts={urlsplit(url).hostname}, headers=headers, limit=16_000_000), parse_float=Decimal)
    if not isinstance(data.get('rows'), list):
        raise ValueError('Market data schema is invalid')
    return data


def collect(source, started, *, market_archive=None):
    policy = json.loads((Path(source) / 'config/investment.json').read_text())
    cutoff = timestamp(started)
    today = cutoff.astimezone(ZoneInfo('Europe/Lisbon')).date()
    messages = []
    feed_failed = False
    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = [pool.submit(call) for call in (lambda: fetch_catalog(today), lambda: private_portfolio(today), market_rows,
                                                  lambda: confirmed_terms(today))]
        research = pool.submit(archive_session, market_archive, cutoff) if market_archive else None
        results = []
        for task, name in zip(futures, ('XTB catalogue', 'Private portfolio', 'Market data', 'XTB fees')):
            try:
                results.append(task.result())
            except Exception as error:
                if name in XTB_INPUTS:
                    messages.append(f'{name} unavailable because {xtb_failure_reason(error)}.')
                elif name == 'Market data':
                    feed_failed = True
                else:
                    messages.append(name + ' unavailable.')
                results.append(None)
        if research is not None:
            try:
                sessions, evidence = research.result()
            except Exception:
                print('research-market-unavailable', file=sys.stderr)
                messages.append(INPUT_STATUS['research-market-unavailable'])
            else:
                print('research-market-ok', file=sys.stderr)
                messages.append(f'Xetra research archive has {sessions} dated sessions.')
                classification_status = ('research-classification-ok' if 'classifications' in evidence
                                         else 'research-classification-missing')
                print(classification_status, file=sys.stderr)
                if 'classifications' not in evidence:
                    messages.append(INPUT_STATUS[classification_status])
                if {'order_book', 'commission', 'notices'} <= evidence:
                    print('research-execution-ok', file=sys.stderr)
                else:
                    print('research-execution-partial', file=sys.stderr)
                    messages.append(INPUT_STATUS['research-execution-partial'])
            try:
                research = archive_coverage(market_archive, today)
                streak = research['consecutive_benchmark_opens']
                target = research['required_sessions']
                latest = research['latest_expected']
                gap = research['gaps'].get(latest, [])
            except (OSError, ValueError, RuntimeError, sqlite3.Error):
                messages.append('Momentum archive coverage could not be calculated.')
            else:
                if streak < target:
                    messages.append(f'Momentum data warm-up · {streak} of {target} consecutive Xetra benchmark openings.')
                if 'missing_session' in gap:
                    messages.append(f'Momentum data warm-up · The latest Xetra session ({latest}) is missing.')
                elif gap:
                    descriptions = {'benchmark_open': 'benchmark opening price', 'opening_book': 'opening quotes',
                                    'commission': 'commission evidence', 'notices': 'corporate-action notices',
                                    'classifications': 'share classifications'}
                    missing = ', '.join(descriptions[field] for field in gap)
                    messages.append(f'Momentum data warm-up · Xetra data missing for {latest}: {missing}.')
    catalog, private, market, verified_fees = results
    print('catalogue-ok' if catalog else 'catalogue-unavailable', file=sys.stderr)
    print('fees-ok' if verified_fees else 'fees-unavailable', file=sys.stderr)
    status = ('portfolio-read-failed' if private is None else
              'portfolio-read-unconfigured' if private[-1] else 'portfolio-read-ok')
    print(status, file=sys.stderr)
    rows = market['rows'] if market else []
    if catalog and catalog['excluded']:
        messages.append(f"XTB catalogue quarantined {len(catalog['excluded'])} ambiguous entries.")
    monitorable = listings(catalog)
    changes = catalogue_changes(catalog) if catalog else None
    identity_changed = changes['identity_changed'] if changes else set()
    if changes and any(changes.values()):
        messages.append(f"XTB catalogue {catalog['effective']} vs {catalog['previous']['effective']} "
                        f"· {len(changes['added'])} added · {len(changes['absent'])} absent · "
                        f"{len(changes['changed'])} changed.")
    if catalog and catalog.get('previous_unavailable'):
        messages.append('The prior XTB catalogue was unavailable for comparison.')
    marks = {}
    market_statuses = {}
    seen = set()
    for row in rows or []:
        try:
            symbol = row['xtb_symbol']
            if symbol in seen:
                marks.pop(symbol, None)
                market_statuses.pop(symbol, None)
                continue
            seen.add(symbol)
            instrument = monitorable[symbol]
            if symbol in identity_changed or instrument.restriction not in (None, 'close_only'):
                continue
            market_statuses[symbol] = broker_status(row, instrument, cutoff)
            marks[symbol] = quote(row, instrument, cutoff, allow_close_only=True)
        except (KeyError, ValueError, TypeError, ArithmeticError):
            continue
    strategy_ready = promotion_valid(policy['promotion'], cutoff, policy.get('order_size_eur'), universe='market')
    xetra_pilot = strategy_ready and (
        policy['promotion']['evidence']['evaluation'].get('dataset_scope') == XETRA_PILOT_SCOPE)
    buy_rows = rows
    if xetra_pilot:
        buy_rows = None
        if next_session('XETR', today) != today or decision_date(cutoff) is None:
            messages.append(BUY_XETRA_CLOSED)
        else:
            if market_archive is not None:
                try:
                    buy_rows = reviewed_market_rows(market_archive, cutoff, policy['order_size_eur'])
                except (KeyError, ValueError, TypeError, ArithmeticError, OSError, sqlite3.Error):
                    pass
            if buy_rows is None:
                messages.append(BUY_XETRA_REVIEW_MISSING)
    buys = market_recommendations(buy_rows or [], cutoff, policy, policy['max_buys'])
    buy_history_issue = None
    if buys and buys[0].get('forecast_only'):
        if private is None or private[-1]:
            buy_history_issue = BUY_HISTORY_MISSING
        else:
            try:
                for day in private[1]:
                    if any(previous.get('forecast_only') and date.fromisoformat(previous['exit_on']) >= today
                           for previous in day.get('buys', [])):
                        buy_history_issue = BUY_OPEN_COHORT
                        break
            except (KeyError, ValueError, TypeError):
                buy_history_issue = BUY_HISTORY_MISSING
        if buy_history_issue:
            buys = []
            messages.append(buy_history_issue)
    print('strategy-ready' if strategy_ready else 'strategy-pending', file=sys.stderr)
    if not strategy_ready:
        messages.append(BUY_ELIGIBILITY_PENDING if policy.get('buy_validation_status') == 'historical_eligibility_unverified'
                        else BUY_STRATEGY_PENDING)
    if feed_failed:
        feed_status = 'feed-unavailable'
    elif market is None:
        feed_status = 'feed-unconfigured'
    else:
        feed_status = 'feed-ok' if rows else 'feed-empty'
    print(feed_status, file=sys.stderr)
    if xetra_pilot:
        if buy_rows is not None and not buys and not buy_history_issue:
            messages.append(BUY_NO_MATCH)
    elif feed_status == 'feed-unconfigured':
        messages.append(BUY_FEED_MISSING)
    elif feed_status != 'feed-ok':
        messages.append(INPUT_STATUS[feed_status])
    elif strategy_ready and not buys and not buy_history_issue:
        messages.append(BUY_NO_MATCH)
    portfolio = value = paper = None
    coverage = {}
    sells, upcoming = [], []
    if private is not None:
        accounts, archived, reminder, previous_sells, warning = private
        if warning:
            messages.append(warning)
        else:
            def calendar(symbol, day):
                mark = marks.get(symbol)
                return next_session(mark['exchange'], day) if mark else None

            portfolio, coverage, sells, upcoming, notes = review(
                accounts, today, marks, calendar, reminder or policy['reconciliation_days'])
            sells = keep_open_price_alerts(portfolio, sells, previous_sells, marks, calendar, today)
            messages.extend(notes)
            if market and market.get('paper_bars'):
                try:
                    paper = simulate([(b['report_date'], b['buys']) for b in archived
                                      if b.get('buys') and b['report_date'] < str(today)],
                                     market['paper_bars'], cutoff, policy['order_size_eur'])
                except (KeyError, ValueError, TypeError, ArithmeticError):
                    messages.append('Paper portfolio data could not be reconciled.')
            open_lots = [lot for lots in portfolio.lots.values() for lot in lots]
            for symbol in sorted(portfolio.lots):
                if not catalog:
                    continue
                if symbol in identity_changed:
                    messages.append(f'{symbol} changed ISIN or currency in the XTB catalogue. Verify the holding.')
                elif symbol not in monitorable:
                    if symbol in catalog['excluded']:
                        messages.append(f'{symbol} was quarantined while reading the current XTB catalogue.')
                    else:
                        messages.append(f'{symbol} is absent from the current verified XTB share and ETF tables.')
                else:
                    restriction = monitorable[symbol].restriction
                    market_status = market_statuses.get(symbol)
                    if restriction == 'suspended':
                        messages.append(f'{symbol} is listed as suspended by XTB.')
                    elif restriction == 'delisted':
                        messages.append(f'{symbol} is listed as removed from trading by XTB.')
                    elif market_status == 'suspended':
                        messages.append(f'{symbol} is reported as suspended by the verified broker feed.')
                    elif market_status == 'delisted':
                        messages.append(f'{symbol} is reported as removed from trading by the verified broker feed.')
                    elif restriction == 'close_only' or market_status == 'close_only':
                        messages.append(f'{symbol} is close-only at XTB.')
                    elif restriction == 'hours_unverified':
                        messages.append(f'{symbol} has unverified XTB trading hours.')
            # Delayed external prints may value a confirmed holding for reference.
            # They never supply a broker status, a sell trigger or a buy quote.
            reference_lots = {}
            for lot in open_lots:
                instrument = monitorable.get(lot.symbol)
                if (lot.symbol not in marks and instrument and lot.symbol.endswith('.DE')
                        and lot.symbol not in identity_changed and instrument.restriction is None
                        and instrument.currency == 'EUR' and lot.currency in (None, 'EUR')):
                    reference_lots.setdefault(instrument.isin, []).append(lot)
            if reference_lots:
                try:
                    references = fetch_references(cutoff, reference_lots.keys())
                    print('xetra-ok' if references else 'xetra-no-match', file=sys.stderr)
                    if not references:
                        messages.append(INPUT_STATUS['xetra-no-match'])
                    for isin, trade in references.items():
                        for lot in reference_lots[isin]:
                            lot.xetra_price_eur = trade['price_eur']
                            lot.xetra_quoted_at = trade['quoted_at']
                except (OSError, ValueError, TypeError, KeyError, ArithmeticError, EOFError):
                    print('xetra-unavailable', file=sys.stderr)
                    messages.append(INPUT_STATUS['xetra-unavailable'])
            members = ('corrida',) if 'corrida' in coverage else MEMBERS
            if open_lots or all(coverage.get(member, {}).get('complete_as_of') for member in members):
                if all(lot.symbol in marks and lot.currency in (None, marks[lot.symbol]['currency']) for lot in open_lots):
                    value = sum((lot.quantity * number(marks[lot.symbol]['price'])
                                 * number(marks[lot.symbol]['fx_eur']) for lot in open_lots), ZERO)
                else:
                    messages.append('Some confirmed holdings have no verified valuation.')
    for row in sells:
        lot = row['lot']
        mark = marks.get(lot.symbol)
        row['as_of'] = today
        if row.get('carried'):
            row['urgency'] = 'Recheck the prior price alert'
        else:
            row['urgency'] = 'Exit review today' if row['due'] else 'Review at the next session'
        row['gross_eur'] = row['proceeds_eur'] = None
        if row['price'] is not None and mark:
            row['gross_eur'] = lot.quantity * row['price'] * number(mark['fx_eur'])
            try:
                # Estimate the requested single-position view only with portfolio-level turnover.
                turnover = mark['corrida_monthly_turnover_eur']
                if verified_fees and mark['expense_verified'] is True:
                    expense = trading_cost(row['gross_eur'], turnover,
                                           lot.currency, verified_fees, mark['sell_costs'])
                    row['proceeds_eur'] = row['gross_eur'] - expense
            except (KeyError, ValueError, TypeError, ArithmeticError):
                pass
    return buys, sells, upcoming, portfolio, value, coverage, messages, paper


def markdown(snapshot):
    buys, sells, upcoming, portfolio, value, coverage, messages, paper = snapshot
    lines = ['# Daily Investment Report']
    if coverage:
        lines.extend(['', '## Sell recommendations', ''])
        if sells:
            lines.extend(['Net proceeds are estimates for the combined holding before personal income tax.', ''])
        for row in sells:
            lot = row['lot']
            session = row['next_session']
            proceeds = f"€{row['proceeds_eur']:,.2f}" if row['proceeds_eur'] is not None else 'Unavailable'
            first_seen = f" on {row['triggered_on']}" if row.get('carried') else ''
            quantity_label = 'Shares to review' if row.get('carried') else 'Quantity'
            lines.extend([
                f"### {clean(lot.symbol)}",
                '',
                f"- **Urgency** · {row['urgency']}",
                f"- **Reason** · {clean(row['reason'])}{first_seen}",
                f"- **{quantity_label}** · {lot.quantity} · **Oldest holding date** · {lot.as_of}",
                f"- **Planned exit** · {lot.exit_on or 'Unrecorded'} · **Estimated net proceeds** · {proceeds}",
            ])
            if session is None:
                lines.append('- **Exchange session** · Unverified')
            elif session > row['as_of']:
                lines.append(f'- **Next exchange session** · {session}')
            lines.append('')
        if not sells:
            lines.append('No confirmed sell signals.')
    lines.extend(['', '## Today’s buy recommendations', ''])
    if buys and any(':' in row['symbol'] for row in buys):
        lines.extend(['Estimates use the stated cost model. Check availability and actual fees with your broker.', ''])
    for row in buys:
        currency = clean(row['currency'])
        target_label = 'Forecast price' if row.get('forecast_only') else 'Target'
        quote_time = [f"- **Quote time** · {clean(row['quote_timestamp'])}"] if row.get('quote_timestamp') else []
        public_sources = []
        for item in row.get('sources') or ():
            if not isinstance(item, str) or clean(item) != item:
                continue
            try:
                source = urlsplit(item)
            except ValueError:
                continue
            if (source.scheme == 'https' and source.hostname and not source.username and not source.password
                    and not source.query and not source.fragment and not re.search(r'\s', item)):
                public_sources.append(item)
        sources = [f"- **Sources** · {' · '.join(dict.fromkeys(public_sources))}"] if public_sources else []
        lines.extend([
            f"### {row['rank']}. {clean(row['symbol'])} · {clean(row['name'])}",
            '',
            f"- **Entry range** · {row['entry_low']}–{row['entry_high']} {currency} · **{target_label}** · {row['target']} {currency}",
            f"- **Estimated net upside** · EUR {row['net_eur']} · **Score** · {row['score']}",
            *quote_time,
            f"- **Holding period** · {row['holding_days']} days · **Planned exit** · {row['exit_on']}",
            f"- **Thesis** · {clean(row['thesis'])}",
            f"- **Major risks** · {clean(row['risks'])}",
            *sources,
            '',
        ])
    buy_notes = []
    if not buys:
        lines.append('No verified buy recommendations.')
        buy_reasons = {BUY_STRATEGY_PENDING, BUY_ELIGIBILITY_PENDING, BUY_FEED_MISSING, BUY_NO_MATCH, BUY_OPEN_COHORT, BUY_HISTORY_MISSING,
                       BUY_XETRA_REVIEW_MISSING, BUY_XETRA_CLOSED, PREVIEW_FAILED,
                       INPUT_STATUS['feed-unavailable'], INPUT_STATUS['feed-empty']}
        buy_notes = [note for note in messages if note in buy_reasons or note.startswith('Momentum data warm-up · ')]
        if buy_notes:
            lines.append('')
            lines.extend(f'- {clean(note)}' for note in buy_notes)
    lines.extend(['', '## Corrida’s portfolio', ''])
    if portfolio is None:
        lines.append('Portfolio overview unavailable.')
    else:
        holdings_dates = [row['latest_as_of'] for row in coverage.values() if row['latest_as_of']]
        last_full = coverage.get('corrida', {}).get('complete_as_of')
        lines.append(f"- Latest confirmed holdings date {max(holdings_dates, default='unavailable')} "
                     f"· last full portfolio replacement {last_full or 'unavailable'}")
        holdings = [lot for group in portfolio.lots.values() for lot in group]
        reported_dates = {lot.reported_on for lot in holdings}
        if len(reported_dates) == 1 and None not in reported_dates:
            reported_date = next(iter(reported_dates))
            if all(lot.reported_value_eur is not None for lot in holdings):
                subtotal = sum(lot.reported_value_eur for lot in holdings)
                lines.append(f'- Reported value of confirmed holdings on {reported_date} €{subtotal:,.2f}')
            if all(lot.reported_open_profit_eur is not None for lot in holdings):
                subtotal = sum(lot.reported_open_profit_eur for lot in holdings)
                lines.append(f'- Reported open P/L on {reported_date} €{subtotal:+,.2f}')
        for symbol, quantity in sorted(totals(portfolio).items()):
            lot, = portfolio.lots[symbol]
            row = f'- {symbol} · {quantity} confirmed shares'
            if lot.reported_on:
                row += f' · XTB upload {lot.reported_on}'
                if lot.reported_value_eur is not None:
                    row += f' · reported value €{lot.reported_value_eur:,.2f}'
                if lot.reported_open_profit_eur is not None:
                    row += f' · reported open P/L €{lot.reported_open_profit_eur:+,.2f}'
            if lot.xetra_price_eur is not None:
                reference_value = lot.xetra_price_eur * lot.quantity
                quoted_at = timestamp(lot.xetra_quoted_at).strftime('%Y-%m-%d %H:%M UTC')
                row += f' · delayed Xetra reference €{reference_value:,.2f} ({quoted_at})'
            lines.append(row)
        if value is not None:
            lines.append(f'- Market value of confirmed holdings €{value:,.2f}')
        lines.append('- Purchase costs, realised results and account-level returns require transaction records.')
    if coverage:
        lines.extend(['', '## Upcoming exits', ''])
        lines.extend([f"- **{clean(row['lot'].symbol)}** · {row['lot'].exit_on} · {row['lot'].quantity} total"
                      for row in upcoming] or ['No scheduled exits in the next seven days.'])
    system_notes = [note for note in messages if note not in buy_notes]
    if system_notes:
        lines.extend(['', '## System status', ''])
        lines.extend(f'- {clean(note)}' for note in system_notes)
    lines.extend(['', '[Investment dashboard](https://corrida-repos.github.io/tiny-job-scraper/investment/)', ''])
    return '\n'.join(lines)


def save_daily(snapshot, started):
    buys, sells, upcoming, portfolio, value, coverage, messages, paper = snapshot
    lots = [asdict(lot) for group in portfolio.lots.values() for lot in group] if portfolio else []
    report = {
        'paper': paper, 'buys': buys,
        'strategy': ({'version': buys[0]['strategy'], 'evidence': buys[0]['confidence']} if buys else None),
        'sells': [{**row, 'lot': asdict(row['lot'])} for row in sells],
        'upcoming': [{**row, 'lot': asdict(row['lot'])} for row in upcoming],
        'lots': lots, 'value_eur': value, 'account_coverage': coverage, 'portfolio_reviewed': portfolio is not None,
        'status': ' '.join(messages),
    }
    day = timestamp(started).astimezone(ZoneInfo('Europe/Lisbon')).date()
    if reporter_rpc('save_corrida_daily_report', {'p_report_date': day, 'p_report': report}) is not None:
        return
    origin = os.environ.get('INVESTMENT_SUPABASE_URL', '').rstrip('/')
    key = os.environ.get('INVESTMENT_SUPABASE_SERVICE_KEY', '')
    owner = os.environ.get('INVESTMENT_OWNER_ID', '')
    if not all((origin, key, owner)):
        return
    host = urlsplit(origin).hostname
    if not host or not host.endswith('.supabase.co'):
        raise ValueError('Expected a Supabase project HTTPS address')
    body = json.dumps({'owner': owner, 'report_date': day, 'report': report}, default=str).encode()
    read_url(origin + '/rest/v1/investment_daily', hosts={host}, payload=body,
             headers={'apikey': key, 'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json',
                      'Prefer': 'resolution=ignore-duplicates,return=minimal'})


def attach(draft, source, started, *, save=False, market_archive=None):
    if not (Path(source) / 'config/investment.json').is_file():
        return
    try:
        command = [sys.executable, '-m', 'pm_scraper.investment.report', str(Path(source).resolve()), started]
        if market_archive is not None:
            command.extend(['--market-archive', str(market_archive)])
        if save:
            command.append('--save')
        result = subprocess.run(command, cwd=source, capture_output=True, text=True, timeout=60, check=True)
        content = result.stdout
        if not content.startswith('# Daily Investment Report\n'):
            raise ValueError('Investment section is missing')
        for line in result.stderr.splitlines():
            if line in PORTFOLIO_ACCESS:
                print('::notice title=Investment portfolio access::' + PORTFOLIO_ACCESS[line])
            elif line in INPUT_STATUS:
                print('::notice title=Investment inputs::' + INPUT_STATUS[line])
    except Exception:
        # Keep the draft deliverable and avoid serializing sensitive provider errors.
        content = '# Daily Investment Report\n\nInvestment analysis was unavailable for this run.\n'
    before, marker, after = draft['body_markdown'].partition('\n# Run notes\n')
    draft['body_markdown'] = before.rstrip() + '\n\n---\n\n' + content + '\n' + marker + after


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source')
    parser.add_argument('started')
    parser.add_argument('--market-archive', type=Path)
    parser.add_argument('--save', action='store_true')
    args = parser.parse_args()
    snapshot = collect(args.source, args.started, market_archive=args.market_archive)
    if snapshot[0]:
        preview = {'body_markdown': markdown(snapshot)}
        protect_buy_preview(preview)
        if preview['investment_buy_preview']['status'] != 'verified':
            snapshot[-2].append(PREVIEW_FAILED)
            snapshot = ([], *snapshot[1:])
    if args.save:
        try:
            save_daily(snapshot, args.started)
        except Exception:
            snapshot[-2].append('Private dashboard snapshot could not be saved.')
    print(markdown(snapshot))


if __name__ == '__main__':
    main()
