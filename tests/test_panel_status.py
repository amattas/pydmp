"""Status scans over the fake panel (docs/protocol.md "Status queries"), output status, sensor reset and the
not-connected guard of every panel coroutine."""

from __future__ import annotations

import asyncio
import inspect
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

import pytest

from pydmp import DMPPanel
from pydmp.exceptions import DMPConnectionError, DMPInvalidResponseError
from pydmp.model.snapshot import AreaInfo, ZoneInfo
from pydmp.model.state import AreaState, ZoneState
from pydmp.panel.status import _AREA_WALK, _ZONE_PAGES
from pydmp.session.paging import iter_cursor_pages, iter_resend_last
from pydmp.sync._adapter import _sync
from pydmp.testing import FakeArea, FakeZone, Scenario
from pydmp.wire import registry
from pydmp.wire.pages.scans import decode_wa_page, decode_wb_page

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable

    from pydmp.model.snapshot import PanelSnapshot
    from pydmp.session.session import Session
    from pydmp.testing import FakePanel
    from pydmp.wire.pages.scans import ScanPage
    from tests.bench import PanelTarget


def _bodies(fake: FakePanel) -> list[bytes]:
    """Request bodies after the login, without the ``@AAAAA`` header and CR."""
    return [request[6:-1] for request in fake.requests[1:]]


# 13 areas of 2 zones each plus two 24-hour zones: every area starts a new ?WB page (Zones ?WB), so a
# complete scan needs 1 + 13 data pages and the end page, more than the 11 requests 1.x sent.
_MANY_AREAS = tuple(FakeArea(n, f"AREA {n}") for n in range(1, 14))
_MANY_ZONES = (
    FakeZone(501, "SMOKE", area=1, zone_type="FI"),
    FakeZone(502, "CO", area=1, zone_type="CO"),
    *(FakeZone(600 + 2 * n + k, f"Z{n}-{k}", area=n) for n in range(1, 14) for k in range(2)),
)
_UNUSED_ZONES = (
    FakeZone(1, "FRONT", status="X"),
    FakeZone(3, "HALL", status="-"),
    FakeZone(501, "SMOKE", zone_type="FI"),
)
_PAGE = "*WBL001NFRONT\x1e-"
# Zones ?WB: pages hold at most 11 records and about 144 bytes, so the worst case is one record per page: one
# page per zone (1-999) and per area header (1-32), the 24-hour phase start and the *WB- end page.
_WB_BOUND = 999 + 32 + 2
# Areas ?WA<aa>: 10 rows per page, then ?WA<last+1>; area 12 has no zones, so only ?WA lists it.
_PAGED_AREAS = (
    FakeArea(1, "MAIN"),
    FakeArea(2, "UP", armed=True, alarm=True),
    FakeArea(3, "SHOP", armed=True, burglary=True, schedule=True),
    *(FakeArea(n, f"AREA {n}") for n in range(4, 11)),
    FakeArea(11, "YARD", late=True),
    FakeArea(12, "EMPTY"),
)
_PAGED_ZONES = (FakeZone(1, "FRONT", area=1), FakeZone(2, "BACK", area=11))
_TOP_AREAS = tuple(FakeArea(n, f"AREA {n}") for n in range(22, 33))


def _as_dict(areas: tuple[FakeArea, ...], zones: tuple[FakeZone, ...]) -> dict[str, object]:
    """``PanelSnapshot.to_dict()`` of the fake's areas and zones: states as wire letters."""
    return {
        "areas": [
            {
                "number": area.number,
                "name": area.name,
                "state": "A" if area.armed else "D",
                "in_alarm": area.alarm,
                "in_schedule": area.schedule,
                "late": area.late,
            }
            for area in areas
        ],
        "zones": [{"number": zone.number, "name": zone.name, "state": zone.status} for zone in zones],
    }


def _zones(*zones: FakeZone) -> tuple[ZoneInfo, ...]:
    return tuple(ZoneInfo(number=zone.number, name=zone.name, state=ZoneState(zone.status)) for zone in zones)


def _areas(*areas: FakeArea) -> tuple[AreaInfo, ...]:
    return tuple(
        AreaInfo(
            number=area.number,
            name=area.name,
            state=AreaState.ARMED if area.armed else AreaState.DISARMED,
            in_alarm=area.alarm,
            in_schedule=area.schedule,
            late=area.late,
        )
        for area in areas
    )


