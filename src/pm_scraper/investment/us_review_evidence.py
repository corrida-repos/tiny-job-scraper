"""Use dated private evidence for cash-share eligibility and historical exits."""

import argparse
from dataclasses import dataclass
from datetime import date
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit

from .calendar import session_bounds
from pm_scraper.actions_runner import key_bytes
from .envelope import decrypt_payload, encrypt_payload, envelope_limit, write_private
from .portfolio import number
from .research import cash_equity, timestamp
from .transport import cited_source
from .us_weekly_evaluation import ExitTerms
from .us_weekly_execution import BuyOrder
from .us_weekly_reversal import Candidate, DecisionWeek
from .us_weekly_plan import load_plan
from .us_review_handoff import MAX_REVIEW_BYTES


DOMAINS = {
    'eligibility': b'corrida-us-reviewed-eligibility-v1',
    'settlements': b'corrida-us-reviewed-settlements-v1',
    'liquidity-coverage': b'corrida-us-provisional-liquidity-coverage-v1',
}
LISTING_STATES = {'active', 'close_only', 'suspended', 'delisted'}


class MissingEligibilityEvidence(ValueError):
    """A candidate cannot be classified at the decision cutoff."""


def provisional_liquidity_review(packet: dict, plan_digest: str) -> dict:
    if packet['plan_sha256'] != plan_digest or packet.get('scope') != 'liquidity-only-coverage':
        raise ValueError('Coverage evidence must come from the matching liquidity-only inventory')
    records = []
    for row in packet['rows']:
        if (row.get('cover_status') != 'matched' or not row.get('cover_exchange')
                or row['cover_exchange'] != row.get('primary_exchange')):
            continue
        if timestamp(row['available_at']) > timestamp(row['cutoff']):
            raise ValueError('A matched filing was published after its decision cutoff')
        restrictions = row['sec_opening_restrictions']
        if any(item['known_at_cutoff'] for item in restrictions):
            continue
        records.append({
            'entry_session': row['entry_session'], 'ticker': row['ticker'], 'share_class': row['share_class'],
            'available_at': row['available_at'], 'source': cited_source(row['source']),
            'cover_source': cited_source(row['cover_source']), 'listing_status': 'unknown',
            'execution_type': 'fully_paid_cash_equity', 'security_type': 'common_stock',
            'currency': 'USD', 'additional_liability': False,
        })
    return {'plan_sha256': plan_digest, 'purpose': 'liquidity-coverage', 'rows': records}


def load_review_packet(path: Path, key: bytes, plan_digest: str, role: str) -> dict:
    domain = DOMAINS[role]
    with path.open('rb') as stream:
        body = stream.read(envelope_limit(domain, MAX_REVIEW_BYTES) + 1)
    review = json.loads(decrypt_payload(body, key, domain, MAX_REVIEW_BYTES))
    if review.get('plan_sha256') != plan_digest or not isinstance(review.get('rows'), list):
        raise ValueError('US review packet does not match the declared plan')
    return review


def load_review(path: Path, key: bytes, plan_digest: str, role: str) -> list:
    return load_review_packet(path, key, plan_digest, role)['rows']


@dataclass(frozen=True)
class EligibilityReview:
    rows: dict[tuple[date, str], dict]
    opening_minute: bool = False

    @classmethod
    def from_rows(cls, rows: list, *, opening_minute: bool = False):
        reviews = {}
        states = LISTING_STATES | {'unknown'} if opening_minute else LISTING_STATES
        for row in rows:
            day = date.fromisoformat(row['entry_session'])
            identity = (day, row['share_class'])
            if (identity in reviews or not row.get('ticker') or not row['share_class']
                    or not row.get('execution_type') or not row.get('security_type') or not row.get('currency')
                    or type(row.get('additional_liability')) is not bool
                    or row.get('listing_status') not in states):
                raise ValueError('Conflicting or incomplete US share eligibility review')
            cited_source(row['source'])
            timestamp(row['available_at'])
            reviews[identity] = row
        return cls(reviews, opening_minute)

    def can_buy(self, week: DecisionWeek, candidate: Candidate) -> bool:
        row = self.rows.get((week.entry, candidate.share_class))
        if not self._matches(week, candidate.ticker, row):
            raise MissingEligibilityEvidence('No matching US cash-share evidence available at the decision cutoff')
        return self._eligible(row)

    def verified_ticker(self, week: DecisionWeek, ticker: str, share_class: str) -> bool:
        row = self.rows.get((week.entry, share_class))
        return self._matches(week, ticker, row) and self._eligible(row)

    @staticmethod
    def _matches(week: DecisionWeek, ticker: str, row: dict | None) -> bool:
        return row is not None and row['ticker'] == ticker and timestamp(row['available_at']) <= week.cutoff

    def _eligible(self, row: dict) -> bool:
        modeled_status = row['listing_status'] == 'active' or (
            self.opening_minute and row['listing_status'] == 'unknown')
        return (cash_equity(row) and modeled_status
                and row.get('security_type') == 'common_stock' and row.get('currency') == 'USD')

    def ordinary_us_source(self, week: DecisionWeek, candidate: Candidate) -> bool:
        row = self.rows[(week.entry, candidate.share_class)]
        if row.get('ordinary_us_source_dividends') is not True:
            return False
        if row.get('dividend_source'):
            cited_source(row['dividend_source'])
            if timestamp(row['dividend_source_available_at']) > week.cutoff:
                raise ValueError('Dividend source was unavailable at the decision cutoff')
        return True


