import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from pm_scraper.criteria import freshness_days
from pm_scraper.data_boards import DataFetcher, employers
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
        self.assertEqual(len(rows), 176)
        names = {c['name'] for c in rows}
        self.assertIn('Sportradar', names)
        self.assertFalse(names & {'Blip', 'Betsson Group', 'Feedzai', 'OLX Group', 'Bosch',
                                  'Nokia', 'OutSystems', 'Santander', 'Bending Spoons', 'Vestas',
                                  'Accenture', 'Vodafone', 'Ericsson', 'Personio', 'FinTrU'})
        infineon = next(c['source'] for c in rows if c['name'] == 'Infineon Technologies')
        self.assertEqual(infineon['max_pages'], 200)
        self.assertEqual(infineon['budget_seconds'], 600)

    def test_user_exclusions_apply_independently_of_layoff_evidence(self):
        config = Path(__file__).resolve().parents[1] / 'config'
        rows = json.loads((config / 'data-employers.json').read_text())
        excluded = {'Accenture', 'Vodafone', 'sennder', 'F-Secure', 'Bird', 'Tradeshift',
                    'Siteimprove', 'Klarna', 'Forto', 'Software AG', 'Dassault Systèmes',
                    'Hexagon', 'Basware'}
        for row in rows:
            if row['name'] in excluded:
                row.pop('exclude_for_layoffs', None)
        with TemporaryDirectory() as temp:
            isolated = Path(temp)
            (isolated / 'data-employers.json').write_text(json.dumps(rows))
            (isolated / 'companies.json').write_text((config / 'companies.json').read_text())
            self.assertFalse(excluded & {company['name'] for company in employers(isolated)})

    def test_teamtailor_reads_turbo_pages_and_requires_end_marker(self):
        url = 'https://example.org/jobs'
        first = '''
            <turbo-frame id="jobs_list">
              <ul id="jobs_list_container"><li><a href="/jobs/1-accountant">Accountant</a></li></ul>
              <div id="show_more_button"><a href="/jobs/show_more?page=2">Show more</a></div>
            </turbo-frame>
        '''
        second = '''
            <turbo-stream action="append" target="jobs_list_container"><template>
              <li><a href="/jobs/2-manager">Manager</a></li>
            </template></turbo-stream>
        '''
        end = '<turbo-stream action="update" target="show_more_button"><template></template></turbo-stream>'
        source = dict(id='x', name='Example', careers_url=url, source={'adapter': 'teamtailor'})
        for marker in (end, ''):
            with self.subTest(end_marker=bool(marker)):
                client = Mock()
                client.text.side_effect = [first, second + marker]
                result = DataFetcher(client, DataRoles()).fetch(source)
                self.assertEqual(result.complete, bool(marker))
                self.assertEqual(result.discovered, 2)
                client.text.assert_called_with(url + '/show_more?page=2', payload=None, form=None,
                                               headers={'Accept': 'text/vnd.turbo-stream.html'})

    def test_capgemini_reconciles_scoped_inventory(self):
        url = 'https://example.org/wp-json/llm/v1/jobs'
        source = dict(id='x', name='Example', careers_url='https://example.org',
                      source={'adapter': 'capgemini_jobs', 'jobs_url': url})
        first = {'type': 'job_index', 'page': 1, 'count': 2, 'applied_filters': {'country_code': 'en-pt'},
                 'links': {'next': url + '?page=2'},
                 'items': [{'id': '1', 'title': 'Accountant', 'country_code': 'en-pt',
                            'html_url': 'https://example.org/jobs/1/'}]}
        second = dict(first, page=2, links={'next': None})
        for identity in ('2', '1'):
            with self.subTest(second_id=identity):
                second['items'] = [dict(first['items'][0], id=identity,
                                        html_url=f'https://example.org/jobs/{identity}/')]
                client = Mock()
                client.json.side_effect = [first, second]
                result = DataFetcher(client, DataRoles()).fetch(source)
                self.assertEqual(result.complete, identity == '2')
                self.assertEqual(result.discovered, 2 if identity == '2' else 1)

    def test_oracle_details_require_the_listed_requisition_id(self):
        company = {
            'id': 'example', 'name': 'Example', 'source': {
                'adapter': 'oracle_careers', 'base': 'https://example.org', 'site': 'CX_1',
            },
        }
        listing = {'items': [{'TotalJobsCount': 1, 'requisitionList': [
            {'Id': '12', 'Title': 'Data Engineer', 'PostedDate': '2026-11-30'},
        ]}]}
        detail = {
            'ExternalDescriptionStr': '<p>Build and maintain data pipelines across several business units.</p>',
            'ExternalQualificationsStr': '<p>Experience with SQL and Python.</p>',
            'PrimaryLocation': 'Portugal',
            'WorkplaceType': 'Hybrid',
        }
        for detail_id in ('12', '13'):
            with self.subTest(detail_id=detail_id):
                client = Mock()
                client.json.side_effect = [listing, {'items': [dict(detail, Id=detail_id)]}]
                result = DataFetcher(client, DataRoles()).fetch(company)
                job, = result.jobs
                self.assertEqual(result.complete, detail_id == '12')
                self.assertEqual(job.detail_ok, detail_id == '12')
                self.assertEqual(job.date_kind, 'published')
                if job.detail_ok:
                    self.assertIn('Experience with SQL and Python', job.description)
                    self.assertEqual(job.workplace, 'hybrid')
                    self.assertEqual(job.location, 'Portugal')
                else:
                    self.assertIn('identity mismatch', job.metadata['detail_error'])

    def test_counted_html_requires_inventory_to_match_the_published_total(self):
        company = {
            'id': 'example', 'name': 'Example', 'source': {
                'adapter': 'counted_html', 'listing_url': 'https://example.org/careers',
                'total_xpath': '//h3', 'total_pattern': r'(\d+) Job offers?',
                'job_pattern': '/vacancy/',
            },
        }
        for total in (1, 2):
            with self.subTest(total=total):
                client = Mock()
                client.text.return_value = f'<h3>{total} Job offers</h3><a href="/vacancy/1">Accountant</a>'
                result = DataFetcher(client, DataRoles()).fetch(company)
                self.assertEqual(result.complete, total == 1)
                self.assertEqual(result.discovered, 1)

    def test_kingfisher_checks_pagination_and_duplicate_ids(self):
        company = {'id': 'example', 'name': 'Example', 'source': {
            'adapter': 'kingfisher_jobs', 'jobs_url': 'https://example.org/jobs',
        }}
        for second_id in ('2026-2', '2026-1'):
            with self.subTest(second_id=second_id):
                client = Mock()
                client.json.side_effect = [
                    {'jobDetails': [{'jobId': identity, 'jobTitle': 'Accountant'}],
                     'totalJobs': 2, 'totalPages': 2, 'pageSize': 1, 'currentPage': page}
                    for page, identity in enumerate(('2026-1', second_id), 1)
                ]
                result = DataFetcher(client, DataRoles()).fetch(company)
                self.assertEqual(result.complete, second_id == '2026-2')
                self.assertEqual(result.discovered, 2 if result.complete else 1)

    def test_zalando_checks_that_each_response_is_the_requested_page(self):
        company = {'id': 'example', 'name': 'Example', 'careers_url': 'https://example.org/en/jobs',
                   'source': {'adapter': 'zalando_jobs'}}

        def listing(page):
            first = 'disabled' if page == 1 else ''
            last = 'disabled' if page == 2 else ''
            return f"""
                <section>
                  <button {first} aria-label="Page 1 button">1</button>
                  <button {last} aria-label="Page 2 button">2</button>
                  <button {last} aria-label="Next page button">Next</button>
                </section>
                <a href="/en/jobs/{page}-accountant"><article><h2>Accountant</h2></article></a>
            """

        for second_page in (1, 2):
            with self.subTest(second_page=second_page):
                client = Mock()
                client.text.side_effect = [listing(1), listing(second_page)]
                result = DataFetcher(client, DataRoles()).fetch(company)
                self.assertEqual(result.complete, second_page == 2)
                self.assertEqual(result.discovered, second_page)

    def test_sanofi_show_all_requires_the_published_inventory_count(self):
        company = {'id': 'example', 'name': 'Example', 'careers_url': 'https://example.org/en/search-jobs',
                   'source': {'adapter': 'sanofi_jobs'}}
        for returned in (1, 2):
            with self.subTest(returned=returned):
                client = Mock()
                client.text.return_value = """
                    <section id="search-results" data-total-job-results="2" data-ajax-url="/en/search-jobs/results"
                        data-search-results-module-name="Search Results" data-search-type="5"></section>
                """
                rows = ''.join(
                    f'<a data-job-id="{job_id}" href="/en/job/paris/accountant/2649/{job_id}"><h2>Accountant</h2></a>'
                    for job_id in range(1, returned + 1)
                )
                client.json.return_value = {'results': f"""
                    <section id="search-results" data-current-page="1" data-total-pages="1" data-total-job-results="2">
                        <div id="search-results-list">{rows}</div>
                    </section>
                """}
                result = DataFetcher(client, DataRoles()).fetch(company)
                self.assertEqual(result.complete, returned == 2)
                self.assertEqual(result.discovered, returned)

    def test_bmw_counts_untitled_vacancies_and_marks_the_scope_partial(self):
        company = {'id': 'example', 'name': 'Example', 'source': {
            'adapter': 'bmw_jobs', 'listing_url': 'https://example.org/de/en/jobs.html',
        }}
        for title in ('Accountant', ''):
            with self.subTest(title=title):
                client = Mock()
                client.text.side_effect = [
                    '<div data-jobfinder-path="/_jcr_content/component.jobfinder_table.content.html"></div>',
                    f"""<div data-counter="1">
                      <div class="grp-jobfinder__wrapper" data-job-id="123">
                        <a href="/de/en/jobfinder/job-description-copy.123.html">
                          <div class="grp-jobfinder-cell-refno" data-job-title="{title}">123</div>
                        </a>
                      </div>
                    </div>""",
                ]
                result = DataFetcher(client, DataRoles()).fetch(company)
                self.assertEqual(result.discovered, 1)
                self.assertEqual(result.complete, bool(title))

    def test_msg_checks_the_unique_inventory_against_the_feed_count(self):
        company = {'id': 'example', 'name': 'Example', 'source': {
            'adapter': 'msg_jobs', 'jobs_url': 'https://example.org/jobs',
        }}
        for identities in ((1, 2), (1, 1)):
            with self.subTest(identities=identities):
                client = Mock()
                rows = [{'position': 'Accountant', 'jobPublicationUrl': f'https://jobs.msg.group/de/jobs/{job_id}/accountant'}
                        for job_id in identities]
                client.json.side_effect = [{'count': 2, 'results': rows[:1]}, {'count': 2, 'results': rows}]
                result = DataFetcher(client, DataRoles()).fetch(company)
                self.assertEqual(result.complete, identities == (1, 2))
                self.assertEqual(result.discovered, len(set(identities)))

    def test_scoped_empty_search_requires_the_requested_location(self):
        url = 'https://example.org/search/?locationsearch=Portugal'
        source = dict(id='x', name='Example', careers_url=url, source={
            'adapter': 'successfactors_listing', 'listing_url': url, 'job_pattern': '/vacancy/',
            'empty_pattern': 'no hay ninguna vacante acorde a sus preferencias',
        })
        for location in ('Portugal', 'Spain'):
            with self.subTest(location=location):
                client = Mock()
                client.text.return_value = f'''
                    <div id="noresults">No hay ninguna vacante acorde a sus preferencias
                      <span class="securitySearchString">{location}</span>
                    </div>
                '''
                result = DataFetcher(client, DataRoles()).fetch(source)
                self.assertEqual(result.complete, location == 'Portugal')

    def test_revolut_does_not_infer_portugal_remote_from_foreign_location(self):
        url = 'https://example.org/careers/'
        identity = '7fdeec15-cd49-4ca9-b509-ae6ca2613cd5'
        listing = {'id': identity, 'text': 'Data Engineer', 'locations': [
            {'name': 'Lisbon', 'type': 'office', 'country': 'Portugal'},
            {'name': 'Spain - Remote', 'type': 'remote', 'country': 'Spain'},
        ]}
        detail = dict(listing, description='Build and maintain data pipelines across several business units using Python.')

        def page(props):
            payload = json.dumps({'props': {'pageProps': props}})
            return f'<script id="__NEXT_DATA__" type="application/json">{payload}</script>'

        client = Mock()
        client.text.side_effect = [page({'positions': [listing], 'isLanding': True}), page({'position': detail})]
        result = DataFetcher(client, DataRoles()).fetch(dict(
            id='x', name='Example', careers_url=url, source={'adapter': 'revolut_jobs'},
        ))
        self.assertTrue(result.complete)
        job, = result.jobs
        self.assertEqual(job.location, 'Lisbon')
        self.assertEqual(job.workplace, 'unknown')
        self.assertIn('remote arrangement', DataRoles().evaluate(job)['unknown'])

    def test_rolling_window_includes_all_matches_and_excludes_unverified_dates(self):
        c = company(26)
        c['matches'] += [
            dict(c['matches'][0]),
            dict(c['matches'][0], url='https://example.org/jobs/u', date=None),
            dict(c['matches'][0], url='https://example.org/jobs/f', date=(NOW + timedelta(seconds=1)).isoformat()),
        ]
        c['matches'][1]['unknown'] = []
        report = section([c], NOW, 24)
        self.assertEqual(report.count('## Example'), 1)
        self.assertNotIn('Confirmed data matches', report)
        self.assertNotIn('Potential data matches', report)
        self.assertIn('25 matching vacancies. 1 with unknown posting dates', report)
        self.assertIn('[View job](https://example.org/jobs/24)', report)
        self.assertNotIn('[View job](https://example.org/jobs/25)', report)
        self.assertNotIn('[View job](https://example.org/jobs/f)', report)

    def test_same_email_design_uses_daily_window(self):
        with TemporaryDirectory() as temp:
            path = Path(temp)
            (path/'config').mkdir()
            (path/'config/data-employers.json').write_text('[]')
            excluded = dict(company(1), rank=134, name='Vestas')
            (path/'data-scan.jsonl').write_text('\n'.join(map(json.dumps, [company(50), excluded])) + '\n')
            draft = dict(subject='Daily report', body_markdown='PM roles\n\n# Run notes\n\n- Saving: pending')
            with (patch('pm_scraper.data_report.subprocess.run'),
                  patch('pm_scraper.data_report.employers', return_value=[{'rank': 1}, {'rank': 2}])):
                days = freshness_days(Path(__file__).resolve().parents[1])
                attach_data_report(draft, path, path, NOW.isoformat(), days)
            self.assertIn('48-hour posting window', draft['body_markdown'])
            self.assertIn('49 matching vacancies', draft['body_markdown'])
            body = render_draft_html(draft, embed=False)[0]
            self.assertLess(body.index('PM roles'), body.index('id="jobs-cucu"'))
            self.assertLess(body.index('id="jobs-cucu"'), body.index('id="run-notes"'))
            self.assertIn('View job →', body)
            self.assertIn('Careers page ↗', body)
            self.assertIn('Pros:', body)
            self.assertNotIn('Vestas', body)
            self.assertIn('1 employer did not finish this run.', body)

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
        from pm_scraper.http import FetchError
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
