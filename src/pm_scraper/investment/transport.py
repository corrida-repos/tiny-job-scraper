"""Bounded HTTPS data reads with explicit redirect trust."""
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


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
        payload = response.read(limit if prefix else limit + 1)
    if len(payload) > limit:
        raise ValueError('Investment response exceeded size limit')
    return payload
