"""An urllib opener that speaks https alone.

``build_opener`` would also open ``file:``, ``ftp:`` and ``data:``, and follow a redirect to ftp:.
Any other scheme fails with ``URLError("unknown url type")``. Proxies from the environment are used
for https only.
"""

from __future__ import annotations

import urllib.error
import urllib.parse
import urllib.request


class _HttpsRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Follow redirects to https only; refuse any other scheme."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, ANN201, PLR0913 - urllib's
        if urllib.parse.urlsplit(newurl).scheme != "https":
            raise urllib.error.HTTPError(newurl, code, f"redirect to {newurl} refused: https only", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def https_opener(*handlers: urllib.request.BaseHandler) -> urllib.request.OpenerDirector:
    proxies = {k: v for k, v in urllib.request.getproxies().items() if k == "https"}
    opener = urllib.request.OpenerDirector()
    default_handlers: list[urllib.request.BaseHandler] = [
        urllib.request.ProxyHandler(proxies),
        urllib.request.UnknownHandler(),
        urllib.request.HTTPSHandler(),
        urllib.request.HTTPDefaultErrorHandler(),
        urllib.request.HTTPErrorProcessor(),
    ]
    default_handlers = [d for d in default_handlers if not any(isinstance(h, type(d)) for h in handlers)]
    if not any(isinstance(h, urllib.request.HTTPRedirectHandler) for h in handlers):
        default_handlers.append(_HttpsRedirectHandler())
    for handler in (*default_handlers, *handlers):
        opener.add_handler(handler)
    return opener
