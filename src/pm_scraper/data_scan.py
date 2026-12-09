"""Run an isolated, read-only scan of all ranked employer careers sources."""
import argparse
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from .data_boards import DataFetcher, employers
from .data_roles import DataRoles
from .http import HttpClient
from .models import canonical_url, parse_date, utcnow
from .posting_dates import estimate_publication, publication_candidate


def scan(company, as_of=None):
    as_of = as_of or utcnow()
    client = HttpClient(timeout=8, retries=1, max_bytes=12_000_000)
    roles = DataRoles()
    fetcher = DataFetcher(client, roles, max_details=company['source'].get('max_details', 80))
    result = fetcher.fetch(company)
    jobs = list(result.jobs)
    denied = {'robots_denied', 'robots_unavailable', 'blocked', 'rate_limited'}
    if not result.complete and not jobs and result.adapter not in {'career_site', 'rendered_site'} and result.status not in denied:
        fallback = fetcher.fetch({**company, 'source': {'adapter': 'career_site', 'budget_seconds': 35, 'max_pages': 10}})
        jobs.extend(fallback.jobs)
        result.messages.extend(fallback.messages)
        result.discovered = max(result.discovered, fallback.discovered)
    if not result.complete and not jobs and not result.discovered and result.status not in denied and result.adapter != 'rendered_site':
        rendered = fetcher.fetch({**company, 'source': {**company['source'], 'adapter': 'rendered_site',
                                                        'budget_seconds': 40, 'max_pages': 10}})
        jobs.extend(rendered.jobs)
        result.messages.extend(rendered.messages)
        result.discovered = max(result.discovered, rendered.discovered)
    matches = {}
    fetcher.date_lookups = 0
    for job in jobs:
        job.metadata['standard_origin_verified'] = company.get('origin') in {
            'LU','IS','CH','DK','NO','IE','BE','AT','NL','DE','GB','FI','SE','FR','ES','IT','PT'}
        if company.get('recommend_to_friend_pct') is not None:
            job.metadata['known_recommendation'] = company['recommend_to_friend_pct']
        match = roles.evaluate(job)
        if match and company.get('origin') and not job.metadata['standard_origin_verified'] and match['route'] != '€80k route':
            match = None
        if match and job.url.startswith('https://'):
            date = publication_candidate(job, accept_employer_dates=True)
            if not date:
                fetcher.lookup_date(job)
                date = publication_candidate(job, accept_employer_dates=True) or estimate_publication(job, as_of)
            row = dict(match, title=job.title, url=job.url, date=date['value'] if date else None)
            if date and date['kind'] == 'estimated':
                row['date_estimate_from'] = date['source']
            matches[canonical_url(job.url)] = row
    return dict(rank=company['rank'], name=company['name'], status=result.status,
                url=company['careers_url'], logo_id=company.get('source_ref', company['id']),
                complete=result.complete, listed=result.discovered, notes=result.messages, matches=list(matches.values()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=Path('config'))
    parser.add_argument('--as-of', type=parse_date, help='UTC reference time for relative posting dates')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--rank', type=int, action='append', choices=range(1, 201), metavar='1–200',
                        help='check only this employer rank (repeatable)')
    args = parser.parse_args()
    as_of = args.as_of or utcnow()
    watchlist = employers(args.config)
    active_ranks = {company['rank'] for company in watchlist}
    excluded_ranks = set(args.rank or ()) - active_ranks
    if excluded_ranks:
        parser.error('Inactive employer ranks: ' + ', '.join(map(str, sorted(excluded_ranks))))
    companies = [company for company in watchlist if not args.rank or company['rank'] in args.rank]
    with args.output.open('w') as stream, ThreadPoolExecutor(max_workers=16) as pool:
        futures = {pool.submit(scan, company, as_of): company for company in companies}
        for future in as_completed(futures):
            company = futures[future]
            try:
                result = future.result()
            except Exception as error:
                result = dict(rank=company['rank'], name=company['name'], url=company['careers_url'],
                              logo_id=company['id'], status='error', complete=False, listed=0,
                              notes=[type(error).__name__], matches=[])
            stream.write(json.dumps(result, ensure_ascii=False)+'\n')
            stream.flush()


if __name__ == '__main__':
    main()
