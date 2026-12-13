"""Read-only Remote channel check, also sent to the target for direct HTTPS."""

from contextlib import closing
from http.client import HTTPSConnection, HTTPException
import ssl
from urllib.parse import urlsplit


def channel_available(url: str, ca_pem: str) -> bool:
    if not ca_pem:
        return False
    address = urlsplit(url)
    try:
        context = ssl.create_default_context(cadata=ca_pem)
        with closing(HTTPSConnection(address.hostname, address.port, timeout=5, context=context)) as connection:
            connection.request("GET", "/remote/v1/sample")
            return connection.getresponse().status in (405, 401, 422)
    except (OSError, HTTPException, ValueError):
        return False
