from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from pm_scraper.investment.us_fx_archive import collect_fx, load_fx


class UsFxArchiveTests(unittest.TestCase):
    @patch('pm_scraper.investment.us_fx_archive.fetch_reference_csv')
    def test_round_trip_checks_session_coverage_and_plan_fingerprint(self, fetch):
        plan = SimpleNamespace(warmup=date(2025, 1, 3), end=date(2025, 1, 6), digest='recorded')
        fetch.return_value = (
            b'KEY,TIME_PERIOD,OBS_VALUE,OBS_STATUS\n'
            b'EXR.D.USD.EUR.SP00.A,2025-01-02,1.10,A\n'
            b'EXR.D.USD.EUR.SP00.A,2025-01-03,1.20,A\n'
            b'EXR.D.USD.EUR.SP00.A,2025-01-06,1.15,A\n'
        )
        key = bytes(32)
        with TemporaryDirectory() as temp:
            path = Path(temp, 'fx.enc')
            self.assertEqual(collect_fx(plan, key, path), 2)
            self.assertEqual(load_fx(plan, key, path).dates[-1], plan.end)
            changed = SimpleNamespace(warmup=plan.warmup, end=plan.end, digest='changed')
            with self.assertRaises(ValueError):
                load_fx(changed, key, path)

    @patch('pm_scraper.investment.us_fx_archive.fetch_published_history')
    @patch('pm_scraper.investment.us_fx_archive.fetch_reference_csv')
    def test_api_denial_uses_the_ecb_published_download(self, api, historical):
        plan = SimpleNamespace(warmup=date(2025, 1, 3), end=date(2025, 1, 3), digest='recorded')
        api.side_effect = HTTPError('https://data-api.ecb.europa.eu', 403, 'Denied', None, None)
        historical.return_value = b'Date,USD,JPY\n2025-01-03,1.10,100\n2025-01-02,1.20,100\n'
        with TemporaryDirectory() as temp:
            path = Path(temp, 'fx.enc')
            self.assertEqual(collect_fx(plan, bytes(32), path), 1)
            self.assertEqual(load_fx(plan, bytes(32), path).dates[-1], plan.end)