@dataclass(frozen=True)
class ScanCase:
    """One status scan: the panel state, scripted replies, what ``refresh()`` returns and what was sent."""

    scenario: Scenario
    zones: tuple[ZoneInfo, ...] | None = None
    areas: tuple[AreaInfo, ...] | None = None
    error: type[Exception] | None = None
    match: str = ""  # the error message
    as_dict: dict[str, object] | None = None  # snapshot.to_dict()
    sent: dict[str, tuple[str, ...]] = field(default_factory=dict)  # request root -> every body with it
    scripts: tuple[tuple[str, str], ...] = ()
    invariants: bool = False
    zone_first: int | None = None  # panel.zone(n), then get_zones() twice instead of refresh()


def _scan(row_id: str, case: ScanCase, *marks: pytest.MarkDecorator) -> object:
    """One ``test_panel_scan`` row; the fake serves the case's scenario."""
    return pytest.param(case, case.scenario, id=row_id, marks=marks)


class _Recorder[T]:
    """A page decoder that also keeps every raw payload it decodes."""

    def __init__(self, decode: Callable[[str], ScanPage[T]]) -> None:
        self.decode = decode
        self.payloads: list[str] = []

    def __call__(self, payload: str) -> ScanPage[T]:
        self.payloads.append(payload)
        return self.decode(payload)


async def _assert_scan_invariants(panel: DMPPanel, snapshot: PanelSnapshot) -> None:
    """Facts of "Zones ?WB" and "Areas ?WA<aa>", re-reading both scans raw.

    The last assertion is a precondition on the bench panel's setup, not a panel-agnostic fact: the panel must
    have one area without zones (or with 24-hour zones only).
    """
    session = panel._session
    assert session is not None
    wa, wb = _Recorder(decode_wa_page), _Recorder(decode_wb_page)
    [_ async for _ in iter_resend_last(session, registry.AREA_STATUS, 1, replace(_AREA_WALK, decode=wa))]
    seed, cont = registry.ZONE_SCAN_START.build(start=1), registry.ZONE_SCAN_NEXT.build()
    [_ async for _ in iter_cursor_pages(session, seed, cont, max_pages=_ZONE_PAGES, decode=wb)]
    records = [record for payload in wb.payloads for record in payload.split("\x1e")[:-1]]
    headers = {int(record[1:4]) for record in records if record[:1] == "A"}
    numbers = [zone.number for zone in snapshot.zones]
    listed = {area.number for area in snapshot.areas}
    assert wb.payloads[-1] == "-"  # *WB- ends ?WB
    assert wa.payloads[-1] == "--" or max(listed) == 32  # *WA-- ends ?WA; area 32 ends it without ?WA33
    assert len(numbers) == len(set(numbers))  # no zone number repeats
    assert headers <= listed  # every ?WB header area is a ?WA area
    assert listed - headers  # bench setup: the zoneless area is in ?WA, never a ?WB header


async def _check_get_zones(panel: DMPPanel, fake: FakePanel, case: ScanCase, number: int) -> None:
    """``get_zones()`` and ``get_areas()`` at once after ``zone(number)`` scan once, list only the scanned zones
    and then answer from cache."""
    assert case.zones is not None
    created = panel.zone(number)
    zones, _ = await asyncio.gather(panel.get_zones(), panel.get_areas())
    assert [(zone.number, zone.name, zone.state) for zone in zones] == [
        (zone.number, zone.name, zone.state) for zone in case.zones
    ]
    sent = len(fake.requests)
    assert await panel.get_zones() == zones
    assert len(fake.requests) == sent
    assert panel.zone(number) is created


async def _check_refresh(panel: DMPPanel, fake: FakePanel | None, case: ScanCase) -> None:
    """Run ``refresh()`` once (or the case's ``get_zones()`` path) and check what the case names."""
    if case.zone_first is not None:
        assert fake is not None
        await _check_get_zones(panel, fake, case, case.zone_first)
        return
    if case.error is not None:
        with pytest.raises(case.error, match=case.match):
            await panel.refresh()
        assert (panel._last_snapshot, dict(panel.areas), dict(panel.zones)) == (None, {}, {})
        return
    snapshot = await panel.refresh()
    assert panel._last_snapshot is snapshot
    if case.areas is not None:
        assert snapshot.areas == case.areas
    if case.zones is not None:
        assert snapshot.zones == case.zones
    if case.as_dict is not None:
        assert snapshot.to_dict() == case.as_dict
    if case.invariants:
        await _assert_scan_invariants(panel, snapshot)


