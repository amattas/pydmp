"""Status scans over the fake panel (docs/protocol.md "Status queries"), output status, sensor reset and the
not-connected guard of every panel coroutine."""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import TYPE_CHECKING, Final

import pytest

from pydmp import DMPPanel
from pydmp.exceptions import (
    DMPCommandRejectedError,
    DMPConnectionError,
    DMPInvalidResponseError,
    DMPUnsupportedFirmwareError,
)
from pydmp.model.history import HistoryBuffer, HistoryWindow
from pydmp.model.output_options import OutputAssignments, OutputOptions
from pydmp.model.programming import ZoneType
from pydmp.model.snapshot import AreaInfo, Inventory, OutputInfo, SystemStatus, ZoneInfo
from pydmp.model.state import AreaState, OutputState, SystemItemState, ZoneState
from pydmp.panel.status import _AREA_WALK, _ZONE_PAGES
from pydmp.session.paging import ResendWalk, iter_cursor_pages, iter_resend_last
from pydmp.sync._adapter import _sync
from pydmp.testing import FakeArea, FakeOutput, FakeZone, Scenario
from pydmp.testing.obfuscation import render_user_row
from pydmp.testing.scenario import DEFAULT_PROFILES, TEST_USER
from pydmp.wire import registry
from pydmp.wire.pages.scans import decode_wa_page, decode_wb_page, decode_wq_page
from tests import history_rows as rows
from tests.fakes import CONNECT_FRAMES

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable

    from pydmp.model.snapshot import PanelSnapshot
    from pydmp.model.users import UserCode, UserProfile
    from pydmp.session.session import Session
    from pydmp.testing import FakePanel
    from pydmp.wire.pages.scans import ScanPage
    from tests.bench import PanelTarget


def _bodies(fake: FakePanel) -> list[bytes]:
    """Request bodies after ``connect()`` (login and identity read), without the ``@AAAAA`` header and CR."""
    return [request[6:-1] for request in fake.requests[CONNECT_FRAMES:]]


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
# Outputs ?WQ<sss>: 14 outputs in walk order (1-6, 450-474, 480-499, 500+, then doors), listed out of order
# so the order comes from the panel; 11 rows a page, so ?WQ001, ?WQ501 (its first row repeats 501) and
# ?WQD18 (only the repeated row: nothing new) end the walk (re-send-last paging is docs/protocol.md open
# item 4 **[bench]**; the fake encodes the same assumption, so this row does not close it).
_MANY_OUTPUTS = (
    FakeOutput("D17", "GATE", "S"),
    FakeOutput("001", "SIREN", "S"),
    FakeOutput("002"),
    FakeOutput("003", "STROBE", "P"),
    FakeOutput("004", "BELL", "T"),
    FakeOutput("005", "LIGHT", "W"),
    FakeOutput("006", "PANIC", "a"),
    FakeOutput("450", "", "t"),
    FakeOutput("451", "PORCH"),
    FakeOutput("480", "SHED"),
    FakeOutput("500", "LX 1"),
    FakeOutput("501", "LX 2", "S"),
    FakeOutput("D01", "FRONT DOOR"),
    FakeOutput("D18", "DOCK"),
)
# Outputs ?WQ<sss> sets no minimum rows a page ("0..11 rows"): 211 pages of the repeated row plus one new
# output each must still end the walk (re-send-last paging is docs/protocol.md open item 4 **[bench]**).
_SHORT_WQ_PAGES = tuple(
    (f"?WQ{n:03}", f"*WQ{n:03}O\x1e" + (f"{n + 1:03}O\x1e" if n < 211 else "") + "---") for n in range(1, 212)
)
# Outputs ?WQ<sss>: 12 rows on the first page, then a re-send answered with only the repeated row. Both
# walks re-send, yet no re-send page carries a new record, so the walk never shows a continuation page.
_ONE_PAGE_WQ = (
    ("?WQ001", "*WQ" + "".join(f"{n:03}O\x1e" for n in range(1, 13)) + "---"),
    ("?WQ012", "*WQ012O\x1e---"),
)
_WALK_ORDER = ("001", "002", "003", "004", "005", "006", "450", "451", "480", "500", "501", "D01", "D17", "D18")


type Read = Callable[[DMPPanel, FakePanel | None], Awaitable[None]]


def _users(*numbers: int) -> tuple[UserCode, ...]:
    return tuple(replace(TEST_USER, number=number, name=f"USER {number}") for number in numbers)


def _profiles(*numbers: int) -> tuple[UserProfile, ...]:
    return tuple(replace(DEFAULT_PROFILES[0], number=number, name=f"PROFILE {number}") for number in numbers)


# Profile 000 is always listed, as the all-zero record: "00" schedules, and each zero door byte is device 001 [F].
_PROFILE_ZERO = replace(
    DEFAULT_PROFILES[0],
    number=0,
    name="",
    arm_disarm_areas=(),
    access_areas=(),
    menu_options=(0, 0, 0, 0),
    schedules=(0,) * 8,
    private_doors=(1, 1, 1, 1),
)


def _reads(method: str, expected: tuple[object, ...]) -> Read:
    """A read that calls ``panel.<method>()`` and expects exactly ``expected``."""

    async def read(panel: DMPPanel, fake: FakePanel | None) -> None:
        del fake
        assert await getattr(panel, method)() == list(expected)

    return read


