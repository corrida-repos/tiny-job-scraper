import unittest

from pm_scraper.investment.sec_suspensions import parse_index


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
