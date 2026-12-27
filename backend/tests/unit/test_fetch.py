import _socket
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import suppress
from typing import Any

import pytest

from app.jobs import fetch as module
from app.jobs.fetch import Blocked, Unreachable, fetch, file_name
from tests.file_server import FileServer, picture

PAGE = "CLM001/scan_01.pdf"
PUBLIC = "93.184.216.34"


@pytest.fixture
def files() -> Iterator[FileServer]:
    with FileServer() as server:
        yield server


@pytest.fixture
def names(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    """Made-up DNS: each lookup of a name uses up one answer, and the last one stays."""
    answers: dict[str, list[str]] = {}

    def lookup(host: str, *args: Any, **kwargs: Any) -> Any:
        if host in answers:
            left = answers[host]
            host = left.pop(0) if len(left) > 1 else left[0]
        # The C function: tests may look up no other names, but these are all numbers.
        return _socket.getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    return answers


@pytest.fixture
def dialled(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Connections to the public address end at the test server. Records every address used."""
    used: list[str] = []
    real = socket.create_connection

    def connect(address: tuple[str, int], *args: Any, **kwargs: Any) -> socket.socket:
        used.append(address[0])
        return real(("127.0.0.1", address[1]), *args, **kwargs)

    monkeypatch.setattr(socket, "create_connection", connect)
    return used


@pytest.mark.parametrize(
    "host",
    [
        "127.0.0.1", "2130706433", "0x7f000001", "0", "10.1.2.3", "172.18.0.2",
        "192.168.1.1", "169.254.169.254", "100.64.0.1", "224.0.0.1", "255.255.255.255",
        "[::1]", "[::]", "[fe80::1]", "[fd00:ec2::254]", "[::ffff:10.0.0.1]",
        "[64:ff9b::a9fe:a9fe]", "[2002:7f00:1::]",
    ],
)  # fmt: skip
def test_private_addresses_are_never_opened(
    host: str, names: dict[str, list[str]], dialled: list[str]
) -> None:
    with pytest.raises(Unreachable):
        fetch(f"http://{host}/latest/meta-data")
    assert dialled == []


@pytest.mark.parametrize(
    "url",
    ["file:///etc/passwd", "ftp://a/b", "gopher://a", "//a/b", "", "http://", "http://[", "x"],
)
def test_other_kinds_of_address_are_refused(url: str, dialled: list[str]) -> None:
    with pytest.raises(Unreachable):
        fetch(url)
    assert dialled == []


def test_a_name_that_leads_inside_is_blocked(
    names: dict[str, list[str]], dialled: list[str]
) -> None:
    names["db"] = ["172.18.0.2"]
    with pytest.raises(Blocked):
        fetch("http://db:5432/")
    assert dialled == []


def test_the_checked_address_is_the_one_used(
    files: FileServer, names: dict[str, list[str]], dialled: list[str]
) -> None:
    """The name's second answer is private. It must not be asked for again."""
    names["files.example"] = [PUBLIC, "169.254.169.254"]
    assert fetch(f"http://files.example:{files.port}/{PAGE}") == picture(PAGE)
    assert dialled == [PUBLIC]


@pytest.mark.parametrize(
    "target", ["http://169.254.169.254/latest", "http://inside/x", "file:///etc/passwd"]
)
def test_a_redirect_is_checked_again(
    target: str, files: FileServer, names: dict[str, list[str]], dialled: list[str]
) -> None:
    names["files.example"], names["inside"] = [PUBLIC], ["10.0.0.7"]
    files.redirect_to = target
    with pytest.raises(Blocked):
        fetch(f"http://files.example:{files.port}/redirect/{PAGE}")
    assert dialled == [PUBLIC]


def test_a_good_redirect_is_followed(files: FileServer) -> None:
    files.redirect_to = f"/{PAGE}"
    assert fetch(f"{files.url}/redirect/{PAGE}", allow_private=True) == picture(PAGE)


def test_endless_redirects_stop(files: FileServer) -> None:
    files.redirect_to = f"/redirect/{PAGE}"
    with pytest.raises(Unreachable, match="redirects"):
        fetch(f"{files.url}/redirect/{PAGE}", allow_private=True)
    assert sum(files.hits.values()) == module.MAX_REDIRECTS + 1


@pytest.mark.parametrize(
    ("fault", "message"),
    [("missing", "404"), ("huge", "too large"), ("cut", "cut off"), ("slow", "TimeoutError")],
)
def test_bad_downloads(files: FileServer, fault: str, message: str) -> None:
    with pytest.raises(Unreachable, match=message):
        fetch(f"{files.url}/{fault}/{PAGE}", allow_private=True, seconds=1)


def test_spaces_and_signatures_in_an_address(files: FileServer) -> None:
    fetch(f"{files.url}/a b.pdf?sig=a%2Fb+c==&x=1", allow_private=True)
    assert list(files.hits) == ["/a%20b.pdf"]


def test_file_name() -> None:
    assert file_name("https://h/a/scan%2001.pdf?token=secret") == "scan 01.pdf"
    assert file_name("https://h/") == "file"
    assert file_name("http://[") == "file"
    assert file_name("https://h/a%00b%0a.pdf") == "ab.pdf"


@pytest.mark.parametrize("start", [b"", b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n1;"])
def test_a_server_that_drips_bytes_is_cut_off(start: bytes) -> None:
    """Each byte starts a socket's own timeout again."""
    with socket.create_server(("127.0.0.1", 0)) as server:

        def drip() -> None:
            peer, _ = server.accept()
            with peer, suppress(OSError):
                peer.sendall(start or b"HTTP/1.1 200 OK\r\nX: ")
                for _ in range(100):
                    peer.sendall(b"a")
                    time.sleep(0.1)

        threading.Thread(target=drip, daemon=True).start()
        began = time.monotonic()
        with pytest.raises(Unreachable):
            fetch(f"http://127.0.0.1:{server.getsockname()[1]}/a", allow_private=True, seconds=0.5)
        assert time.monotonic() - began < 3
