import unittest
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory
import json

from pm_scraper.actions_runner import seal, unseal
from pm_scraper.state import State
from pm_scraper.investment.preview import PREVIEW_FAILED, protect_buy_preview, verify_buy_preview
from pm_scraper.investment.report import markdown


def populated_body():
    buy = {'rank': 1, 'symbol': 'XETR:TST', 'name': 'Test & Test', 'currency': 'EUR',
           'entry_low': '99', 'entry_high': '101', 'target': '115', 'net_eur': '24', 'score': '0.7',
           'holding_days': 7, 'exit_on': '2026-12-10', 'thesis': 'Reviewed input',
           'risks': 'Loss of capital', 'forecast_only': True,
           'sources': ['https://example.test/filing', 'https://example.test/quote?token=FIXTURE']}
    return ('# Jobs for Tiny\n\nExample job.\n\n' + markdown(([buy], [], [], None, None, {}, [], None))
            + '\n# Run notes\n\n- Saving: pending\n')


class InvestmentPreviewTests(unittest.TestCase):
    def test_encrypted_dry_run_retains_public_sources_and_excludes_query_strings(self):
        draft = {'body_markdown': populated_body()}
        protect_buy_preview(draft)
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            State(root / 'state.sqlite3').close()
            (root / 'meta.json').write_text('{}')
            (root / 'email.json').write_text(json.dumps(draft))
            packet = seal(root, bytes(32))
            self.assertNotIn(b'example.test', packet)
            unseal(packet, root / 'restored', bytes(32))
            restored = json.loads((root / 'restored/email.json').read_text())
            self.assertEqual(restored['investment_buy_preview']['status'], 'verified')
            self.assertIn('https://example.test/filing', restored['body_markdown'])
            self.assertNotIn('token=FIXTURE', restored['body_markdown'])

    def test_complete_html_and_plain_text_share_the_same_buy_fields(self):
        proof = verify_buy_preview({'body_markdown': populated_body()})
        self.assertEqual(proof['status'], 'verified')
        self.assertEqual(proof['count'], 1)
        self.assertRegex(proof['buy_section_sha256'], r'^[0-9a-f]{64}$')

    def test_removes_buy_only_if_html_drops_a_required_field(self):
        draft = {'body_markdown': populated_body()}
        bad_html = ('<html><body><h2>Today’s buy recommendations</h2>'
                    '<div><h3>1. XETR:TST · Test &amp; Test</h3></div></body></html>')
        with patch('pm_scraper.investment.preview.render_draft_html', return_value=(bad_html, [])):
            protect_buy_preview(draft)
        self.assertEqual(draft['investment_buy_preview'], {'status': 'withheld'})
        self.assertIn(PREVIEW_FAILED, draft['body_markdown'])
        self.assertNotIn('XETR:TST', draft['body_markdown'])
        for surrounding in ('Jobs for Tiny', 'Corrida’s portfolio', 'Run notes'):
            self.assertIn(surrounding, draft['body_markdown'])
