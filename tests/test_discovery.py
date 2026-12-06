"""SDDP discovery (docs/protocol.md "Discovery (SDDP)"): the datagram parser, active search and the listener."""

from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING

import pytest

from pydmp.discovery.scanner import discover
from pydmp.discovery.sddp import DiscoveredPanel, panel_from_message, parse_sddp
from pydmp.exceptions import DMPDiscoveryError

if TYPE_CHECKING:
    from collections.abc import Callable

    from pydmp.testing import FakeSddpPanel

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
        # Host is <prefix>-<MAC as 12 hex>: a datagram cut inside it carries a short MAC.
        pytest.param(NOTIFY[: NOTIFY.index(b"c5a9")], None, id="truncated-host-mac"),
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
    assert _discovered(datagram) == expected


LOOPBACK = "127.0.0.1"
OTHER_MAC = b"000b9402c5aa"


def _second_panel_reply(tran: bytes | None) -> bytes:
    """A second panel's 200 OK from the loopback fake's address, carrying ``tran`` (none when ``None``)."""
    reply = NOTIFY.replace(b"NOTIFY ALIVE SDDP/1.0", b"SDDP/1.0 200 OK").replace(PANEL_IP.encode(), LOOPBACK.encode())
    reply = reply.replace(MAC.encode(), OTHER_MAC)
    return reply if tran is None else reply.replace(b'c5aa"\r\n', b'c5aa"\r\nTran: ' + tran + b"\r\n")


@pytest.mark.parametrize(
    ("arrange", "bind", "expected"),
    [
        # Active search: the reply's source port is not the port the SEARCH went to; no source-port filter.
        pytest.param(lambda fake: None, "0.0.0.0", [_panel(host=LOOPBACK)], id="ignores-source-port"),
        # Tran is echoed when the request carried one: a reply with another Tran was not for our search.
        pytest.param(
            lambda fake: fake.script_reply(_second_panel_reply(b"1000000000")),
            "0.0.0.0",
            [_panel(host=LOOPBACK)],
            id="foreign-tran-dropped",
        ),
        pytest.param(
            lambda fake: fake.script_reply(_second_panel_reply(None)),
            "0.0.0.0",
            [_panel(host=LOOPBACK)],
            id="missing-tran-dropped",
        ),
        pytest.param(lambda fake: fake.script_reply(), "0.0.0.0", [_panel(host=LOOPBACK)], id="duplicate-replies"),
        pytest.param(lambda fake: fake.hold(), "0.0.0.0", [], id="silence"),
        # TEST-NET-1 is assigned to no local interface: bind fails.
        pytest.param(lambda fake: None, "192.0.2.1", DMPDiscoveryError, id="unbindable-bind"),
    ],
)
async def test_active_search_outcomes(
    fake_sddp: FakeSddpPanel,
    arrange: Callable[[FakeSddpPanel], None],
    bind: str,
    expected: list[DiscoveredPanel] | type[Exception],
) -> None:
    arrange(fake_sddp)
    started = time.monotonic()
    if isinstance(expected, type):
        with pytest.raises(expected):
            await discover(timeout=0.2, bind=bind, target=fake_sddp.address)
        assert fake_sddp.requests == ()
        return
    assert await discover(timeout=0.2, bind=bind, target=fake_sddp.address) == expected
    assert time.monotonic() - started < 0.2 + 0.5
    assert len(fake_sddp.requests) == 1
    assert re.fullmatch(rb"SEARCH dmp:security SDDP/1\.0\r\nTran: \d{1,9}\r\n", fake_sddp.requests[0])
    assert fake_sddp.address[1] not in fake_sddp.reply_ports
