"""SDDP discovery (docs/protocol.md "Discovery (SDDP)"): the datagram parser, active search and the listener."""

from __future__ import annotations

import asyncio
import dataclasses
import itertools
import logging
import re
import socket
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

import pytest

from pydmp import DMPPanelSync, discover_sync
from pydmp.discovery import SDDP_GROUP, SDDP_PORT
from pydmp.discovery.listener import SddpListener
from pydmp.discovery.scanner import _collect, discover
from pydmp.discovery.sddp import (
    MAX_PANELS,
    ChangeKind,
    DiscoveredPanel,
    DiscoveryChange,
    build_search,
    panel_from_message,
    parse_sddp,
)
from pydmp.exceptions import DMPDiscoveryError
from tests.fakes import ManualClock

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from pydmp.testing import FakeSddpPanel
    from tests.bench import PanelTarget

PANEL_IP = "192.168.1.50"
MAC = "000b9402c5a9"
# Discovery (SDDP) "Advertisement": the reference sample, CRLF line ends, no blank line, the MAC filled in.
NOTIFY = (
    b"NOTIFY ALIVE SDDP/1.0\r\n"
    b'From: "192.168.1.50:1902"\r\n'
    b'Host: "xr150-000b9402c5a9"\r\n'
    b"Max-Age: 90\r\n"
    b'Type: "dmp:security:XR150"\r\n'
    b'Primary-Proxy: "security"\r\n'
    b'Proxies: "security"\r\n'
    b'Manufacturer: "DMP"\r\n'
    b'Model: "XR150"\r\n'
    b'Driver: "dmp_security_panel.c4z"\r\n'
)


def _panel(*, host: str = PANEL_IP, max_age: int = 90, model: str = "XR150") -> DiscoveredPanel:
    return DiscoveredPanel(
        host=host,
        mac=MAC,
        model=model,
        sddp_type=f"dmp:security:{model}",
        max_age=max_age,
        last_seen=5.0,
    )


def _discovered(datagram: bytes) -> DiscoveredPanel | None:
    msg = parse_sddp(datagram)
    return None if msg is None else panel_from_message(msg, source=PANEL_IP, seen_at=5.0)


@pytest.mark.parametrize(
    ("datagram", "expected"),
    [
        pytest.param(NOTIFY, _panel(), id="notify-sample"),
        # Tolerant parser: header names are case-insensitive.
        pytest.param(
            NOTIFY.replace(b"Host:", b"HOST:").replace(b"Manufacturer:", b"manufacturer:"),
            _panel(),
            id="lower-case-names",
        ),
        # Quoting: "All values are double-quoted except Tran, Max-Age, Timeout"; bare and quoted both accepted.
        pytest.param(
            NOTIFY.replace(b'"DMP"', b"DMP").replace(b"Max-Age: 90", b'Max-Age: "90"'),
            _panel(),
            id="quoted-and-bare-values",
        ),
        pytest.param(NOTIFY.replace(b"\r\n", b"\n"), _panel(), id="lf-only"),
        # "no blank line or body follows": a blank line that does follow is ignored.
        pytest.param(NOTIFY + b"\r\n", _panel(), id="trailing-blank-line"),
        # Active search reply: SDDP/1.0 200 OK + the same headers, Tran echoed (bare) after Host.
        pytest.param(
            NOTIFY.replace(b"NOTIFY ALIVE SDDP/1.0", b"SDDP/1.0 200 OK").replace(b'c5a9"\r\n', b'c5a9"\r\nTran: 7\r\n'),
            _panel(),
            id="ok-with-tran",
        ),
        # MAC case in Host is [bench]: upper-case hex is normalised to PanelIdentity.mac's lower case.
        pytest.param(
            NOTIFY.replace(MAC.encode(), MAC.upper().encode()),
            _panel(),
            id="upper-case-mac",
        ),
        pytest.param(NOTIFY.replace(b'"DMP"', b'"ACME"'), None, id="non-dmp-manufacturer"),
        # Type must be dmp:security or start with dmp:security: (prefix ending at a colon).
        pytest.param(
            NOTIFY.replace(b"dmp:security:XR150", b"c4:light:dimmer"),
            None,
            id="foreign-type",
        ),
        # "Datagrams over 512 bytes are dropped."
        pytest.param(NOTIFY + b"X-Pad: " + b"a" * (512 - len(NOTIFY)), None, id="oversize-512"),
        # Host is <prefix>-<MAC as 12 hex>; every other header is intact, so only Host can reject these.
        pytest.param(NOTIFY.replace(b"-000b9402c5a9", b"-000b9402c5"), None, id="short-host-mac"),
        pytest.param(NOTIFY.replace(b"-000b9402c5a9", b"-000b9402c5zz"), None, id="non-hex-host-mac"),
        pytest.param(NOTIFY.replace(b"xr150-", b"xr 150-"), None, id="non-alnum-host-prefix"),
        # Type is shown to users: an escape or other control byte (terminal injection) drops the datagram.
        pytest.param(
            NOTIFY.replace(b"dmp:security:XR150", b"dmp:security:\x1b]0;x\x07XR150"),
            None,
            id="type-control-chars-dropped",
        ),
        pytest.param(
            NOTIFY.replace(b"Max-Age: 90\r\n", b"Max-Age 90\r\n"),
            None,
            id="colon-less-line",
        ),
        pytest.param(
            NOTIFY.replace(b"Max-Age: 90", b"Max-Age: 999999"),
            _panel(max_age=1800),
            id="max-age-capped",
        ),
        # From is the panel IP: a sender that disagrees with it is dropped (host never comes from a header).
        pytest.param(
            NOTIFY.replace(b"192.168.1.50:1902", b"10.0.0.9:1902"),
            None,
            id="from-mismatch-dropped",
        ),
    ],
)
def test_parse_sddp(datagram: bytes, expected: DiscoveredPanel | None) -> None:
    found = _discovered(datagram)
    # Every field, max_age included: equality leaves it out.
    assert (found and dataclasses.astuple(found)) == (expected and dataclasses.astuple(expected))


