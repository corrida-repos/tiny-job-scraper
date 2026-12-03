from datetime import datetime
from io import BytesIO
from time import monotonic
import unittest
from zipfile import ZipFile

from pm_scraper.investment.firds import FILES_HOST, HEADER, XML, equity_files, read_equities, verified_classification

ISIN = 'DE0007164600'
LEI = '529900D6BF99LW9R2E68'
NOW = datetime.fromisoformat('2026-12-03T05:30:00Z')
FILE = 'FULINS_E_20261128_01of01.zip'


def classification_fixture(isin, observed_at, published_date):
    return {'published_date': published_date, 'observed_at': observed_at,
            'files': [{'source': 'https://example.test/fixture.zip'}],
            'rows': {f'XETA:{isin}': {'cfi': 'ESVUFB', 'issuer_lei': LEI, 'currency': 'EUR',
                                     'first_trading_at': '2000-01-03T08:00:00Z', 'termination_at': None}}}


class FirdsTests(unittest.TestCase):
    def test_selects_all_parts_of_the_latest_complete_release(self):
        def row(name):
            return {'file_name': name, 'publication_date': '2026-11-28T00:00:00Z',
                    'download_link': f'https://{FILES_HOST}/firds/{name}'}
        payload = {'response': {'docs': [row('FULINS_E_20261128_02of02.zip'), row('FULINS_E_20261128_01of02.zip')]}}
        day, parts = equity_files(payload, NOW)
        self.assertEqual(str(day), '2026-11-28')
        self.assertEqual([part for _, _, part, _ in parts], [1, 2])
        payload['response']['docs'].pop()
        with self.assertRaisesRegex(ValueError, 'missing a part'):
            equity_files(payload, NOW)

    def test_reads_cfi_and_quarantines_conflicting_records_for_the_exact_segment(self):
        def row(venue, cfi):
            return f'''<RefData><FinInstrmGnlAttrbts><Id>{ISIN}</Id><ClssfctnTp>{cfi}</ClssfctnTp>
            <NtnlCcy>EUR</NtnlCcy></FinInstrmGnlAttrbts><Issr>{LEI}</Issr><TradgVnRltdAttrbts>
            <Id>{venue}</Id><FrstTradDt>2000-01-03T08:00:00Z</FrstTradDt>
            </TradgVnRltdAttrbts></RefData>'''
        data = f'''<BizData><AppHdr xmlns="{HEADER[1:-1]}"><BizMsgIdr>{FILE[:-4]}</BizMsgIdr>
        <CreDt>2026-11-28T05:10:43Z</CreDt></AppHdr><Document xmlns="{XML[1:-1]}">
        {row('XETA', 'ESVUFB')}{row('XETB', 'ESVUPB')}{row('XETB', 'ESVUFB')}{row('FRAB', 'ESVUFB')}
        </Document></BizData>'''
        buffer = BytesIO()
        with ZipFile(buffer, 'w') as archive:
            archive.writestr(FILE[:-4] + '.xml', data)
        rows = read_equities(buffer.getvalue(), FILE, datetime(2026, 11, 28).date(), NOW, monotonic() + 2)
        self.assertEqual(rows[f'XETA:{ISIN}']['cfi'], 'ESVUFB')
        self.assertIsNone(rows[f'XETB:{ISIN}'])
        self.assertNotIn(f'FRAB:{ISIN}', rows)

    def test_refuses_partial_payment_future_observation_stale_release_and_termination(self):
        bundle = classification_fixture(ISIN, NOW.isoformat(), '2026-11-28')
        row = verified_classification(bundle, ISIN, 'XETA', NOW)
        self.assertEqual(row['issuer_lei'], LEI)
        for field, value in (('cfi', 'ESVUPB'), ('termination_at', '2026-12-02T21:59:59Z')):
            invalid = {**bundle, 'rows': {f'XETA:{ISIN}': {**row, field: value}}}
            with self.assertRaises(ValueError):
                verified_classification(invalid, ISIN, 'XETA', NOW)
        for invalid in ({**bundle, 'published_date': '2026-11-25'},
                        {**bundle, 'observed_at': '2026-12-03T06:00:00Z'}):
            with self.assertRaises(ValueError):
                verified_classification(invalid, ISIN, 'XETA', NOW)
