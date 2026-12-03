"""Bounded HTTPS data reads with explicit redirect trust."""
from time import monotonic
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


def cited_source(value):
    parsed = urlsplit(value)
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError('A reviewed HTTPS evidence source is required')
    return value


def read_url(url, *, hosts, limit=4_000_000, headers=None, timeout=8, payload=None, prefix=False):
    def validate(target):
        parsed = urlsplit(target)
        if (parsed.scheme != 'https' or parsed.hostname not in hosts
                or parsed.port not in (443, None) or parsed.username or parsed.password):
            raise ValueError('Investment endpoint is outside its configured HTTPS origin')

    class Redirect(HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, response_headers, newurl):
            validate(newurl)
            if headers or urlsplit(req.full_url).hostname not in hosts:
                raise ValueError('Redirect on authenticated investment request')
            return super().redirect_request(req, fp, code, msg, response_headers, newurl)

    validate(url)
    request = Request(url, data=payload, headers={'User-Agent': 'CorridaDailyReport/1.0', **(headers or {})})
    with build_opener(Redirect()).open(request, timeout=timeout) as response:
        if prefix:
            # Partial downloads are deliberate for delayed order-book files.
            deadline = monotonic() + timeout
            chunks = bytearray()
            while len(chunks) < limit and monotonic() < deadline:
                try:
                    chunk = response.read1(min(262_144, limit - len(chunks)))
                except TimeoutError:
                    break
                if not chunk:
                    break
                chunks.extend(chunk)
            return bytes(chunks)
        payload = response.read(limit + 1)
    if len(payload) > limit:
        raise ValueError('Investment response exceeded size limit')
    return payload
