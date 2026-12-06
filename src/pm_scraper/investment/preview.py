"""Verify the buy cards in the same plain text and HTML used for delivery."""
from hashlib import sha256
import re

from lxml import html

from pm_scraper.email_design import render_draft_html

BUY_TITLE = 'Today’s buy recommendations'
BUY_LINE = re.compile(r'^## ' + re.escape(BUY_TITLE) + r'[ \t]*$', re.M)
NEXT_SECTION = re.compile(r'^(?:# |## )', re.M)
CARD = re.compile(r'^### (\d+)\. (\S+) · (.+)$', re.M)
REQUIRED = ('Entry range', 'Estimated net upside', 'Planned exit', 'Major risks', 'Sources')
NO_PICKS = 'No verified buy recommendations.'
PREVIEW_FAILED = 'The buy recommendations could not be verified in the email preview.'


def buy_section(markdown):
    label = BUY_LINE.search(markdown)
    if label is None:
        return None
    end = NEXT_SECTION.search(markdown, label.end())
    return label.end(), end.start() if end else len(markdown)


def normalise(value):
    return ' '.join(value.split())


def visible_card_text(page):
    root = html.fromstring(page)
    headings = [node for node in root.iter('h2') if normalise(node.text_content()) == BUY_TITLE]
    if len(headings) != 1:
        raise ValueError('The buy section is missing or ambiguous in the HTML email')
    cards = {}
    for sibling in headings[0].itersiblings():
        if sibling.tag in {'h1', 'h2', 'hr'}:
            break
        for heading in sibling.iter('h3'):
            title = normalise(heading.text_content())
            if title in cards:
                raise ValueError('The HTML email repeats a buy card')
            cards[title] = normalise(sibling.text_content())
    return cards


def verify_buy_preview(draft):
    markdown = draft['body_markdown']
    section = buy_section(markdown)
    if section is None:
        return {'status': 'unavailable'}
    start, end = section
    body = markdown[start:end]
    cards = list(CARD.finditer(body))
    if not cards:
        if NO_PICKS in body:
            return {'status': 'no_picks'}
        raise ValueError('The plain-text buy section lacks valid buy cards')
    if len(cards) != len(re.findall(r'^### ', body, re.M)) or NO_PICKS in body:
        raise ValueError('The plain-text buy section contains inconsistent cards')
    page, _ = render_draft_html(draft)
    html_cards = visible_card_text(page)
    if len(cards) != len(html_cards):
        raise ValueError('The plain-text and HTML card counts differ')
    for index, card in enumerate(cards, start=1):
        next_start = cards[index].start() if index < len(cards) else len(body)
        fields = body[card.end():next_start]
        title = normalise(card[0][len('### '):])
        if int(card[1]) != index or title not in html_cards:
            raise ValueError('The plain-text and HTML buy headings differ')
        for label in REQUIRED:
            match = re.search(r'\*\*' + re.escape(label) + r'\*\* · ([^\n]+)', fields)
            if not match or normalise(match[1].split(' · **', 1)[0]) == '':
                raise ValueError('A buy card is missing a required field')
            value = normalise(match[1].split(' · **', 1)[0])
            if normalise(f'{label} · {value}') not in html_cards[title]:
                raise ValueError('The plain-text and HTML buy fields differ')
    return {'status': 'verified', 'count': len(cards), 'buy_section_sha256': sha256(body.encode()).hexdigest()}


def protect_buy_preview(draft):
    try:
        draft['investment_buy_preview'] = verify_buy_preview(draft)
    except Exception:
        section = buy_section(draft['body_markdown'])
        if section:
            start, end = section
            draft['body_markdown'] = (draft['body_markdown'][:start] + f'\n\n{NO_PICKS}\n\n{PREVIEW_FAILED}\n\n'
                                      + draft['body_markdown'][end:])
        draft['investment_buy_preview'] = {'status': 'withheld'}
