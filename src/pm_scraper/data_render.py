"""Render public JS listings when static discovery cannot find vacancy links."""
import re
import shutil
import threading
import time
from urllib.parse import urlsplit, urljoin
from .htmlutil import document
from .http import FetchError, USER_AGENT

_slots = threading.BoundedSemaphore(3)


def rendered_listing(url, client):
    from playwright.sync_api import sync_playwright
    executable = shutil.which('google-chrome') or shutil.which('chromium')
    if not executable:
        raise RuntimeError('Chrome unavailable')
    # Load script dependencies referenced by the official listing. Do not let
    # page JavaScript turn the renderer into a general-purpose network client.
    doc = document(client.text(url))
    origin = urlsplit(url).hostname
    hosts = {origin}
    for path in doc.xpath('//script[@src]/@src'):
        host = urlsplit(urljoin(url, path)).hostname or ''
        if re.fullmatch(r'(?:[a-z0-9-]+\.)+[a-z]{2,}', host) and not host.endswith(('.internal', '.local', '.localhost')):
            hosts.add(host)
    with _slots, sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=executable)
        try:
            page = browser.new_page(user_agent=USER_AGENT, service_workers='block')
            deadline = time.monotonic() + 22

            def intercept(route):
                request = route.request
                parts = urlsplit(request.url)
                if (time.monotonic() >= deadline or request.method != 'GET' or parts.scheme != 'https'
                        or parts.hostname not in hosts or parts.port not in (443, None)
                        or request.resource_type not in {'document','script','fetch','xhr'}
                        or request.resource_type == 'document' and request.url != url):
                    route.abort()
                    return
                try:
                    body, _, headers = client.get(request.url)
                except (FetchError, ValueError):
                    route.abort()
                    return
                content_type = next((v for k, v in headers.items() if k.lower() == 'content-type'), 'text/plain')
                route.fulfill(body=body, content_type=content_type)

            page.route('**/*', intercept)
            page.route_web_socket('**/*', lambda socket: socket.close())
            from playwright.sync_api import TimeoutError as BrowserTimeout
            try:
                page.goto(url, wait_until='networkidle', timeout=20000)
            except BrowserTimeout:
                pass
            return page.content()
        finally:
            browser.close()
