"""Public vacancy discovery for the ranked data-engineering watchlist."""
import json
import re
import time
from collections import deque
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlsplit, unquote, urlencode

from lxml import etree, html

from .fetchers import Fetcher, require_list, with_query
from .htmlutil import document, from_schema, jsonld_nodes, norm, plain
from .http import FetchError
from .models import canonical_url
from .posting_dates import enrich_dates


def employers(config):
    config = Path(config)
    existing = {c['id']: c for c in json.loads((config / 'companies.json').read_text())}
    rows = json.loads((config / 'data-employers.json').read_text())
    if ([c['rank'] for c in rows] != list(range(1, 201))
            or len({c['careers_url'] for c in rows}) != 200
            or len({norm(c['name']) for c in rows}) != 200):
        raise ValueError('Expected 200 distinct ranked companies and career pages')
    rows = [row for row in rows if not (row.get('exclude_by_request') or row.get('exclude_for_layoffs'))]
    for row in rows:
        row['id'] = 'data-' + re.sub(r'[^a-z0-9]+', '-', norm(row['name'])).strip('-')
        if 'source_ref' in row:
            row.setdefault('source', dict(existing[row['source_ref']]['source']))
        row.setdefault('source', {'adapter': 'career_site'})
        source = row['source']
        if source.get('kind') == 'teamtailor':
            source['adapter'] = 'teamtailor'
        if source['adapter'] in {'career_site', 'rendered_site'}:
            source.setdefault('max_pages', 10)
        source.setdefault('budget_seconds', 120)
    return rows


# On unknown sites only follow vacancy navigation and plausible job details.
# Each hop starts at the configured official listing or a link from that page.
BOARD = re.compile(r'^(?:see |view |browse |explore |search |find |show )?(?:all |our )?(?:jobs|job openings|open (?:positions|roles)|vacancies|opportunities|vagas|ofertas de emprego)$', re.I)
DETAIL = re.compile(r'/job_posting/|/projetos/[^/?#]+|/job[s]?/[^/?#]+|/position[s]?/[^/?#]+|/vacanc(?:ies|y)/[^/?#]+|[?&](?:job|jobid|gh_jid|ashby_jid|job_id)=', re.I)
NEXT = re.compile(r'^(?:next(?: page)?|seguinte|próxim[oa]|suivant|weiter|›|»)$', re.I)


