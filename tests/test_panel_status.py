"""Status scans over the fake panel (docs/protocol.md "Status queries"), output status, sensor reset and the
not-connected guard of every panel coroutine."""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import TYPE_CHECKING

import pytest

from pydmp import DMPPanel
from pydmp.exceptions import DMPCommandRejectedError, DMPConnectionError, DMPInvalidResponseError
from pydmp.model.history import HistoryBuffer, HistoryWindow
from pydmp.model.output_options import OutputAssignments, OutputOptions
from pydmp.model.programming import ZoneType
from pydmp.model.snapshot import AreaInfo, Inventory, OutputInfo, SystemStatus, ZoneInfo
from pydmp.model.state import AreaState, OutputState, SystemItemState, ZoneState
from pydmp.sync._adapter import _sync
from pydmp.testing import FakeArea, FakeOutput, FakeZone, Scenario
from pydmp.testing.obfuscation import render_user_row
from pydmp.testing.scenario import DEFAULT_PROFILES, TEST_USER
from tests import history_rows as rows
from tests.fakes import CONNECT_FRAMES

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from pydmp.model.snapshot import PanelSnapshot
    from pydmp.model.users import UserCode, UserProfile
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
# ?WQD18 (only the repeated row: nothing new) end the walk.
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
_WALK_ORDER = ("001", "002", "003", "004", "005", "006", "450", "451", "480", "500", "501", "D01", "D17", "D18")


type Read = Callable[[DMPPanel, FakePanel | None], Awaitable[None]]


def _users(*numbers: int) -> tuple[UserCode, ...]:
    return tuple(replace(TEST_USER, number=number, name=f"USER {number}") for number in numbers)


def _profiles(*numbers: int) -> tuple[UserProfile, ...]:
    return tuple(replace(DEFAULT_PROFILES[0], number=number, name=f"PROFILE {number}") for number in numbers)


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
    match: str | None = None  # the error message pattern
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


async def _assert_output_invariants(panel: DMPPanel, snapshot: PanelSnapshot) -> None:
    """Panel-agnostic facts of "Outputs ?WQ<sss>" (bench item 4), re-walking ``?WQ`` raw."""
    from pydmp.session.paging import ResendWalk, iter_resend_last
    from pydmp.wire import registry
    from pydmp.wire.pages.scans import decode_wq_page

    session = panel._session
    assert session is not None
    wq, resent = _Recorder(decode_wq_page), []

    def step(last: str) -> str:
        resent.append(last)
        return last

    walk = ResendWalk(key=lambda output: output.selector, step=step, decode=wq, max_pages=200)
    walked = [
        output async for page in iter_resend_last(session, registry.OUTPUT_STATUS, 1, walk) for output in page.records
    ]
    pages = [decode_wq_page(payload) for payload in wq.payloads]
    selectors = [output.selector for output in snapshot.outputs]
    # ?WQ001 first, then each request re-sends the last selector of the page before it.
    assert resent == [page.records[-1].selector for page in pages[: len(resent)]]
    assert len(pages) == len(resent) + 1 < 200  # the walk ended within the bound
    assert len(selectors) == len(set(selectors))  # no selector repeats
    assert selectors == [output.selector for output in walked]
    assert all(isinstance(output.state, OutputState) for output in snapshot.outputs)


async def _assert_scan_invariants(panel: DMPPanel, snapshot: PanelSnapshot) -> None:
    """Panel-agnostic facts of "Zones ?WB" and "Areas ?WA<aa>" (bench item 4), re-reading both scans raw."""
    from pydmp.session.paging import ResendWalk, iter_cursor_pages, iter_resend_last
    from pydmp.wire import registry
    from pydmp.wire.pages.scans import decode_wa_page, decode_wb_page

    session = panel._session
    assert session is not None
    wa, wb = _Recorder(decode_wa_page), _Recorder(decode_wb_page)
    walk = ResendWalk(
        key=lambda area: area.number, step=lambda last: last + 1 if last < 32 else None, decode=wa, max_pages=4
    )
    [_ async for _ in iter_resend_last(session, registry.AREA_STATUS, 1, walk)]
    seed, cont = registry.ZONE_SCAN_START.build(start=1), registry.ZONE_SCAN_NEXT.build()
    [_ async for _ in iter_cursor_pages(session, seed, cont, max_pages=200, decode=wb)]
    records = [record for payload in wb.payloads for record in payload.split("\x1e")[:-1]]
    headers = {int(record[1:4]) for record in records if record[:1] == "A"}
    numbers = [zone.number for zone in snapshot.zones]
    listed = {area.number for area in snapshot.areas}
    assert (wa.payloads[-1], wb.payloads[-1]) == ("--", "-")  # *WA-- ends ?WA, *WB- ends ?WB
    assert len(numbers) == len(set(numbers))  # no zone number repeats
    assert headers <= listed  # every ?WB header area is a ?WA area
    assert listed - headers  # the zoneless area: in ?WA, never a ?WB header
    await _assert_output_invariants(panel, snapshot)