@dataclass(frozen=True)
class SettlementReview:
    rows: dict[tuple[date, str], dict]

    @classmethod
    def from_rows(cls, rows: list):
        reviews = {}
        for row in rows:
            day = date.fromisoformat(row['entry_session'])
            identity = (day, row['share_class'])
            if identity in reviews or not row.get('ticker') or not row['share_class']:
                raise ValueError('Conflicting or incomplete US settlement review')
            cited_source(row['source'])
            timestamp(row['settled_at'])
            timestamp(row['evidence_published_at'])
            reviews[identity] = row
        return cls(reviews)

    def resolved_exit(self, week: DecisionWeek, order: BuyOrder) -> ExitTerms:
        candidate = order.candidate
        row = self.rows.get((week.entry, candidate.share_class))
        opening = session_bounds('XNYS', week.entry)[0]
        closing = session_bounds('XNYS', week.exit)[1]
        if (row is None or row['ticker'] != candidate.ticker or row['through_session'] != str(week.exit)
                or not opening <= timestamp(row['settled_at']) <= closing):
            raise ValueError('US exit or delisting terms are not verified for the scheduled holding window')
        shares_per_original = number(row['shares_remaining_per_original'])
        cash_value = number(row['cash_value_eur_per_original'])
        terminal = row['terminal']
        if (type(terminal) is not bool or terminal != (shares_per_original == 0)
                or (not terminal and row.get('remaining_ticker') != candidate.ticker)):
            raise ValueError('US successor or terminal settlement needs separate review')
        return ExitTerms(shares_per_original * order.quantity, cash_value * order.quantity,
                         row['source'], terminal)


def seal_review(body: bytes, plan, role: str, key: bytes, output: Path) -> None:
    if len(body) > MAX_REVIEW_BYTES:
        raise ValueError('US review packet is too large')
    review = json.loads(body)
    if review['plan_sha256'] != plan.digest or not isinstance(review['rows'], list):
        raise ValueError('US review packet does not match the plan')
    expected_purpose = 'liquidity-coverage' if role == 'liquidity-coverage' else None
    if review.get('purpose') != expected_purpose:
        raise ValueError('US review packet cannot be used for this purpose')
    if role in {'eligibility', 'liquidity-coverage'}:
        records = EligibilityReview.from_rows(
            review['rows'], opening_minute=plan.config.get('entry_policy') == 'observed_opening_minute').rows
        if role == 'eligibility' and plan.config.get('universe_policy') == 'verified_before_ranking':
            for row in records.values():
                if (not re.fullmatch(r'[0-9]{10}', row['cik'])
                        or not re.fullmatch(r'[A-Z0-9]{4}', row['primary_exchange'])
                        or date.fromisoformat(row['listing_session']) >= date.fromisoformat(row['entry_session'])):
                    raise ValueError('Verified-universe evidence requires an issuer, exchange, and dated SEC cover')
                issuer_path = f'/Archives/edgar/data/{int(row["cik"])}/'
                evidence_fields = ['source', 'cover_source']
                if row.get('ordinary_us_source_dividends') is True:
                    timestamp(row['dividend_source_available_at'])
                    evidence_fields.append('dividend_source')
                for field in evidence_fields:
                    source = urlsplit(cited_source(row[field]))
                    if source.netloc != 'www.sec.gov' or not source.path.startswith(issuer_path):
                        raise ValueError('Verified-universe sources must belong to the same SEC issuer')
    else:
        records = SettlementReview.from_rows(review['rows']).rows
    if any(not plan.start <= day <= plan.end for day, _ in records):
        raise ValueError('US review record falls outside the holdout')
    write_private(output, encrypt_payload(body, key, DOMAINS[role], MAX_REVIEW_BYTES))


def main() -> int:
    parser = argparse.ArgumentParser(description='Seal a reviewed US research packet')
    parser.add_argument('role', choices=DOMAINS)
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--review', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try:
        key = key_bytes(os.environ['STATE_ENCRYPTION_KEY'])
        plan = load_plan(args.plan)
        with args.review.open('rb') as stream:
            body = stream.read(MAX_REVIEW_BYTES + 1)
        seal_review(body, plan, args.role, key, args.output)
    except (ArithmeticError, KeyError, OSError, TypeError, ValueError):
        print('Could not validate or seal the US review packet.')
        return 1
    print('Sealed the US review packet.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