LOOPBACK = "127.0.0.1"
OTHER_MAC = b"000b9402c5aa"


def _second_panel_reply(tran: bytes | None) -> bytes:
    """A second panel's 200 OK from the loopback fake's address, carrying ``tran`` (none when ``None``)."""
    reply = NOTIFY.replace(b"NOTIFY ALIVE SDDP/1.0", b"SDDP/1.0 200 OK").replace(PANEL_IP.encode(), LOOPBACK.encode())
    reply = reply.replace(MAC.encode(), OTHER_MAC)
    return reply if tran is None else reply.replace(b'c5aa"\r\n', b'c5aa"\r\nTran: ' + tran + b"\r\n")


class _Search(NamedTuple):
    """The ``discover()`` arguments a row varies besides ``target``."""

    bind: str = LOOPBACK
    timeout: float = 0.2


@pytest.mark.parametrize(
    ("arrange", "search", "expected"),
    [
        # Active search: the reply's source port is not the port the SEARCH went to; no source-port filter.
        pytest.param(lambda _: None, _Search(), [_panel(host=LOOPBACK)], id="ignores-source-port"),
        # Tran is echoed when the request carried one: a reply with another Tran was not for our search.
        pytest.param(
            lambda fake: fake.script_reply(_second_panel_reply(b"1000000000")),
            _Search(),
            [_panel(host=LOOPBACK)],
            id="foreign-tran-dropped",
        ),
        pytest.param(
            lambda fake: fake.script_reply(_second_panel_reply(None)),
            _Search(),
            [_panel(host=LOOPBACK)],
            id="missing-tran-dropped",
        ),
        pytest.param(lambda fake: fake.script_reply(), _Search(), [_panel(host=LOOPBACK)], id="duplicate-replies"),
        pytest.param(lambda fake: fake.hold(), _Search(), [], id="silence"),
        # Error rows give the DMPDiscoveryError message. TEST-NET-1 is assigned to no local interface.
        pytest.param(lambda _: None, _Search("192.0.2.1"), r"192\.0\.2\.1 failed", id="unbindable-bind"),
        # arrange returns the target when it is not the fake's address: an IPv4 address and a port 1-65535
        # (a name would block the loop on DNS).
        pytest.param(lambda _: (LOOPBACK, 70000), _Search(), r"target port 70000", id="target-port-out-of-range"),
        pytest.param(
            lambda _: ("localhost", 1902), _Search(), r"target 'localhost' is not an IPv4", id="target-not-ipv4"
        ),
        # Strict parsing: inet_aton accepts trailing text, and bind() would hand the whole string to the
        # resolver, a blocking lookup on the event loop.
        pytest.param(
            lambda _: None,
            _Search("127.0.0.1 evil.invalid"),
            r"bind '127\.0\.0\.1 evil\.invalid' is not an IPv4 address",
            id="bind-trailing-text",
        ),
        # A NaN deadline never fires: the search would hang with its socket open.
        pytest.param(
            lambda _: None, _Search(timeout=float("nan")), r"timeout nan is not a finite number", id="timeout-nan"
        ),
    ],
)
async def test_active_search_outcomes(
    fake_sddp: FakeSddpPanel,
    arrange: Callable[[FakeSddpPanel], tuple[str, int] | None],
    search: _Search,
    expected: list[DiscoveredPanel] | str,
) -> None:
    target = arrange(fake_sddp) or fake_sddp.address
    started = time.monotonic()
    if isinstance(expected, str):
        with pytest.raises(DMPDiscoveryError, match=expected):
            async with asyncio.timeout(1.0):  # refused up front, never a hang
                await discover(timeout=search.timeout, bind=search.bind, target=target)
        with pytest.raises(DMPDiscoveryError, match=expected):  # the blocking form refuses the same way
            discover_sync(timeout=search.timeout, bind=search.bind, target=target)
        assert fake_sddp.requests == ()
        return
    assert await discover(timeout=search.timeout, bind=search.bind, target=target) == expected
    assert time.monotonic() - started < search.timeout + 0.5
    assert len(fake_sddp.requests) == 1
    assert re.fullmatch(rb"SEARCH dmp:security SDDP/1\.0\r\nTran: \d{1,9}\r\n", fake_sddp.requests[0])
    assert fake_sddp.address[1] not in fake_sddp.reply_ports


