from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pm_scraper.investment.research import research_digest
from pm_scraper.investment.us_holdout_lock import INPUT_ROLES, describe_holdout, verify_lock
from pm_scraper.investment.us_weekly_plan import load_plan


PLAN = Path(__file__).resolve().parents[1] / 'config' / 'us-weekly-reversal.json'


class UsHoldoutLockTests(unittest.TestCase):
    def test_pins_every_packet_and_rejects_later_input_changes(self):
        plan = load_plan(PLAN)
        revision = 'a' * 40
        with TemporaryDirectory() as temp:
            packets = {}
            for role in INPUT_ROLES:
                path = Path(temp, f'{role}.enc')
                path.write_bytes(role.encode())
                packets[role] = [path]
            expected = research_digest(describe_holdout(plan, revision, packets))
            verify_lock(expected, plan, revision, packets)
            with self.assertRaises(ValueError):
                verify_lock(expected, plan, 'b' * 40, packets)
            packets['execution'][0].write_bytes(b'changed execution evidence')
            with self.assertRaises(ValueError):
                verify_lock(expected, plan, revision, packets)
            packets.pop('settlements')
            with self.assertRaises(ValueError):
                describe_holdout(plan, revision, packets)