class DataFetcher(Fetcher):
    def new(self, *args, **kwargs):
        job = super().new(*args, **kwargs)
        job.metadata['collect_visible_posting_labels'] = True
        return job

    def date_fallbacks(self):
        # The data scan looks up dates only after screening.
        pass

    def lookup_date(self, job):
        """Try the official detail page without changing inventory coverage."""
        if (job.metadata.get('date_page_checked') or self.date_lookups >= 8
                or self.details >= self.max_details or time.monotonic() >= self.deadline
                or self.r.status in {'robots_denied', 'robots_unavailable', 'blocked', 'rate_limited'}):
            return
        self.date_lookups += 1
        self.details += 1
        try:
            enrich_dates(job, self.read(job.url), job.url)
        except FetchError as error:
            if error.kind in {'robots_denied', 'robots_unavailable', 'blocked', 'rate_limited'}:
                self.date_lookups = 8

    def teamtailor(self):
        start = self.s.get('listing_url', self.c['careers_url'])
        url = start
        seen = set()
        for page in range(1, self.max_pages + 1):
            headers = {'Accept': 'text/vnd.turbo-stream.html'} if page > 1 else None
            doc = document(self.read(url, headers=headers))
            if page == 1:
                listing = doc.xpath('//*[@id="jobs_list_container"]')
                next_controls = doc.xpath('//*[@id="show_more_button"]')
                if not listing and doc.xpath('//turbo-frame[@id="jobs_list"]'):
                    if re.search(self.s.get('empty_pattern', r'there are no jobs'), norm(doc.text_content())):
                        return
            else:
                listing = doc.xpath('//turbo-stream[@action="append" and @target="jobs_list_container"]/template')
                next_controls = doc.xpath('//turbo-stream[@action="update" and @target="show_more_button"]/template')
            if not listing:
                raise FetchError('Teamtailor vacancy list missing', 'schema_changed')
            before = len(seen)
            for node in listing:
                for anchor in node.xpath('.//a[@href]'):
                    target = canonical_url(urljoin(url, anchor.get('href').strip()))
                    parts = urlsplit(target)
                    identity = re.fullmatch(r'/jobs/(\d+)-[^/]+', parts.path)
                    if parts.scheme != 'https' or not identity:
                        continue
                    title = ' '.join(anchor.text_content().split())
                    if not title or target in seen:
                        continue
                    seen.add(target)
                    self.r.discovered += 1
                    if self.wanted(title):
                        self.r.jobs.append(self.detail(self.new(title, target, str(identity[1]))))
            if len(seen) == before:
                raise FetchError('Teamtailor vacancy page empty or repeated', 'pagination_error')
            if page > 1 and len(next_controls) != 1:
                raise FetchError('Teamtailor pagination end marker missing', 'schema_changed')
            next_links = [href for node in next_controls for href in node.xpath('.//a[@href]/@href')]
            if not next_links:
                return
            if len(next_links) != 1:
                raise FetchError('Teamtailor returned multiple next pages', 'pagination_error')
            url = urljoin(url, next_links[0])
            parts = urlsplit(url)
            if (parts.scheme != 'https' or parts.netloc != urlsplit(start).netloc
                    or parts.path != '/jobs/show_more'
                    or parse_qs(parts.query).get('page') != [str(page + 1)]):
                raise FetchError('Teamtailor next page is out of sequence', 'pagination_error')
        self.partial('Teamtailor pagination limit reached')

    def capgemini_jobs(self):
        endpoint = self.s['jobs_url']
        self.r.messages.append('Query scope: Capgemini public vacancy index, Portugal country locale')
        seen = set()
        expected = None
        for page in range(1, self.max_pages + 1):
            response = self.read(with_query(endpoint, country_code='en-pt', size=50, page=page), as_json=True)
            rows = require_list(response, 'items')
            total = response.get('count')
            if (response.get('type') != 'job_index' or response.get('page') != page
                    or response.get('applied_filters', {}).get('country_code') != 'en-pt'
                    or type(total) is not int or total < 0):
                raise FetchError('Capgemini vacancy index scope or total could not be verified', 'schema_changed')
            if expected is not None and total != expected:
                self.partial('Capgemini vacancy total changed during pagination')
            expected = total
            for row in rows:
                identity, title, url = row['id'], row['title'], row['html_url']
                parts = urlsplit(url)
                if (not identity or not title or row.get('country_code') != 'en-pt'
                        or parts.scheme != 'https' or parts.netloc != urlsplit(endpoint).netloc
                        or parts.path.rstrip('/') != '/jobs/' + identity):
                    raise FetchError('Capgemini vacancy identity or country could not be verified', 'schema_changed')
                if identity in seen:
                    self.partial('Capgemini pagination returned duplicate vacancies')
                    continue
                seen.add(identity)
                self.r.discovered += 1
                if self.wanted(title):
                    job = self.new(title, url, identity, location=row.get('location') or '', countries=['PT'])
                    self.r.jobs.append(self.detail(job))
            if not response['links'].get('next'):
                if len(seen) != total:
                    self.partial('Capgemini listing count did not match the advertised total')
                return
            if not rows or len(seen) >= total:
                raise FetchError('Capgemini vacancy pagination is inconsistent', 'pagination_error')
        self.partial('Capgemini pagination limit reached')

    def wearemeta_jobs(self):
        endpoint = self.s['jobs_url']
        response = self.read(endpoint, as_json=True)
        if response.get('success') is not True:
            raise FetchError('We Are META public listing request failed', 'source_error')
        doc = document(response['data']['html'])
        listing = doc.xpath('//*[@id="listOfJobs"]')
        if len(listing) != 1:
            raise FetchError('We Are META vacancy list missing', 'schema_changed')
        seen = set()
        for card in listing[0].xpath('./*'):
            links = card.xpath('.//h3/a[@href] | .//h2/a[@href]')
            if len(links) != 1:
                self.partial('Some We Are META listing cards lack a vacancy link')
                continue
            link, = links
            url = urljoin(endpoint, link.get('href'))
            parts = urlsplit(url)
            identity = re.fullmatch(r'/careers/job/(\d+)/?', parts.path)
            if parts.scheme != 'https' or parts.netloc != urlsplit(endpoint).netloc or not identity:
                self.partial('We Are META returned an unrecognized vacancy link')
                continue
            title = ' '.join(link.text_content().split())
            if norm(title) == 'spontaneous application':
                continue
            if identity[1] in seen:
                continue
            seen.add(identity[1])
            self.r.discovered += 1
            if self.wanted(title):
                location = ' '.join(card.xpath('.//*[contains(@class,"locationString")]//text()')).strip()
                self.r.jobs.append(self.detail(self.new(title, url, identity[1], location=location)))
        if not seen:
            self.partial('We Are META vacancy list returned no recognizable openings')

    def cvwarehouse(self):
        start = self.c['careers_url']
        doc = document(self.read(start))
        postings = doc.xpath('//*[@id="jobDetails"]/*[@data-jobdetail-job-id]')
        if not postings:
            raise FetchError('CVWarehouse embedded vacancy list missing', 'schema_changed')
        seen = set()
        for posting in postings:
            identity = posting.get('data-jobdetail-job-id')
            titles = posting.xpath('.//*[contains(concat(" ", normalize-space(@class), " "), " job-title ")]')
            if not identity.isdigit() or identity in seen or len(titles) != 1:
                self.partial('CVWarehouse returned a missing or duplicate vacancy identity')
                continue
            seen.add(identity)
            self.r.discovered += 1
            title = ' '.join(titles[0].text_content().split())
            if not self.wanted(title):
                continue
            location = ' '.join(posting.xpath('.//*[@class="location"]/text()')).strip()
            workplace = norm(' '.join(posting.xpath('.//*[@class="workType"]/text()')))
            desc = posting.xpath('.//*[contains(concat(" ", normalize-space(@class), " "), " jobDescriptionText ")]')
            description = plain(html.tostring(desc[0], encoding='unicode')) if desc else ''
            workplace = {'100% trabalho remoto': 'remote', 'trabalho remoto parcial': 'hybrid'}.get(workplace, 'unknown')
            job = self.new(title, with_query(start, job=identity), identity, location=location,
                           workplace=workplace, description=description, detail_ok=len(description) > 60, evidence=[start])
            if not job.detail_ok:
                self.detail(job)
            self.r.jobs.append(job)

    def valantic_jobs(self):
        endpoint = self.s['jobs_url']
        rows = self.read(endpoint, as_json=True)
        if not isinstance(rows, dict) or not rows:
            raise FetchError('Valantic vacancy data missing', 'schema_changed')
        for identity, row in rows.items():
            title = row['title']
            url = urljoin(endpoint, row['url'])
            parts = urlsplit(url)
            if (identity != str(row['id']) or not title or parts.scheme != 'https'
                    or parts.netloc != urlsplit(endpoint).netloc
                    or not parts.path.startswith(('/en/careers/vacancies/', '/en/jobs/'))):
                raise FetchError('Valantic vacancy identity could not be verified', 'schema_changed')
            self.r.discovered += 1
            if self.wanted(title):
                job = self.new(title, url, identity, location='; '.join(require_list(row, 'cities')),
                               countries=require_list(row, 'countrycodes'))
                self.r.jobs.append(self.detail(job))

    def revolut_jobs(self):
        start = self.c['careers_url']

        def page_props(body):
            payload = document(body).xpath('//script[@id="__NEXT_DATA__"]/text()')
            if len(payload) != 1:
                raise FetchError('Revolut careers page data missing', 'schema_changed')
            return json.loads(payload[0])['props']['pageProps']

        inventory = page_props(self.read(start))
        rows = require_list(inventory, 'positions')
        if inventory.get('isLanding') is not True or not rows or inventory.get('searchParams'):
            raise FetchError('Revolut vacancy inventory could not be verified', 'schema_changed')
        seen = set()
        for row in rows:
            identity, title = row['id'], row['text']
            if not re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', identity) or not title:
                raise FetchError('Revolut vacancy identity missing', 'schema_changed')
            if identity in seen:
                self.partial('Revolut vacancy inventory returned duplicate IDs')
                continue
            seen.add(identity)
            self.r.discovered += 1
            if not self.wanted(title):
                continue
            locations = require_list(row, 'locations')
            countries = list(dict.fromkeys(item['country'] for item in locations if item.get('country')))
            portugal = [item for item in locations if item.get('country') == 'Portugal']
            locations_text = '; '.join(item['name'] for item in (portugal or locations))
            remote = any(item.get('type') == 'remote' for item in portugal)
            url = urljoin(start, 'position/' + identity + '/')
            job = self.new(title, url, identity, location=locations_text, countries=countries,
                           workplace='remote' if remote else 'unknown', evidence=[start])
            self.r.jobs.append(job)
            if self.details >= self.max_details:
                self.partial('Revolut candidate detail limit reached')
                continue
            self.details += 1
            try:
                body = self.read(url)
                position = page_props(body)['position']
                if position.get('id') != identity or not position.get('description'):
                    raise FetchError('Revolut vacancy detail is missing or belongs to another role', 'schema_changed')
                job.description = plain(position['description'])
                job.detail_ok = len(job.description) > 60
                if not job.detail_ok:
                    self.partial('Some Revolut vacancy descriptions are incomplete')
                job.evidence.append(url)
                enrich_dates(job, body, url)
            except FetchError as error:
                job.metadata['detail_error'] = str(error)
                self.partial('Some Revolut vacancy details are unavailable')

    def exact_jobs(self):
        start = self.c['careers_url']
        doc = document(self.read(start))
        payloads = doc.xpath('//script[starts-with(normalize-space(.), "const allVacancies =")]/text()')
        if len(payloads) != 1:
            raise FetchError('Exact vacancy inventory missing', 'schema_changed')
        payload = payloads[0].split('=', 1)[1].lstrip()
        rows, _ = json.JSONDecoder().raw_decode(payload)
        if not isinstance(rows, list) or not rows:
            raise FetchError('Exact vacancy inventory is missing or empty', 'schema_changed')

        seen = set()
        for row in rows:
            job_id, title = row['id'], row['title']
            target = urljoin(start, row['url'])
            parts = urlsplit(target)
            if (not isinstance(job_id, int) or isinstance(job_id, bool) or job_id <= 0
                    or not isinstance(title, str) or not title.strip()
                    or parts.scheme != 'https' or parts.netloc != urlsplit(start).netloc
                    or not re.fullmatch(r'/careers/vacancies/[A-Za-z0-9]+-[^/]+', parts.path)):
                raise FetchError('Exact vacancy identity could not be verified', 'schema_changed')
            if job_id in seen:
                self.partial('Exact vacancy inventory returned duplicate IDs')
                continue
            seen.add(job_id)
            self.r.discovered += 1
            if self.wanted(title):
                location = '; '.join(require_list(row, 'locations'))
                self.r.jobs.append(self.detail(self.new(title, target, str(job_id), location=location)))

    def kingfisher_jobs(self):
        endpoint = self.s['jobs_url']
        seen = set()
        expected = None
        for page in range(1, self.max_pages + 1):
            response = self.read(with_query(endpoint, sort='Newest', page=page), as_json=True)
            rows = require_list(response, 'jobDetails')
            total, pages, page_size = (response[key] for key in ('totalJobs', 'totalPages', 'pageSize'))
            if (not all(type(number) is int for number in (total, pages, page_size))
                    or total < 0 or page_size <= 0 or pages != (total + page_size - 1) // page_size
                    or response['currentPage'] != page):
                raise FetchError('Kingfisher pagination metadata is invalid', 'schema_changed')
            if expected is not None and total != expected:
                self.partial('Kingfisher vacancy count changed during pagination')
            expected = total
            for row in rows:
                identity, title = row['jobId'], row['jobTitle']
                if not re.fullmatch(r'\d{4}-\d+', identity) or not title.strip():
                    raise FetchError('Kingfisher vacancy identity or title missing', 'schema_changed')
                if identity in seen:
                    self.partial('Kingfisher pagination returned duplicate vacancy IDs')
                    continue
                seen.add(identity)
                self.r.discovered += 1
                if self.wanted(title):
                    slugs = [re.sub(r'[^a-z0-9]+', '-', norm(value)).strip('-')
                             for value in (row['location'], row['teamName'], title)]
                    target = urljoin(endpoint, '/job/' + '/'.join([*slugs, identity]))
                    job = self.new(title, target, identity, location=row['locations'],
                                   updated_at=row.get('updatedDate'))
                    self.r.jobs.append(self.detail(job))
            if page >= pages:
                if len(seen) != expected:
                    self.partial(f'Kingfisher returned {len(seen)} unique vacancies of {expected}')
                return
            if not rows:
                raise FetchError('Kingfisher pagination ended before the final page', 'pagination_error')
        self.partial('Kingfisher pagination limit reached')

    def zalando_jobs(self):
        start = self.c['careers_url']
        seen = set()
        expected_pages = None
        for page in range(1, self.max_pages + 1):
            doc = document(self.read(with_query(start, page=page)))
            pager = '//section[button[@aria-label="Next page button"]]'
            page_labels = doc.xpath(pager + '//button[starts-with(@aria-label, "Page ")]/text()')
            current = doc.xpath(pager + '//button[@disabled and starts-with(@aria-label, "Page ")]/text()')
            if not page_labels or set(current) != {str(page)}:
                raise FetchError('Zalando did not return the requested vacancy page', 'pagination_error')
            last_page = max(map(int, page_labels))
            if expected_pages is not None and last_page != expected_pages:
                self.partial('Zalando page count changed during pagination')
            expected_pages = last_page
            links = doc.xpath('//a[starts-with(@href, "/en/jobs/") and article//h2]')
            if not links:
                raise FetchError('Zalando vacancy cards missing', 'schema_changed')
            for link in links:
                target = link.get('href')
                identity = re.match(r'^/en/jobs/(\d+)-', target)
                if not identity:
                    raise FetchError('Zalando vacancy ID missing', 'schema_changed')
                job_id = identity[1]
                if job_id in seen:
                    self.partial('Zalando pagination returned duplicate vacancy IDs')
                    continue
                seen.add(job_id)
                self.r.discovered += 1
                title = ' '.join(link.xpath('.//h2')[0].text_content().split())
                if self.wanted(title):
                    location = ' '.join(link.xpath('.//img[contains(@src, "/location.svg")]/following-sibling::p/text()'))
                    target = urljoin(start, target)
                    self.r.jobs.append(self.detail(self.new(title, target, job_id, location=location)))
            next_buttons = doc.xpath(pager + '/button[@aria-label="Next page button"]')
            if any(('disabled' in button.attrib) != (page == last_page) for button in next_buttons):
                raise FetchError('Zalando next-page control contradicts its page count', 'pagination_error')
            if page == last_page:
                return
        self.partial('Zalando pagination limit reached')

    def sanofi_jobs(self):
        start = self.c['careers_url']
        search, = document(self.read(start)).xpath('//*[@id="search-results"]')
        total = int(search.get('data-total-job-results'))
        if total < 0:
            raise FetchError('Sanofi vacancy count is invalid', 'schema_changed')
        if total == 0:
            return

        endpoint = urljoin(start, search.get('data-ajax-url'))
        if urlsplit(endpoint).netloc != urlsplit(start).netloc or urlsplit(endpoint).scheme != 'https':
            raise FetchError('Sanofi results endpoint changed', 'schema_changed')
        inventory = self.read(with_query(
            endpoint, CurrentPage=1, RecordsPerPage=total, TotalResults=total,
            TotalPages=1, IsPagination='True', SearchType=search.get('data-search-type'),
            SearchResultsModuleName=search.get('data-search-results-module-name'),
            SearchFiltersModuleName='Search Filters',
        ), as_json=True)
        results, = document(inventory['results']).xpath('//*[@id="search-results"]')
        if (results.get('data-current-page') != '1' or results.get('data-total-pages') != '1'
                or results.get('data-total-job-results') != str(total)):
            self.partial('Sanofi advertised vacancy count or page changed during retrieval')

        seen = set()
        for link in results.xpath('.//*[@id="search-results-list"]//a[@data-job-id and h2]'):
            identity = link.get('data-job-id')
            target = link.get('href') or ''
            title = ' '.join(link.xpath('./h2')[0].text_content().split())
            if not identity.isdigit() or not re.fullmatch(r'/en/job/[^/?#]+/[^/?#]+/2649/' + identity, target) or not title:
                raise FetchError('Sanofi vacancy identity or title missing', 'schema_changed')
            if identity in seen:
                self.partial('Sanofi results returned duplicate vacancy IDs')
                continue
            seen.add(identity)
            self.r.discovered += 1
            if self.wanted(title):
                location = ' '.join(' '.join(link.xpath('./span[@class="job-location"]/text()')).split())
                self.r.jobs.append(self.detail(self.new(title, urljoin(start, target), identity, location=location)))
        if len(seen) != total:
            self.partial(f'Sanofi returned {len(seen)} unique vacancies of {total}')

    def bmw_jobs(self):
        listing = self.s['listing_url']
        paths = document(self.read(listing)).xpath('//*[@data-jobfinder-path]/@data-jobfinder-path')
        if len(paths) != 1 or not re.fullmatch(r'/_jcr_content/[\w/.-]+\.jobfinder_table\.content\.html', paths[0]):
            raise FetchError('BMW vacancy endpoint missing', 'schema_changed')
        endpoint = listing.removesuffix('.html') + paths[0]
        offset = 0
        seen = set()
        expected = None
        for _ in range(self.max_pages):
            page = document(self.read(with_query(endpoint, rowIndex=offset, blockCount=100)))
            totals = page.xpath('//*[@data-counter]/@data-counter')
            if len(totals) != 1 or not totals[0].isdigit():
                raise FetchError('BMW vacancy count missing', 'schema_changed')
            total = int(totals[0])
            if expected is not None and total != expected:
                self.partial('BMW vacancy count changed during pagination')
            expected = total
            rows = page.xpath('//*[@data-job-id and contains(@class, "grp-jobfinder__wrapper")]')
            for row in rows:
                identity = row.get('data-job-id')
                fields = row.xpath('.//*[contains(@class, "grp-jobfinder-cell-refno")]')
                hrefs = row.xpath('.//a[@href]/@href')
                if (not identity.isdigit() or len(fields) != 1 or len(hrefs) != 1
                        or not re.fullmatch(r'/de/en/jobfinder/[\w-]+\.' + identity + r'\.html', hrefs[0])):
                    raise FetchError('BMW vacancy identity or URL could not be verified', 'schema_changed')
                if identity in seen:
                    self.partial('BMW pagination returned duplicate vacancy IDs')
                    continue
                seen.add(identity)
                self.r.discovered += 1
                title = (fields[0].get('data-job-title') or '').strip()
                if not title:
                    self.partial(f'BMW vacancy {identity} is missing its title')
                    continue
                if self.wanted(title):
                    target = urljoin(listing, hrefs[0])
                    location = fields[0].get('data-job-location') or ''
                    self.r.jobs.append(self.detail(self.new(title, target, identity, location=location)))
            offset += len(rows)
            if offset >= total:
                if len(seen) != total:
                    self.partial(f'BMW returned {len(seen)} unique vacancies of {total}')
                return
            if not rows:
                raise FetchError('BMW pagination stopped before the advertised count', 'pagination_error')
        self.partial('BMW pagination limit reached')

    def msg_jobs(self):
        endpoint = self.s['jobs_url']
        inventory = self.read(with_query(endpoint, locale='en', limit=20), as_json=True)
        total = inventory['count']
        if type(total) is not int or total < 0:
            raise FetchError('msg vacancy count missing', 'schema_changed')
        rows = require_list(inventory, 'results')
        if len(rows) < total:
            full = self.read(with_query(endpoint, locale='en', limit=total), as_json=True)
            rows = require_list(full, 'results')
            if full.get('count') != total:
                self.partial('msg vacancy count changed during retrieval')

        seen = set()
        posting_paths = {
            'jobs.msg.group': r'/(?:de|en)/jobs/(\d+)/[^/]+/?',
            'm3maco.dvinci-hr.com': r'/(?:de|en)/jobs/(\d+)/[^/]+/?',
            'msgservices.dvinci-hr.com': r'/(?:de|en)/jobs/(\d+)/[^/]+/?',
            'msg-industry-advisors-ag.jobs.personio.de': r'/job/(\d+)/?',
        }
        for row in rows:
            title, target = row['position'], row['jobPublicationUrl']
            parts = urlsplit(target)
            pattern = posting_paths.get(parts.netloc)
            identity = re.fullmatch(pattern, parts.path) if pattern and parts.scheme == 'https' else None
            if not identity or not title.strip():
                raise FetchError('msg vacancy identity or title missing', 'schema_changed')
            job_id = f'{parts.netloc}/{identity[1]}'
            if job_id in seen:
                self.partial('msg returned duplicate vacancy IDs')
                continue
            seen.add(job_id)
            self.r.discovered += 1
            if self.wanted(title):
                locations = '; '.join(item['displayName'] for item in require_list(row, 'locations'))
                job = self.new(title, target, job_id, location=locations)
                self.r.jobs.append(self.detail(job, headers={'Accept': 'text/html'}))
        if len(seen) != total:
            self.partial(f'msg returned {len(seen)} unique vacancies of {total}')

    def counted_html(self):
        body = self.read(self.s['listing_url'])
        headings = document(body).xpath(self.s['total_xpath'])
        total = re.fullmatch(self.s['total_pattern'], ' '.join(headings[0].text_content().split())) if len(headings) == 1 else None
        if not total:
            raise FetchError('HTML vacancy count missing', 'schema_changed')
        self.html(initial_body=body)
        expected = int(total[1])
        if self.r.discovered != expected:
            self.partial(f'HTML listing returned {self.r.discovered} unique vacancies of {expected}')

    def successfactors_listing(self):
        listing = self.s['listing_url']
        body = self.read(listing)
        empty = document(body).xpath('//*[@id="noresults"]')
        empty_text = self.s.get('empty_pattern', 'no open positions matching')
        if empty and re.search(empty_text, norm(empty[0].text_content())):
            query = parse_qs(urlsplit(listing).query)['locationsearch'][0]
            if empty[0].xpath('.//*[contains(@class, "securitySearchString")]/text()') != [query]:
                raise FetchError('SuccessFactors empty search did not confirm the requested location', 'schema_changed')
            self.r.messages.append(f'Employer search explicitly returned zero vacancies for {query}')
            return
        self.html(initial_body=body)

    def oracle_careers(self):
        base, site = self.s['base'], self.s['site']
        seen = set()
        expected = None
        for page in range(self.max_pages):
            query = urlencode({'onlyData': 'true', 'expand': 'requisitionList', 'finder':
                f'findReqs;siteNumber={site},limit=25,offset={page*25}'})
            response = self.read(base+'/hcmRestApi/resources/latest/recruitingCEJobRequisitions?'+query, as_json=True)
            result, = require_list(response, 'items')
            postings = require_list(result, 'requisitionList')
            total = int(result['TotalJobsCount'])
            if expected is not None and total != expected:
                self.partial('Oracle vacancy count changed during pagination')
            expected = total
            for row in postings:
                identity = str(row['Id'])
                title = row['Title']
                if not identity.isdigit() or not isinstance(title, str) or not title.strip():
                    raise FetchError('Oracle vacancy identity or title missing', 'schema_changed')
                if identity in seen:
                    self.partial('Oracle pagination returned duplicate vacancy IDs')
                    continue
                seen.add(identity)
                self.r.discovered += 1
                if self.wanted(title):
                    url = f'{base}/hcmUI/CandidateExperience/en/sites/{site}/job/{identity}'
                    job = self.new(title, url, identity, location=row.get('PrimaryLocation') or '',
                                   posted_at=row.get('PostedDate'), date_kind='published')
                    self.oracle_detail(job, base, site)
                    self.r.jobs.append(job)
            if len(seen) == total:
                return
            if len(seen) > total or not postings:
                break
        self.partial('Oracle listings did not reconcile with the advertised total')

    def oracle_detail(self, job, base, site):
        if self.details >= self.max_details:
            self.partial('Oracle candidate detail limit reached')
            return
        self.details += 1
        query = urlencode({'onlyData': 'true', 'expand': 'all',
                           'finder': f'ById;Id={job.source_id},siteNumber={site}'})
        url = base + '/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails?' + query
        try:
            rows = require_list(self.read(url, as_json=True), 'items')
            if len(rows) != 1 or str(rows[0].get('Id')) != job.source_id:
                raise FetchError('Oracle detail identity mismatch', 'schema_changed')
            row = rows[0]
            description = '\n'.join(filter(None, (plain(row.get(field) or '') for field in
                ('ExternalDescriptionStr', 'ExternalResponsibilitiesStr', 'ExternalQualificationsStr'))))
            if len(description) < 60:
                raise FetchError('Oracle public detail lacks a full job description', 'schema_changed')
            job.description = description
            job.location = row.get('PrimaryLocation') or job.location
            workplace = norm(row.get('WorkplaceType') or '')
            if workplace in {'remote', 'hybrid', 'onsite', 'on-site'}:
                job.workplace = workplace
            job.detail_ok = True
            job.evidence.append(url)
        except FetchError as error:
            self.partial('Some Oracle candidate details are unavailable')
            job.metadata['detail_error'] = str(error)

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
        candidates = set()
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
                self.r.discovered = len(seen)
            for node in doc.xpath('//a[@href] | //iframe[@src]'):
                href = (node.get('href') or node.get('src') or '').strip()
                if not href or any(character.isspace() for character in href):
                    continue
                target = canonical_url(urljoin(url, href))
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
                    seen.add(target)
                    self.r.discovered = len(seen)
                    title = label if self.wanted(label) else slug
                    if self.wanted(title) and target not in candidates:
                        candidates.add(target)
                        job = self.detail(self.new(title, target))
                        if job.detail_ok:
                            self.r.jobs.append(job)
        # A crawl of HTML cannot in general prove pagination is exhausted.
        self.partial('HTML discovery; full vacancy inventory unverified')
        if not self.r.jobs and self.details < self.max_details:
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
            except FetchError as error:
                if error.kind != 'not_found':
                    raise
                continue
            except etree.XMLSyntaxError:
                continue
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
