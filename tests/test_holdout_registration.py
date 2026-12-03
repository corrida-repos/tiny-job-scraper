import json
import unittest
from unittest.mock import patch

from pm_scraper.investment.holdout_registration import TITLE, WORKFLOW, plan_digest, verify_registration


class HoldoutRegistrationTests(unittest.TestCase):
    def setUp(self):
        self.plan = {'version': 'momentum-v1', 'horizon_days': 7, 'test_start': '2026-07-01',
                     'test_end': '2027-01-01', 'forecast': {'gross_price_return': '.1'}}
        self.digest = plan_digest(self.plan)
        self.result = {'holdout_plan_sha256': self.digest, 'research_through': '2026-06-25',
                       'test_start': self.plan['test_start']}
        self.run = {'id': 42, 'path': WORKFLOW, 'event': 'workflow_dispatch', 'head_branch': 'main',
                    'conclusion': 'success', 'display_title': TITLE + self.digest,
                    'created_at': '2026-06-30T22:59:59Z'}

    def test_verifies_matching_run_using_github_timestamp(self):
        jobs = {'jobs': [{'name': 'register', 'conclusion': 'success'}]}
        with patch('pm_scraper.investment.holdout_registration.read_url',
                   side_effect=[json.dumps(self.run).encode(), json.dumps(jobs).encode()]):
            approval = verify_registration('example/repo', '42', 'fixture-token', self.result)
        self.assertEqual(approval['source'], 'https://github.com/example/repo/actions/runs/42')
        self.assertNotEqual(self.digest, plan_digest({**self.plan, 'horizon_days': 30}))

    def test_rejects_late_registration_at_lisbon_midnight_and_wrong_run_metadata(self):
        for field, value in (('created_at', '2026-06-30T23:00:00Z'),
                             ('created_at', '2026-06-25T18:00:00Z'),
                             ('display_title', TITLE + 'a' * 64), ('conclusion', 'failure'),
                             ('event', 'push'), ('head_branch', 'alternate'), ('path', 'other.yml')):
            with self.subTest(field=field, value=value):
                payload = json.dumps({**self.run, field: value}).encode()
                with patch('pm_scraper.investment.holdout_registration.read_url', return_value=payload):
                    with self.assertRaisesRegex(ValueError, 'before the test window'):
                        verify_registration('example/repo', '42', 'fixture-token', self.result)

    def test_rejects_workflow_where_registration_job_was_skipped(self):
        jobs = {'jobs': [{'name': 'register', 'conclusion': 'skipped'}]}
        with patch('pm_scraper.investment.holdout_registration.read_url',
                   side_effect=[json.dumps(self.run).encode(), json.dumps(jobs).encode()]):
            with self.assertRaisesRegex(ValueError, 'did not run'):
                verify_registration('example/repo', '42', 'fixture-token', self.result)
