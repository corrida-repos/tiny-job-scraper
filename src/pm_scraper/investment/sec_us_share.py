"""Find dated EDGAR descriptions of an issuer's outstanding common shares."""

from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
import json
import re
from urllib.parse import parse_qs, urljoin, urlsplit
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
SHARE_DESCRIPTION = re.compile(
    r'\bdescription of (?:registered )?(?:securities|capital stock|common stock)\b', re.IGNORECASE,
)
REGISTRATION_FORMS = {'S-1', 'S-3', 'S-3ASR', '8-A12B', '424B4', '424B5'}
COMMON_TITLE = re.compile(r'(?:(Class [A-Z0-9]+) )?Common Stock(?:,? \$[\d.]+ par value per share)?',
                          re.IGNORECASE)
EXCHANGE_NAMES = {
    'XNAS': {'nasdaq', 'nasdaq stock market', 'nasdaq stock market llc', 'the nasdaq stock market llc'},
    'XNYS': {'nyse', 'new york stock exchange', 'new york stock exchange llc'},
    'XASE': {'nyse american', 'nyse american llc', 'nyseamer'},
    'ARCX': {'nyse arca', 'nyse arca inc', 'nysearca'},
}


@dataclass(frozen=True)
class ShareFiling:
    ticker: str
    available_at: datetime
    source: str
    cover_index: str | None = None
    expected_exchange: str | None = None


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


def filing_document_rows(index: bytes, folder: str):
    document = html.fromstring(index)
    for row in document.xpath('//tr[td]'):
        fields = row.xpath('./td')
        if len(fields) < 4:
            continue
        links = fields[2].xpath('.//a/@href')
        if not links:
            continue
        link = urlsplit(links[0])
        path = link.path
        if path == '/ix':
            documents = parse_qs(link.query).get('doc', [])
            if len(documents) != 1 or not documents[0].startswith(urlsplit(folder).path + '/'):
                continue
            path = documents[0]
        filename = path.rsplit('/', 1)[-1]
        if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.html?', filename, re.IGNORECASE):
            yield fields[3].text_content().strip(), fields[1].text_content().strip(), f'{folder}/{filename}'


def filing_documents(index: bytes, folder: str, forms: set[str]):
    return (url for form, _, url in filing_document_rows(index, folder) if form in forms)


def securities_exhibits(index: bytes, folder: str):
    for form, description, url in filing_document_rows(index, folder):
        if form == 'EX-4.1' or (re.fullmatch(r'EX-4\.\d+', form) and SHARE_DESCRIPTION.search(description)):
            yield url


def incorporated_share_exhibits(cover: bytes, cover_url: str, cik: str):
    prefix = f'/Archives/edgar/data/{int(cik)}/'
    seen = set()
    for link in html.fromstring(cover).xpath('//a[@href]'):
        if not SHARE_DESCRIPTION.search(' '.join(link.text_content().split())):
            continue
        url = urlsplit(urljoin(cover_url, link.attrib['href']))
        if url.scheme != 'https' or url.netloc != ARCHIVES:
            continue
        if (not re.fullmatch(re.escape(prefix) + r'[0-9]{18}/[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.html?',
                             url.path, re.IGNORECASE) or url.query):
            continue
        source = f'https://{ARCHIVES}{url.path}'
        if source != cover_url and source not in seen:
            seen.add(source)
            yield source


def listed_common_share_title(cover: bytes, ticker: str, expected_exchange: str | None = None) -> str | None:
    """Find the exact common-stock class attached to a ticker on the tagged cover."""
    doc = html.fromstring(cover)
    titles = doc.xpath('//*[@name="dei:Security12bTitle"]')
    common = [title for title in titles if re.search(r'\bcommon stock\b', title.text_content(), re.I)]
    symbols = doc.xpath('//*[@name="dei:TradingSymbol"]')
    contexts = {node.get('contextref') for node in symbols if node.text_content().strip() == ticker}
    matching = [title for title in common if title.get('contextref') in contexts]
    if len(matching) != 1:
        return None
    title = matching[0]
    label = ' '.join(title.text_content().split())
    class_match = COMMON_TITLE.fullmatch(label)
    if not class_match or (len(common) > 1 and not class_match.group(1)):
        return None
    context = title.get('contextref')
    if not context:
        return None
    context_symbols = [node.text_content().strip() for node in symbols if node.get('contextref') == context]
    if len(contexts) != 1 or context_symbols != [ticker]:
        return None
    if expected_exchange:
        exchanges = [' '.join(node.text_content().casefold().replace(',', '').replace('.', '').split())
                     for node in doc.xpath('//*[@name="dei:SecurityExchangeName"]')
                     if node.get('contextref') == context]
        if len(exchanges) != 1 or exchanges[0] not in EXCHANGE_NAMES.get(expected_exchange, ()):
            return None
    return label


def confirms_listed_class(exhibit: bytes, title: str) -> bool:
    match = COMMON_TITLE.fullmatch(title)
    if not match:
        return False
    expected = match.group(1)
    body = ' '.join(html.fromstring(exhibit).text_content().split())
    for clause in PAID_CLAUSE.finditer(body):
        stated = re.findall(r'\bclass [A-Z0-9]+\b', clause.group(), re.IGNORECASE)
        if expected and len(stated) == 1 and stated[0].casefold() == expected.casefold():
            return True
        if expected is None and not stated:
            return True
    return False


