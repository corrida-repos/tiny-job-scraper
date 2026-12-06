"""Prepare or evaluate the registered US candidate using only private evidence."""

import argparse
from collections import Counter
from dataclasses import asdict
from functools import partial
from pathlib import Path
import json
import os
from statistics import median
from tempfile import TemporaryDirectory
from subprocess import TimeoutExpired, run
from zipfile import BadZipFile

from pm_scraper.actions_runner import key_bytes
from .calendar import sessions_between
from .envelope import encrypt_payload, write_private
from .portfolio import number
from .us_action_history import load_actions
from .us_benchmark import total_return_factor
from .us_execution_archive import (
    REQUESTS, Window, archive_execution, load_execution, seal_order_windows, read_private_packet, window_from,
)
from .us_exit_ledger import ExitEvidenceRequired, ordinary_exit
from .us_fx_archive import load_fx
from .us_holdout_lock import INPUT_ROLES, describe_holdout, verify_lock
from .us_research_inputs import load_inputs
from .us_review_evidence import (
    EligibilityReview, MissingEligibilityEvidence, SettlementReview, load_review, load_review_packet, seal_review,
)
from .us_review_handoff import open_from_dispatch, recipient_public
from .us_weekly_evaluation import simulate_week, summarize_holdout
from .us_weekly_execution import choose_order, size_cash_entry
from .us_weekly_plan import load_plan
from .us_weekly_reversal import decision_weeks, liquid_universe
from .research import research_digest, timestamp


RESULT_DOMAIN = b'corrida-us-weekly-reversal-results-v1'
INVENTORY_DOMAIN = b'corrida-us-weekly-reversal-review-inventory-v1'
LEADS_DOMAIN = b'corrida-us-weekly-reversal-sec-leads-v1'
MAX_RESULT_BYTES = 16_000_000


def only_packet(files: list[Path]) -> Path:
    if len(files) != 1:
        raise ValueError('Expected exactly one private US evidence packet in this category')
    return files[0]


def load_market_inputs(plan, files: dict[str, list[Path]], key: bytes):
    sessions = tuple(sessions_between('XNYS', plan.warmup, plan.end))
    listing_days = set({day.isocalendar()[:2]: day for day in sessions}.values())
    return load_inputs(files['prices'], files['listings'], key, set(sessions), listing_days)


def reviewed_universe_member(inputs, eligibility, week, ticker: str, share_class: str) -> bool:
    if not eligibility.verified_ticker(week, ticker, share_class):
        return False
    row = eligibility.rows[(week.entry, share_class)]
    listing_day = week.lookback[-1]
    if (row['listing_session'] != str(listing_day)
            or row['cik'] != inputs.issuers[listing_day].get(ticker)
            or row['primary_exchange'] != inputs.primary_exchanges[listing_day].get(ticker)):
        raise ValueError('Reviewed listing identity does not match the pre-cutoff market archive')
    return True


def prepare_market(plan, files: dict[str, list[Path]], key: bytes, *, eligibility=None, scan_manifest=None):
    inputs = load_market_inputs(plan, files, key)
    actions = load_actions(only_packet(files['corporate']), key, plan.warmup, plan.end)
    references = load_fx(plan, key, only_packet(files['fx']))
    weeks = list(decision_weeks(plan.start, plan.end))
    if eligibility is not None:
        inventory = liquidity_inventory(plan, inputs, weeks)
        validate_universe_scan(inventory['rows'], scan_manifest, eligibility)
    ranked = {}
    for week in weeks:
        can_rank = partial(reviewed_universe_member, inputs, eligibility, week) if eligibility is not None else None
        ranked[week.entry] = inputs.candidates(week, actions, can_rank=can_rank)
    return inputs, actions, references, weeks, ranked


