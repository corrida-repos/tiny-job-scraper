"""Append data vacancies to the normal daily draft before it is checkpointed."""
import json
import subprocess
import sys
from pathlib import Path

from .branding import company_heading
from .daily import clean, display_title, link
from .data_boards import employers
from .models import parse_date


def section(results, now, hours, *, expected_count=None):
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
    lines = ['# Jobs for Cucu', '']
    complete = sum(company['complete'] for company in results)
    lines += [f'{len(results)} employers checked · {complete} source scopes complete · {hours}-hour posting window.',
              f'{len(candidates)} matching vacancies. {undated} with unknown posting dates excluded.', '']
    estimated = sum(bool(match.get('date_estimate_from')) for _, _, match in candidates)
    if estimated:
        lines += [f'{estimated} of these use estimated posting dates.', '']
    if expected_count is not None and len(results) < expected_count:
        missing = expected_count - len(results)
        noun = 'employer' if missing == 1 else 'employers'
        lines += [f'{missing} {noun} did not finish this run.', '']
    previous_rank = None
    for _, company, match in sorted(candidates, key=lambda row: (
            row[1]['rank'], bool(row[2]['unknown']), row[0], row[2]['title'])):
        if company['rank'] != previous_rank:
            lines += [company_heading(company['logo_id'], clean(company['name'])),
                      f'[Company careers]({link(company["url"])})', '']
        previous_rank = company['rank']
        tech = ', '.join(match['skills']) or 'Relevant role responsibilities'
        if match.get('salary'):
            low, high = match['salary']
            tech += f'. Portugal annual base €{low:,.0f}–€{high:,.0f}'
        concerns = ', '.join(match['unknown']) or 'No outstanding requirements identified'
        date = f'Employer posting date: {clean(match["date"])}'
        if match.get('date_estimate_from'):
            day = parse_date(match['date']).date().isoformat()
            date = f'Estimated posting date: {day} (employer says “{clean(match["date_estimate_from"])}”)'
        lines += [f'### **{display_title(match["title"])}**', f'[View job]({link(match["url"])})',
                  f'- **Pros:** {clean(tech)}. {date}.',
                  f'- **Cons:** {clean(concerns)}.', '']
    results = sorted(results, key=lambda company: company['rank'])
    gaps = [f'{clean(c["name"])} ({clean(c["status"])})' for c in results if not c['complete']]
    if gaps:
        lines += ['## Data source coverage', '', 'Incomplete or inaccessible boards: '+', '.join(gaps)+'.', '']
    return '\n'.join(lines)


def attach_data_report(draft, source, reports, started, freshness_days):
    if not (Path(source) / 'config/data-employers.json').is_file():
        return
    path = reports / 'data-scan.jsonl'
    try:
        active_ranks = {company['rank'] for company in employers(Path(source) / 'config')}
        try:
            subprocess.run([sys.executable, '-m', 'pm_scraper.data_scan', '--output', str(path.resolve()),
                            '--as-of', started],
                       cwd=source, check=True, timeout=1200)
        except subprocess.TimeoutExpired:
            pass
        results = [json.loads(line) for line in path.read_text().splitlines() if line.endswith('}')]
        results = [company for company in results if company['rank'] in active_ranks]
        if not results:
            raise ValueError('No boards completed')
        content = section(results, parse_date(started), freshness_days * 24,
                          expected_count=len(active_ranks))
    except (OSError, ValueError, subprocess.SubprocessError):
        content = '# Jobs for Cucu\n\nData retrieval was unavailable for this run.\n'
    before, marker, after = draft['body_markdown'].partition('\n# Run notes\n')
    draft['body_markdown'] = before.rstrip() + '\n\n---\n\n' + content + '\n' + marker + after
