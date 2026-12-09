import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from pm_scraper.data_boards import DataFetcher
from pm_scraper.data_report import section
from pm_scraper.data_scan import scan
from pm_scraper.http import FetchError
from pm_scraper.models import Job, parse_date
from pm_scraper.posting_dates import add_evidence, enrich_dates, estimate_publication


NOW = datetime(2026, 12, 9, 6, tzinfo=timezone.utc)
URL = 'https://example.org/jobs/123'
TITLE = 'AWS Data Engineer'
EMPLOYER = {'id': 'example', 'name': 'Example', 'rank': 1, 'origin': 'PT',
            'careers_url': 'https://example.org/jobs', 'source': {'adapter': 'fixture'}}


def fixture(fetcher):
    fetcher.r.discovered = 1
    fetcher.r.jobs.append(fetcher.new(
        TITLE, URL, '123', location='Portugal', workplace='remote', detail_ok=True,
        description='Build permanent data engineering pipelines using AWS and Python.'
    ))


class DataPostingEstimates(unittest.TestCase):
    def candidate(self, label, kind='published'):
        job = Job('example', 'Example', TITLE, URL)
        add_evidence(job, label, kind, 'fixture', URL)
        return job

    def test_infers_relative_age_and_previous_year(self):
        for label, expected in [
            ('3 hours ago', NOW - timedelta(hours=3)),
            ('há 2 dias', NOW - timedelta(days=2)),
            ('today', NOW.replace(hour=0)),
            ('yesterday', NOW.replace(hour=0) - timedelta(days=1)),
            ('Dec 8', NOW.replace(day=8, hour=0)),
            ('25 December', NOW.replace(year=2025, day=25, hour=0)),
        ]:
            with self.subTest(label=label):
                self.assertEqual(parse_date(estimate_publication(self.candidate(label), NOW)['value']), expected)

    def test_never_guesses_from_updates_deadlines_or_ambiguous_dates(self):
        for label, kind in [('3 hours ago', 'updated'), ('today', 'valid_through'),
                            ('09/12', 'published'), ('new', 'published')]:
            with self.subTest(label=label):
                self.assertIsNone(estimate_publication(self.candidate(label, kind), NOW))

    def test_unrelated_label_and_identity_mismatch_are_ignored(self):
        job = self.candidate('')
        job.metadata['collect_visible_posting_labels'] = True
        body = f'<h1>{TITLE}</h1><p>Updated today</p><p><a href="/jobs/unrelated">Posted today</a></p>'
        enrich_dates(job, body, URL)
        enrich_dates(job, f'<h1>Project Manager</h1><p>Posted today</p>', URL)
        self.assertIsNone(estimate_publication(job, NOW))

    def test_scan_checks_detail_and_labels_estimate_in_report(self):
        body = f'<h1>{TITLE}</h1><p>Posted: <time>3 hours ago</time></p>'
        with (patch.object(DataFetcher, 'fixture', fixture, create=True),
              patch.object(DataFetcher, 'read', return_value=body) as read):
            company = scan(EMPLOYER, NOW)
        read.assert_called_once_with(URL)
        self.assertTrue(company['complete'])
        row, = company['matches']
        self.assertEqual(row['date'], (NOW - timedelta(hours=3)).isoformat())
        self.assertIn('Estimated posting date: 2026-12-09', section([company], NOW, 24))
        self.assertIn('employer says “3 hours ago”', section([company], NOW, 24))

    def test_known_stale_date_is_not_replaced_and_is_still_excluded(self):
        def dated(fetcher):
            fixture(fetcher)
            job = fetcher.r.jobs[0]
            job.posted_at = '2026-12-05'
            job.date_kind = 'original_posted'
            add_evidence(job, 'today', 'published', 'fixture', URL)

        with (patch.object(DataFetcher, 'fixture', dated, create=True),
              patch.object(DataFetcher, 'read') as read):
            company = scan(EMPLOYER, NOW)
        read.assert_not_called()
        self.assertEqual(company['matches'][0]['date'], '2026-12-05')
        self.assertIn('0 matching vacancies. 0 with unknown posting dates', section([company], NOW, 24))

    def test_no_hint_or_blocked_lookup_does_not_invent_date_or_change_coverage(self):
        for body in (f'<h1>{TITLE}</h1><p>Apply by 31 December 2026</p>',
                     FetchError('Blocked', 'blocked')):
            with (patch.object(DataFetcher, 'fixture', fixture, create=True),
                  patch.object(DataFetcher, 'read') as read):
                if isinstance(body, Exception):
                    read.side_effect = body
                else:
                    read.return_value = body
                company = scan(EMPLOYER, NOW)
            self.assertTrue(company['complete'])
            self.assertIsNone(company['matches'][0]['date'])
            self.assertIn('0 matching vacancies. 1 with unknown posting dates', section([company], NOW, 24))