def prepare_inputs(plan, files: dict[str, list[Path]], key: bytes):
    review = load_review_packet(only_packet(files['eligibility']), key, plan.digest, 'eligibility')
    eligibility = EligibilityReview.from_rows(
        review['rows'], opening_minute=plan.config.get('entry_policy') == 'observed_opening_minute')
    early_filter = eligibility if plan.config.get('universe_policy') == 'verified_before_ranking' else None
    inputs, actions, references, weeks, ranked = prepare_market(
        plan, files, key, eligibility=early_filter, scan_manifest=review.get('universe_scan'))
    return inputs, actions, references, eligibility, weeks, ranked


def eligibility_inventory(plan, inputs, references, weeks, ranked) -> dict:
    rows = []
    for week in weeks:
        fx = references.at(week.cutoff)
        fees = plan.costs(week.entry, 'buy', 'base')
        for candidate in ranked[week.entry]:
            order = choose_order([candidate], {candidate.share_class}, plan.budget_eur, fx, week.entry, fees)
            if order:
                listing_day = week.lookback[-1]
                rows.append({'entry_session': str(week.entry), 'exit_session': str(week.exit),
                             'cutoff': week.cutoff.isoformat(), 'ticker': candidate.ticker,
                             'share_class': candidate.share_class,
                             'cik': inputs.issuers[listing_day].get(candidate.ticker)})
    return {'plan_sha256': plan.digest, 'rows': rows}


def liquidity_inventory(plan, inputs, weeks) -> dict:
    rows = []
    for week in weeks:
        listing_day = week.lookback[-1]
        for ticker, share_class in liquid_universe(week, inputs.closes, inputs.common_shares):
            rows.append({'entry_session': str(week.entry), 'exit_session': str(week.exit),
                         'cutoff': week.cutoff.isoformat(), 'ticker': ticker, 'share_class': share_class,
                         'listing_session': str(listing_day), 'cik': inputs.issuers[listing_day].get(ticker),
                         'primary_exchange': inputs.primary_exchanges[listing_day][ticker]})
    return {'plan_sha256': plan.digest, 'scope': 'liquidity-only-coverage', 'rows': rows}


def validate_universe_scan(inventory: list[dict], manifest: dict | None, eligibility: EligibilityReview) -> None:
    # Each record is approved, missing acceptable evidence, restricted, or unavailable.
    if not isinstance(manifest, dict) or manifest.get('inventory_sha256') != research_digest(inventory):
        raise ValueError('Reviewed universe requires a scan bound to the exact dated liquidity inventory')
    decisions = manifest.get('decisions')
    if not isinstance(decisions, str) or len(decisions) != len(inventory) or set(decisions) - set('AMRU'):
        raise ValueError('Reviewed universe requires a documented decision for every liquidity record')
    approved = {(row['entry_session'], row['share_class']) for row, decision in zip(inventory, decisions, strict=True)
                if decision == 'A'}
    if approved != {(day.isoformat(), share_class) for day, share_class in eligibility.rows}:
        raise ValueError('Reviewed eligibility rows do not match the recorded universe scan decisions')


LIQUIDITY_IDENTITY = ('entry_session', 'exit_session', 'cutoff', 'ticker', 'share_class',
                      'listing_session', 'cik', 'primary_exchange')
ISSUER_PROOF_FIELDS = ('ticker', 'share_class', 'cik', 'primary_exchange', 'source', 'cover_source', 'cover_title')


def issuer_proof_digest(row: dict) -> str:
    return research_digest({field: row[field] for field in ISSUER_PROOF_FIELDS})


