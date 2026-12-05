import unittest

from pm_scraper.investment.sec_suspensions import annotate_opening_restrictions, parse_index


class SecSuspensionTests(unittest.TestCase):
    def test_reads_dated_orders_and_rejects_truncated_pages(self):
        body = b'''<table><tr class="pr-list-page-row">
          <td><time datetime="2025-11-15T01:28:13Z"></time></td>
          <td><div class="release-view__respondents">
            <a href="/files/litigation/suspensions/2025/34-104180.pdf">Issuer</a>
          </div><div class="view-table_subfield_release_number">
            <span class="view-table_subfield_value">34-104180</span>
          </div></td>
        </tr></table>'''
        order, = parse_index(body, 2025)
        self.assertEqual(order.release, '34-104180')
        self.assertTrue(order.order_url.startswith('https://www.sec.gov/'))
        with self.assertRaises(ValueError):
            parse_index(body + b'<div class="pager__item--next"></div>', 2025)

    def test_order_extracts_inclusive_eastern_window_and_requires_explicit_symbol(self):
        from datetime import UTC, datetime

        from pm_scraper.investment.sec_suspensions import SuspensionLead, parse_order_text

        lead = SuspensionLead('34-123', datetime(2025, 11, 14, tzinfo=UTC), 'Issuer', 'https://www.sec.gov')
        body = """Release No. 123 / November 14, 2025
        Common stock of Issuer (CIK No. 0001234567) is listed under the symbol “TEST.”
        Suspended for the period from 4:00 AM ET on November 17, 2025,
        through 11:59 PM ET on December 1, 2025."""
        order = parse_order_text(lead, body)
        self.assertEqual(order.symbol, 'TEST')
        self.assertEqual(order.cik, '0001234567')
        self.assertEqual(order.starts_at.astimezone(UTC), datetime(2025, 11, 17, 9, tzinfo=UTC))
        self.assertEqual(order.through.astimezone(UTC), datetime(2025, 12, 2, 4, 59, tzinfo=UTC))
        with self.assertRaisesRegex(ValueError, 'manual'):
            parse_order_text(lead, body.replace('under the symbol', 'with the name'))
        cutoff = datetime(2025, 11, 17, 6, tzinfo=UTC)
        opening = datetime(2025, 11, 17, 14, 30, tzinfo=UTC)
        self.assertTrue(order.known_restriction(symbol='TEST', cik=order.cik, cutoff=cutoff, execution_at=opening))
        self.assertFalse(order.known_restriction(symbol='TEST', cik='0007654321', cutoff=cutoff, execution_at=opening))
        self.assertFalse(order.known_restriction(
            symbol='TEST', cik=order.cik, cutoff=datetime(2025, 11, 13, tzinfo=UTC), execution_at=opening))
        self.assertFalse(order.known_restriction(
            symbol='TEST', cik=order.cik, cutoff=cutoff, execution_at=datetime(2025, 12, 2, 14, 30, tzinfo=UTC)))
        row = {'entry_session': '2025-11-17', 'cutoff': cutoff.isoformat(),
               'ticker': order.symbol, 'cik': order.cik}
        matched, recycled = annotate_opening_restrictions([row, row | {'cik': '0007654321'}], [order])
        self.assertTrue(matched['sec_opening_restrictions'][0]['known_at_cutoff'])
        self.assertEqual(recycled['sec_opening_restrictions'], [])
