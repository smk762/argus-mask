"""The one way argus-mask opens a URL: http and https only, as asked and on every redirect.

urllib's own opener (``urlopen``, ``build_opener``) also opens ``file:``, ``ftp:`` and ``data:``, and follows a
redirect to ``ftp:``. Every address mask opens is a service on the network (its server, darkroom, curator, a TTS
service, a pack host), so :func:`http_opener` registers only the http(s) handlers, and :func:`open_http` checks the
scheme of the very URL it opens. Anything else fails before a byte is read.

:func:`sends` is the one helper here for answering: the route options both apps give a route that returns a file.
"""

from __future__ import annotations

import urllib.parse
import urllib.request
from typing import Any

HTTP_SCHEMES = ("http", "https")

# What build_opener registers, less FTPHandler, FileHandler and DataHandler. UnknownHandler stays: it turns a scheme
# with no handler (a redirect to ftp:, say) into URLError("unknown url type"), not a silent None.
_DEFAULTS: tuple[type[urllib.request.BaseHandler], ...] = (
    urllib.request.UnknownHandler,
    urllib.request.HTTPHandler,
    urllib.request.HTTPSHandler,
    urllib.request.HTTPDefaultErrorHandler,
    urllib.request.HTTPRedirectHandler,
    urllib.request.HTTPErrorProcessor,
)


class NotHttp(ValueError):
    """A URL whose scheme is not http or https: mask opens nothing else."""


def http_opener(*handlers: urllib.request.BaseHandler) -> urllib.request.OpenerDirector:
    """An opener with only urllib's http(s) handlers, and *handlers* each in place of the default it subclasses (as
    :func:`urllib.request.build_opener` places them: pass ``ProxyHandler({})`` to ignore proxies). Proxies from the
    environment are used for http(s) only: an ``ftp_proxy`` must not turn ``ftp:`` into something this can open."""
    opener = urllib.request.OpenerDirector()
    for default in (urllib.request.ProxyHandler, *_DEFAULTS):
        if any(isinstance(h, default) for h in handlers):
            continue
        if default is urllib.request.ProxyHandler:
            proxies = {k: v for k, v in urllib.request.getproxies().items() if k in HTTP_SCHEMES}
            opener.add_handler(urllib.request.ProxyHandler(proxies))
        else:
            opener.add_handler(default())
    for handler in handlers:
        opener.add_handler(handler)
    return opener


OPENER = http_opener()
"""The default http(s)-only opener: urllib's own redirects, environment proxies for http(s)."""


def open_http(
    url: str,
    *,
    timeout: float,
    data: bytes | None = None,
    method: str | None = None,
    headers: dict[str, str] | None = None,
    opener: urllib.request.OpenerDirector | None = None,
):  # noqa: ANN201 - an http.client.HTTPResponse, or what a test's opener gives
    """Open *url*, http or https only, through *opener* (:data:`OPENER` by default, or one from
    :func:`http_opener`). Raises :class:`NotHttp` for another scheme, and urllib's own errors otherwise."""
    if urllib.parse.urlsplit(url).scheme not in HTTP_SCHEMES:
        raise NotHttp(f"{url!r} is not an http(s) URL: give the service's http:// or https:// address")
    request = urllib.request.Request(url, data=data, method=method, headers=headers or {})  # noqa: S310 - checked above
    return (opener or OPENER).open(request, timeout=timeout)


def sends(*media: str) -> dict[str, Any]:
    """Route options for an answer that is a file: OpenAPI then names its media types, not FastAPI's default JSON."""
    from fastapi.responses import Response  # noqa: PLC0415 - the server extra

    content = {kind: {"schema": {"type": "string", "format": "binary"}} for kind in media}
    return {"response_class": Response, "responses": {200: {"description": "The file", "content": content}}}