async def _check_get_zones(panel: DMPPanel, fake: FakePanel, case: ScanCase, number: int) -> None:
    """``get_zones()`` after ``zone(number)`` scans once, lists only the scanned zones and then answers from cache."""
    assert case.zones is not None
    created = panel.zone(number)
    zones = await panel.get_zones()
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


async def _check_refresh(panel: DMPPanel, fake: FakePanel | None, case: ScanCase) -> None:
    """Run ``refresh()`` once (or the case's ``get_zones()`` path) and check what the case names."""
    if case.read is not None:
        await case.read(panel, fake)
        return
    if case.zone_first is not None:
        assert fake is not None
        await _check_get_zones(panel, fake, case, case.zone_first)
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
            "zones-bound (200 ?WB pages without *WB- raise; nothing is kept)",
            ScanCase(
                Scenario(),
                error=DMPInvalidResponseError,
                match="did not end within 200 pages",
                sent={"?WB": ("?WB**Y001", *("?WB",) * 199)},
                scripts=(("?WB", _PAGE),) * 201,
            ),
        ),
        _scan(
            "areas-paged (Areas ?WA<aa>: ?WA<last+1> until *WA--; flags; zoneless area listed)",
            ScanCase(
                Scenario(areas=_PAGED_AREAS, zones=_PAGED_ZONES),
                areas=_areas(*_PAGED_AREAS),
                zones=_zones(*_PAGED_ZONES),
                sent={"?WA": ("?WA01", "?WA11", "?WA13")},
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
            "get-zones-after-zone-n (hass-dmp cache: zone(n) first, then one scan; get_zones() lists the scan's zones)",
            ScanCase(
                Scenario(),
                zones=_zones(*Scenario().zones),
                sent={"?WA": ("?WA01", "?WA03"), "?WB": ("?WB**Y001", "?WB", "?WB")},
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
            "outputs_none (Outputs ?WQ<sss>: no outputs, one empty page)",
            ScanCase(Scenario(outputs=()), outputs=(), sent={"?WQ": ("?WQ001",)}),
        ),
        _scan(
            "outputs_refused (a refused ?WQ fails refresh(); nothing is kept)",
            ScanCase(
                Scenario(),
                error=DMPCommandRejectedError,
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
                Scenario(inventory=(2, 3, 25, 4, 7)),
                inventory=Inventory(areas=2, zones=3, users=25, unlabelled=(4, 7)),
                delay=("?WX", 0.2),
                timeout=0.1,
                sent={"?WX": ("?WX",), "?WS": ("?WS",)},
            ),
        ),
        _scan(
            "bench-invariants (bench item 4: *WB- end page, zoneless area in ?WA, ?WQ re-send walk)",
            ScanCase(Scenario(areas=_PAGED_AREAS, zones=_PAGED_ZONES), invariants=True),
            pytest.mark.bench,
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
            "profiles-bound-100 (?U<NNN>: profile 100 is read; last >= 100 ends the loop)",
            ScanCase(
                Scenario(profiles=_profiles(1, 99, 100)),
                read=_reads("get_user_profiles", _profiles(1, 99, 100)),
                sent={"?U": ("?U000", "?U100")},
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
                sent={"?Zl": ("?Zl001", "?Zl003", "?Zl005", "?Zl007")},
                warning="*Zl scan skipped 1 malformed rows",
            ),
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
            "devices-programming (?ZF<NN>: 4 rows a page, ?ZF<last+1>)",
            ScanCase(
                Scenario(programming={"ZF": tuple(_zf_row(n) for n in range(1, 6))}),
                read=_programming("get_device_programming", tuple(range(1, 6))),
                sent={"?ZF": ("?ZF01", "?ZF05", "?ZF06")},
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
            "output-options-programming (?ZQ: one record)",
            ScanCase(Scenario(programming={"ZQ": (_ZQ_RECORD,)}), read=_output_options, sent={"?ZQ": ("?ZQ",)}),
        ),
        _scan(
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
            "history-early-end (?EI: ----- = no rows ends the walk before the count)",
            ScanCase(
                Scenario(history_rows=_HISTORY[:3]),
                read=_history(_LAST_HOUR, 3, ()),
                sent={"?EI": ("?EI00000",)},
                scripts=(("?EI00000", "+EI-----"),),
            ),
        ),
        _scan(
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
    assert [body for body in _bodies(fake_panel) if body[:3] in {b"?WQ", b"?WS"}] == []
    assert ({area[0] for area in after_alias[0]}, {zone[0] for zone in after_alias[1]}) == ({1, 2}, {1, 2, 3})
    if refused is not None:
        return
    snapshot = await connected_panel.refresh()
    expected = (
        {(area.number, area.name, area.state) for area in snapshot.areas},
        {(zone.number, zone.name, zone.state) for zone in snapshot.zones},
    )
    assert after_alias == expected == _entities(connected_panel)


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