async def _has_test_user(panel: DMPPanel, fake: FakePanel | None) -> None:
    """The dedicated test user decodes to its programmed code and PIN (bench item 5; values never printed)."""
    if fake is None:
        number = int(os.environ["PYDMP_BENCH_TEST_USER"])
        code, pin = os.environ["PYDMP_BENCH_TEST_USER_CODE"], os.environ["PYDMP_BENCH_TEST_USER_PIN"]
    else:
        number, code, pin = TEST_USER.number, TEST_USER.code, TEST_USER.pin
    found = {user.number: (user.code, user.pin) for user in await panel.get_user_codes()}.get(number)
    matches = found == (code, pin)
    assert matches, "the test user is missing or decodes to other values"


# ?P=0000 scripted: one good row, then a row whose secret block is not hex (counted, number 5 still advances).
_SKIP_PAGE = (
    "*P=" + render_user_row(TEST_USER, level=213, account=1, key="ABCD1234") + "\x1e0005" + "Z" * 49 + "\x1e----"
)


# Programming pages, v213 fixed parts (docs/protocol.md "Programming pages"): ?ZL 98, ?Za 28, ?Zi 14, ?ZF 52.
def _zl_row(number: int, kind: str) -> str:
    return f"{number:03d}{kind}01" + "-" * 91 + f"ZONE {number}"


def _za_row(number: int) -> str:
    return f"{number:02d}" + "12345NBY000NNAN000060Y001N" + f"AREA {number}"


def _zi_row(number: int) -> str:
    return f"{number:03d}" + "--------" + "-NN" + f"OUT {number}"


# Zones of a 2-device panel across its slot gaps: 010 then 011, 014 then 021, 024 then (031: no slot) 500.
_GAPPED_ZONES: Final = (1, 10, 11, 14, 21, 24, 501)


def _zf_row(number: int) -> str:
    return f"{number:02d}" + "-" * 50 + f"DEVICE {number}"


# ?ZG 27 + name, ?ZK 78 (no name, no 0x1E), ?ZH 5-character cells, ?ZQ v213 83 (docs/protocol.md "Programming pages").
def _zg_row(number: int) -> str:
    return f"{number:03d}" + "001" + "000" * 7 + f"GROUP {number}"


def _zk_row(number: int) -> str:
    return f"{number:03d}" + "00012" + "05012345" + "1" + "4" + ("01" + "80000000" + "0" + "001" + "S") * 4


_ZH_CELLS = ("A2512", "A0000", "B0407", *("A0000",) * 17, "C0101", "A9999")  # slot 22: month 99, skipped
_ZQ_RECORD = "C015" + "001" + "000" * 16 + "6800" + "------" + "004005---006000007"


async def _output_options(panel: DMPPanel, fake: FakePanel | None) -> None:
    """The one ``?ZQ`` record: cutoff outputs 1 and 2, 15 minutes, heat saver 68, cool saver off."""
    del fake
    assignments = OutputAssignments(
        comm_fail="001", home_perimeter="004", all_away="005", carbon_monoxide="006", zone_monitor="007"
    )
    assert await panel.get_output_options() == OutputOptions(
        cutoff_outputs=(1, 2),
        cutoff_minutes=15,
        heat_saver_temperature=68,
        cool_saver_temperature=None,
        assignments=assignments,
    )


def _programming(method: str, numbers: tuple[int, ...], skipped: int = 0) -> Read:
    """A read that calls ``panel.<method>()`` and expects these record numbers and skipped count."""

    async def read(panel: DMPPanel, fake: FakePanel | None) -> None:
        del fake
        scan = await getattr(panel, method)()
        assert ([record.number for record in scan.records], scan.skipped) == (list(numbers), skipped)

    return read


_EVERY_PROGRAMMING_READ: Final[tuple[tuple[str, dict[str, int]], ...]] = (
    ("get_zone_programming", {}),
    ("get_zone_programming", {"zone": 5}),
    ("get_area_programming", {}),
    ("get_output_programming", {}),
    ("get_device_programming", {}),
    ("get_output_groups", {}),
    ("get_key_fobs", {}),
    ("get_holidays", {}),
    ("get_output_options", {}),
)


def _refused(*calls: tuple[str, dict[str, int]]) -> Read:
    """Reads that refuse the panel's firmware level before sending (the case's ``sent`` checks nothing went)."""

    async def read(panel: DMPPanel, fake: FakePanel | None) -> None:
        del fake
        for method, kwargs in calls:
            with pytest.raises(DMPUnsupportedFirmwareError):
                await getattr(panel, method)(**kwargs)

    return read


async def _zone_types(panel: DMPPanel, fake: FakePanel | None) -> None:
    """Zone 6's row has an unknown type code: skipped, absent, and its handle keeps no type."""
    await _programming("get_zone_programming", (1, 2, 3, 4), skipped=1)(panel, fake)
    assert [panel.zone(n).zone_type for n in (1, 4, 6)] == [ZoneType.NIGHT, ZoneType.FIRE, None]


# Get time / event history: five rows inside a 60-minute window (four fill the first ?EI page), one outside it.
_HISTORY = (rows.ALARM, rows.ARMED, rows.AGE_ZERO, rows.ESCAPED, rows.DOOR, rows.OLD)
_LAST_HOUR = HistoryWindow(older_minutes=60)
_BLANK_ACCOUNT = " " * 5 + rows.AGE_ZERO[5:]  # splits by its LLL, but an all-space account does not parse