def compile_reviewed_universe(inventory: dict, scan: dict, approvals: dict[str, bool], plan_digest: str) -> dict:
    if (inventory.get('scope') != 'liquidity-only-coverage' or scan.get('scope') != inventory['scope']
            or scan['plan_sha256'] != inventory['plan_sha256']):
        raise ValueError('The issuer scan must match the private liquidity inventory')
    decisions = []
    records = []
    seen_approvals = set()
    for original, found in zip(inventory['rows'], scan['rows'], strict=True):
        if any(original[field] != found[field] for field in LIQUIDITY_IDENTITY):
            raise ValueError('The issuer scan contains a different dated listing identity')
        restrictions = found['sec_opening_restrictions']
        if any(record['known_at_cutoff'] for record in restrictions):
            decisions.append('R')
            continue
        if 'unavailable' in {found['filing_status'], found['cover_status']}:
            decisions.append('U')
            continue
        if found['cover_status'] != 'matched' or found.get('cover_exchange') != original['primary_exchange']:
            decisions.append('M')
            continue
        approval = issuer_proof_digest(found)
        if type(approvals.get(approval)) is not bool:
            raise ValueError('Every matching issuer proof needs an explicit review decision')
        seen_approvals.add(approval)
        if not approvals[approval]:
            decisions.append('M')
            continue
        if timestamp(found['available_at']) > timestamp(original['cutoff']):
            raise ValueError('A reviewed filing was accepted after the decision cutoff')
        decisions.append('A')
        records.append({
            **{field: original[field] for field in ('entry_session', 'listing_session', 'ticker', 'share_class',
                                                    'cik', 'primary_exchange')},
            'available_at': found['available_at'], 'source': found['source'], 'cover_source': found['cover_source'],
            'listing_status': 'unknown', 'execution_type': 'fully_paid_cash_equity',
            'security_type': 'common_stock', 'currency': 'USD', 'additional_liability': False,
        })
    if seen_approvals != set(approvals):
        raise ValueError('The approvals include proofs absent from the completed issuer scan')
    return {
        'plan_sha256': plan_digest,
        'universe_scan': {'inventory_sha256': research_digest(inventory['rows']), 'decisions': ''.join(decisions)},
        'rows': records,
    }


def affordable_liquidity_coverage(plan, inputs, references, eligibility, weeks) -> dict:
    affordable = []
    distinct_share_classes = set()
    for week in weeks:
        fx = references.at(week.cutoff)
        fees = plan.costs(week.entry, 'buy', 'base')
        closes = inputs.closes[week.lookback[-1]]
        eligible_count = 0
        for ticker, share_class in liquid_universe(week, inputs.closes, inputs.common_shares):
            if not eligibility.verified_ticker(week, ticker, share_class):
                continue
            quantity, _ = size_cash_entry(closes[ticker].price_usd, plan.budget_eur, fx, week.entry, fees)
            if quantity:
                eligible_count += 1
                distinct_share_classes.add(share_class)
        affordable.append(eligible_count)
    return {
        'decision_weeks': len(affordable),
        'weeks_with_verified_affordable_shares': sum(depth > 0 for depth in affordable),
        'minimum_verified_affordable_shares': min(affordable, default=0),
        'median_verified_affordable_shares': median(affordable) if affordable else 0,
        'distinct_verified_affordable_share_classes': len(distinct_share_classes),
    }


def export_age_packet(packet: dict, recipient: str, output: Path) -> None:
    if not recipient:
        raise ValueError('Private export requires an age recipient')
    encrypted = run(['age', '-r', recipient], input=json.dumps(packet, default=str).encode(),
                    capture_output=True, timeout=30, check=False)
    if encrypted.returncode:
        raise ValueError('Could not encrypt the research packet for the recipient')
    write_private(output, encrypted.stdout)


def reuse_issuer_leads(inventory: dict, previous: dict) -> list[dict]:
    if (previous['plan_sha256'] != inventory['plan_sha256']
            or previous.get('scope') != inventory.get('scope')):
        raise ValueError('Previous issuer leads refer to a different plan or inventory scope')
    identity = ('entry_session', 'exit_session', 'cutoff', 'ticker', 'share_class', 'listing_session', 'cik')
    filing = ('filing_status', 'source', 'available_at', 'cover_index', 'incorporating_index')
    refreshed = []
    for row, prior in zip(inventory['rows'], previous['rows'], strict=True):
        if any(row.get(field) != prior.get(field) for field in identity):
            raise ValueError('Previous issuer lead does not match the dated inventory identity')
        refreshed.append(row | {field: prior[field] for field in filing if field in prior})
    return refreshed