async def test_search_drops_a_mac_answered_from_two_hosts() -> None:
    # SDDP is unauthenticated: a second host answering for a MAC (a late forged reply) must not replace the
    # panel's address, so the MAC is left out of the result instead of the last reply winning.
    def reply(source: str, mac: bytes) -> tuple[bytes, str]:
        ok = NOTIFY.replace(b"NOTIFY ALIVE SDDP/1.0", b"SDDP/1.0 200 OK").replace(b"Max-Age", b"Tran: 7\r\nMax-Age")
        return ok.replace(PANEL_IP.encode(), source.encode()).replace(MAC.encode(), mac), source

    replies: asyncio.Queue[tuple[bytes, str]] = asyncio.Queue()
    for datagram in (reply("10.0.0.5", MAC.encode()), reply("10.0.0.6", MAC.encode()), reply("10.0.0.7", OTHER_MAC)):
        replies.put_nowait(datagram)
    assert [(found.host, found.mac) for found in await _collect(replies, "7", 0.05)] == [
        ("10.0.0.7", OTHER_MAC.decode())
    ]


async def _next(listener: SddpListener) -> DiscoveryChange:
    async with asyncio.timeout(1.0):
        return await anext(listener)


async def _until(predicate: Callable[[], bool]) -> None:
    async with asyncio.timeout(1.0):
        while not predicate():  # noqa: ASYNC110 - polls the listener task's state under a deadline
            await asyncio.sleep(0.005)


type Script = Callable[[SddpListener, FakeSddpPanel, ManualClock], Awaitable[list[object]]]


async def _expires_without_traffic(listener: SddpListener, fake: FakeSddpPanel, clock: ManualClock) -> list[object]:
    fake.notify(listener.address)
    joined = await _next(listener)
    clock.advance(91)  # past Max-Age 90; no datagram follows
    return [joined, await _next(listener), dict(listener.panels)]