@lru_cache(maxsize=1024)
def filing_cover_evidence(filing: ShareFiling) -> tuple[str, str] | None:
    source = urlsplit(filing.source)
    match = re.fullmatch(r'/Archives/edgar/data/([0-9]+)/([0-9]{10})([0-9]{2})([0-9]{6})/[^/]+',
                         source.path)
    if source.scheme != 'https' or source.netloc != ARCHIVES or not match:
        raise ValueError('Expected an SEC exhibit in a dated accession folder')
    cik, issuer, year, serial = match.groups()
    folder = filing.source.rsplit('/', 1)[0]
    index_url = filing.cover_index or f'{folder}/{issuer}-{year}-{serial}-index.htm'
    index_path = urlsplit(index_url)
    if (index_path.scheme != 'https' or index_path.netloc != ARCHIVES
            or not re.fullmatch(rf'/Archives/edgar/data/{cik}/[0-9]{{18}}/[0-9-]+-index\.htm', index_path.path)):
        raise ValueError('The cover filing must identify the same SEC issuer')
    folder = index_url.rsplit('/', 1)[0]
    index = _read(index_url, ARCHIVES, 1_000_000)
    covers = tuple(filing_documents(index, folder, {'10-K', '10-K/A', '20-F', '40-F'}))
    if len(covers) != 1:
        return None
    title = listed_common_share_title(_read(covers[0], ARCHIVES, 8_000_000), filing.ticker,
                                     filing.expected_exchange)
    if title and confirms_listed_class(_read(filing.source, ARCHIVES, 8_000_000), title):
        return covers[0], title
    return None


def verifies_common_shares(exhibit: bytes, ticker: str) -> bool:
    body = ' '.join(html.fromstring(exhibit).text_content().split())
    return bool(PAID_CLAUSE.search(body) and re.search(rf'(?<![A-Z0-9]){re.escape(ticker)}(?![A-Z0-9])', body))


def prior_registration_documents(cik: str, cutoff: datetime, recent: dict):
    results = []
    for form, accepted, accession, document in zip(
        recent['form'], recent['acceptanceDateTime'], recent['accessionNumber'],
        recent['primaryDocument'], strict=True,
    ):
        if (form not in REGISTRATION_FORMS or not re.fullmatch(r'[0-9]{10}-[0-9]{2}-[0-9]{6}', accession)
                or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.html?', document, re.IGNORECASE)):
            continue
        when = timestamp(accepted)
        if when <= cutoff:
            folder = f'https://{ARCHIVES}/Archives/edgar/data/{int(cik)}/{accession.replace("-", "")}'
            results.append((when, f'{folder}/{document}'))
    return sorted(results, reverse=True)


@lru_cache(maxsize=256)
def _issuer_filing_history(cik: str):
    url = f'https://{SUBMISSIONS}/submissions/CIK{cik}.json'
    submissions = json.loads(_read(url, SUBMISSIONS, 3_000_000))
    latest = datetime.max.replace(tzinfo=timezone.utc)
    annuals = prior_filing_indexes(cik, latest, submissions)
    recent = submissions['filings']['recent']
    accepted_accessions = {
        accession.replace('-', ''): timestamp(when)
        for accession, when in zip(recent['accessionNumber'], recent['acceptanceDateTime'], strict=True)
        if when
    }
    return annuals, prior_registration_documents(cik, latest, recent), accepted_accessions


@lru_cache(maxsize=2048)
def _has_paid_clause(source: str, ticker: str, limit: int) -> bool:
    return verifies_common_shares(_read(source, ARCHIVES, limit), ticker)


def find_share_filing(cik: str, ticker: str, cutoff: datetime, *, check_registrations: bool = False) -> ShareFiling | None:
    if (not re.fullmatch(r'[0-9]{10}', cik) or not re.fullmatch(r'[A-Z][A-Z0-9.-]{0,15}', ticker)
            or cutoff.utcoffset() is None):
        raise ValueError('Invalid issuer or ticker for SEC source lookup')
    annuals, registrations, accepted_accessions = _issuer_filing_history(cik)
    indexes = [record for record in annuals if record[0] <= cutoff]
    for accepted, folder, index in indexes[:2]:
        index_body = _read(index, ARCHIVES, 1_000_000)
        for exhibit in securities_exhibits(index_body, folder):
            if _has_paid_clause(exhibit, ticker, 1_000_000):
                return ShareFiling(ticker, accepted, exhibit)
        for cover in filing_documents(index_body, folder, {'10-K', '10-K/A', '20-F', '40-F'}):
            for exhibit in incorporated_share_exhibits(_read(cover, ARCHIVES, 8_000_000), cover, cik):
                original = accepted_accessions.get(urlsplit(exhibit).path.split('/')[-2])
                if original is None or original > accepted:
                    continue
                if _has_paid_clause(exhibit, ticker, 1_000_000):
                    return ShareFiling(ticker, accepted, exhibit, index)
    if check_registrations and indexes:
        annual_at, _, annual_index = indexes[0]
        for accepted, source in [record for record in registrations if record[0] <= cutoff][:3]:
            if _has_paid_clause(source, ticker, 8_000_000):
                filing = ShareFiling(ticker, max(accepted, annual_at), source, annual_index)
                if filing_cover_evidence(filing):
                    return filing
    return None
