"""Find dated EDGAR descriptions of an issuer's outstanding common shares."""

from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
import json
import re
from urllib.parse import urlsplit
from time import sleep

from lxml import html

from .research import timestamp
from .transport import read_url


SUBMISSIONS = 'data.sec.gov'
ARCHIVES = 'www.sec.gov'
USER_AGENT = 'Corrida market research https://github.com/corrida-repos/tiny-job-scraper'
PAID_CLAUSE = re.compile(
    r'\boutstanding\s+(?:shares\s+of\s+)?[^.;:]{0,100}\bcommon\s+stock'
    r'[^.;:]{0,45}\bare\s+fully\s+paid\s+and\s+non[ -]?assessable\b', re.IGNORECASE,
)


@dataclass(frozen=True)
class ShareFiling:
    ticker: str
    available_at: datetime
    source: str


@lru_cache(maxsize=256)
def _read(url: str, host: str, limit: int) -> bytes:
    sleep(0.25)
    return read_url(url, hosts={host}, limit=limit, headers={'User-Agent': USER_AGENT})


def prior_filing_indexes(cik: str, cutoff: datetime, submissions: dict):
    if (not re.fullmatch(r'[0-9]{10}', cik) or cutoff.utcoffset() is None
            or str(submissions.get('cik')).zfill(10) != cik):
        raise ValueError('A verified CIK and point-in-time cutoff are required')
    recent = submissions['filings']['recent']
    available = []
    for form, accepted, accession in zip(
        recent['form'], recent['acceptanceDateTime'], recent['accessionNumber'], strict=True,
    ):
        if form not in {'10-K', '10-K/A', '20-F', '40-F'}:
            continue
        when = timestamp(accepted)
        if when <= cutoff and re.fullmatch(r'[0-9]{10}-[0-9]{2}-[0-9]{6}', accession):
            folder = f'https://{ARCHIVES}/Archives/edgar/data/{int(cik)}/{accession.replace("-", "")}'
            available.append((when, folder, f'{folder}/{accession}-index.htm'))
    return sorted(available, reverse=True)


def securities_exhibits(index: bytes, folder: str):
    document = html.fromstring(index)
    for row in document.xpath('//tr[td]'):
        fields = row.xpath('./td')
        if len(fields) < 4 or fields[3].text_content().strip() != 'EX-4.1':
            continue
        links = fields[2].xpath('.//a/@href')
        if not links:
            continue
        filename = urlsplit(links[0]).path.rsplit('/', 1)[-1]
        if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.html?', filename, re.IGNORECASE):
            yield f'{folder}/{filename}'


def verifies_common_shares(exhibit: bytes, ticker: str) -> bool:
    body = ' '.join(html.fromstring(exhibit).text_content().split())
    return bool(PAID_CLAUSE.search(body) and re.search(rf'(?<![A-Z0-9]){re.escape(ticker)}(?![A-Z0-9])', body))


def find_share_filing(cik: str, ticker: str, cutoff: datetime) -> ShareFiling | None:
    if not re.fullmatch(r'[0-9]{10}', cik) or not re.fullmatch(r'[A-Z][A-Z0-9.-]{0,15}', ticker):
        raise ValueError('Invalid issuer or ticker for SEC source lookup')
    url = f'https://{SUBMISSIONS}/submissions/CIK{cik}.json'
    submissions = json.loads(_read(url, SUBMISSIONS, 3_000_000))
    for accepted, folder, index in prior_filing_indexes(cik, cutoff, submissions)[:2]:
        for exhibit in securities_exhibits(_read(index, ARCHIVES, 1_000_000), folder):
            if verifies_common_shares(_read(exhibit, ARCHIVES, 1_000_000), ticker):
                return ShareFiling(ticker, accepted, exhibit)
    return None
