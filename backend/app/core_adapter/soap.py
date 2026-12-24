"""One SOAP 1.1 request and its reply. No retries and no session here."""

import http.client
import re
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from xml.sax.saxutils import escape

from app.core_adapter.faults import TemporaryFault, fault_for

NAMESPACE = "http://starrhealth.example/core/v1"
MAX_REPLY_BYTES = 1_000_000
NOT_XML = re.compile("[^\t\n\r\u0020-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """A redirect would carry the login or a member's details to another address."""

    def redirect_request(self, *_: object, **__: object) -> None:
        return None


_opener = urllib.request.build_opener(_NoRedirects)


def envelope(operation: str, params: Mapping[str, str]) -> bytes:
    fields = "".join(
        f"<v1:{name}>{escape(NOT_XML.sub('', value))}</v1:{name}>" for name, value in params.items()
    )
    return (
        '<?xml version="1.0" encoding="utf-8"?><soapenv:Envelope '
        f'xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/" xmlns:v1="{NAMESPACE}">'
        f"<soapenv:Body><v1:{operation}>{fields}</v1:{operation}></soapenv:Body></soapenv:Envelope>"
    ).encode()


def send(
    base_url: str, operation: str, params: Mapping[str, str], timeout: float
) -> dict[str, str]:
    """The reply's values by element name. Raises a CoreError for a fault or no usable reply."""
    request = urllib.request.Request(  # noqa: S310  the scheme is checked by CoreClient
        f"{base_url}/core",
        envelope(operation, params),
        {
            "Content-Type": "text/xml; charset=utf-8",
            "SOAPAction": f'"{NAMESPACE}/{operation}"',
            "User-Agent": "claims-copilot",
        },
    )
    try:
        try:
            with _opener.open(request, timeout=timeout) as response:
                status, body = response.status, response.read(MAX_REPLY_BYTES)
        except urllib.error.HTTPError as error:  # faults arrive as 4xx and 5xx with a body
            with error:
                status, body = error.code, error.read(MAX_REPLY_BYTES)
    except (OSError, http.client.HTTPException) as exc:
        reason = getattr(exc, "reason", exc)
        raise TemporaryFault(type(reason).__name__) from None
    return read_reply(status, body)


def read_reply(status: int, body: bytes) -> dict[str, str]:
    values = _values(body)
    if values is None:
        if status < 300:
            raise TemporaryFault("UNREADABLE_REPLY")
        raise fault_for(f"HTTP_{status}", status)
    code = values.get("ErrorCode")
    if code or "faultstring" in values or status >= 300:
        raise fault_for(code or f"HTTP_{status}", status)
    return values


def _values(body: bytes) -> dict[str, str] | None:
    """Elements without children, by local name, so prefixes and nesting do not matter."""
    if b"<!DOCTYPE" in body:  # SOAP forbids it, and an XML bomb needs it
        return None
    try:
        root = ET.fromstring(body)  # noqa: S314  see the check above
    except (ET.ParseError, LookupError, ValueError):
        return None
    if root.tag.rsplit("}", 1)[-1] != "Envelope":
        return None
    return {e.tag.rsplit("}", 1)[-1]: (e.text or "").strip() for e in root.iter() if len(e) == 0}