@pytest.mark.parametrize(
    ("case", "panel_target"),
    [
        _scan(
            "zones-multi-page (Zones ?WB: a new area starts a new page; only *WB- ends the scan)",
            ScanCase(
                Scenario(areas=_MANY_AREAS, zones=_MANY_ZONES),
                zones=_zones(*_MANY_ZONES),
                sent={"?WB": ("?WB**Y001", *("?WB",) * 14)},
            ),
        ),
        _scan(
            "zones-unused-24h (Zones ?WB: 24-hour zones first; - is the fourth state)",
            ScanCase(
                Scenario(areas=(FakeArea(1, "MAIN"),), zones=_UNUSED_ZONES),
                zones=_zones(_UNUSED_ZONES[2], _UNUSED_ZONES[0], _UNUSED_ZONES[1]),
                sent={"?WB": ("?WB**Y001", "?WB", "?WB")},
            ),
        ),
        _scan(
            "zones-bound (1033 ?WB pages without *WB- raise; nothing is kept)",
            ScanCase(
                Scenario(),
                error=DMPInvalidResponseError,
                match=f"did not end within {_WB_BOUND} pages",
                sent={"?WB": ("?WB**Y001", *("?WB",) * (_WB_BOUND - 1))},
                scripts=(("?WB", _PAGE),) * (_WB_BOUND + 1),
            ),
        ),
        _scan(
            "areas-paged (Areas ?WA<aa>: ?WA<last+1> until *WA--; flags; zoneless area listed)",
            ScanCase(
                Scenario(areas=_PAGED_AREAS, zones=_PAGED_ZONES),
                areas=_areas(*_PAGED_AREAS),
                zones=_zones(*_PAGED_ZONES),
                as_dict=_as_dict(_PAGED_AREAS, _PAGED_ZONES),
                sent={"?WA": ("?WA01", "?WA11", "?WA13")},
            ),
        ),
        _scan(
            "areas-malformed-page (Areas ?WA<aa>: a page of bad rows is not *WA--; ?WA<last aa+1> goes on)",
            ScanCase(
                Scenario(areas=_PAGED_AREAS, zones=_PAGED_ZONES),
                areas=_areas(*_PAGED_AREAS[10:]),
                sent={"?WA": ("?WA01", "?WA11", "?WA13")},
                scripts=(("?WA01", "*WA" + "".join(f"{n:02d}Q---BAD\x1e" for n in range(1, 11)) + "--"),),
            ),
        ),
        _scan(
            "areas-unreadable-page (Areas ?WA<aa>: no row gives an aa to resume from, so the walk raises)",
            ScanCase(
                Scenario(),
                error=DMPInvalidResponseError,
                match="no readable row",
                sent={"?WA": ("?WA01",)},
                scripts=(("?WA01", "*WA0xN---BAD\x1e--"),),
            ),
        ),
        _scan(
            "areas-repeated-row (a row repeated on one page is listed once)",
            ScanCase(
                Scenario(areas=_PAGED_AREAS, zones=_PAGED_ZONES),
                areas=(*_areas(FakeArea(5, "A")), *_areas(*_PAGED_AREAS[5:])),
                sent={"?WA": ("?WA01", "?WA06", "?WA13")},
                scripts=(("?WA01", "*WA05N---A\x1e05N---A\x1e--"),),
            ),
        ),
        _scan(
            "areas-trailing-bad-row (Areas ?WA<aa>: ?WA<last+1> steps past a page's last readable aa, read once)",
            ScanCase(
                Scenario(areas=_PAGED_AREAS, zones=_PAGED_ZONES),
                areas=_areas(*_PAGED_AREAS[:11]),
                sent={"?WA": ("?WA01", "?WA11", "?WA13")},
                scripts=(("?WA11", "*WA11N--YYARD\x1e12Q---BAD\x1e--"),),
            ),
        ),
        _scan(
            "areas-duplicate-page (Areas ?WA<aa>: only *WA-- ends the walk; a page of already-listed rows raises)",
            ScanCase(
                Scenario(),
                error=DMPInvalidResponseError,
                match="repeated already-listed records",
                sent={"?WA": ("?WA01", "?WA02")},
                scripts=(("?WA01", "*WA01N---A\x1e--"), ("?WA02", "*WA01N---A\x1e--")),
            ),
        ),
        _scan(
            "areas-no-advance (Areas ?WA<aa> is stateless: a step back to the request just sent raises at once)",
            ScanCase(
                Scenario(),
                error=DMPInvalidResponseError,
                match="did not advance past 2",
                sent={"?WA": ("?WA01", "?WA02")},
                scripts=(("?WA01", "*WA01N---A\x1e--"), ("?WA02", "*WA01Q---BAD\x1e--")),
            ),
        ),
        _scan(
            "areas-bound (33 ?WA pages without *WA-- raise; nothing is kept)",
            ScanCase(
                Scenario(),
                error=DMPInvalidResponseError,
                match="did not end within 33 pages",
                sent={"?WA": ("?WA01", *("?WA06", "?WA04") * 16)},
                scripts=(
                    ("?WA", "*WA05N---A\x1e--"),
                    *(("?WA", "*WA03Q---BAD\x1e--"), ("?WA", "*WA05Q---BAD\x1e--")) * 16,
                ),
            ),
        ),
        _scan(
            "areas-stop-at-32 (Areas ?WA<aa>: aa is 01-32, so ?WA33 is never sent)",
            ScanCase(
                Scenario(areas=_TOP_AREAS, zones=()),
                areas=_areas(*_TOP_AREAS),
                zones=(),
                sent={"?WA": ("?WA01", "?WA32"), "?WB": ("?WB**Y001",)},
            ),
        ),
        _scan(
            "get-zones-after-zone-n (hass-dmp cache: zone(n), then get_zones() and get_areas() at once share one scan)",
            ScanCase(
                Scenario(),
                zones=_zones(*Scenario().zones),
                sent={"?WA": ("?WA01", "?WA03"), "?WB": ("?WB**Y001", "?WB", "?WB")},
                zone_first=5,
            ),
        ),
        _scan(
            "bench-invariants (Zones ?WB: *WB- end page; Areas ?WA<aa>: zoneless area listed; needs one zoneless area)",
            ScanCase(Scenario(areas=_PAGED_AREAS, zones=_PAGED_ZONES), invariants=True),
            pytest.mark.bench,
        ),
    ],
    indirect=["panel_target"],
)
async def test_panel_scan(panel_target: PanelTarget, case: ScanCase) -> None:
    fake = panel_target.fake
    for prefix, reply in case.scripts:
        assert fake is not None
        fake.script(prefix, reply)
    panel = DMPPanel(port=panel_target.port, timeout=2.0)
    await panel.connect(panel_target.host, panel_target.account, panel_target.key)
    try:
        await _check_refresh(panel, fake, case)
    finally:
        await panel.disconnect()
    if fake is not None:
        sent = [body.decode() for body in _bodies(fake)]
        assert {root: tuple(body for body in sent if body.startswith(root)) for root in case.sent} == case.sent


