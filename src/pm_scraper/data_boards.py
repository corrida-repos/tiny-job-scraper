"""Public vacancy discovery for the ranked data-engineering watchlist."""
import json
import re
from collections import deque
from pathlib import Path
from urllib.parse import urljoin, urlsplit, unquote, urlencode

from lxml import etree

from .fetchers import Fetcher, require_list
from .htmlutil import document, from_schema, jsonld_nodes, norm
from .models import canonical_url


def employers(config):
    config = Path(config)
    existing = {c['id']: c for c in json.loads((config / 'companies.json').read_text())}
    rows = json.loads((config / 'data-employers.json').read_text())
    if ([c['rank'] for c in rows] != list(range(1, 201))
            or len({c['careers_url'] for c in rows}) != 200
            or len({norm(c['name']) for c in rows}) != 200):
        raise ValueError('Expected 200 distinct ranked companies and career pages')
    for row in rows:
        row['id'] = 'data-' + re.sub(r'[^a-z0-9]+', '-', norm(row['name'])).strip('-')
        if 'source_ref' in row:
            row['source'] = dict(existing[row['source_ref']]['source'])
        row.setdefault('source', {'adapter': 'career_site'})
        row['source'] = {**row['source'], 'budget_seconds': 75}
    return rows


# On unknown sites only follow vacancy navigation and plausible job details.
# Each hop starts at the configured official listing or a link from that page.
BOARD = re.compile(r'^(?:see |view |browse |explore |search |find |show )?(?:all |our )?(?:jobs|job openings|open (?:positions|roles)|vacancies|opportunities|vagas|ofertas de emprego)$', re.I)
DETAIL = re.compile(r'/job_posting/|/projetos/[^/?#]+/|/job[s]?/[^/?#]+|/position[s]?/[^/?#]+|/vacanc(?:ies|y)/[^/?#]+|[?&](?:job|jobid|gh_jid|job_id|id)=', re.I)
NEXT = re.compile(r'^(?:next(?: page)?|seguinte|próxim[oa]|suivant|weiter|›|»)$', re.I)