def issuer_leads(rows: list[dict], *, check_registrations: bool = False) -> list[dict]:
    from urllib.error import URLError
    from .sec_us_share import find_share_filing

    # Keep one issuer's submissions and documents warm in the SEC reader's
    # cache while preserving the original per-week order in the output.
    by_issuer = sorted(enumerate(rows), key=lambda pair: pair[1].get('cik') or '')
    leads = list(rows)
    for index, row in by_issuer:
        updates = {'filing_status': 'missing'}
        if row.get('cik'):
            try:
                filing = find_share_filing(row['cik'], row['ticker'], timestamp(row['cutoff']),
                                           check_registrations=check_registrations)
            except (URLError, TimeoutError, ValueError, KeyError):
                updates['filing_status'] = 'unavailable'
            else:
                if filing:
                    updates = {'filing_status': 'lead', 'source': filing.source,
                               'available_at': filing.available_at.isoformat()}
                    if filing.cover_index:
                        updates['cover_index'] = filing.cover_index
        leads[index] = row | updates
    return leads


def issuer_lead_coverage(rows: list[dict]) -> dict:
    """Report source coverage without publishing any candidate or market data."""
    counts = Counter()
    first_by_session = {}
    sessions_with_leads = set()
    for row in rows:
        status = row['filing_status']
        if status not in {'lead', 'missing', 'unavailable'}:
            raise ValueError('Unknown issuer filing status')
        session = row['entry_session']
        counts[status] += 1
        first_by_session.setdefault(session, status)
        if status == 'lead':
            sessions_with_leads.add(session)
    coverage = {
        'candidate_rows_with_leads': counts['lead'],
        'candidate_rows_without_leads': counts['missing'],
        'candidate_rows_source_unavailable': counts['unavailable'],
        'sessions_with_candidates': len(first_by_session),
        'sessions_with_any_lead': len(sessions_with_leads),
        'sessions_with_top_candidate_lead': sum(status == 'lead' for status in first_by_session.values()),
    }
    if any('cover_status' in row for row in rows):
        shares_by_session = {session: set() for session in first_by_session}
        for row in rows:
            if row.get('cover_status') == 'matched':
                shares_by_session[row['entry_session']].add(row['share_class'])
        depths = [len(shares) for shares in shares_by_session.values()]
        coverage.update({
            'sessions_with_cover_match': sum(depth > 0 for depth in depths),
            'distinct_cover_matched_share_classes': len(set().union(*shares_by_session.values())),
            'minimum_cover_matches_per_session': min(depths),
            'median_cover_matches_per_session': median(depths),
            'maximum_cover_matches_per_session': max(depths),
        })
    if any('sec_opening_restrictions' in row for row in rows):
        restriction_timing = Counter(
            known for row in rows for known in {item['known_at_cutoff']
                                               for item in row.get('sec_opening_restrictions', ())}
        )
        coverage.update({
            'candidate_rows_with_sec_restriction_known_at_cutoff': restriction_timing[True],
            'candidate_rows_with_sec_restriction_published_after_cutoff': restriction_timing[False],
        })
    return coverage


def annotate_issuer_covers(rows: list[dict]) -> list[dict]:
    from urllib.error import URLError
    from .sec_us_share import ShareFiling, filing_cover_evidence

    updated = []
    for row in rows:
        if row['filing_status'] != 'lead':
            updated.append(row | {'cover_status': 'no_filing_lead'})
            continue
        available = timestamp(row['available_at'])
        if available > timestamp(row['cutoff']):
            raise ValueError('SEC filing lead is newer than the decision cutoff')
        filing = ShareFiling(row['ticker'], available, row['source'],
                             row.get('cover_index') or row.get('incorporating_index'), row.get('primary_exchange'))
        try:
            cover = filing_cover_evidence(filing)
        except (URLError, TimeoutError, ValueError):
            proof = {'cover_status': 'unavailable'}
        else:
            proof = {'cover_status': 'manual_review'}
            if cover:
                proof = {'cover_status': 'matched', 'cover_source': cover[0], 'cover_title': cover[1]}
                if filing.expected_exchange:
                    proof['cover_exchange'] = filing.expected_exchange
        updated.append(row | proof)
    return updated