async def _refresh(listener: SddpListener, fake: FakeSddpPanel, clock: ManualClock) -> list[object]:
    fake.notify(listener.address)
    joined = await _next(listener)
    clock.advance(60)  # the panel re-sends at 2/3 of Max-Age
    fake.notify(listener.address)
    await _until(lambda: listener.panels[MAC].last_seen == 60)
    clock.advance(31)  # past the first announcement's deadline (90)
    await asyncio.sleep(0.05)
    present = MAC in listener.panels
    clock.advance(60)  # past the refreshed deadline (150)
    return [joined, present, await _next(listener)]


async def _changed(listener: SddpListener, fake: FakeSddpPanel, clock: ManualClock) -> list[object]:
    del clock
    fake.notify(listener.address)
    joined = await _next(listener)
    fake.notify(listener.address, model="XR550")
    return [joined, await _next(listener)]


async def _max_age_only(listener: SddpListener, fake: FakeSddpPanel, clock: ManualClock) -> list[object]:
    del clock
    fake.notify(listener.address)
    joined = await _next(listener)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as other:
        other.sendto(_loopback_notify(MAC).replace(b"Max-Age: 90", b"Max-Age: 60"), listener.address)
    fake.notify(listener.address, model="XR550")  # the next change, so a CHANGED for Max-Age alone would show
    return [joined, await _next(listener)]


async def _garbage_ignored(listener: SddpListener, fake: FakeSddpPanel, clock: ManualClock) -> list[object]:
    del clock
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as other:
        other.sendto(b"\xffNOTIFY ALIVE", listener.address)
        other.sendto(NOTIFY, listener.address)  # From names 192.168.1.50, not the sender
    fake.notify(listener.address)
    return [await _next(listener)]


async def _exit_cancelled(listener: SddpListener, fake: FakeSddpPanel, clock: ManualClock) -> list[object]:
    del fake, clock
    waiting = asyncio.ensure_future(_next(listener))
    await asyncio.sleep(0)  # the consumer waits in __anext__
    closing = asyncio.ensure_future(listener.__aexit__(None, None, None))
    await asyncio.sleep(0)  # __aexit__ waits for the tracking task to end
    closing.cancel()  # e.g. an unload under a timeout
    await asyncio.wait([closing])
    woken = await asyncio.gather(waiting, return_exceptions=True)
    return [closing.cancelled(), [type(result) for result in woken]]


async def _reenter(listener: SddpListener, fake: FakeSddpPanel, clock: ManualClock) -> list[object]:
    del clock
    with pytest.raises(RuntimeError, match="already open"):
        await listener.__aenter__()
    fake.notify(listener.address)
    first = await _next(listener)
    consumer = asyncio.ensure_future(_drain(listener))  # a background consumer waiting across the restart
    await asyncio.sleep(0)
    await listener.__aexit__(None, None, None)
    await listener.__aenter__()  # a fresh session: no stale panels, changes or end of iteration
    stale = dict(listener.panels)
    fake.notify(listener.address)
    return [first, stale, await _next(listener), await consumer]


async def _drain(listener: SddpListener) -> list[DiscoveryChange]:
    async with asyncio.timeout(1.0):
        return [change async for change in listener]


async def _enter_twice_at_once(listener: SddpListener, fake: FakeSddpPanel, clock: ManualClock) -> list[object]:
    del fake, clock
    await listener.__aexit__(None, None, None)
    entered = await asyncio.gather(listener.__aenter__(), listener.__aenter__(), return_exceptions=True)
    return [result is listener or type(result) for result in entered]


async def _clock_fails(listener: SddpListener, fake: FakeSddpPanel, clock: ManualClock) -> list[object]:
    clock.fail = RuntimeError("clock broke")  # the next expiry wait fails, as a broken injected Clock would
    fake.notify(listener.address)
    joined = await _next(listener)
    with pytest.raises(StopAsyncIteration):  # the iteration ends instead of hanging
        await _next(listener)
    return [joined]


_LOOP_PANEL = _panel(host=LOOPBACK)


