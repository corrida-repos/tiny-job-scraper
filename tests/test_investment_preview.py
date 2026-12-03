import unittest
from unittest.mock import patch

from pm_scraper.investment.preview import PREVIEW_FAILED, protect_buy_preview, verify_buy_preview
from pm_scraper.investment.report import markdown


def populated_body():
    buy = {'rank': 1, 'symbol': 'XETR:TST', 'name': 'Test & Test', 'currency': 'EUR',
           'entry_low': '99', 'entry_high': '101', 'target': '115', 'net_eur': '24', 'score': '0.7',
           'holding_days': 7, 'exit_on': '2026-12-10', 'thesis': 'Reviewed input',
           'risks': 'Loss of capital', 'forecast_only': True}
    return ('# Jobs for Tiny\n\nExample job.\n\n' + markdown(([buy], [], [], None, None, {}, [], None))
            + '\n# Run notes\n\n- Saving: pending\n')


class InvestmentPreviewTests(unittest.TestCase):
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
