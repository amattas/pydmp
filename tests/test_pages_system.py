"""Version ``? ``, identity ``?ZX1``, system status ``?WS`` and inventory ``?WX`` replies (docs/protocol.md "Status
queries"), decoded from frames the fake panel's own framing builds."""

from __future__ import annotations

import dataclasses
from datetime import date, datetime
from typing import TYPE_CHECKING

import pytest

from pydmp.exceptions import DMPInvalidResponseError
from pydmp.model.snapshot import FirmwareLevel, Inventory, PanelIdentity, SystemStatus
from pydmp.model.state import SystemItemState
from pydmp.testing.frames import reply
from pydmp.wire.pages import system
from pydmp.wire.pages.system import (
    build_identity,
    decode_inventory,
    decode_system_status,
)
from pydmp.wire.replies import Data, decode_reply

if TYPE_CHECKING:
    from collections.abc import Callable

N, T = SystemItemState.NORMAL, SystemItemState.TROUBLE
VERSION_V213 = "* 213 X15012/17/21213 "  # Version "? ": the v213 sample
ZX1_C4 = "*ZX1000B9402C5A900035FE1"  # Identity "?ZX1": the C4 sample


def _data(body: str) -> Data:
    """Decode one reply body framed by ``pydmp.testing.frames`` (independent of ``pydmp.wire.framing``)."""
    decoded = decode_reply(reply("1", body)[1:-2])
    assert isinstance(decoded, Data)
    return decoded


def _identity(version: Data) -> PanelIdentity:
    """The identity from ``version`` and the C4 ``?ZX1`` sample."""
    return build_identity(version, _data(ZX1_C4))


def _identity_of(zx1: Data) -> PanelIdentity:
    """The identity from the v213 version sample and ``zx1``."""
    return build_identity(_data(VERSION_V213), zx1)


def _status(**items: SystemItemState | None) -> SystemStatus:
    return SystemStatus(**items)


def _em_header(data: Data) -> tuple[int, dict[str, object]]:
    """The ``?EM`` window count and the clock's fields (resolved by module attribute, so a red is one row)."""
    count, clock = system.decode_em_header(data)
    return count, dataclasses.asdict(clock)


@pytest.mark.parametrize(
    ("body", "decode", "expected"),
    [
        pytest.param(
            VERSION_V213,
            _identity,
            PanelIdentity(
                mac="000b9402c5a9",
                serial="00035FE1",
                model="X150",
                firmware_level=FirmwareLevel(213),
                build_date=date(2021, 12, 17),
            ),
            id="identity (Version ? v213 + Identity ?ZX1 C4 sample; MAC normalised to lowercase)",
        ),
        pytest.param(
            "*WS---N-NN-NN-N-N",
            decode_system_status,
            _status(
                telephone_line_1=N,
                ac_power=N,
                battery=N,
                tamper=N,
                printer=N,
                wireless=N,
                telephone_line_2=N,
            ),
            id="ws-all-normal (System status ?WS)",
        ),
        pytest.param(
            "*WS---T-RT-RT-R-T",
            decode_system_status,
            _status(
                telephone_line_1=T,
                ac_power=N,
                battery=T,
                tamper=N,
                printer=T,
                wireless=N,
                telephone_line_2=T,
            ),
            id="ws-trouble (System status ?WS: R reads as normal)",
        ),
        pytest.param(
            "*WS-----TN-TN-T--",
            decode_system_status,
            _status(
                telephone_line_1=None,
                ac_power=T,
                battery=N,
                tamper=T,
                printer=N,
                wireless=T,
                telephone_line_2=None,
            ),
            id="ws-not-used (System status ?WS: - is not used)",
        ),
        pytest.param(
            "*WX1020120025004000007",
            decode_inventory,
            Inventory(areas=2, zones=12, users=25, unlabelled=(4, 7)),
            id="wx-counts (Inventory ?WX: the last two counts are unlabelled)",
        ),
        pytest.param(
            "+EM00000143005120426605",
            _em_header,
            (0, {"local_time": datetime.fromisoformat("2026-12-04T14:30:05"), "weekday": 6, "offset_code": 5}),
            id="em-clock (Get time / event history ?EM ?EI: count 0, 24-hour HHMMSS, MMDDYY, w, zz)",
        ),
        pytest.param(
            "+EM00003143005120426605",
            _em_header,
            (3, {"local_time": datetime.fromisoformat("2026-12-04T14:30:05"), "weekday": 6, "offset_code": 5}),
            id="em-window (Get time / event history ?EM: the window's record count, then the clock)",
        ),
    ],
)
def test_decode_query_reply(body: str, decode: Callable[[Data], object], expected: object) -> None:
    assert decode(_data(body)) == expected


@pytest.mark.parametrize(
    ("body", "decode"),
    [
        pytest.param("*WS---N-NN-NN-N-", decode_system_status, id="ws-13-chars"),
        pytest.param("*WS---N-NX-NN-N-N", decode_system_status, id="ws-unknown-letter-at-battery"),
        pytest.param("*ZX1000B9402C5AZ00035FE1", _identity_of, id="zx1-non-hex-mac"),
        pytest.param("*ZX1000b9402c5a900035FE1", _identity_of, id="zx1-lowercase-mac (?ZX1 sends uppercase hex)"),
        pytest.param("* 213 X15013/45/21213 ", _identity, id="version-bad-date"),
        pytest.param("* 213 X15012-17-21213 ", _identity, id="version-date-not-mm-dd-yy"),
        pytest.param("*WX102012002500400000X", decode_inventory, id="wx-non-digit-count"),
        # Get time / event history ?EM ?EI: count(5) + HHMMSS + MMDDYY + w + zz is 20 characters.
        pytest.param("+EM0000014300512042660", _em_header, id="em-truncated-zz (Get time: 19-character payload)"),
        pytest.param("+EM00000143005130426605", _em_header, id="em-month-13 (Get time: MMDDYY)"),
        pytest.param("+EM00000143005120426805", _em_header, id="em-weekday-8 (Get time: w is 1-7)"),
        pytest.param("+EM00000143005120426605-", _em_header, id="em-trailing-fill (Get time: 21-character payload)"),
    ],
)
def test_malformed_query_reply_raises(body: str, decode: Callable[[Data], object]) -> None:
    # A malformed reply raises instead of yielding a value, and the message never carries the payload.
    data = _data(body)
    with pytest.raises(DMPInvalidResponseError) as raised:
        decode(data)
    assert data.payload not in str(raised.value)