def _history(window: HistoryWindow, count: int, expected: tuple[str, ...]) -> Read:
    """A read that calls ``get_event_history(window)``: the count and one replayed event per expected row."""

    async def read(panel: DMPPanel, fake: FakePanel | None) -> None:
        del fake
        history = await panel.get_event_history(window)
        events = [(event.account, event.minutes_ago, event.raw, event.is_replay) for event in history.events]
        account = rows.ACCOUNT.strip()
        assert (history.window, history.count, events) == (
            window,
            count,
            [(account, int(row[7:12]), row[12:], True) for row in expected],
        )

    return read


async def _holidays_other_half(panel: DMPPanel, fake: FakePanel | None) -> None:
    del fake
    with pytest.raises(DMPInvalidResponseError, match="other half"):
        await panel.get_holidays()


async def _users_raise_invalid(panel: DMPPanel, fake: FakePanel | None) -> None:
    del fake
    with pytest.raises(DMPInvalidResponseError):
        await panel.get_user_codes()


def _user_page(number: int) -> str:
    """A scripted ``*P=`` page holding only user ``number`` (the test user's fields)."""
    return "*P=" + render_user_row(replace(TEST_USER, number=number), level=213, account=1, key="ABCD1234") + "\x1e----"


def _as_dict(
    areas: tuple[FakeArea, ...], zones: tuple[FakeZone, ...], outputs: tuple[FakeOutput, ...]
) -> dict[str, object]:
    """``PanelSnapshot.to_dict()`` of the fake's areas, zones and outputs and its default ``?WS`` (all normal)."""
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
        "outputs": [
            {
                "selector": output.selector,
                "number": int(output.selector) if output.selector.isdigit() else None,
                "name": output.name,
                "state": output.state,
            }
            for output in outputs
        ],
        "system": dict.fromkeys(
            ("telephone_line_1", "ac_power", "battery", "tamper", "printer", "wireless", "telephone_line_2"), "N"
        ),
    }


def _zones(*zones: FakeZone) -> tuple[ZoneInfo, ...]:
    return tuple(ZoneInfo(number=zone.number, name=zone.name, state=ZoneState(zone.status)) for zone in zones)


def _outputs(*selectors: str) -> tuple[OutputInfo, ...]:
    """The scenario's outputs in the given order, as the panel reads them back."""
    by_selector = {output.selector: output for output in _MANY_OUTPUTS}
    return tuple(
        OutputInfo(
            selector=selector,
            number=int(selector) if selector.isdigit() else None,
            name=by_selector[selector].name,
            state=OutputState(by_selector[selector].state),
        )
        for selector in selectors
    )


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
    outputs: tuple[OutputInfo, ...] | None = None
    error: type[Exception] | None = None
    match: str = ""  # the error message
    as_dict: dict[str, object] | None = None  # snapshot.to_dict()
    sent: dict[str, tuple[str, ...]] = field(default_factory=dict)  # request root -> every body with it
    scripts: tuple[tuple[str, str], ...] = ()
    invariants: bool = False
    zone_first: int | None = None  # panel.zone(n), then get_zones() twice instead of refresh()
    system: SystemStatus | None = None
    inventory: Inventory | None = None  # refresh() and get_inventory() run concurrently
    delay: tuple[str, float] | None = None  # the fake answers requests with this prefix late
    timeout: float = 2.0  # the panel's (session default) reply timeout
    read: Read | None = None  # instead of refresh(): reads and asserts its own result
    warning: str | None = None  # the one WARNING the run must log
    outputs_first: bool = False  # get_outputs() instead of refresh()
    bench: bool = False  # run the bench setup precondition on the fake too; ``match`` expects it to fail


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


async def _assert_output_invariants(panel: DMPPanel, snapshot: PanelSnapshot, *, bench: bool) -> None:
    """Panel-agnostic facts of "Outputs ?WQ<sss>" (open item 4 **[bench]**: the re-send restart row), re-walking
    ``?WQ`` raw.

    Every walk re-sends: it ends on a page of exactly ``---`` or on a re-send page with nothing new, so a
    non-empty first page is always followed by ``?WQ<last selector>`` and the restart-row assertions run even
    when the panel lists one page. With
    ``bench`` the last assertion is a precondition on the bench panel's setup, not a panel-agnostic fact: a
    re-send page must carry a new record after its repeated row (the panel must list more than 11 outputs),
    so the walk shows a continuation page and the row can close open item 4. A re-send answered with only the
    repeated row proves the restart but never that the panel continues past it.
    """
    session = panel._session
    assert session is not None
    wq, resent = _Recorder(decode_wq_page), []

    def step(last: str) -> str:
        resent.append(last)
        return last

    # Every page that continues the walk adds one of the 999 + 96 selectors decode_wq_page accepts; + the end page.
    bound = 999 + 96 + 1
    walk = ResendWalk(key=lambda output: output.selector, step=step, decode=wq, max_pages=bound)
    walked = [
        output async for page in iter_resend_last(session, registry.OUTPUT_STATUS, 1, walk) for output in page.records
    ]
    pages = [decode_wq_page(payload) for payload in wq.payloads]
    selectors = [output.selector for output in snapshot.outputs]
    # ?WQ001 first, then each request re-sends the last selector of the page before it.
    assert resent == [page.records[-1].selector for page in pages[: len(resent)]]
    # ?WQ<last selector> restarts at that row (the duplicate first row): an empty or shifted page fails here
    # instead of silently cutting both walks short.
    for sent_selector, page in zip(resent, pages[1:], strict=True):
        assert page.records[:1], f"?WQ{sent_selector} answered an empty page"
        assert page.records[0].selector == sent_selector, f"?WQ{sent_selector} did not restart at {sent_selector}"
    assert len(pages) == len(resent) + 1 <= bound  # the walk ended within the bound
    assert len(selectors) == len(set(selectors))  # no selector repeats
    assert selectors == [output.selector for output in walked]
    assert all(isinstance(output.state, OutputState) for output in snapshot.outputs)
    # Bench setup: open item 4 closes only if a re-send page carried a new row after its repeated first row.
    assert not bench or any(page.records[1:] for page in pages[1:]), (
        "bench setup: list more than 11 outputs so a ?WQ re-send page carries a new record"
    )