def _mixed_cursor_scan(session: Session) -> AsyncIterator[object]:
    seed, cont = registry.OUTPUT_STATUS.build(output=1), registry.ZONE_SCAN_NEXT.build()
    return iter_cursor_pages(session, seed, cont, max_pages=2, decode=decode_wb_page)


def _fieldless_walk(session: Session) -> AsyncIterator[object]:
    return iter_resend_last(session, registry.ZONE_SCAN_NEXT, 1, _AREA_WALK)


@pytest.mark.parametrize(
    "scan",
    [
        pytest.param(_mixed_cursor_scan, id="cursor-scan-needs-one-cursor-group"),
        pytest.param(_fieldless_walk, id="resend-walk-needs-one-field"),
    ],
)
async def test_paging_rejects_misbuilt_scan(
    fake_panel: FakePanel, connected_panel: DMPPanel, scan: Callable[[Session], AsyncIterator[object]]
) -> None:
    sent = fake_panel.requests
    assert connected_panel._session is not None
    with pytest.raises(ValueError, match="needs"):
        [_ async for _ in scan(connected_panel._session)]
    assert fake_panel.requests == sent


async def test_resend_last_walk_repeats_after_a_new_row(fake_panel: FakePanel, connected_panel: DMPPanel) -> None:
    """A re-send-last walk (``?WQ<last selector>``) may repeat a request after a new row: the repeat's page
    holds only that row, so it ends the walk; only a repeat from a page without a new row raises."""
    walk = replace(_AREA_WALK, step=lambda last: last, end_on_repeat=True)
    fake_panel.script("?WA01", "*WA01N---A\x1e--")
    fake_panel.script("?WA01", "*WA01N---A\x1e--")
    assert connected_panel._session is not None
    pages = [page async for page in iter_resend_last(connected_panel._session, registry.AREA_STATUS, 1, walk)]
    assert [len(page.records) for page in pages] == [1, 0]
    assert [body.decode() for body in _bodies(fake_panel)] == ["?WA01", "?WA01"]


async def _identity(panel: DMPPanel) -> None:
    assert panel.zone(5) is panel.zone(5)
    assert panel.area(2) is panel.area(2)
    assert panel.output(3) is panel.output(3)


async def _read_only_mapping(panel: DMPPanel) -> None:
    await panel.refresh()
    with pytest.raises(TypeError):
        panel.zones[9] = panel.zone(1)  # type: ignore[index]


