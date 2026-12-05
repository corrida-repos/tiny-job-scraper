"""Read dated leads from the SEC's public Commission suspension index."""

from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urljoin, urlsplit

from lxml import html

from .research import timestamp
from .sec_us_share import ARCHIVES, USER_AGENT
from .transport import read_url


INDEX = f'https://{ARCHIVES}/enforcement-litigation/trading-suspensions'


@dataclass(frozen=True)
class SuspensionLead:
    release: str
    published: datetime
    respondent: str
    order_url: str


def parse_index(payload: bytes, year: int) -> list[SuspensionLead]:
    page = html.fromstring(payload)
    leads = []
    seen = set()
    if page.xpath('//*[contains(@class, "pager__item--next")]'):
        raise ValueError('SEC suspension results require additional pages')
    for row in page.xpath('//tr[contains(@class, "pr-list-page-row")]'):
        date_text, = row.xpath('.//time/@datetime')
        published = timestamp(date_text)
        releases = row.xpath('.//*[contains(@class, "view-table_subfield_release_number")]'
                             '//*[contains(@class, "view-table_subfield_value")]/text()')
        release, = (value.strip() for value in releases)
        link, = row.xpath('.//*[contains(@class, "release-view__respondents")]/a')
        url = urljoin(INDEX, link.attrib['href'])
        parsed = urlsplit(url)
        if (abs(published.year - year) > 1 or release in seen or parsed.scheme != 'https'
                or parsed.netloc != ARCHIVES or not parsed.path.startswith('/files/litigation/suspensions/')):
            raise ValueError('Unexpected SEC suspension index row')
        seen.add(release)
        leads.append(SuspensionLead(release, published, ' '.join(link.text_content().split()), url))
    if not leads:
        raise ValueError('SEC suspension index returned no interpretable orders')
    return leads


def fetch_index(year: int) -> list[SuspensionLead]:
    payload = read_url(f'{INDEX}?year={year:d}', hosts={ARCHIVES},
                       headers={'User-Agent': USER_AGENT}, limit=2_000_000)
    return parse_index(payload, year)
