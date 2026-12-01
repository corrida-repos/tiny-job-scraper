"""Append data vacancies to the normal daily draft before it is checkpointed."""
import json
import subprocess
import sys
from pathlib import Path

from .branding import company_heading
from .daily import clean, display_title, link
from .data_boards import employers
from .models import parse_date


def section(results, now, hours, first, *, expected_count=None):
    candidates = []
    undated = 0
    seen = set()
    for company in results:
        for match in company['matches']:
            identity = (company['rank'], match['url'])
            if identity in seen:
                continue
            seen.add(identity)
            date = parse_date(match['date'])
            if not date:
                undated += 1
                continue
            age = (now - date).total_seconds() / 3600
            if 0 <= age <= hours:
                candidates.append((age, company, match))
    before = len(candidates)
    if first and before > 20:
        while hours > 1 and len(candidates) > 20:
            hours = max(1, hours // 2)
            candidates = [row for row in candidates if row[0] <= hours]
    lines = ['# Jobs for Cucu', '']
    complete = sum(company['complete'] for company in results)
    lines += [f'{len(results)} employers checked · {complete} source scopes complete · {hours}-hour posting window.',
              f'{len(candidates)} matching vacancies. {undated} with unknown posting dates excluded.', '']
    if expected_count is not None and len(results) < expected_count:
        missing = expected_count - len(results)
        noun = 'employer' if missing == 1 else 'employers'
        lines += [f'{missing} {noun} did not finish this run.', '']
    if first and before > 20:
        lines += [f'The first scan found {before} fresh matches. The data section now uses a {hours}-hour window.', '']
    previous = None
    for _, company, match in sorted(candidates, key=lambda row: (
            bool(row[2]['unknown']), row[1]['rank'], row[0], row[2]['title'])):
        group = (bool(match['unknown']), company['rank'])
        if previous is None or group[0] != previous[0]:
            lines += ['# Potential data matches' if group[0] else '# Confirmed data matches', '']
        if group != previous:
            lines += [company_heading(company['logo_id'], clean(company['name'])),
                      f'[Company careers]({link(company["url"])})', '']
        previous = group
        tech = ', '.join(match['skills']) or 'Relevant role responsibilities'
        if match.get('salary'):
            low, high = match['salary']
            tech += f'. Portugal annual base €{low:,.0f}–€{high:,.0f}'
        concerns = ', '.join(match['unknown']) or 'No outstanding requirements identified'
        lines += [f'### **{display_title(match["title"])}**', f'[View job]({link(match["url"])})',
                  f'- **Pros:** {clean(tech)}. Employer posting date: {clean(match["date"])}.',
                  f'- **Cons:** {clean(concerns)}.', '']
    results = sorted(results, key=lambda company: company['rank'])
    gaps = [f'{clean(c["name"])} ({clean(c["status"])})' for c in results if not c['complete']]
    if gaps:
        lines += ['## Data source coverage', '', 'Incomplete or inaccessible boards: '+', '.join(gaps)+'.', '']
    return '\n'.join(lines), hours


def attach_data_report(draft, source, reports, meta, started, freshness_days):
    if not (Path(source) / 'config/data-employers.json').is_file():
        return
    path = reports / 'data-scan.jsonl'
    try:
        active_ranks = {company['rank'] for company in employers(Path(source) / 'config')}
        try:
            subprocess.run([sys.executable, '-m', 'pm_scraper.data_scan', '--output', str(path.resolve())],
                       cwd=source, check=True, timeout=1200)
        except subprocess.TimeoutExpired:
            pass
        results = [json.loads(line) for line in path.read_text().splitlines() if line.endswith('}')]
        results = [company for company in results if company['rank'] in active_ranks]
        if not results:
            raise ValueError('No boards completed')
        previous = meta.get('data_freshness_hours')
        content, hours = section(results, parse_date(started), previous or freshness_days * 24, previous is None,
                                 expected_count=len(active_ranks))
        if any(c['complete'] or c['listed'] for c in results):
            meta['data_freshness_hours'] = hours
    except (OSError, ValueError, subprocess.SubprocessError):
        content = '# Jobs for Cucu\n\nData retrieval was unavailable for this run.\n'
    before, marker, after = draft['body_markdown'].partition('\n# Run notes\n')
    draft['body_markdown'] = before.rstrip() + '\n\n---\n\n' + content + '\n' + marker + after
