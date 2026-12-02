"""Verify the latest effective XTB Portugal commission table and public terms."""
from datetime import date
from decimal import Decimal
from hashlib import sha256
import re
import subprocess
from urllib.parse import urljoin

from pm_scraper.htmlutil import document, norm
from .catalog import ALLOWED
from .transport import read_url

TERMS = 'https://www.xtb.com/pt/conta-e-taxas'
AMOUNT = r'(?:\d{1,3}(?:[., ]\d{3})+|\d+)'
PERCENT = r'\d+(?:[.,]\d+)?'
MONTHS = 'janeiro fevereiro marco abril maio junho julho agosto setembro outubro novembro dezembro'.split()


def amount(value):
    return Decimal(re.sub(r'[., ]', '', value))


def percent(value):
    return Decimal(value.replace(',', '.')) / 100


def one_value(matches):
    values = set(matches)
    if len(values) != 1:
        raise ValueError('XTB terms did not provide an unambiguous EUR cost schedule')
    return values.pop()


def parse_terms(html):
    text = norm(' '.join(document(html).itertext()))
    tiers = re.findall(rf'volumes de negociacao mensal ate ({AMOUNT}) eur\s*'
                       rf'\(apos,?\s*com\.\s*({PERCENT})%,?\s*min\.\s*({AMOUNT}) eur', text)
    conversions = re.findall(rf'taxa de conversao de moeda\s+({PERCENT})%', text)
    threshold, commission, minimum = one_value((amount(a), percent(b), amount(c)) for a, b, c in tiers)
    return {
        'zero_turnover_eur': threshold, 'commission': commission, 'minimum_eur': minimum,
        'conversion': one_value(percent(value) for value in conversions),
    }


def current_fee_document(html, today):
    effective = []
    for link in document(html).xpath('//a[@href]'):
        label = norm(' '.join(link.itertext()))
        found = re.fullmatch(r'tabela de taxas e comissoes a partir (?:de )?(\d{2})\.(\d{2})\.(\d{4})', label)
        if found:
            day, month, year = map(int, found.groups())
            start = date(year, month, day)
            if start <= today:
                effective.append((start, urljoin(TERMS, link.get('href'))))
    if not effective:
        raise ValueError('No dated XTB commission table is effective')
    start = max(day for day, _ in effective)
    return start, one_value(url for day, url in effective if day == start)


def parse_commissions(text, effective):
    text = norm(text.replace('\u200b', ''))
    cover = re.search(r'tabela de taxas (?:e comissoes )?de (\d{1,2}) de ([a-z]+) de (\d{4})', text[:400])
    if not cover or cover[2] not in MONTHS or date(int(cover[3]), MONTHS.index(cover[2]) + 1, int(cover[1])) != effective:
        raise ValueError('The XTB fee table cover and effective listing date do not match')
    section = re.search(r'instrumentos de mercados? organizados? \(omi\) e direitos fracionados\s+'
                        r'comissoes sobre transacoes (.+?) taxas e impostos impostos pelas autoridades locais', text)
    if not section:
        raise ValueError('The XTB cash instrument fee schedule is missing')
    rows = section[1]
    thresholds = re.findall(
        rf'(?:acumulado de ({AMOUNT}) eur|({AMOUNT}) eur de volume de negocios acumulado)', rows
    )
    threshold = one_value(amount(value) for match in thresholds for value in match if value)
    low_rate, low_minimum, rate, minimum, fx = one_value(re.findall(
        rf'({PERCENT})%,\s*minimo ({AMOUNT}) eur\s+({PERCENT})%,\s*minimo ({AMOUNT}) eur\s+({PERCENT})%', rows
    ))
    if percent(low_rate) or amount(low_minimum):
        raise ValueError('The XTB fee schedule no longer has the documented zero-fee tier')
    prior, order, base, example_rate = one_value(re.findall(
        rf'valor acumulado das primeiras \d+ transacoes e igual a ({AMOUNT}) eur\. o valor nominal da '
        rf'\w+ transacao .*? e de ({AMOUNT}) eur\. .*?\[\s*({AMOUNT}) eur\s*x\s*({PERCENT})%\s*\]', rows
    ))
    prior, order, base = map(amount, (prior, order, base))
    excess = prior + order - threshold
    if not (prior < threshold and excess > 0 and percent(example_rate) == percent(rate)):
        raise ValueError('The XTB commission example does not identify a crossing trade')
    if base == excess:
        basis = 'excess_only'
    elif base == order:
        basis = 'full_order'
    else:
        raise ValueError('The XTB commission example disagrees with the fee schedule')
    return {'zero_turnover_eur': threshold, 'commission': percent(rate), 'minimum_eur': amount(minimum),
            'conversion': percent(fx), 'commission_basis': basis}


def confirmed_terms(today):
    html = read_url(TERMS, hosts=ALLOWED).decode()
    public = parse_terms(html)
    effective, source = current_fee_document(html, today)
    pdf = read_url(source, hosts=ALLOWED, limit=12_000_000)
    if not pdf.startswith(b'%PDF-'):
        raise ValueError('The XTB fee table is missing or unreadable')
    text = subprocess.run(['pdftotext', '-layout', '-', '-'], input=pdf, capture_output=True, check=True,
                          timeout=8).stdout.decode()
    fees = parse_commissions(text, effective)
    if any(fees[key] != value for key, value in public.items()):
        raise ValueError('The XTB fee table and public terms disagree')
    return {**fees, 'effective': str(effective), 'source': source, 'source_sha256': sha256(pdf).hexdigest()}