@pytest.mark.parametrize(
    ("script", "expected"),
    [
        # "No OFFLINE or IDENTIFY is ever sent": Max-Age expiry, driven by the clock alone, is the only removal.
        pytest.param(
            _expires_without_traffic,
            [DiscoveryChange(ChangeKind.JOINED, _LOOP_PANEL), DiscoveryChange(ChangeKind.EXPIRED, _LOOP_PANEL), {}],
            id="expires-without-traffic",
        ),
        pytest.param(
            _refresh,
            [DiscoveryChange(ChangeKind.JOINED, _LOOP_PANEL), True, DiscoveryChange(ChangeKind.EXPIRED, _LOOP_PANEL)],
            id="refresh",
        ),
        pytest.param(
            _changed,
            [
                DiscoveryChange(ChangeKind.JOINED, _LOOP_PANEL),
                DiscoveryChange(ChangeKind.CHANGED, _panel(host=LOOPBACK, model="XR550")),
            ],
            id="changed",
        ),
        # CHANGED is a different host, model or type; a new Max-Age alone is a refresh.
        pytest.param(
            _max_age_only,
            [
                DiscoveryChange(ChangeKind.JOINED, _LOOP_PANEL),
                DiscoveryChange(ChangeKind.CHANGED, _panel(host=LOOPBACK, model="XR550")),
            ],
            id="max-age-only-refresh",
        ),
        pytest.param(_garbage_ignored, [DiscoveryChange(ChangeKind.JOINED, _LOOP_PANEL)], id="garbage-ignored"),
        # A cancelled exit still closes the socket and ends a waiting consumer's iteration.
        pytest.param(_exit_cancelled, [True, [StopAsyncIteration]], id="exit-cancelled"),
        # A consumer waiting across exit and re-entry ends; the new session still yields its changes.
        pytest.param(
            _reenter,
            [DiscoveryChange(ChangeKind.JOINED, _LOOP_PANEL), {}, DiscoveryChange(ChangeKind.JOINED, _LOOP_PANEL), []],
            id="reenter",
        ),
        pytest.param(_enter_twice_at_once, [True, RuntimeError], id="enter-twice-at-once"),
        # A failing tracking task (here the injected clock) ends the iteration rather than hanging it.
        pytest.param(_clock_fails, [DiscoveryChange(ChangeKind.JOINED, _LOOP_PANEL)], id="clock-fails"),
    ],
)
async def test_listener_changes(fake_sddp: FakeSddpPanel, script: Script, expected: list[object]) -> None:
    clock = ManualClock(gated=True)
    async with SddpListener(bind=LOOPBACK, port=0, group=None, clock=clock) as listener:
        assert await script(listener, fake_sddp, clock) == expected
    with pytest.raises(StopAsyncIteration):
        await _next(listener)


def _loopback_notify(mac: str, *, model: bytes = b"XR150") -> bytes:
    """The reference ``NOTIFY`` from the loopback address, for ``mac``."""
    return (
        NOTIFY.replace(PANEL_IP.encode(), LOOPBACK.encode())
        .replace(MAC.encode(), mac.encode())
        .replace(b"XR150", model)
        .replace(b"xr150", model.lower())
    )


async def test_listener_table_full_warns_once(caplog: pytest.LogCaptureFixture) -> None:
    # A full table is logged once per listener, not once per refresh of a tracked panel (untrusted UDP).
    macs = [f"{n:012x}" for n in range(MAX_PANELS + 1)]
    async with SddpListener(bind=LOOPBACK, port=0, group=None, clock=ManualClock(gated=True)) as listener:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
            for mac in macs:
                sender.sendto(_loopback_notify(mac), listener.address)
            for _ in range(3):
                sender.sendto(_loopback_notify(macs[0]), listener.address)
            sender.sendto(_loopback_notify(macs[0], model=b"XR550"), listener.address)
        kinds = [(await _next(listener)).kind for _ in range(MAX_PANELS + 1)]
    assert kinds == [ChangeKind.JOINED] * MAX_PANELS + [ChangeKind.CHANGED]
    assert [r.levelno for r in caplog.records if "table full" in r.getMessage()] == [logging.WARNING]


