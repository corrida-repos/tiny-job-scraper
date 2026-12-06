from datetime import date, datetime, timedelta, timezone
import unittest

from pm_scraper.investment.nasdaq_halts import overlapping_halt_notices, parse_halt_feed


FEED = b'''<rss xmlns:n="http://www.nasdaqtrader.com/"><channel>
<description>NASDAQ Trade Halts</description><pubDate>Sun, 06 Dec 2026 10:16:47 GMT</pubDate>
<n:numItems>1</n:numItems>
<item><n:IssueSymbol>FIX</n:IssueSymbol><n:Mkt>Q</n:Mkt><n:ReasonCode>T3</n:ReasonCode>
<n:HaltDate>12/01/2025</n:HaltDate><n:HaltTime>09:03:40             .100</n:HaltTime>
<n:ResumptionDate>12/01/2025</n:ResumptionDate><n:ResumptionTradeTime>09:50:00</n:ResumptionTradeTime>
</item></channel></rss>'''


class NasdaqHaltTests(unittest.TestCase):
    def test_keeps_venue_symbol_punctuation_and_combined_reason_codes_literal(self):
        body = FEED.replace(b'>FIX<', b'>FIX$A<').replace(b'>T3<', b'>T1/T12<')
        row, = parse_halt_feed(body, date(2025, 12, 1))[1]
        self.assertEqual((row.ticker, row.reason), ('FIX$A', 'T1/T12'))

    def test_returns_carryover_conflicts_without_treating_expired_notice_as_active(self):
        day = date(2025, 12, 1)
        records = parse_halt_feed(FEED, day)[1]
        start = datetime(2025, 12, 1, 14, 30, tzinfo=timezone.utc)
        self.assertEqual(overlapping_halt_notices(
            records, 'FIX', 'XNAS', start, start + timedelta(minutes=1)), records)
        self.assertEqual(overlapping_halt_notices(
            records, 'FIX', 'XNYS', start, start + timedelta(minutes=1)), [])
        resumption = records[0].trade_resumes_at
        self.assertEqual(overlapping_halt_notices(
            records, 'FIX', 'XNAS', resumption, resumption + timedelta(minutes=1)), [])
        carried = parse_halt_feed(FEED.replace(b'09:50:00', b''), day)[1]
        self.assertEqual(overlapping_halt_notices(
            carried, 'FIX', 'XNAS', start + timedelta(days=1), start + timedelta(days=1, minutes=1)), carried)

    def test_requires_matching_count_and_date_and_distinguishes_trade_resumption(self):
        day = date(2025, 12, 1)
        published, records = parse_halt_feed(FEED, day)
        row, = records
        self.assertEqual(published.year, 2026)
        self.assertEqual(row.halt_at.microsecond, 100000)
        self.assertEqual(row.trade_resumes_at.hour, 9)
        self.assertEqual(row.trade_resumes_at.minute, 50)
        no_trade = FEED.replace(b'09:50:00', b'')
        self.assertIsNone(parse_halt_feed(no_trade, day)[1][0].trade_resumes_at)
        with self.assertRaisesRegex(ValueError, 'different halt date'):
            parse_halt_feed(FEED, date(2025, 12, 2))
        with self.assertRaisesRegex(ValueError, 'count'):
            parse_halt_feed(FEED.replace(b'numItems>1', b'numItems>2'), day)
