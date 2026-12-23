"""Find hiring announcements in the public posts of selected LinkedIn profiles."""
import argparse
import imaplib
import json
import os
import re
import sqlite3
import sys
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
from uuid import NAMESPACE_URL, uuid5

from .criteria import load
from .daily import clean
from .data_boards import employers
from .htmlutil import norm
from .models import parse_date, utcnow

API = 'https://api.harvestapi.io/linkedin'
HIRING_TITLES = ('Recruiter', 'Technical Recruiter', 'Talent Acquisition', 'Talent Partner',
                 'Talent Sourcer', 'Recruitment Manager', 'HR Manager', 'HR Business Partner',
                 'People Partner', 'Head of People', 'Engineering Manager', 'Data Engineering Manager',
                 'Head of Data', 'Product Manager', 'Head of Product', 'PMO Manager',
                 'Head of Delivery', 'Gestor de Recursos Humanos', 'Recrutador')
DATA_TERMS = ('Data Engineer', 'Data Architect', 'Analytics Engineer', 'Data Platform Engineer',
              'Data Integration Engineer', 'Big Data Engineer', 'ETL Developer', 'AWS Glue',
              'PySpark', 'Engenheiro de Dados', 'Engenheira de Dados', 'Arquitecto de Dados',
              'Arquiteto de Dados', 'Arquiteta de Dados')
HIRING_TERMS = ('hiring', 'join our team', 'open role', 'open position', 'job opening',
                'looking to hire', 'we are looking for', "we're looking for", 'recruiting for', 'estamos a contratar', 'estamos contratando',
                'procuramos', 'vaga', 'vagas', 'junta-te à nossa equipa')


def linkedin_path(value):
    parts = urlsplit(value)
    if parts.scheme != 'https' or not re.fullmatch(r'(?:(?:www|[a-z]{2})\.)?linkedin\.com', parts.netloc.lower()):
        raise ValueError('Expected an HTTPS LinkedIn URL')
    return parts.path.rstrip('/')


def profile_url(value):
    path = linkedin_path(value)
    if not re.fullmatch(r'/in/[\w%.-]+', path, re.ASCII):
        raise ValueError('Use a LinkedIn personal profile URL such as linkedin.com/in/name')
    return 'https://www.linkedin.com' + path


def post_url(value):
    path = linkedin_path(value)
    if not re.fullmatch(r'/posts/[A-Za-z0-9._%~-]+|/feed/update/urn:li:(?:activity|share|ugcPost):\d+', path):
        raise ValueError('Expected a LinkedIn timeline post')
    identity = re.search(r'(?:activity|share|ugcPost)[-:](\d+)', path)
    if not identity:
        raise ValueError('LinkedIn post is missing its activity identifier')
    return identity[1], 'https://www.linkedin.com' + path


def keywords(text):
    # Split punctuation and case changes so Data-Engineer and #DataEngineer both match.
    text = re.sub(r'([a-z])([A-Z])', r'\1 \2', text)
    return ' '.join(re.findall(r'\w+', norm(text)))


def hits(text, terms):
    text = ' ' + keywords(text) + ' '
    return [term for term in terms if ' ' + keywords(term) + ' ' in text]


def match_post(person, post, start, end, hiring_terms):
    stamp = post.get('postedAt') or {}
    posted = parse_date(stamp.get('date') or stamp.get('timestamp'))
    if posted is None or not start <= posted <= end:
        return None
    author = post.get('author') or {}
    url = author.get('linkedinUrl')
    if not url or not linkedin_path(url).startswith('/in/'):
        return None
    if profile_url(url).casefold() != person['url'].casefold() and not (
            person.get('profile_id') and author.get('id') == person['profile_id']):
        return None
    text = post.get('content') or ''
    hiring = hits(text, hiring_terms)
    roles = hits(text, person['role_keywords'])
    if not hiring or not roles:
        return None
    identity, url = post_url(post['linkedinUrl'])
    return dict(id=identity, url=url, person=person['name'], company=person['company'],
                date=posted.isoformat(), roles=roles, hiring=hiring,
                excerpt=' '.join(text.split())[:500])


