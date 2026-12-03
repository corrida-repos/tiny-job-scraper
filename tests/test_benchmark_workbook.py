from datetime import date
from decimal import Decimal
import unittest

from lxml import etree

from pm_scraper.investment.benchmark_workbook import BENCHMARK_ISIN, FUND, read_benchmark_workbook
from pm_scraper.investment.pilot_dataset import issuer_benchmark_level

XML = f'''<ss:Workbook xmlns:ss="urn:schemas-microsoft-com:office:spreadsheet">
<ss:Worksheet ss:Name="Eckdaten"><ss:Table>
<ss:Row><ss:Cell><ss:Data>ISIN</ss:Data></ss:Cell><ss:Cell><ss:Data>{BENCHMARK_ISIN}</ss:Data></ss:Cell></ss:Row>
<ss:Row><ss:Cell><ss:Data>Basiswährung</ss:Data></ss:Cell><ss:Cell><ss:Data>EUR</ss:Data></ss:Cell></ss:Row>
<ss:Row><ss:Cell><ss:Data>Währung der Reihe</ss:Data></ss:Cell><ss:Cell><ss:Data>EUR</ss:Data></ss:Cell></ss:Row>
<ss:Row><ss:Cell><ss:Data>Gewinnverwendung</ss:Data></ss:Cell>
<ss:Cell><ss:Data>thesaurierend</ss:Data></ss:Cell></ss:Row>
</ss:Table></ss:Worksheet>
<ss:Worksheet ss:Name="Historische NAVs"><ss:Table>
<ss:Row><ss:Cell><ss:Data>Historische NAVs</ss:Data></ss:Cell></ss:Row>
<ss:Row><ss:Cell><ss:Data>31.Juli2026</ss:Data></ss:Cell><ss:Cell><ss:Data>200,00</ss:Data></ss:Cell></ss:Row>
<ss:Row><ss:Cell><ss:Data>03.Aug.2026</ss:Data></ss:Cell><ss:Cell><ss:Data>205,00</ss:Data></ss:Cell></ss:Row>
</ss:Table></ss:Worksheet>
<ss:Worksheet ss:Name="Gesamtrenditen"><ss:Table>
<ss:Row><ss:Cell><ss:Data/></ss:Cell><ss:Cell><ss:Data>{FUND}</ss:Data></ss:Cell></ss:Row>
<ss:Row><ss:Cell><ss:Data>Fr., 31 Juli 2026</ss:Data></ss:Cell><ss:Cell><ss:Data>40.000,00</ss:Data></ss:Cell>
<ss:Cell><ss:Data>77.777,00</ss:Data></ss:Cell></ss:Row>
<ss:Row><ss:Cell><ss:Data/></ss:Cell><ss:Cell><ss:Data/></ss:Cell>
<ss:Cell><ss:Data>78.888,00</ss:Data></ss:Cell></ss:Row>
</ss:Table></ss:Worksheet></ss:Workbook>'''.encode()


class BenchmarkWorkbookTests(unittest.TestCase):
    def test_only_same_session_nav_and_fund_returns_enter_formula(self):
        series = read_benchmark_workbook(XML)
        self.assertEqual(series, {'2026-07-31': (Decimal('200'), Decimal('40000'))})
        snapshot = {'benchmark': {'isin': BENCHMARK_ISIN, 'listing': {'segment': 'XETA'}, 'observed_price_bar': {
            'open_price_eur': '202', 'venue': 'XETA', 'opened_at': '2026-07-31T07:01:00Z'}}}
        self.assertEqual(Decimal(issuer_benchmark_level(snapshot, date(2026, 7, 31), series)), Decimal('40400'))
        snapshot['benchmark']['observed_price_bar']['opened_at'] = '2026-07-31T07:06:00Z'
        with self.assertRaisesRegex(ValueError, 'regular opening'):
            issuer_benchmark_level(snapshot, date(2026, 7, 31), series)
        snapshot['benchmark']['observed_price_bar']['opened_at'] = '2026-08-03T07:01:00Z'
        with self.assertRaises(KeyError):
            issuer_benchmark_level(snapshot, date(2026, 8, 3), series)

    def test_wrong_share_class_or_duplicate_date_fails(self):
        with self.assertRaisesRegex(ValueError, 'wrong ISIN'):
            read_benchmark_workbook(XML.replace(BENCHMARK_ISIN.encode(), b'IE0000000000'))
        with self.assertRaisesRegex(ValueError, 'Duplicate date'):
            read_benchmark_workbook(XML.replace(b'03.Aug.2026', b'31.Juli2026'))

    def test_xml_with_a_doctype_is_rejected(self):
        payload = b'<!DOCTYPE ss:Workbook [<!ENTITY x SYSTEM "file:///etc/hostname">]>' + XML
        with self.assertRaisesRegex(ValueError, 'SpreadsheetML'):
            read_benchmark_workbook(payload)
        with self.assertRaises(etree.XMLSyntaxError):
            read_benchmark_workbook(b'<invalid>')
