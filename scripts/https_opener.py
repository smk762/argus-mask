"""An urllib opener that speaks https alone.

``build_opener`` would also open ``file:``, ``ftp:`` and ``data:``, and follow a redirect to ftp:.
Any other scheme fails with ``URLError("unknown url type")``. Proxies from the environment are used
for https only.
"""

from __future__ import annotations

import urllib.request


def https_opener(*handlers: urllib.request.BaseHandler) -> urllib.request.OpenerDirector:
    proxies = {k: v for k, v in urllib.request.getproxies().items() if k == "https"}
    opener = urllib.request.OpenerDirector()
    for handler in (
        urllib.request.ProxyHandler(proxies),
        urllib.request.UnknownHandler(),
        urllib.request.HTTPSHandler(),
        urllib.request.HTTPDefaultErrorHandler(),
        urllib.request.HTTPErrorProcessor(),
        *handlers,
    ):
        opener.add_handler(handler)
    return opener