@pytest.mark.parametrize(
    ("bind", "port", "group", "match"),
    [
        pytest.param(LOOPBACK, 70000, None, r"bind 127\.0\.0\.1:70000", id="port-out-of-range"),
        # Addresses are strict dotted IPv4, checked before any socket call: a host name is refused, not resolved
        # by a blocking lookup on the event loop, and BSD shorthand is refused as discover() refuses it.
        pytest.param("localhost", 0, None, r"bind 'localhost' is not an IPv4 address", id="host-name"),
        pytest.param("127.1", 0, None, r"bind '127\.1' is not an IPv4 address", id="bind-shorthand"),
        pytest.param(LOOPBACK, 0, "localhost", r"group 'localhost' is not an IPv4 address", id="group-host-name"),
    ],
)
async def test_listener_bad_bind(bind: str, port: int, group: str | None, match: str) -> None:
    with pytest.raises(DMPDiscoveryError, match=match):
        async with SddpListener(bind=bind, port=port, group=group):
            pass


async def test_group_listener_ignores_unicast() -> None:
    # Bound to the group (POSIX), the listener hears only datagrams sent to the group: a unicast NOTIFY from
    # a routed host, or on another interface, never reaches it.
    async with SddpListener(bind=LOOPBACK, port=0, clock=ManualClock(gated=True)) as listener:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
            sender.sendto(_loopback_notify(MAC), (LOOPBACK, listener.address[1]))
        await asyncio.sleep(0.1)
        assert dict(listener.panels) == {}
        if sys.platform == "linux":  # IP_MULTICAST_ALL (49) off: no group joined by another socket on the host
            transport = listener._transport
            assert transport is not None
            assert transport.get_extra_info("socket").getsockopt(socket.IPPROTO_IP, 49) == 0


_EVIDENCE = Path(__file__).resolve().parents[1] / "panel" / "validation" / "bench" / "sddp"
type _Captured = list[tuple[float, str, bytes]]


def _capture(seconds: float, *, search_to: tuple[str, int] | None) -> _Captured:
    """Raw datagrams for ``seconds``: a SEARCH sent to ``search_to``, or (``None``) the group joined on 1902."""
    captured: _Captured = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        if search_to is None:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("", SDDP_PORT))
            membership = socket.inet_aton(SDDP_GROUP) + socket.inet_aton("0.0.0.0")  # noqa: S104 - any interface
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, membership)
        else:
            sock.bind(("", 0))
            sock.sendto(build_search("1"), search_to)
        deadline = time.monotonic() + seconds
        while (left := deadline - time.monotonic()) > 0:
            sock.settimeout(left)
            try:
                data, (source, port) = sock.recvfrom(2048)
            except TimeoutError:
                break
            captured.append((time.monotonic(), f"{source}:{port}", data))
    return captured


def _record(row: str, captured: _Captured) -> None:
    """Keep the raw datagrams with their times as bench evidence (gitignored ``panel/``)."""
    _EVIDENCE.mkdir(parents=True, exist_ok=True)
    (_EVIDENCE / f"{row}.txt").write_text("".join(f"{at:.3f} {source} {data!r}\n" for at, source, data in captured))


@pytest.mark.bench
@pytest.mark.parametrize("row", ["search-matches-identity", "notify-interval", "unicast-search"])
def test_bench_sddp_capture(panel_target: PanelTarget, row: str) -> None:
    # Discovery (SDDP) "Needs a capture [bench]": the Type an XR150 sends, MAC case in Host, the re-send
    # interval, and whether a unicast SEARCH is answered. Run on the panel's L2 segment (host networking).
    if panel_target.fake is not None:
        pytest.skip("bench item 9: needs --bench and the XR150 on this network segment")
    host = panel_target.host
    if row == "notify-interval":
        captured = _capture(150, search_to=None)
        _record(row, captured)
        sent = [at for at, source, data in captured if source.startswith(f"{host}:") and data.startswith(b"NOTIFY")]
        assert len(sent) >= 2
        assert all(50 <= later - earlier <= 70 for earlier, later in itertools.pairwise(sent))
        return
    captured = _capture(5, search_to=(SDDP_GROUP if row == "search-matches-identity" else host, SDDP_PORT))
    _record(row, captured)
    assert all(source.startswith(f"{host}:") for _, source, _ in captured)
    if row == "search-matches-identity":
        with DMPPanelSync(port=panel_target.port) as panel:
            panel.connect(host, panel_target.account, panel_target.key)
            mac = panel.identity.mac
        assert [found.host for found in discover_sync(timeout=5) if found.mac == mac] == [host]
