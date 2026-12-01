"""Cross-check the dated EUR policy against XTB Portugal's public terms."""
from decimal import Decimal
import re

from pm_scraper.htmlutil import document, norm
from .transport import read_url

TERMS = 'https://www.xtb.com/pt/conta-e-taxas'


def parse_terms(html):
    text = norm(' '.join(document(html).itertext()))
    tiers = re.search(r'volumes de negociacao mensal ate ([\d. ]+) eur\s*\(apos,?\s*com\.\s*(\d+,\d+)%,?\s*min\.\s*(\d+) eur', text)
    conversion = re.search(r'taxa de conversao de moeda\s+(\d+,\d+)%', text)
    if not tiers or not conversion:
        raise ValueError('XTB terms did not provide an unambiguous EUR cost schedule')
    return {
        'zero_turnover_eur': Decimal(tiers[1].replace('.', '').replace(' ', '')),
        'commission': Decimal(tiers[2].replace(',', '.')) / 100,
        'minimum_eur': Decimal(tiers[3]),
        'conversion': Decimal(conversion[1].replace(',', '.')) / 100,
    }


def confirmed_terms(fees, today):
    if not fees['effective'] <= str(today) <= fees['review_by']:
        return False
    parsed = parse_terms(read_url(TERMS, hosts={'www.xtb.com'}).decode())
    return all(Decimal(fees[key]) == current for key, current in parsed.items())
