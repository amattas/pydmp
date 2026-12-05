"""Status/zone/area/output-status update paths, plus command-sequence
and not-connected edge cases from the panel test cluster."""

from __future__ import annotations

import inspect
from typing import TYPE_CHECKING

import pytest

from pydmp.exceptions import DMPConnectionError

if TYPE_CHECKING:
    from pydmp import DMPPanel
    from pydmp.testing import FakePanel


def _bodies(fake: FakePanel) -> list[bytes]:
    """Request bodies after the login, without the ``@AAAAA`` header and CR."""
    return [request[6:-1] for request in fake.requests[1:]]


async def test_update_status_merges_areas_and_zones_across_frames(
    connected_panel: DMPPanel,
) -> None:
    # The default scenario's ?WB scan spans two data pages (one per area) before *WB-: the
    # areas and zones of every page are merged.
    await connected_panel.update_status()

    areas = await connected_panel.get_areas()
    zones = await connected_panel.get_zones()
    assert [(a.number, a.name, a.state) for a in areas] == [
        (1, "PERIMETER", "D"),
        (2, "INTERIOR", "D"),
    ]
    assert [(z.number, z.name) for z in zones] == [
        (1, "FRONT DOOR"),
        (2, "BACK DOOR"),
        (3, "HALL MOTION"),
    ]


@pytest.mark.parametrize(
    ("mode", "expected_state", "extra"),
    [
        ("T", "TP", ""),
        ("P", "PL", ""),
        ("O", "OF", ""),
        ("S", "ON", ""),
        ("W", "MO", ""),
        ("A", "MO", ""),
        ("a", "MO", ""),
        ("t", "MO", ""),
        # A selector that is not three ASCII digits (latin-1 superscript two) is skipped.
        pytest.param("S", "ON", "0\xb22SODD\x1e", id="non-ASCII selector skipped"),
        # Output 000 does not exist: a panel row naming it is skipped, not a caller's parameter error.
        pytest.param("S", "ON", "000SZERO\x1e", id="selector 000 skipped"),
    ],
)
async def test_update_output_status_maps_modes(
    fake_panel: FakePanel,
    connected_panel: DMPPanel,
    *,
    mode: str,
    expected_state: str,
    extra: str,
) -> None:
    fake_panel.script("?WQ001", f"*WQ001{mode}O1\x1e{extra}---")
    await connected_panel.update_output_status()
    o1 = await connected_panel.get_output(1)
    assert o1._state == expected_state
    assert set(connected_panel._outputs) == {1}


@pytest.mark.parametrize(
    "row",
    [
        pytest.param("L1x1NBAD", id="non-digit zone"),
        pytest.param("L\xb2\xb2\xb2NBAD", id="non-ASCII zone"),
        pytest.param("L000NBAD", id="zone 000"),
        pytest.param("A000DBAD", id="area 000"),
        pytest.param("A 33DBAD", id="area 33"),
    ],
)
async def test_update_status_skips_malformed_numbers(
    fake_panel: FakePanel, connected_panel: DMPPanel, row: str
) -> None:
    # A *WB number that is not ASCII digits in range is a bad panel row: it is skipped, never raised
    # as a bare ValueError or as the caller's DMPInvalidParameterError.
    fake_panel.script("?WB**Y001", f"*WBA001DHOUSE\x1eL001NFRONT\x1e{row}\x1e-")
    await connected_panel.update_status()
    assert (set(connected_panel._areas), set(connected_panel._zones)) == ({1}, {1})


async def test_update_status_command_sequence(
    fake_panel: FakePanel, connected_panel: DMPPanel
) -> None:
    await connected_panel.update_status()
    # Zones ?WB: the seed, then bare ?WB until the end page *WB- (the scenario's two area pages, then
    # *WB-); nothing is sent after the end page.
    assert _bodies(fake_panel) == [b"?WB**Y001", b"?WB", b"?WB"]


async def test_update_output_status_command_sequence(
    fake_panel: FakePanel, connected_panel: DMPPanel
) -> None:
    await connected_panel.update_output_status()
    # Outputs ?WQ<sss>: stateless, there is no bare ?WQ continuation (resend paging arrives later).
    assert _bodies(fake_panel) == [b"?WQ001"]


async def test_sensor_reset_wire_bytes(
    fake_panel: FakePanel, connected_panel: DMPPanel
) -> None:
    # docs/protocol.md "Sensor reset !E001": the only E selector the panel may send.
    fake_panel.script("!E001", "+E")
    await connected_panel.sensor_reset()
    assert fake_panel.requests[1:] == (b"@    1!E001\r",)


# Every public coroutine of DMPPanel that talks to the panel, with call arguments. The others need no
# connection: connect, disconnect and stop_keepalive manage it; get_output(s) create handles locally;
# check_code answers from its cache and reads a failed refresh as "not found".
_IO_METHODS: dict[str, tuple[object, ...]] = {
    "update_status": (),
    "get_areas": (),
    "get_area": (1,),
    "get_zones": (),
    "get_zone": (1,),
    "update_output_status": (),
    "start_keepalive": (),
    "arm_areas": ([1],),
    "disarm_areas": ([1],),
    "bypass_zone": (1,),
    "restore_zone": (1,),
    "set_output": (1, "S"),
    "sensor_reset": (),
    "get_user_codes": (),
    "get_user_profiles": (),
}
_LOCAL_METHODS = frozenset(
    {
        "connect",
        "disconnect",
        "stop_keepalive",
        "get_outputs",
        "get_output",
        "check_code",
    }
)


def _io_coroutines() -> list[str]:
    from pydmp import DMPPanel

    public = {
        name
        for name, _ in inspect.getmembers(DMPPanel, inspect.iscoroutinefunction)
        if name[0] != "_"
    }
    return sorted(public - _LOCAL_METHODS)


@pytest.mark.parametrize("method", _io_coroutines())
async def test_requires_connection(
    fake_panel: FakePanel, connected_panel: DMPPanel, method: str
) -> None:
    # The panel was connected and is now down, so only the method's own connection guard can
    # raise; nothing may reach the wire. The rows are every public panel coroutine: the args table
    # must name exactly those.
    assert set(_IO_METHODS) == set(_io_coroutines())
    await connected_panel.disconnect()
    sent = fake_panel.requests
    with pytest.raises(DMPConnectionError):
        await getattr(connected_panel, method)(*_IO_METHODS[method])
    assert fake_panel.requests == sent