async def _assert_scan_invariants(panel: DMPPanel, snapshot: PanelSnapshot, *, bench: bool) -> None:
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
    await _assert_output_invariants(panel, snapshot, bench=bench)


async def _check_invariants(panel: DMPPanel, snapshot: PanelSnapshot, *, bench: bool, refused: str) -> None:
    """Run the scan invariants; a non-empty ``refused`` expects the bench precondition to fail with it."""
    if not refused:
        await _assert_scan_invariants(panel, snapshot, bench=bench)
        return
    with pytest.raises(AssertionError, match=refused):
        await _assert_scan_invariants(panel, snapshot, bench=bench)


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


async def _refreshed(panel: DMPPanel, case: ScanCase) -> PanelSnapshot:
    """``refresh()``, alongside ``get_inventory()`` when the case expects an inventory."""
    if case.inventory is None:
        return await panel.refresh()
    snapshot, inventory = await asyncio.gather(panel.refresh(), panel.get_inventory())
    assert inventory == case.inventory
    return snapshot


async def _check_get_outputs(panel: DMPPanel, case: ScanCase) -> None:
    """``get_outputs()`` returns the live handles of exactly the outputs the walk listed, in walk order."""
    assert case.outputs is not None
    got = await panel.get_outputs()
    assert [(o.selector, o.name, o.state) for o in got] == [(i.selector, i.name, i.state) for i in case.outputs]
    assert all(panel.output(o.selector) is o for o in got)


async def _check_other_path(panel: DMPPanel, fake: FakePanel | None, case: ScanCase) -> bool:
    """Run the case's own ``read``, ``get_zones()`` or ``get_outputs()`` path, if it names one."""
    if case.read is not None:
        await case.read(panel, fake)
    elif case.zone_first is not None:
        assert fake is not None
        await _check_get_zones(panel, fake, case, case.zone_first)
    elif case.outputs_first:
        await _check_get_outputs(panel, case)
    else:
        return False
    return True