class Harvest:
    def __init__(self, token):
        self.token = token

    def request(self, route, **query):
        request = Request(f'{API}/{route}?{urlencode(query)}', headers={'X-API-Key': self.token})
        with urlopen(request, timeout=60) as response:
            result = json.load(response)
        if not isinstance(result, dict) or result.get('error') or not isinstance(result.get('elements'), list):
            raise ValueError('Provider returned an invalid response')
        return result

    def pages(self, route, **query):
        seen = set()
        for page in range(1, 101):
            result = self.request(route, page=page, **query)
            rows = result['elements']
            if not rows:
                return
            identities = tuple(row.get('id') or row.get('linkedinUrl') for row in rows)
            if identities in seen:
                raise ValueError('Provider repeated a result page')
            seen.add(identities)
            yield rows
            pagination = result.get('pagination') or {}
            if not (pagination.get('hasNextPage') or page < (pagination.get('totalPages') or 0)):
                return
            if pagination.get('paginationToken'):
                query['paginationToken'] = pagination['paginationToken']
        raise ValueError('Provider pagination exceeded 100 pages')

    def posts(self, person, start):
        for rows in self.pages('profile-posts', profile=person['url']):
            yield from rows
            dates = [parse_date((row.get('postedAt') or {}).get('date') or
                                (row.get('postedAt') or {}).get('timestamp')) for row in rows]
            # A pinned older post can occur alongside recent posts.
            if all(date is not None and date < start for date in dates):
                return


def company_url(value):
    path = linkedin_path(value)
    if not re.fullmatch(r'/company/[\w%.-]+', path, re.ASCII):
        raise ValueError('Expected a LinkedIn company page URL')
    return 'https://www.linkedin.com' + path


def watched_companies(config):
    criteria = load(config / 'criteria.json')
    pm_terms = criteria['role_families'] + list(criteria['portuguese_titles'])
    merged = {}
    pm = json.loads((config / 'companies.json').read_text())
    for companies, roles in ((pm, pm_terms), (employers(config), DATA_TERMS)):
        for company in companies:
            row = merged.setdefault(keywords(company['name']), dict(name=company['name'], roles=[]))
            row['roles'] = list(dict.fromkeys([*row['roles'], *roles]))
    return merged


def discover(api, companies, overrides, titles):
    people = {}
    coverage = []
    for key, company in companies.items():
        name = company['name']
        found = set()
        try:
            url = overrides.get(key)
            if not url:
                candidates = {company_url(row['linkedinUrl']) for row in
                              api.request('company-search', search=name, page=1)['elements']
                              if keywords(row.get('name', '')) == key and row.get('linkedinUrl')}
                if len(candidates) != 1:
                    coverage.append(dict(company=name, status='needs_company_url'))
                    continue
                url, = candidates
            for rows in api.pages('lead-search', currentCompanies=url, currentJobTitles=','.join(titles)):
                for row in rows:
                    positions = [position for position in row.get('currentPositions') or []
                                 if position.get('companyLinkedinUrl') and
                                 company_url(position['companyLinkedinUrl']).casefold() == url.casefold() and
                                 hits(position.get('title') or '', titles)]
                    if not positions:
                        continue
                    person_url = profile_url(row['linkedinUrl'])
                    person_name = ' '.join(str(row.get(field) or '').strip()
                                           for field in ('firstName', 'lastName')).strip() or person_url
                    person = people.setdefault(person_url.casefold(), dict(
                        url=person_url, name=person_name, company=name, profile_id=row.get('id'),
                        title=positions[0]['title'], role_keywords=[]))
                    person['role_keywords'] = list(dict.fromkeys([*person['role_keywords'], *company['roles']]))
                    found.add(person_url.casefold())
        except (OSError, KeyError, TypeError, ValueError) as error:
            coverage.append(dict(company=name, status='incomplete', reason=type(error).__name__, people=len(found)))
            continue
        coverage.append(dict(company=name, status='searched', people=len(found)))
    return dict(people=list(people.values()), coverage=coverage)


def terms(value):
    if not isinstance(value, list) or not value or any(not isinstance(s, str) or not keywords(s) for s in value):
        raise ValueError('Keyword lists must contain at least one nonempty phrase')
    return value


def load_config(path):
    config = json.loads(path.read_text())
    people = config['people']
    if not isinstance(people, list) or not people:
        raise ValueError('Add at least one person to the watchlist')
    seen = set()
    for person in people:
        person['url'] = profile_url(person['url'])
        if person['url'].casefold() in seen:
            raise ValueError('Each LinkedIn profile may appear only once')
        seen.add(person['url'].casefold())
        if not all(isinstance(person[key], str) and person[key].strip() for key in ('name', 'company')):
            raise ValueError('Each person needs a name and company')
        person['role_keywords'] = terms(person.get('role_keywords', config.get('role_keywords')))
    return people, terms(config.get('hiring_keywords', list(HIRING_TERMS)))


