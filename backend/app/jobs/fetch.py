"""Downloads claim files from addresses that strangers send us, so every address is checked."""

import http.client
import ipaddress
import re
import socket
import ssl
import threading
import time
from contextlib import suppress
from urllib.parse import quote, unquote, urljoin, urlsplit

from app.extraction.files import MAX_FILE_BYTES

SECONDS = 30.0
MAX_REDIRECTS = 5
_EMBEDS_IPV4 = [ipaddress.ip_network(n) for n in ("64:ff9b::/96", "2002::/16", "2001::/32")]


class Unreachable(Exception):
    """No file from this address. The message is safe to show and names no address."""


class Blocked(Unreachable):
    """Not an address we may open. Trying again cannot help."""


def fetch(url: str, *, allow_private: bool = False, seconds: float = SECONDS) -> bytes:
    """The file. `allow_private` is for tests only: it opens addresses inside our own network."""
    give_up_at = time.monotonic() + seconds
    for _ in range(MAX_REDIRECTS + 1):
        try:
            status, location, data = _get(url, allow_private, give_up_at)
        except (OSError, http.client.HTTPException, ValueError) as exc:
            raise Unreachable(f"the download failed ({type(exc).__name__})") from None
        if status in (301, 302, 303, 307, 308) and location:
            url = urljoin(url, location)
        elif status == 200:
            return data
        else:
            raise Unreachable(f"the server answered {status}")
    raise Unreachable("too many redirects")


def file_name(url: str) -> str:
    try:
        path = urlsplit(url).path
    except ValueError:
        path = ""
    name = unquote(path).rsplit("/", 1)[-1]
    return re.sub(r"[\x00-\x1f\x7f]", "", name)[:200] or "file"


def _get(url: str, allow_private: bool, give_up_at: float) -> tuple[int, str | None, bytes]:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise Blocked("only http and https addresses are allowed")
    secure = parts.scheme == "https"
    port = parts.port or (443 if secure else 80)
    address = _checked_address(parts.hostname, port, allow_private)
    connection = _Connection(parts.hostname, port, address, secure, _left(give_up_at))
    # A socket's own timeout starts again with every byte, so a slow server could hold us for hours.
    alarm = threading.Timer(_left(give_up_at), connection.abort)
    alarm.daemon = True
    alarm.start()
    try:
        target = quote(parts.path or "/", safe="/%:@!$&'()*+,;=~")
        if parts.query:
            target += "?" + quote(parts.query, safe="/%:@!$&'()*+,;=~?")
        connection.request("GET", target, headers={"User-Agent": "claims-copilot"})
        response = connection.getresponse()
        _left(give_up_at)
        if response.status != 200:
            return response.status, response.getheader("Location"), b""
        chunks, size = [], 0
        while True:
            left = _left(give_up_at)
            if connection.sock:
                connection.sock.settimeout(left)
            chunk = response.read1(65536)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
            if size > MAX_FILE_BYTES:
                raise Blocked("the file is too large")
        _left(give_up_at)  # after the alarm the answer looks finished
        if response.length:
            raise Unreachable("the download was cut off")
        return 200, None, b"".join(chunks)
    finally:
        alarm.cancel()
        connection.close()


def _left(give_up_at: float) -> float:
    left = give_up_at - time.monotonic()
    if left <= 0:
        raise TimeoutError
    return left


def _checked_address(host: str, port: int, allow_private: bool) -> str:
    found = [str(info[4][0]) for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]
    if not found or not (allow_private or all(_is_public(address) for address in found)):
        raise Blocked("the address is inside a private network")
    # IPv4 first: many servers have no working IPv6.
    return min(found, key=lambda address: ":" in address)


def _is_public(text: str) -> bool:
    address = ipaddress.ip_address(text.split("%")[0])
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped:
            address = address.ipv4_mapped
        elif any(address in network for network in _EMBEDS_IPV4):
            return False
    return address.is_global and not address.is_multicast and not address.is_reserved


class _Connection(http.client.HTTPConnection):
    """Connects to the address that was checked. A second lookup could give another one."""

    def __init__(self, host: str, port: int, address: str, secure: bool, timeout: float) -> None:
        super().__init__(host, port, timeout=timeout)
        self._address, self._secure = address, secure
        if secure:
            self.default_port = 443

    def connect(self) -> None:
        self.sock = socket.create_connection((self._address, self.port), self.timeout)
        if self._secure:
            context = ssl.create_default_context()
            # The handshake comes after `self.sock` is set, so `abort` can end that too.
            self.sock = context.wrap_socket(
                self.sock, server_hostname=self.host, do_handshake_on_connect=False
            )
            self.sock.do_handshake()

    def abort(self) -> None:
        """Called from another thread. Whoever waits for this server gets an error at once."""
        if self.sock:
            with suppress(OSError):
                socket.socket.shutdown(self.sock, socket.SHUT_RDWR)
