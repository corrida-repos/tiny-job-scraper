import sqlite3
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from pm_scraper.linkedin_watch import HIRING_TERMS, Harvest, deliver, discover, match_post, watched_companies

NOW = datetime(2026, 12, 24, 12, tzinfo=timezone.utc)
PROFILE = 'https://www.linkedin.com/in/example-recruiter'
COMPANY = 'https://www.linkedin.com/company/example'
PERSON = dict(name='Example Recruiter', company='Example', url=PROFILE, role_keywords=['Data Engineer'])
POST = {
    'linkedinUrl': 'https://www.linkedin.com/posts/example_activity-123?tracking=example',
    'author': {'linkedinUrl': PROFILE},
    'postedAt': {'date': (NOW - timedelta(hours=2)).isoformat()},
    'content': 'Estamos a contratar! #DataEngineer',
}


class LinkedInWatchTests(unittest.TestCase):
    def test_scopes_role_keywords_using_the_actual_watchlists(self):
        companies = watched_companies(Path(__file__).resolve().parents[1] / 'config')
        self.assertIn('Project Manager', companies['bosch']['roles'])
        self.assertNotIn('Data Engineer', companies['bosch']['roles'])
        self.assertIn('Data Engineer', companies['hostelworld']['roles'])

    def test_discovery_checks_job_title_and_current_company_for_same_position(self):
        provider = Mock()
        provider.request.return_value = {'elements': [{'name': 'Example', 'linkedinUrl': COMPANY}]}
        position = {'title': 'Technical Recruiter', 'companyLinkedinUrl': COMPANY}
        candidate = {'id': '123', 'linkedinUrl': PROFILE, 'firstName': 'Example',
                     'lastName': 'Recruiter', 'currentPositions': [position]}
        mismatch = dict(candidate, linkedinUrl='https://www.linkedin.com/in/somebody-else',
                        currentPositions=[dict(position, title='Designer'),
                                          dict(position, companyLinkedinUrl=COMPANY + '-other')])
        provider.pages.return_value = iter(([candidate, mismatch], [candidate]))
        result = discover(provider, {'example': {'name': 'Example', 'roles': ['Data Engineer']}},
                          {}, ['Technical Recruiter'])
        provider.pages.assert_called_once_with('lead-search', currentCompanies=COMPANY,
                                               currentJobTitles='Technical Recruiter')
        self.assertEqual([person['url'] for person in result['people']], [PROFILE])
        self.assertEqual(result['coverage'][0]['people'], 1)

    def test_discovery_reports_ambiguous_company_without_searching_employees(self):
        provider = Mock()
        provider.request.return_value = {'elements': [{'name': 'Example', 'linkedinUrl': COMPANY},
                                                  {'name': 'Example', 'linkedinUrl': COMPANY + '-other'}]}
        report = discover(provider, {'example': {'name': 'Example', 'roles': []}}, {}, ['Recruiter'])
        self.assertEqual(report['coverage'], [{'company': 'Example', 'status': 'needs_company_url'}])
        provider.pages.assert_not_called()

    def test_profile_feed_uses_pagination_token_and_stops_past_lookback(self):
        api = Harvest('fixture')
        old = dict(POST, id='old', postedAt={'date': (NOW - timedelta(days=3)).isoformat()})
        with patch.object(api, 'request', side_effect=[
            {'elements': [dict(POST, id='new')], 'pagination': {'hasNextPage': True, 'paginationToken': 'next'}},
            {'elements': [old], 'pagination': {'hasNextPage': True}},
        ]) as request:
            self.assertEqual(len(list(api.posts(PERSON, NOW - timedelta(days=2)))), 2)
        request.assert_called_with('profile-posts', page=2, profile=PROFILE, paginationToken='next')

    def test_matching_requires_hiring_role_author_and_date(self):
        start = NOW - timedelta(days=2)
        match = match_post(PERSON, POST, start, NOW, HIRING_TERMS)
        self.assertEqual(match['id'], '123')
        self.assertEqual(match['url'], POST['linkedinUrl'].split('?')[0])
        for overrides in [
            {'content': 'I am a #DataEngineer looking for a new job'},
            {'content': 'We are hiring a software tester'},
            {'author': {'linkedinUrl': 'https://www.linkedin.com/in/other'}},
            {'postedAt': {'date': (start - timedelta(seconds=1)).isoformat()}},
        ]:
            with self.subTest(overrides=overrides):
                self.assertIsNone(match_post(PERSON, dict(POST, **overrides), start, NOW, HIRING_TERMS))

    def test_receipt_prevents_duplicate_email(self):
        match = match_post(PERSON, POST, NOW - timedelta(days=2), NOW, HIRING_TERMS)
        gmail = Mock()
        gmail.find.return_value = []
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('CREATE TABLE linkedin_alerts (post_id TEXT, recipient TEXT, PRIMARY KEY (post_id, recipient))')
        self.assertTrue(deliver(db, gmail, 'example@example.org', match))
        self.assertFalse(deliver(db, gmail, 'example@example.org', match))
        gmail.send.assert_called_once()