async def _check_refresh(panel: DMPPanel, fake: FakePanel | None, case: ScanCase) -> None:
    """Run ``refresh()`` once (or the case's own read path) and check what the case names."""
    if await _check_other_path(panel, fake, case):
        return
    if case.error is not None:
        with pytest.raises(case.error, match=case.match):
            await panel.refresh()
        assert (panel._last_snapshot, dict(panel.areas), dict(panel.zones), dict(panel.outputs)) == (None, {}, {}, {})
        return
    snapshot = await _refreshed(panel, case)
    assert panel._last_snapshot is snapshot
    if case.system is not None:
        assert snapshot.system == case.system
    if case.areas is not None:
        assert snapshot.areas == case.areas
    if case.zones is not None:
        assert snapshot.zones == case.zones
    if case.outputs is not None:
        assert snapshot.outputs == case.outputs
        # The live handles, keyed by selector, carry the read-back names and states.
        handles = {selector: (output.name, output.state) for selector, output in panel.outputs.items()}
        assert handles == {info.selector: (info.name, info.state) for info in case.outputs}
    if case.as_dict is not None:
        assert snapshot.to_dict() == case.as_dict
    if case.invariants:
        await _check_invariants(panel, snapshot, bench=fake is None or case.bench, refused=case.match)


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
                as_dict=_as_dict(_PAGED_AREAS, _PAGED_ZONES, Scenario().outputs),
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
            "get-zones-after-zone-n (hass-dmp cache: zone(n), then get_zones() and get_areas() at once share one "
            "?WA + ?WB scan, no ?WQ (1.x scope))",
            ScanCase(
                Scenario(),
                zones=_zones(*Scenario().zones),
                sent={"?WA": ("?WA01", "?WA03"), "?WB": ("?WB**Y001", "?WB", "?WB"), "?WQ": ()},
                zone_first=5,
            ),
        ),
        _scan(
            "outputs_multi_page (Outputs ?WQ<sss>: re-send the last selector, drop the repeat, stop when nothing new)",
            ScanCase(
                Scenario(outputs=_MANY_OUTPUTS),
                outputs=_outputs(*_WALK_ORDER),
                sent={"?WQ": ("?WQ001", "?WQ501", "?WQD18")},
            ),
        ),
        _scan(
            "outputs_short_pages (Outputs ?WQ<sss>: one new row a page still ends within the bound)",
            ScanCase(
                Scenario(),
                outputs=tuple(
                    OutputInfo(selector=f"{n:03}", number=n, name="", state=OutputState.OFF) for n in range(1, 212)
                ),
                sent={"?WQ": tuple(body for body, _ in _SHORT_WQ_PAGES)},
                scripts=_SHORT_WQ_PAGES,
            ),
        ),
        _scan(
            "outputs_none (Outputs ?WQ<sss>: no outputs, one empty page)",
            ScanCase(Scenario(outputs=()), outputs=(), sent={"?WQ": ("?WQ001",)}),
        ),
        _scan(
            "get_outputs-walk-order (Outputs ?WQ<sss>: get_outputs() returns the listed outputs in walk order)",
            ScanCase(
                Scenario(outputs=_MANY_OUTPUTS),
                outputs=_outputs(*_WALK_ORDER),
                sent={"?WQ": ("?WQ001", "?WQ501", "?WQD18")},
                outputs_first=True,
            ),
        ),
        _scan(
            "get_outputs-none (Outputs ?WQ<sss>: no outputs listed, get_outputs() is [], no 1-4 defaults)",
            ScanCase(Scenario(outputs=()), outputs=(), sent={"?WQ": ("?WQ001",)}, outputs_first=True),
        ),
        _scan(
            "outputs_refused (a refused ?WQ fails refresh(); nothing is kept)",
            ScanCase(
                Scenario(),
                error=DMPCommandRejectedError,
                match=r"output_status rejected by panel \(--\)",
                sent={"?WQ": ("?WQ001",)},
                scripts=(("?WQ001", "--"),),
            ),
        ),
        _scan(
            "system (System status ?WS: refresh() sends one ?WS after the scans; R is normal, - not used)",
            ScanCase(
                Scenario(system="-----TR-TN-T--"),
                system=SystemStatus(
                    ac_power=SystemItemState.TROUBLE,
                    battery=SystemItemState.NORMAL,
                    tamper=SystemItemState.TROUBLE,
                    printer=SystemItemState.NORMAL,
                    wireless=SystemItemState.TROUBLE,
                ),
                sent={"?WS": ("?WS",)},
            ),
        ),
        _scan(
            "inventory (Inventory ?WX: slow; its 60 s spec timeout beats the 0.1 s session default; status cursor)",
            ScanCase(
                # The areas and zones counts are the scenario's programmed areas and zones ("not capacity").
                Scenario(areas=_MANY_AREAS, zones=(), inventory=(25, 4, 7)),
                inventory=Inventory(areas=13, zones=0, users=25, unlabelled=(4, 7)),
                delay=("?WX", 0.2),
                timeout=0.1,
                sent={"?WX": ("?WX",), "?WS": ("?WS",)},
            ),
        ),
        _scan(
            "bench-invariants (Zones ?WB: *WB- end page; Areas ?WA<aa>: zoneless area listed; Outputs ?WQ<sss>: "
            "re-send restart row, open item 4; bench needs one zoneless area and more than 11 outputs)",
            ScanCase(
                Scenario(areas=_PAGED_AREAS, zones=_PAGED_ZONES, outputs=_MANY_OUTPUTS), invariants=True, bench=True
            ),
            pytest.mark.bench,
        ),
        _scan(
            "bench-precondition-one-page (Outputs ?WQ<sss>: 12 outputs on one page, then a re-send with only the "
            "repeated row; no re-send page carried a new record, so the bench precondition refuses the setup)",
            ScanCase(
                Scenario(areas=_PAGED_AREAS, zones=_PAGED_ZONES),
                match="bench setup",
                scripts=_ONE_PAGE_WQ * 2,
                invariants=True,
                bench=True,
            ),
        ),
        _scan(
            "users-pages (?P=<NNNN>: ?P=<last+1> until a page has no row; ---- is fill)",
            ScanCase(
                Scenario(users=_users(1, 2, 3, 10)),
                read=_reads("get_user_codes", _users(1, 2, 3, 10)),
                sent={"?P=": ("?P=0000", "?P=0003", "?P=0011")},
            ),
        ),
        _scan(
            "users-bound-9999 (?P=<NNNN>: last = 9999 ends the loop; ?P=10000 is never sent)",
            ScanCase(
                Scenario(users=_users(9998, 9999)),
                read=_reads("get_user_codes", _users(9998, 9999)),
                sent={"?P=": ("?P=0000",)},
            ),
        ),
        _scan(
            "profiles-bound-100 (?U<NNN>: profile 000 always listed; profile 100 read; last >= 100 ends the loop)",
            ScanCase(
                Scenario(profiles=_profiles(1, 99, 100)),
                read=_reads("get_user_profiles", (_PROFILE_ZERO, *_profiles(1, 99, 100))),
                sent={"?U": ("?U000", "?U002")},
            ),
        ),
        _scan(
            "users-skip-logged (a malformed row is skipped and counted in one WARNING without row text)",
            ScanCase(
                Scenario(),
                read=_reads("get_user_codes", (TEST_USER,)),
                sent={"?P=": ("?P=0000", "?P=0006")},
                scripts=(("?P=0000", _SKIP_PAGE),),
                warning="*P= scan skipped 1 malformed rows",
            ),
        ),
        _scan(
            "zones-programming (?Zl<NNN>: 2 rows a page, ?Zl<last+1>; a malformed row is counted, not returned)",
            ScanCase(
                Scenario(
                    programming={
                        "ZL": (*(_zl_row(n, "NT") for n in (1, 2, 3)), _zl_row(4, "FI"), _zl_row(6, "ZZ")),
                    }
                ),
                read=_zone_types,
                sent={"?Zl": ("?Zl001", "?Zl003", "?Zl005", "?Zl007", "?Zl500")},
                warning="*Zl scan skipped 1 malformed rows",
            ),
        ),
        _scan(
            "zones-programming-gaps (?Zl: the next number with a zone slot, 011 after 010, x1 after x4, then 500)",
            ScanCase(
                Scenario(device_count=2, programming={"ZL": tuple(_zl_row(n, "NT") for n in _GAPPED_ZONES)}),
                read=_programming("get_zone_programming", _GAPPED_ZONES),
                sent={"?Zl": ("?Zl001", "?Zl011", "?Zl021", "?Zl031", "?Zl500", "?Zl502")},
            ),
        ),
        _scan(
            "programming-firmware-90 (?Za: no layout below 100; refused with nothing sent)",
            ScanCase(Scenario(firmware=90), read=_refused(("get_area_programming", {})), sent={"?Z": ()}),
        ),
        _scan(
            "programming-firmware-613 (the 6xx line has its own layouts: every programming read refused, nothing sent)",
            ScanCase(Scenario(firmware=613), read=_refused(*_EVERY_PROGRAMMING_READ), sent={"?Z": ()}),
        ),
        _scan(
            "areas-programming (?Za<NN>: 6 rows a page, ?Za<last+1>)",
            ScanCase(
                Scenario(programming={"Za": tuple(_za_row(n) for n in range(1, 8))}),
                read=_programming("get_area_programming", tuple(range(1, 8))),
                sent={"?Za": ("?Za01", "?Za07", "?Za08")},
            ),
        ),
        _scan(
            "outputs-programming (?Zi<NNN>: re-send the last output; its row repeats and is dropped)",
            ScanCase(
                Scenario(programming={"Zi": tuple(_zi_row(n) for n in range(1, 6))}),
                read=_programming("get_output_programming", tuple(range(1, 6))),
                sent={"?Zi": ("?Zi001", "?Zi003", "?Zi005")},
            ),
        ),
        _scan(
            "outputs-programming-999 (?Zi: outputs 001-999 at 2 new rows a page walk past 200 pages)",
            ScanCase(
                Scenario(programming={"Zi": tuple(_zi_row(n) for n in range(1, 1000))}),
                read=_programming("get_output_programming", tuple(range(1, 1000))),
                sent={"?Zi": ("?Zi001", *(f"?Zi{n:03d}" for n in range(3, 1000, 2)))},
            ),
        ),
        _scan(
            "outputs-programming-malformed-last-row (?Zi: re-send the page's last row number, malformed or not)",
            ScanCase(
                Scenario(programming={"Zi": (_zi_row(1), _zi_row(2), "003SHORT", _zi_row(4), _zi_row(5))}),
                read=_programming("get_output_programming", (1, 2, 4, 5), skipped=1),
                sent={"?Zi": ("?Zi001", "?Zi003", "?Zi005")},
                warning="*Zi scan skipped 1 malformed rows",
            ),
        ),
        _scan(
            "outputs-programming-two-malformed-rows (?Zi: each malformed row counted once)",
            ScanCase(
                Scenario(programming={"Zi": (_zi_row(1), "002SHORT", "003SHORT", _zi_row(4), _zi_row(5))}),
                read=_programming("get_output_programming", (1, 4, 5), skipped=2),
                sent={"?Zi": ("?Zi001", "?Zi003", "?Zi005")},
            ),
        ),
        _scan(
            "outputs-programming-unnumbered-last-row (?Zi: a Dnn row cannot be re-sent, open item 7; the walk ends)",
            ScanCase(
                Scenario(programming={"Zi": (_zi_row(1), _zi_row(2), "D01" + _zi_row(1)[3:], _zi_row(4))}),
                read=_programming("get_output_programming", (1, 2), skipped=1),
                sent={"?Zi": ("?Zi001",)},
            ),
        ),
        _scan(
            "devices-programming (?ZF<NN>: 4 rows a page, ?ZF<last+1>; past the 8 dense devices, ?ZF17 for 17-96)",
            ScanCase(
                Scenario(programming={"ZF": tuple(_zf_row(n) for n in (*range(1, 9), 17))}),
                read=_programming("get_device_programming", (*range(1, 9), 17)),
                sent={"?ZF": ("?ZF01", "?ZF05", "?ZF09", "?ZF17", "?ZF18")},
            ),
        ),
        _scan(
            "devices-programming-17-96-only (?ZF: an empty dense range still reads devices 17-96; 96 ends it)",
            ScanCase(
                Scenario(programming={"ZF": (_zf_row(17), _zf_row(18), _zf_row(96))}),
                read=_programming("get_device_programming", (17, 18, 96)),
                sent={"?ZF": ("?ZF01", "?ZF17")},
            ),
        ),
        _scan(
            "users-pager-backwards (?P=<NNNN>: a page whose last row is before its start raises, never loops)",
            ScanCase(
                Scenario(),
                read=_users_raise_invalid,
                sent={"?P=": ("?P=0000", "?P=0006")},
                scripts=(("?P=0000", _user_page(5)), ("?P=0006", _user_page(1))),
            ),
        ),
        _scan(
            "output-groups-programming (?ZG<NNN>: ?ZG<last+1> until a page has no group)",
            ScanCase(
                Scenario(programming={"ZG": (_zg_row(1), _zg_row(2), _zg_row(5))}),
                read=_programming("get_output_groups", (1, 2, 5)),
                sent={"?ZG": ("?ZG001", "?ZG003", "?ZG006")},
            ),
        ),
        _scan(
            "key-fobs-programming (?ZK<NNN>: 2 fixed-width records a page, ?ZK<last+1>)",
            ScanCase(
                Scenario(programming={"ZK": (_zk_row(1), _zk_row(2), _zk_row(3))}),
                read=_programming("get_key_fobs", (1, 2, 3)),
                sent={"?ZK": ("?ZK001", "?ZK003", "?ZK004")},
            ),
        ),
        _scan(
            "holidays-programming (?ZH1 then ?ZH2: 40 slots; A0000 is empty, a bad date is counted)",
            ScanCase(
                Scenario(programming={"ZH": _ZH_CELLS}),
                read=_programming("get_holidays", (1, 3, 21), skipped=1),
                sent={"?ZH": ("?ZH1", "?ZH2")},
                warning="*ZH1 scan skipped 1 malformed rows",
            ),
        ),
        _scan(
            "holidays-other-half-raises (?ZH1 answered *ZH2: the reply echoes the request's half)",
            ScanCase(
                Scenario(),
                read=_holidays_other_half,
                sent={"?ZH": ("?ZH1",)},
                scripts=(("?ZH1", "*ZH2" + "A0000" * 20),),
            ),
        ),
        _scan(
            "holidays-below-100-refused (no ?ZH table below level 100; nothing is sent)",
            ScanCase(Scenario(firmware=90), read=_refused(("get_holidays", {})), sent={"?Z": ()}),
        ),
        _scan(
            "output-options-programming (?ZQ: one record)",
            ScanCase(Scenario(programming={"ZQ": (_ZQ_RECORD,)}), read=_output_options, sent={"?ZQ": ("?ZQ",)}),
        ),
        _scan(
            # [bench] open item 6: relies on a row aged 00000 being inside a window whose newer bound is 0.
            "history-two-pages (?EM window, then ?EI<last+1> until the index reaches the count)",
            ScanCase(
                Scenario(history_rows=_HISTORY),
                read=_history(_LAST_HOUR, 5, _HISTORY[:5]),
                sent={"?EM": ("?EMS0006000000",), "?EI": ("?EI00000", "?EI00004")},
            ),
        ),
        _scan(
            "history-door-buffer (?EM<m>: D reads the door-access buffer)",
            ScanCase(
                Scenario(door_history_rows=(rows.DOOR,)),
                read=_history(HistoryWindow(older_minutes=60, buffer=HistoryBuffer.DOOR_ACCESS), 1, (rows.DOOR,)),
                sent={"?EM": ("?EMD0006000000",), "?EI": ("?EI00000",)},
            ),
        ),
        _scan(
            "history-count-zero (an empty window sends no ?EI)",
            ScanCase(
                Scenario(history_rows=(rows.OLD,)),
                read=_history(_LAST_HOUR, 0, ()),
                sent={"?EM": ("?EMS0006000000",), "?EI": ()},
            ),
        ),
        _scan(
            # [bench] open item 6: relies on a row aged 00000 being inside a window whose newer bound is 0.
            "history-early-end (?EI: ----- = no rows ends the walk before the count)",
            ScanCase(
                Scenario(history_rows=_HISTORY[:3]),
                read=_history(_LAST_HOUR, 3, ()),
                sent={"?EI": ("?EI00000",)},
                scripts=(("?EI00000", "+EI-----"),),
            ),
        ),
        _scan(
            # [bench] open item 6: relies on a row aged 00000 being inside a window whose newer bound is 0.
            "history-bad-row-skipped (unsplittable or unparseable rows are skipped with one count-only WARNING;"
            " rows short of the count page on until the index reaches the count)",
            ScanCase(
                Scenario(history_rows=(rows.ALARM, _BLANK_ACCOUNT, rows.with_lll(rows.ARMED, "0x9"))),
                read=_history(_LAST_HOUR, 3, (rows.ALARM,)),
                sent={"?EI": ("?EI00000", "?EI00003")},
                warning="Event history read 1 of 3 events: unreadable rows skipped",
            ),
        ),
        _scan(
            "history-capped-at-count (a page with more rows than the ?EM count: only count rows are kept)",
            ScanCase(
                Scenario(history_rows=(rows.ALARM,)),
                read=_history(_LAST_HOUR, 1, (rows.ALARM,)),
                sent={"?EI": ("?EI00000",)},
                scripts=(("?EI00000", "+EI00000" + rows.ALARM + rows.ARMED + rows.AGE_ZERO),),
            ),
        ),
        _scan(
            # [bench] open item 6: relies on a row aged 00000 being inside a window whose newer bound is 0.
            "history-age-zero-is-replay (a history event aged 00000 is still a replay, never live state)",
            ScanCase(
                Scenario(history_rows=(rows.AGE_ZERO,)),
                read=_history(HistoryWindow(older_minutes=5), 1, (rows.AGE_ZERO,)),
                sent={"?EM": ("?EMS0000500000",), "?EI": ("?EI00000",)},
            ),
        ),
        _scan(
            "users-bench-test-user (bench item 5: the dedicated test user decodes to its programmed code and PIN)",
            ScanCase(Scenario(), read=_has_test_user),
            pytest.mark.bench,
        ),
    ],
    indirect=["panel_target"],
)
async def test_panel_scan(caplog: pytest.LogCaptureFixture, panel_target: PanelTarget, case: ScanCase) -> None:
    fake = panel_target.fake
    for prefix, reply in case.scripts:
        assert fake is not None
        fake.script(prefix, reply)
    if case.delay is not None:
        assert fake is not None
        fake.delay(*case.delay)
    panel = DMPPanel(port=panel_target.port, timeout=case.timeout)
    await panel.connect(panel_target.host, panel_target.account, panel_target.key)
    try:
        await _check_refresh(panel, fake, case)
    finally:
        await panel.disconnect()
    if fake is not None:
        sent = [body.decode() for body in _bodies(fake)]
        assert {root: tuple(body for body in sent if body.startswith(root)) for root in case.sent} == case.sent

    if case.warning is not None:
        warnings = [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING]
        assert warnings == [case.warning]
        assert "ZZZZ" not in caplog.text  # no row text reaches the log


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
@pytest.mark.parametrize(
    ("alias", "refused"),
    [
        pytest.param("update_status", None, id="update_status"),
        # hass-dmp reads no outputs: a failing ?WQ walk must not fail its area/zone update.
        pytest.param("update_status", "?WQ001", id="update_status-no-wq"),
        # Nor the system status refresh() adds (System status ?WS).
        pytest.param("update_status", "?WS", id="update_status-no-ws"),
    ],
)
async def test_deprecated_aliases(
    fake_panel: FakePanel, connected_panel: DMPPanel, alias: str, refused: str | None
) -> None:
    # update_status() keeps its 1.x contract (a coroutine returning None) and its 1.x scope (?WA + ?WB, no
    # ?WQ or ?WS), and leaves the area and zone handles exactly as refresh() does.
    if refused is not None:
        fake_panel.script(refused, "--")
    assert inspect.iscoroutinefunction(getattr(DMPPanel, alias))
    with pytest.raises(TypeError):  # a _sync copy would warn on the loop thread under the async name
        _sync(getattr(DMPPanel, alias))
    assert await getattr(connected_panel, alias)() is None
    after_alias = _entities(connected_panel)
    if refused is not None:
        assert [body for body in _bodies(fake_panel) if body[:3] in {b"?WQ", b"?WS"}] == []
        assert ({area[0] for area in after_alias[0]}, {zone[0] for zone in after_alias[1]}) == ({1, 2}, {1, 2, 3})
        return
    snapshot = await connected_panel.refresh()
    expected = (
        {(area.number, area.name, area.state) for area in snapshot.areas},
        {(zone.number, zone.name, zone.state) for zone in snapshot.zones},
    )
    assert after_alias == expected == _entities(connected_panel)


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


