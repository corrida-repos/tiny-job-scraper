from datetime import date, datetime, timezone
from decimal import Decimal
import unittest

from pm_scraper.investment.ecb_fx import parse_references


class EcbFxTests(unittest.TestCase):
    def setUp(self):
        self.payload = (
            b'KEY,TIME_PERIOD,OBS_VALUE,OBS_STATUS\n'
            b'EXR.D.USD.EUR.SP00.A,2025-01-03,1.10,A\n'
            b'EXR.D.USD.EUR.SP00.A,2025-01-06,1.20,A\n'
        )
        self.start, self.end = date(2025, 1, 3), date(2025, 1, 6)

    def test_us_open_excludes_same_day_rate_and_close_can_use_it(self):
        references = parse_references(self.payload, self.start, self.end)
        self.assertEqual(references.at(datetime(2025, 1, 6, 14, 30, tzinfo=timezone.utc)), Decimal('1.10'))
        self.assertEqual(references.at(datetime(2025, 1, 6, 21, tzinfo=timezone.utc)), Decimal('1.20'))

    def test_rejects_stale_and_conflicting_references(self):
        references = parse_references(self.payload, self.start, self.end)
        with self.assertRaises(ValueError):
            references.at(datetime(2025, 1, 20, 21, tzinfo=timezone.utc))
        with self.assertRaises(ValueError):
            parse_references(self.payload + self.payload.splitlines()[-1], self.start, self.end)