def deliver(db, gmail, recipient, match):
    # Serialize overlapping scheduled runs. A stable message ID lets a retry
    # reconcile a send that succeeded before its local receipt was committed.
    with db:
        db.execute('BEGIN IMMEDIATE')
        if db.execute('SELECT 1 FROM linkedin_alerts WHERE post_id=? AND recipient=?',
                      (match['id'], recipient)).fetchone():
            return False
        delivery_id = uuid5(NAMESPACE_URL, f'{match["id"]}:{recipient.casefold()}')
        message_id = f'<linkedin-post-{delivery_id}@tiny-job-scraper.invalid>'
        if not gmail.find(message_id):
            draft = {
                'subject': f'LinkedIn hiring post from {clean(match["person"])}',
                'body_markdown': (
                    f'{clean(match["person"])} · {clean(match["company"])}\n\n'
                    f'{match["date"]}\n\n'
                    f'Matches {clean(", ".join(match["roles"]))}\n\n'
                    f'{clean(match["excerpt"])}\n\n'
                    f'[View the LinkedIn post]({match["url"]})'
                ),
            }
            gmail.send(recipient, draft, message_id)
        db.execute('INSERT INTO linkedin_alerts VALUES (?, ?)', (match['id'], recipient))
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('discover', 'scan'))
    parser.add_argument('--config', type=Path, default=Path('config'),
                        help='Repo configuration directory for discovery, watchlist JSON for scanning')
    parser.add_argument('--company', action='append', help='Limit discovery to this watchlist company')
    parser.add_argument('--company-urls', type=Path, help='JSON map of watchlist names to LinkedIn company URLs')
    parser.add_argument('--hiring-title', action='append', help='Replace the default discovery titles')
    parser.add_argument('--state', type=Path, default=Path('data/linkedin-watch.sqlite3'))
    parser.add_argument('--lookback-hours', type=int, default=48)
    parser.add_argument('--send-to', help='Email each new match to this address. Omit for a JSON preview.')
    args = parser.parse_args()
    if args.lookback_hours < 1:
        parser.error('--lookback-hours must be positive')
    try:
        provider = Harvest(os.environ['HARVEST_API_KEY'])
        if args.mode == 'discover':
            if args.send_to:
                parser.error('Email delivery is available only in scan mode')
            companies = watched_companies(args.config)
            if args.company:
                requested = [keywords(name) for name in args.company]
                companies = {key: companies[key] for key in requested}
            mappings = json.loads(args.company_urls.read_text()) if args.company_urls else {}
            overrides = {keywords(name): company_url(url) for name, url in mappings.items()}
            result = discover(provider, companies, overrides, args.hiring_title or HIRING_TITLES)
            print(json.dumps(result, indent=2, ensure_ascii=False))
            return int(any(row['status'] != 'searched' for row in result['coverage']))
        if args.config.is_dir():
            parser.error('Scan mode needs --config pointing to the discovered watchlist JSON')
        people, hiring_terms = load_config(args.config)
        gmail = None
        if args.send_to:
            from .actions_runner import Gmail
            gmail = Gmail(os.environ['GMAIL_ADDRESS'], os.environ['GMAIL_APP_PASSWORD'])
            args.state.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(args.state, timeout=60)
            db.execute('CREATE TABLE IF NOT EXISTS linkedin_alerts (post_id TEXT, recipient TEXT, '
                       'PRIMARY KEY (post_id, recipient))')
    except (OSError, KeyError, TypeError, ValueError, sqlite3.Error) as error:
        parser.exit(2, f'LinkedIn watch setup failed ({error}).\n')

    end = utcnow()
    start = end - timedelta(hours=args.lookback_hours)
    failed = False
    seen = set()
    try:
        for person in people:
            try:
                for post in provider.posts(person, start):
                    match = match_post(person, post, start, end, hiring_terms)
                    if match is None or match['id'] in seen:
                        continue
                    if gmail:
                        if deliver(db, gmail, args.send_to, match):
                            print(f'Alert sent for LinkedIn post {match["id"]}')
                    else:
                        print(json.dumps(match, ensure_ascii=False))
                    seen.add(match['id'])
            except (OSError, ValueError, TypeError, KeyError, sqlite3.Error, imaplib.IMAP4.error) as error:
                print(f'LinkedIn watch incomplete for {clean(person["name"])} ({type(error).__name__})',
                      file=sys.stderr)
                failed = True
    finally:
        if gmail:
            db.close()
    return int(failed)


if __name__ == '__main__':
    raise SystemExit(main())