async def _in_place_update(panel: DMPPanel) -> None:
    await panel.refresh()
    zone, area, before = panel.zone(1), panel.area(1), panel.zones
    panel.zone(9)  # get-or-create after the proxy was taken
    await panel.refresh()
    assert (panel.zone(1), panel.area(1)) == (zone, area)
    assert (zone.state, area.state) == (ZoneState.NORMAL, AreaState.DISARMED)
    assert (sorted(before), len(before), sorted(panel.zones)) == ([1, 2, 3], 3, [1, 2, 3, 9])


@pytest.mark.parametrize(
    "check",
    [
        pytest.param(_identity, id="identity"),
        pytest.param(_read_only_mapping, id="read-only-mapping"),
        pytest.param(_in_place_update, id="in-place-update"),
    ],
)
async def test_registry_identity(connected_panel: DMPPanel, check: Callable[[DMPPanel], Awaitable[None]]) -> None:
    # hass-dmp keeps entity references: one live instance per number, updated in place; the mappings are
    # read-only and copy-on-write, so a proxy a reader already holds never changes size.
    await check(connected_panel)


def _entities(panel: DMPPanel) -> tuple[set[tuple[int, str, str | None]], set[tuple[int, str, str | None]]]:
    areas: set[tuple[int, str, str | None]] = {(area.number, area.name, area.state) for area in panel.areas.values()}
    return areas, {(zone.number, zone.name, zone.state) for zone in panel.zones.values()}


@pytest.mark.filterwarnings("ignore::DeprecationWarning")  # the warning itself: test_deprecated_members_warn
@pytest.mark.parametrize("alias", ["update_status"])
async def test_deprecated_aliases(connected_panel: DMPPanel, alias: str) -> None:
    # update_status() keeps its 1.x contract (a coroutine returning None) and leaves the live handles
    # exactly as refresh() does.
    assert inspect.iscoroutinefunction(getattr(DMPPanel, alias))
    with pytest.raises(TypeError):  # a _sync copy would warn on the loop thread under the async name
        _sync(getattr(DMPPanel, alias))
    assert await getattr(connected_panel, alias)() is None
    after_alias = _entities(connected_panel)
    snapshot = await connected_panel.refresh()
    expected = (
        {(area.number, area.name, area.state) for area in snapshot.areas},
        {(zone.number, zone.name, zone.state) for zone in snapshot.zones},
    )
    assert after_alias == expected == _entities(connected_panel)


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
    assert set(connected_panel.outputs) == {1}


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
    await connected_panel.refresh()
    assert set(connected_panel.zones) == {1}  # areas come from ?WA


async def test_update_output_status_command_sequence(fake_panel: FakePanel, connected_panel: DMPPanel) -> None:
    await connected_panel.update_output_status()
    # Outputs ?WQ<sss>: stateless, there is no bare ?WQ continuation (resend paging is [bench], open
    # item 4, and arrives later).
    assert _bodies(fake_panel) == [b"?WQ001"]


async def test_sensor_reset_wire_bytes(fake_panel: FakePanel, connected_panel: DMPPanel) -> None:
    # docs/protocol.md "Sensor reset !E001": the only E selector the panel may send.
    fake_panel.script("!E001", "+E")
    await connected_panel.sensor_reset()
    assert fake_panel.requests[1:] == (b"@    1!E001\r",)


# Every public coroutine of DMPPanel that talks to the panel, with call arguments. The others need no
# connection: connect, disconnect and stop_keepalive manage it; get_output(s) create handles locally;
# check_code answers from its cache and reads a failed refresh as "not found".
_IO_METHODS: dict[str, tuple[object, ...]] = {
    "refresh": (),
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
    public = {name for name, _ in inspect.getmembers(DMPPanel, inspect.iscoroutinefunction) if name[0] != "_"}
    return sorted(public - _LOCAL_METHODS)


@pytest.mark.filterwarnings("ignore::DeprecationWarning")  # the warning itself: test_deprecated_members_warn
@pytest.mark.parametrize("method", _io_coroutines())
async def test_requires_connection(fake_panel: FakePanel, connected_panel: DMPPanel, method: str) -> None:
    # The panel was connected and is now down, so only the method's own connection guard can
    # raise; nothing may reach the wire. The rows are every public panel coroutine: the args table
    # must name exactly those.
    assert set(_IO_METHODS) == set(_io_coroutines())
    await connected_panel.disconnect()
    sent = fake_panel.requests
    with pytest.raises(DMPConnectionError):
        await getattr(connected_panel, method)(*_IO_METHODS[method])
    assert fake_panel.requests == sent