async def test_sensor_reset_wire_bytes(fake_panel: FakePanel, connected_panel: DMPPanel) -> None:
    # docs/protocol.md "Sensor reset !E001": the only E selector the panel may send.
    fake_panel.script("!E001", "+E")
    await connected_panel.sensor_reset()
    assert fake_panel.requests[CONNECT_FRAMES:] == (b"@    1!E001\r",)


# Every public coroutine of DMPPanel that talks to the panel, with call arguments. The others need no
# connection: connect, disconnect and stop_keepalive manage it; get_output creates a handle locally.
_IO_METHODS: dict[str, tuple[object, ...]] = {
    "refresh": (),
    "update_status": (),
    "get_areas": (),
    "get_area": (1,),
    "get_zones": (),
    "get_zone": (1,),
    "get_outputs": (),
    "get_system_status": (),
    "get_inventory": (),
    "start_keepalive": (),
    "arm_areas": ([1],),
    "disarm_areas": ([1],),
    "bypass_zone": (1,),
    "restore_zone": (1,),
    "set_output": (1, "S"),
    "silence_alarm": (),
    "sensor_reset": (),
    "get_user_codes": (),
    "get_user_profiles": (),
    "check_code": ("1234",),  # an empty cache is read first
    "door_access": (1,),
    "keypad_message": (1, "HI"),
    "get_clock": (),
    "get_event_history": (HistoryWindow(older_minutes=60),),
    "get_zone_programming": (),
    "get_area_programming": (),
    "get_output_programming": (),
    "get_device_programming": (),
    "get_output_groups": (),
    "get_key_fobs": (),
    "get_holidays": (),
    "get_output_options": (),
    "set_clock": (datetime.fromisoformat("2026-12-06T00:05:09"),),  # a valid wall time reaches the guard
    "write_user": (replace(TEST_USER, pin=""),),
    "delete_user": (1,),
    "write_profile": (DEFAULT_PROFILES[0],),
    "forgive_user": (1,),
}
_LOCAL_METHODS = frozenset(
    {
        "connect",
        "disconnect",
        "stop_keepalive",
        "get_output",
    }
)


def _io_coroutines() -> list[str]:
    public = {name for name, _ in inspect.getmembers(DMPPanel, inspect.iscoroutinefunction) if name[0] != "_"}
    return sorted(public - _LOCAL_METHODS)


@pytest.mark.filterwarnings("ignore::DeprecationWarning")  # the warning itself: test_deprecated_members_warn
@pytest.mark.parametrize("method", _io_coroutines())
@pytest.mark.usefixtures("rate_limit_off")
async def test_requires_connection(fake_panel: FakePanel, method: str) -> None:
    # The panel was connected and is now down, so only the method's own connection guard can
    # raise; nothing may reach the wire. The rows are every public panel coroutine: the args table
    # must name exactly those. Hazardous is allowed so the hazardous gate does not raise first.
    assert set(_IO_METHODS) == set(_io_coroutines())
    panel = DMPPanel(port=fake_panel.port, timeout=2.0, allow_hazardous=True)
    await panel.connect(fake_panel.host, fake_panel.scenario.account, fake_panel.scenario.key)
    await panel.disconnect()
    sent = fake_panel.requests
    with pytest.raises(DMPConnectionError):
        await getattr(panel, method)(*_IO_METHODS[method])
    assert fake_panel.requests == sent