class DataFetcher(Fetcher):
    def date_fallbacks(self):
        # Existing adapters retain employer publication dates. Never infer one
        # from a sitemap modification, requisition creation or first observation.
        pass

    def oracle_careers(self):
        base, site = self.s['base'], self.s['site']
        seen = set()
        for page in range(self.max_pages):
            query = urlencode({'onlyData': 'true', 'expand': 'requisitionList', 'finder':
                f'findReqs;siteNumber={site},limit=25,offset={page*25}'})
            response = self.read(base+'/hcmRestApi/resources/latest/recruitingCEJobRequisitions?'+query, as_json=True)
            result, = require_list(response, 'items')
            postings = require_list(result, 'requisitionList')
            total = int(result['TotalJobsCount'])
            for row in postings:
                identity = str(row['Id'])
                if identity in seen:
                    continue
                seen.add(identity)
                self.r.discovered += 1
                if self.wanted(row['Title']):
                    url = f'{base}/hcmUI/CandidateExperience/en/sites/{site}/job/{identity}'
                    job = self.new(row['Title'], url, identity, location=row.get('PrimaryLocation') or '',
                                   posted_at=row.get('PostedDate'), date_kind='published')
                    self.r.jobs.append(self.detail(job))
            if len(seen) >= total:
                return
            if not postings:
                break
        self.partial('Oracle listing stopped before the advertised total')

    def personio_xml(self):
        base = self.s['base']
        root = etree.fromstring(self.read(base+'/xml?language=en').encode(), etree.XMLParser(resolve_entities=False, no_network=True))
        if etree.QName(root).localname != 'workzag-jobs':
            self.partial('Missing Personio vacancy feed')
            return
        for position in root.findall('position'):
            self.r.discovered += 1
            title = position.findtext('name') or ''
            identity = position.findtext('id') or ''
            if self.wanted(title) and identity.isdigit():
                job = self.new(title, base+'/job/'+identity, identity, location=position.findtext('office') or '')
                self.r.jobs.append(self.detail(job))

    def rendered_site(self):
        from .data_render import rendered_listing
        start = self.s.get('listing_url', self.c['careers_url'])
        self.career_site(rendered_listing(start, self.http))

    def career_site(self, rendered=None):
        start = self.s.get('listing_url', self.c['careers_url'])
        queue = deque([start])
        pages = set()
        seen = set()
        explicit_empty = False
        while queue and len(pages) < self.max_pages:
            url = queue.popleft()
            if url in pages:
                continue
            pages.add(url)
            body = rendered if rendered and url == start else self.read(url)
            doc = document(body)
            for schema in jsonld_nodes(body):
                if not schema.get('url'):
                    continue
                job = from_schema(self.c, schema, url)
                if job.url not in seen and self.wanted(job.title):
                    self.r.jobs.append(job)
                seen.add(job.url)
            for node in doc.xpath('//a[@href] | //iframe[@src]'):
                target = canonical_url(urljoin(url, node.get('href') or node.get('src')))
                parts = urlsplit(target)
                if parts.scheme != 'https' or target in pages:
                    continue
                label = ' '.join(node.text_content().split())
                slug = unquote(parts.path.rsplit('/', 1)[-1]).replace('-', ' ')
                if node.tag == 'iframe':
                    if re.search(r'greenhouse|lever\.co|ashbyhq|teamtailor|workable|smartrecruiters', parts.netloc):
                        queue.append(target)
                elif BOARD.fullmatch(label) or (parts.netloc == urlsplit(url).netloc and
                        (NEXT.fullmatch(label) or 'next' in (node.get('rel') or '').split())):
                    if target not in queue:
                        queue.append(target)
                elif DETAIL.search(target) or self.wanted(label):
                    if target in seen:
                        continue
                    seen.add(target)
                    title = label if self.wanted(label) else slug
                    if self.wanted(title) and self.details < self.max_details:
                        job = self.detail(self.new(title, target))
                        if job.detail_ok:
                            self.r.jobs.append(job)
            explicit_empty |= bool(re.search(r'no (?:current |open )?(?:vacancies|positions|job openings) (?:at this time|available|right now)', norm(doc.text_content())))
        self.r.discovered = len(seen)
        # A crawl of HTML cannot in general prove pagination is exhausted.
        if seen or not explicit_empty or queue:
            self.partial('HTML discovery; full vacancy inventory unverified')
        if not self.r.jobs and not explicit_empty and self.details < self.max_details:
            self.sitemap_candidates(start, seen)

    def sitemap_candidates(self, start, seen):
        """Read employer sitemap URLs for title-bearing slugs on JS-only boards."""
        root = urljoin(start, '/')
        pending = deque([urljoin(root, 'sitemap.xml')])
        visited = set()
        while pending and len(visited) < 5:
            url = pending.popleft()
            if url in visited:
                continue
            visited.add(url)
            try:
                xml = etree.fromstring(self.read(url).encode(), etree.XMLParser(resolve_entities=False, no_network=True))
            except etree.XMLSyntaxError:
                return
            index = etree.QName(xml).localname == 'sitemapindex'
            for loc in xml.xpath('//*[local-name()="loc"]/text()'):
                parts = urlsplit(loc)
                if parts.scheme != 'https' or parts.netloc != urlsplit(root).netloc:
                    continue
                slug = unquote(parts.path).replace('-', ' ').replace('_', ' ')
                if index:
                    if re.search(r'job|career|vacanc|position', loc, re.I):
                        pending.append(loc)
                elif re.search(r'job|career|vacanc|position|recruit|projetos', loc, re.I) and loc not in seen and self.wanted(slug) and self.details < self.max_details:
                    seen.add(loc)
                    self.r.discovered += 1
                    title = slug.strip('/').rsplit('/', 1)[-1]
                    job = self.detail(self.new(title, loc))
                    if job.detail_ok and self.wanted(job.title):
                        self.r.jobs.append(job)