def scan_issuer_groups(rows: list[dict], checkpoint_dir: Path, *, check_registrations: bool,
                       check_covers: bool) -> list[dict]:
    """Keep local issuer evidence between sessions, bound to the exact input and checks."""
    checkpoint_dir.mkdir(mode=0o700, exist_ok=True)
    if checkpoint_dir.stat().st_mode & 0o077:
        raise ValueError('The issuer checkpoints require an owner-only directory')
    groups = {}
    for index, row in enumerate(rows):
        groups.setdefault(row.get('cik') or '', []).append(index)
    output = list(rows)
    for position, indices in enumerate(groups.values(), 1):
        candidates = [rows[index] for index in indices]
        digest = research_digest({'rows': candidates, 'registrations': check_registrations,
                                  'covers': check_covers, 'schema': 1})
        checkpoint = checkpoint_dir / f'{digest}.json'
        if checkpoint.is_file():
            with checkpoint.open('rb') as stream:
                body = stream.read(MAX_RESULT_BYTES + 1)
            if len(body) > MAX_RESULT_BYTES:
                raise ValueError('Issuer evidence checkpoint exceeds the size limit')
            saved = json.loads(body)
            if saved['input_sha256'] != digest:
                raise ValueError('Issuer evidence checkpoint does not match the scan input')
            leads = saved['rows']
        else:
            leads = issuer_leads(candidates, check_registrations=check_registrations)
            if check_covers:
                leads = annotate_issuer_covers(leads)
            with TemporaryDirectory(dir=checkpoint_dir) as temporary:
                pending = Path(temporary) / 'checkpoint.json'
                write_private(pending, json.dumps({'input_sha256': digest, 'rows': leads}).encode())
                pending.replace(checkpoint)
        for index, lead in zip(indices, leads, strict=True):
            output[index] = lead
        if position % 10 == 0 or position == len(groups):
            print(f'Checked {position} of {len(groups)} issuer groups.', flush=True)
    return output


def selected_orders(plan, references, eligibility, weeks, ranked):
    orders = []
    unresolved = 0
    for week in weeks:
        try:
            order = choose_order(
                ranked[week.entry], lambda candidate: eligibility.can_buy(week, candidate), plan.budget_eur,
                references.at(week.cutoff), week.entry, plan.costs(week.entry, 'buy', 'base'),
            )
        except MissingEligibilityEvidence:
            unresolved += 1
            continue
        if order:
            orders.append((week, order))
    if unresolved:
        raise MissingEligibilityEvidence(f'Unresolved share eligibility in {unresolved} of {len(weeks)} decision weeks.')
    return orders


def execution_windows(orders) -> set[Window]:
    return {window for week, order in orders
            for window in (Window(week.entry, order.candidate.ticker, 'buy'),
                           Window(week.exit, order.candidate.ticker, 'sell'))}


def order_windows(plan, references, eligibility, weeks, ranked) -> set[Window]:
    return execution_windows(selected_orders(plan, references, eligibility, weeks, ranked))


def exit_evidence_gaps(plan, inputs, actions, references, eligibility, orders) -> list:
    withholding = number(plan.config['execution']['dividend_withholding'])
    gaps = []
    for week, order in orders:
        candidate = order.candidate
        try:
            ordinary_exit(order, week, inputs.common_shares[week.exit], actions, references, withholding,
                          ordinary_us_source=eligibility.ordinary_us_source(week, candidate))
        except (ExitEvidenceRequired, ValueError) as error:
            reason = str(error) if isinstance(error, ExitEvidenceRequired) else 'Market evidence requires exit review.'
            gaps.append({
                'entry_session': str(week.entry), 'exit_session': str(week.exit),
                'ticker': candidate.ticker, 'share_class': candidate.share_class, 'reason': reason,
                'actions': [event for (day, ticker), events in actions.events.items()
                            if ticker == candidate.ticker and week.entry <= day <= week.exit for event in events],
            })
    return gaps


