"""SDDP discovery (docs/protocol.md "Discovery (SDDP)"): the datagram parser, active search and the listener."""

from __future__ import annotations

import pytest

from pydmp.discovery.sddp import DiscoveredPanel, panel_from_message, parse_sddp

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


def _panel(*, max_age: int = 90) -> DiscoveredPanel:
    return DiscoveredPanel(
        host=PANEL_IP,
        mac=MAC,
        model="XR150",
        sddp_type="dmp:security:XR150",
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
