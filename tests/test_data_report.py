import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from pm_scraper.data_boards import employers
from pm_scraper.data_report import attach_data_report, section
from pm_scraper.data_roles import DataRoles
from pm_scraper.email_design import render_draft_html
from pm_scraper.models import Job

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)


def company(count):
    matches = [{
        'url': f'https://example.org/jobs/{i}', 'title': 'AWS Data Engineer', 'skills': ['AWS'],
        'date': (NOW - timedelta(hours=i)).isoformat(), 'route': 'standard route', 'unknown': ['insurance'],
    } for i in range(count)]
    return dict(name='Example', rank=1, logo_id='example', url='https://example.org/jobs',
                status='ok', complete=True, listed=count, matches=matches)


class DataReportTests(unittest.TestCase):
    def test_watchlist(self):
        rows = employers(Path(__file__).resolve().parents[1]/'config')
        self.assertEqual(len(rows), 200)
        names = {c['name'] for c in rows}
        self.assertIn('Sportradar', names)
        self.assertFalse(names & {'Blip', 'Betsson Group', 'Feedzai', 'OLX Group', 'Bosch',
                                  'Nokia', 'OutSystems', 'Santander', 'Bending Spoons'})

    def test_freshness_boundary_and_retry(self):
        for count, first, expected in [(20, True, 48), (21, True, 12), (21, False, 48)]:
            c = company(count)
            c['matches'] += [dict(c['matches'][0]), dict(c['matches'][0], url='https://example.org/jobs/u', date=None)]
            report, hours = section([c], NOW, 48, first)
            self.assertEqual(hours, expected)
            self.assertIn('1 with unknown posting dates', report)

    def test_same_email_design_and_persisted_window(self):
        with TemporaryDirectory() as temp:
            path = Path(temp)
            (path/'config').mkdir()
            (path/'config/data-employers.json').write_text('[]')
            (path/'data-scan.jsonl').write_text(json.dumps(company(21))+'\n')
            draft = dict(subject='Daily report', body_markdown='PM roles\n\n# Run notes\n\n- Saving: pending')
            meta = {}
            with patch('pm_scraper.data_report.subprocess.run'):
                attach_data_report(draft, path, path, meta, NOW.isoformat(), 2)
            self.assertEqual(meta['data_freshness_hours'], 12)
            body = render_draft_html(draft, embed=False)[0]
            self.assertLess(body.index('PM roles'), body.index('Data engineering, ETL'))
            self.assertLess(body.index('Data engineering, ETL'), body.index('Run notes'))
            self.assertIn('View job →', body)
            self.assertIn('Careers page ↗', body)
            self.assertIn('Pros:', body)

    def test_routes(self):
        job = Job('x','Example','AWS Data Engineer','https://example.org/jobs/1',
                  location='Portugal', workplace='remote', detail_ok=True,
                  description='Mid-level. Build data pipelines in AWS. Permanent contract. Portugal annual base salary €80,000.')
        roles = DataRoles()
        self.assertEqual(roles.evaluate(job)['unknown'], [])
        job.description = job.description.replace('base salary', 'total compensation')
        self.assertIn('Portugal base salary', roles.evaluate(job)['unknown'])
        job.description = job.description.replace('total compensation', 'base salary').replace('80,000','45,000')
        self.assertIsNone(roles.evaluate(job))
        job.title = 'Business Analyst'
        self.assertIsNone(roles.evaluate(job))

    def test_only_local_structured_annual_base_counts(self):
        from pm_scraper.data_roles import local_salary
        job = Job('x','Example','Data Engineer','https://example.org/job', countries=['PT'],
                  salary={'currency':'EUR','value':{'unitText':'YEAR','minValue':60000,'maxValue':70000}})
        self.assertEqual(local_salary(job), (60000, 70000))
        job.countries.append('DE')
        self.assertIsNone(local_salary(job))
        job.description = 'Remote within Portugal annual base salary €55k–65k.'
        self.assertEqual(local_salary(job), (55000, 65000))

    def test_official_link_discovery(self):
        from pm_scraper.data_boards import DataFetcher
        from pm_scraper.http import FetchError
        from unittest.mock import Mock
        client = Mock()
        url = 'https://example.org/jobs'
        def page(target, **kwargs):
            if target == url:
                return '<a href="/jobs/data-engineer">Data Engineer</a>'
            if target.endswith('/jobs/data-engineer'):
                return '<script type="application/ld+json">'+json.dumps({
                    '@type':'JobPosting','title':'Data Engineer','url':target,'datePosted':'2026-11-30',
                    'description':'Build data pipelines for customers using AWS and Apache Iceberg. Remote from Portugal.'})+'</script>'
            raise FetchError('Fixture URL missing', 'not_found')
        client.text.side_effect = page
        result = DataFetcher(client, DataRoles()).fetch(dict(id='x',name='Example',careers_url=url,source={'adapter':'career_site'}))
        self.assertEqual([j.url for j in result.jobs], [url+'/data-engineer'])
        self.assertFalse(result.complete)