def evaluate(plan, files: dict[str, list[Path]], key: bytes) -> dict:
    inputs, actions, references, eligibility, weeks, ranked = prepare_inputs(plan, files, key)
    executions = load_execution(plan, only_packet(files['execution']), key)
    if set(executions) != order_windows(plan, references, eligibility, weeks, ranked):
        raise ValueError('US execution archive does not match the preselected order windows')
    reviews = load_review(only_packet(files['settlements']), key, plan.digest, 'settlements')
    settlements = SettlementReview.from_rows(reviews)
    withholding = number(plan.config['execution']['dividend_withholding'])
    benchmark = {week.entry: total_return_factor(inputs.benchmark, actions, references, week.entry, week.exit)
                 for week in weeks}
    continuous = total_return_factor(inputs.benchmark, actions, references, plan.start, plan.end)

    def execution(ticker, day, side):
        return executions[Window(day, ticker, side)]

    def covered_exit(order, week):
        candidate = order.candidate
        if (week.entry, candidate.share_class) in settlements.rows:
            return settlements.resolved_exit(week, order)
        return ordinary_exit(order, week, inputs.common_shares[week.exit], actions, references, withholding,
                             ordinary_us_source=eligibility.ordinary_us_source(week, candidate))

    cases = {}
    for scenario in ('base', 'stress'):
        ledger = [
            simulate_week(
                week, ranked[week.entry], lambda candidate: eligibility.can_buy(week, candidate),
                plan.budget_eur, references, plan.costs(week.entry, 'buy', scenario),
                plan.costs(week.exit, 'sell', scenario), plan.participation, execution, covered_exit,
            )
            for week in weeks
        ]
        cases[scenario] = {
            'metrics': summarize_holdout(plan.start, plan.end, ledger, plan.budget_eur, benchmark, continuous),
            'ledger': [asdict(row) for row in ledger],
        }
    return {'version': plan.config['version'], 'plan_sha256': plan.digest, 'scenarios': cases}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=('inventory', 'export-inventory', 'liquidity-inventory', 'liquidity-audit',
                                          'scan-exported-issuers',
                                          'issuer-leads', 'issuer-audit',
                                          'open-issuer-leads', 'review-recipient', 'import-eligibility',
                                          'import-liquidity-coverage',
                                          'import-settlements',
                                          'prepare', 'export-orders', 'exit-audit', 'collect', 'freeze', 'evaluate'))
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--registered-plan', required=True)
    parser.add_argument('--inputs', type=Path, required=True)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--revision')
    parser.add_argument('--input-lock')
    parser.add_argument('--age-recipient')
    parser.add_argument('--age-identity', type=Path)
    parser.add_argument('--check-registrations', action='store_true')
    parser.add_argument('--top-candidate-only', action='store_true')
    parser.add_argument('--prior-issuer-leads', type=Path,
                        help='Reuse filings from an exact matching private inventory scan')
    parser.add_argument('--issuer-checkpoints', type=Path,
                        help='Resume local issuer collection using an owner-only directory')
    parser.add_argument('--check-sec-suspensions', action='store_true',
                        help='Annotate the private issuer review with public SEC orders')
    parser.add_argument('--check-sec-covers', action='store_true',
                        help='Annotate the private issuer review with exact SEC cover matches')
    args = parser.parse_args()
    try:
        plan = load_plan(args.plan)
        if plan.digest != args.registered_plan:
            raise ValueError('US plan has changed since registration')
        files = {role: sorted((args.inputs / role).rglob('*.enc')) for role in INPUT_ROLES}
        if args.stage == 'freeze':
            lock = research_digest(describe_holdout(plan, args.revision, files))
            print(f'US evidence lock SHA-256 {lock}.')
            return 0
        if args.stage == 'scan-exported-issuers':
            if args.age_identity is None or args.output is None:
                raise ValueError('Local issuer collection requires an age identity and an unused private output path')
            source = only_packet(sorted(args.inputs.rglob('*.enc')))
            if source.stat().st_size > MAX_RESULT_BYTES + 100_000:
                raise ValueError('The encrypted US inventory exceeds its size limit')
            decrypted = run(['age', '-d', '-i', str(args.age_identity), str(source)],
                            capture_output=True, timeout=30, check=False)
            if decrypted.returncode or len(decrypted.stdout) > MAX_RESULT_BYTES:
                raise ValueError('Could not open the transferred US candidate inventory')
            inventory = json.loads(decrypted.stdout)
            if inventory['plan_sha256'] != plan.digest or not isinstance(inventory['rows'], list):
                raise ValueError('The transferred US inventory does not match the registered plan')
            candidates = inventory['rows']
            if args.top_candidate_only:
                by_session = {}
                for row in candidates:
                    by_session.setdefault(row['entry_session'], row)
                candidates = list(by_session.values())
            if args.prior_issuer_leads:
                if args.check_registrations:
                    raise ValueError('Choose a fresh registrations scan or reuse previous leads')
                with args.prior_issuer_leads.open('rb') as previous_file:
                    previous_bytes = previous_file.read(MAX_RESULT_BYTES + 1)
                if len(previous_bytes) > MAX_RESULT_BYTES:
                    raise ValueError('Previous issuer leads exceed the size limit')
                leads = reuse_issuer_leads(inventory | {'rows': candidates}, json.loads(previous_bytes))
            elif args.issuer_checkpoints:
                leads = scan_issuer_groups(candidates, args.issuer_checkpoints,
                                           check_registrations=args.check_registrations,
                                           check_covers=args.check_sec_covers)
            else:
                leads = issuer_leads(candidates, check_registrations=args.check_registrations)
            if args.check_sec_covers and (args.prior_issuer_leads or not args.issuer_checkpoints):
                leads = annotate_issuer_covers(leads)
            if args.check_sec_suspensions:
                from .sec_suspensions import review_opening_restrictions

                leads = review_opening_restrictions(leads, plan.start, plan.end)
            write_private(args.output, json.dumps(inventory | {'rows': leads}).encode())
            print(json.dumps(issuer_lead_coverage(leads), sort_keys=True))
            return 0
        key = key_bytes(os.environ['STATE_ENCRYPTION_KEY'])
        if args.stage == 'review-recipient':
            print(f'US review recipient public key {recipient_public(key)}')
            return 0
        if args.stage == 'issuer-audit':
            source = only_packet(sorted((args.inputs / 'issuer-leads').rglob('*.enc')))
            leads = read_private_packet(source, key, LEADS_DOMAIN, plan.digest)
            print(json.dumps(issuer_lead_coverage(leads['rows']), sort_keys=True))
            return 0
        if args.output is None:
            raise ValueError('This US research stage requires a private output path')
        if args.stage in {'import-eligibility', 'import-settlements', 'import-liquidity-coverage'}:
            event = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_bytes())
            review = open_from_dispatch(event['inputs']['sealed_review'], key)
            seal_review(review, plan, args.stage.removeprefix('import-'), key, args.output)
        elif args.stage == 'inventory':
            data, _, references, weeks, ranked = prepare_market(plan, files, key)
            inventory = eligibility_inventory(plan, data, references, weeks, ranked)
            payload = json.dumps(inventory).encode()
            write_private(args.output, encrypt_payload(payload, key, INVENTORY_DOMAIN, MAX_RESULT_BYTES))
        elif args.stage == 'export-inventory':
            source = only_packet(sorted((args.inputs / 'inventory').rglob('*.enc')))
            inventory = read_private_packet(source, key, INVENTORY_DOMAIN, plan.digest)
            export_age_packet(inventory, args.age_recipient, args.output)
        elif args.stage == 'liquidity-inventory':
            data = load_market_inputs(plan, files, key)
            inventory = liquidity_inventory(plan, data, decision_weeks(plan.start, plan.end))
            export_age_packet(inventory, args.age_recipient, args.output)
        elif args.stage == 'liquidity-audit':
            data = load_market_inputs(plan, files, key)
            references = load_fx(plan, key, only_packet(files['fx']))
            coverage_files = sorted((args.inputs / 'liquidity-coverage').rglob('*.enc'))
            reviews = load_review(only_packet(coverage_files), key, plan.digest, 'liquidity-coverage')
            eligibility = EligibilityReview.from_rows(
                reviews, opening_minute=plan.config.get('entry_policy') == 'observed_opening_minute')
            print(json.dumps(affordable_liquidity_coverage(
                plan, data, references, eligibility, decision_weeks(plan.start, plan.end)), sort_keys=True))
            return 0
        elif args.stage == 'issuer-leads':
            source = only_packet(sorted((args.inputs / 'inventory').rglob('*.enc')))
            inventory = read_private_packet(source, key, INVENTORY_DOMAIN, plan.digest)
            payload = json.dumps({'plan_sha256': plan.digest, 'rows': issuer_leads(inventory['rows'])}).encode()
            write_private(args.output, encrypt_payload(payload, key, LEADS_DOMAIN, MAX_RESULT_BYTES))
        elif args.stage == 'open-issuer-leads':
            source = only_packet(sorted((args.inputs / 'issuer-leads').rglob('*.enc')))
            leads = read_private_packet(source, key, LEADS_DOMAIN, plan.digest)
            if args.check_sec_covers:
                leads['rows'] = annotate_issuer_covers(leads['rows'])
            if args.check_sec_suspensions:
                from .sec_suspensions import review_opening_restrictions

                leads['rows'] = review_opening_restrictions(leads['rows'], plan.start, plan.end)
            write_private(args.output, json.dumps(leads, indent=2).encode())
        elif args.stage == 'prepare':
            _, _, references, eligibility, weeks, ranked = prepare_inputs(plan, files, key)
            windows = order_windows(plan, references, eligibility, weeks, ranked)
            seal_order_windows(plan, windows, key, args.output)
            print(f'Prepared {sum(window.side == "buy" for window in windows)} hypothetical entry windows.')
        elif args.stage == 'export-orders':
            source = only_packet(sorted((args.inputs / 'orders').rglob('*.enc')))
            orders = read_private_packet(source, key, REQUESTS, plan.digest)
            export_age_packet(orders, args.age_recipient, args.output)
        elif args.stage == 'exit-audit':
            inputs, actions, references, eligibility, weeks, ranked = prepare_inputs(plan, files, key)
            orders = selected_orders(plan, references, eligibility, weeks, ranked)
            source = only_packet(sorted((args.inputs / 'orders').rglob('*.enc')))
            requested = read_private_packet(source, key, REQUESTS, plan.digest)
            if {window_from(row) for row in requested['rows']} != execution_windows(orders):
                raise ValueError('Exit evidence must match the frozen order windows')
            gaps = exit_evidence_gaps(plan, inputs, actions, references, eligibility, orders)
            export_age_packet({'plan_sha256': plan.digest, 'rows': gaps}, args.age_recipient, args.output)
            print(f'Potential exit evidence gaps in {len(gaps)} of {len(orders)} hypothetical orders.')
        elif args.stage == 'collect':
            request = only_packet(sorted((args.inputs / 'orders').rglob('*.enc')))
            archive_execution(plan, request, key, os.environ['MASSIVE_API_KEY'], args.output)
            load_execution(plan, args.output, key)
        else:
            verify_lock(args.input_lock, plan, args.revision, files)
            results = evaluate(plan, files, key)
            results.update({'input_lock_sha256': args.input_lock, 'revision': args.revision})
            plaintext = json.dumps(results, default=str, allow_nan=False).encode()
            write_private(args.output, encrypt_payload(plaintext, key, RESULT_DOMAIN, MAX_RESULT_BYTES))
    except (MissingEligibilityEvidence, ExitEvidenceRequired) as error:
        print(str(error))
        return 1
    except (ArithmeticError, AttributeError, BadZipFile, KeyError, OSError, TimeoutExpired, TypeError, ValueError):
        print('The private US holdout stage could not verify all required evidence.')
        return 1
    if args.stage == 'open-issuer-leads':
        print('Wrote issuer leads to the private review file.')
    else:
        print('The private US holdout stage wrote an encrypted research packet.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
