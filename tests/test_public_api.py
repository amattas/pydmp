"""Public-API gate: the import surface and call shapes that consumers rely on.

Pins hass-dmp's contract and the 1.x sync-script surface by call shape, not by full-signature equality:
each row imports a path, optionally builds the object hass-dmp holds, binds every call with exactly the
arguments the consumer passes, checks which members are coroutine functions, and checks readable
attributes, ``str``-typed values, exception bases and enum member names. A compatible change (wider
annotations, booleans made keyword-only) passes; one that would break a consumer fails. A row changes only
together with a ``docs/guide/migration.md`` entry.
"""

import importlib
import inspect
import pickle
import pkgutil
import typing
from collections.abc import Callable
from dataclasses import dataclass
from types import MappingProxyType, ModuleType
from typing import Final

import pytest

import pydmp
from pydmp import Area, DMPPanel, S3Message, Zone, parse_s3_message
from pydmp.const.events import DMPEventType
from pydmp.exceptions import (
    DMPAreaError,
    DMPArmRefusedError,
    DMPAuthenticationError,
    DMPCommandError,
    DMPCommandNAKError,
    DMPConnectionError,
    DMPError,
    DMPHazardousDisabledError,
    DMPProtocolError,
    DMPUnsupportedFirmwareError,
    DMPZoneError,
)
from pydmp.model.results import ArmResult, FaultedZone
from pydmp.model.snapshot import PanelSnapshot
from pydmp.model.state import AreaState, ZoneState
from pydmp.wire.codes import AuthFailure, NakCode
from pydmp.wire.replies import Nak

type Call = tuple[str, tuple[object, ...], dict[str, object]]


def _call(member: str, *args: object, **kwargs: object) -> Call:
    """Describe one consumer call; an empty ``member`` calls the imported object itself."""
    return member, args, kwargs


@dataclass(frozen=True)
class ApiRow:
    """One pinned import path and what consumers do with it."""

    path: str
    make: Callable[[], object] | None = None
    calls: tuple[Call, ...] = ()
    awaited: frozenset[str] = frozenset()
    attrs: tuple[str, ...] = ()
    values: tuple[tuple[str, object], ...] = ()
    bases: tuple[type, ...] = ()
    members: tuple[str, ...] = ()
    returns: tuple[tuple[str, object], ...] = ()
    holds: tuple[Callable[[object], bool], ...] = ()


async def _callback(*_: object) -> None:
    return None


def _updated[E: (Zone, Area)](entity: E, letter: str) -> E:
    entity.update_state(letter)
    return entity


def _identity_is_a_property(panel: object) -> bool:
    """hass-dmp reads ``panel.identity`` (``DeviceInfo``): a property, raising until the first connect."""
    return isinstance(inspect.getattr_static(type(panel), "identity"), property)


def _one_zone_per_number(panel: object) -> bool:
    """hass-dmp keeps zone references: ``zone(n)`` is get-or-create, one live instance per number."""
    assert isinstance(panel, DMPPanel)
    return panel.zone(1) is panel.zone(1)


def _pickles_level(error: object) -> bool:
    """hass-dmp may hand errors across processes: the firmware level survives pickling."""
    assert isinstance(error, DMPUnsupportedFirmwareError)
    copy = pickle.loads(pickle.dumps(error))  # noqa: S301 - our own object
    return isinstance(copy, DMPUnsupportedFirmwareError) and copy.level == error.level


def _realtime_example() -> S3Message:
    """The docs/protocol.md "Realtime events" example frame, as the status server splits it."""
    return S3Message(
        account="00001",
        definition="Za",
        type_code="BU",
        fields=["Za", "042", 't "BU', 'z 003"FRONT DOOR', 'a 001"MAIN', ""],
        raw='Za\\042\\t "BU\\z 003"FRONT DOOR\\a 001"MAIN\\',
    )


_LAN_ADDRESS: Final = "192.168.1.10"
_SDDP_TARGET: Final = ("239.255.255.250", 1902)


def _discovered_panel(*, last_seen: float, max_age: int = 90) -> object:
    return importlib.import_module("pydmp").DiscoveredPanel(
        host="192.168.1.50",
        mac="000b9402c5a9",
        model="XR150",
        sddp_type="dmp:security:XR150",
        max_age=max_age,
        last_seen=last_seen,
    )


def _discovery_change() -> object:
    discovery = importlib.import_module("pydmp.discovery")
    return discovery.DiscoveryChange(discovery.ChangeKind.CHANGED, _discovered_panel(last_seen=1.0))


def _address_is_a_property(listener: object) -> bool:
    """hass-dmp reads ``listener.address`` inside the block: a property, raising outside it."""
    return isinstance(inspect.getattr_static(type(listener), "address"), property)


def _hashable_without_refresh_fields(panel: object) -> bool:
    """hass-dmp keys discoveries by value: equal and hash-equal whatever ``last_seen`` and ``max_age`` say.

    The same rule as the listener's: a new ``Max-Age`` alone is a refresh, never ``CHANGED``.
    """
    later = _discovered_panel(last_seen=2.0, max_age=60)
    return panel == later and hash(panel) == hash(later)


# The documented 2.0 top-level surface (design spec §4.1). It includes the deprecated AreaSync, ZoneSync and
# OutputSync, which stay exported through every 2.x release. A change here needs a migration entry.
DOCUMENTED_ALL: Final = frozenset(
    {
        *("DMPPanel", "DMPPanelSync", "DMPTransportSync", "PanelSupervisor", "PanelCredentials", "Backoff"),
        *("Availability", "Clock", "MonotonicClock", "Area", "Zone", "Output", "AreaSync", "ZoneSync"),
        *("OutputSync", "AreaState", "ZoneState", "OutputState", "PanelSnapshot", "AreaInfo", "ZoneInfo"),
        *("OutputInfo", "PanelIdentity", "SystemStatus", "SystemItemState", "Inventory", "UserCode"),
        *("UserProfile", "ArmResult", "FaultedZone", "AuthFailure", "NakCode", "DEFAULT_PORT", "Unsubscribe"),
        *("DMPStatusServer", "DMPStatusServerSync", "S3Message", "ParsedEvent", "parse_s3_message"),
        *("account_matches", "discover", "discover_sync", "SddpListener", "DiscoveredPanel"),
        *("DMPError", "DMPConnectionError", "DMPAuthenticationError", "DMPSessionExpiredError"),
        *("DMPTimeoutError", "DMPCommandError", "DMPCommandRejectedError", "DMPCommandNAKError", "DMPAreaError"),
        *("DMPArmRefusedError", "DMPZoneError", "DMPOutputError", "DMPProtocolError", "DMPInvalidResponseError"),
        *("DMPUnsupportedFirmwareError", "DMPInvalidParameterError", "DMPHazardousDisabledError"),
        *("DMPDiscoveryError", "const", "exceptions", "__version__"),
        # New in 2.0 (additive, migration guide): the get_clock() value.
        "PanelClock",
        # New in 2.0 (additive, migration guide): programming page records and their enums.
        *("AreaProgramming", "DeviceProgramming", "OutputProgramming", "ZoneProgramming", "ProgrammingScan"),
        *("BadZones", "DualAuthority", "ZoneType"),
        # New in 2.0 (additive, migration guide): output group, key fob, holiday and output options records.
        *("OutputGroup", "KeyFob", "KeyFobButton", "FobButton", "Holiday", "OutputOptions", "OutputAssignments"),
        # New in 2.0 (additive, migration guide): the get_event_history() window and result.
        *("EventHistory", "HistoryBuffer", "HistoryWindow"),
    }
)


def _is_documented_all(names: object) -> bool:
    """hass-dmp and the docs name exactly the documented surface: nothing missing, nothing undocumented."""
    assert isinstance(names, list)
    assert set(names) == DOCUMENTED_ALL, {"missing": DOCUMENTED_ALL - set(names), "extra": set(names) - DOCUMENTED_ALL}
    return True


_PANEL_AWAITED: Final = frozenset(
    {
        "connect",
        "disconnect",
        "start_keepalive",
        "stop_keepalive",
        "refresh",
        "update_status",
        "get_zones",
        "get_areas",
        "arm_areas",
        "disarm_areas",
        "bypass_zone",
        "restore_zone",
        "set_output",
        "silence_alarm",
        "get_system_status",
        "get_inventory",
    }
)

CONTRACT: Final[tuple[ApiRow, ...]] = (
    ApiRow("pydmp:__all__", holds=(_is_documented_all,)),
    ApiRow(
        "pydmp:DMPPanel",
        make=lambda: DMPPanel(port=2011),
        calls=(
            # Migration "Hazardous commands need an explicit opt-in": keyword-only, default off.
            _call("", port=2011, allow_hazardous=True),
            _call("connect", "h", "1", "k"),
            _call("disconnect"),
            _call("start_keepalive", on_disconnect=_callback),
            _call("stop_keepalive"),
            _call("refresh"),
            _call("update_status"),
            _call("get_zones"),
            _call("get_areas"),
            _call("zone", 1),
            _call("arm_areas", [1, 2, 3], instant=True),
            _call("disarm_areas", [1, 2, 3]),
            _call("bypass_zone", 5),
            _call("restore_zone", 5),
            _call("set_output", 1, "S"),
            # 2.0 outputs (migration: outputs).
            _call("silence_alarm"),
            # Migration "Panel identity": system status and inventory.
            _call("get_system_status"),
            _call("get_inventory"),
            # Migration "Serial 3 events": attach applies events; apply_event is the same mapping, by hand.
            _call("attach_status_server", "server"),
            _call("detach_status_server", "server"),
            _call("apply_event", "event", include_replays=True),
        ),
        awaited=_PANEL_AWAITED,
        returns=(("arm_areas", ArmResult), ("refresh", PanelSnapshot), ("zone", Zone)),
        attrs=("is_connected", "zones", "allow_hazardous"),
        # Migration "Entity registry": the private _zones dict is gone; zones is a read-only mapping.
        values=(("zones", MappingProxyType({})), ("allow_hazardous", False)),
        holds=(_one_zone_per_number, _identity_is_a_property),
    ),
    ApiRow(
        "pydmp:Zone",
        make=lambda: _updated(Zone(DMPPanel(), 1), "X"),
        calls=(_call("update_state", "X"), _call("bypass"), _call("restore")),
        awaited=frozenset({"bypass", "restore"}),
        attrs=("number", "name", "state", "is_bypassed", "is_open", "has_fault"),
        values=(("state", ZoneState.BYPASSED), ("is_bypassed", True)),
    ),
    ApiRow(
        "pydmp:Area",
        make=lambda: _updated(Area(DMPPanel(), 1), "A"),
        calls=(_call("update_state", "A"),),
        attrs=("number", "name", "state"),
        values=(("state", AreaState.ARMED),),
    ),
    ApiRow(
        "pydmp:DMPStatusServer",
        calls=(
            _call("", "0.0.0.0", 5001),  # noqa: S104 - hass-dmp's bind address, only bound here
            _call("register_callback", _callback),
            # Migration "Serial 3 events": subscribe() replaces register_callback() and returns the unsubscribe.
            _call("subscribe", _callback),
            _call("start"),
            _call("stop"),
        ),
        awaited=frozenset({"start", "stop"}),
    ),
    ApiRow(
        "pydmp:DMPStatusServerSync",
        calls=(_call("", "0.0.0.0", 5001), _call("subscribe", _callback), _call("start"), _call("stop")),  # noqa: S104
    ),
    ApiRow("pydmp:S3Message", make=_realtime_example, attrs=("raw", "minutes_ago")),
    ApiRow(
        "pydmp:parse_s3_message",
        make=lambda: parse_s3_message(_realtime_example()),
        values=(
            ("account", "00001"),
            ("type_code", "BU"),
            ("area", "001"),
            ("area_name", "MAIN"),
            ("zone", "003"),
            ("category", DMPEventType.ZONE_ALARM),
            # Migration "Serial 3 events": typed siblings and the replay flag.
            ("area_number", 1),
            ("zone_number", 3),
            ("minutes_ago", 0),
            ("is_replay", False),
        ),
    ),
    ApiRow("pydmp:account_matches", calls=(_call("", "    1", "00001"),)),
    ApiRow(
        "pydmp.const.events:DMPEventType",
        members=(
            "WIRELESS_LOW_BATTERY",
            "ZONE_BYPASS",
            "ZONE_FAIL",
            "WIRELESS_ZONE_MISSING",
            "ZONE_TROUBLE",
            "ZONE_FAULT",
            "ZONE_RESET",
            "ZONE_RESTORE",
            "ZONE_ALARM",
            "ZONE_FORCE_ARM",
            "ARMING_STATUS",
            "REAL_TIME_STATUS",
            "SYSTEM_MESSAGE",
            "DOOR_ACCESS",
            "SCHEDULES",
        ),
    ),
    ApiRow(
        "pydmp:DMPAuthenticationError",
        make=lambda: DMPAuthenticationError("rejected", reason=AuthFailure.WRONG_KEY),
        values=(("reason", AuthFailure.WRONG_KEY), ("requires_reauth", True)),
        bases=(DMPConnectionError,),
    ),
    # hass-dmp builds both with one message (tests/test_config_flow.py, test_connection_loss.py).
    ApiRow(
        "pydmp.exceptions:DMPConnectionError",
        make=lambda: DMPConnectionError("refused"),
        values=(("args", ("refused",)),),
        bases=(DMPError,),
    ),
    ApiRow("pydmp.exceptions:DMPError", make=lambda: DMPError("bad"), values=(("args", ("bad",)),), bases=(Exception,)),
    ApiRow(
        "pydmp.exceptions:DMPZoneError",
        make=lambda: DMPZoneError("bypass_zone", Nak(NakCode.XU)),
        attrs=("command", "reply", "code", "text"),
        values=(("command", "bypass_zone"), ("code", NakCode.XU), ("text", "Unused zone.")),
        bases=(DMPCommandNAKError,),
    ),
    ApiRow("pydmp.exceptions:DMPCommandNAKError", bases=(DMPCommandError,)),
    ApiRow("pydmp.exceptions:DMPCommandError", bases=(DMPError,)),
    ApiRow("pydmp.exceptions:DMPCommandRejectedError", bases=(DMPCommandError,)),
    ApiRow("pydmp.exceptions:DMPAreaError", bases=(DMPCommandNAKError,)),
    ApiRow("pydmp.exceptions:DMPOutputError", bases=(DMPCommandNAKError,)),
    ApiRow(
        "pydmp.exceptions:DMPArmRefusedError",
        make=lambda: DMPArmRefusedError("arm", Nak(NakCode.CS, (FaultedZone(zone=3, name="HALL"),))),
        values=(("faulted_zones", (FaultedZone(zone=3, name="HALL"),)), ("code", NakCode.CS)),
        bases=(DMPAreaError,),
    ),
    ApiRow("pydmp.exceptions:DMPSessionExpiredError", bases=(DMPConnectionError,)),
    # Migration "Hazardous commands need an explicit opt-in": the refusal names the command only.
    ApiRow(
        "pydmp:DMPHazardousDisabledError",
        make=lambda: DMPHazardousDisabledError("set_clock"),
        values=(("command", "set_clock"),),
        bases=(DMPError,),
    ),
    # Migration "Panel discovery": socket failures of discover() and SddpListener.
    ApiRow("pydmp:DMPDiscoveryError", bases=(DMPError,)),
    ApiRow("pydmp.exceptions:DMPDiscoveryError", bases=(DMPError,)),
    # Migration "Panel identity": a page older than every known row layout.
    ApiRow(
        "pydmp:DMPUnsupportedFirmwareError",
        make=lambda: DMPUnsupportedFirmwareError(102),
        values=(("level", 102),),
        bases=(DMPProtocolError,),
        holds=(_pickles_level,),
    ),
    # 2.0 top-level names (migration: reply model): DEFAULT_PORT moved from pydmp.const.protocol.
    ApiRow("pydmp:DEFAULT_PORT", make=lambda: importlib.import_module("pydmp").DEFAULT_PORT, values=(("real", 2011),)),
    *(
        ApiRow(f"pydmp:{name}")
        for name in (
            "ArmResult",
            "FaultedZone",
            "AuthFailure",
            "NakCode",
            "DMPError",
            "DMPCommandError",
            "DMPCommandNAKError",
            "DMPCommandRejectedError",
            "DMPSessionExpiredError",
            "DMPArmRefusedError",
            "DMPAreaError",
            "DMPZoneError",
            "DMPOutputError",
            "DMPInvalidResponseError",
            "DMPInvalidParameterError",
            "DMPTimeoutError",
            "ParsedEvent",
            # 2.0 areas and zones (migration: areas and zones).
            "AreaState",
            "ZoneState",
            "PanelSnapshot",
            "AreaInfo",
            "ZoneInfo",
            # 2.0 outputs (migration: outputs).
            "OutputState",
            "OutputInfo",
            # 2.0 panel identity, system status and inventory (migration: panel identity).
            "PanelIdentity",
            "SystemStatus",
            "Inventory",
            # 2.0 user codes and profiles (migration: user codes and profiles).
            "UserCode",
            "UserProfile",
        )
    ),
    ApiRow("pydmp:SystemItemState", members=("NORMAL", "TROUBLE")),
    # 2.0 reconnect supervisor (session PR): constructor shape, lifecycle and availability.
    ApiRow(
        "pydmp:PanelSupervisor",
        calls=(
            _call("", "panel", "credentials", backoff=None, resync=_callback, clock=None),
            _call("start"),
            _call("stop"),
            _call("on_availability_change", _callback),
        ),
        awaited=frozenset({"start", "stop"}),
        attrs=("availability", "last_error"),
    ),
    ApiRow("pydmp:PanelCredentials", calls=(_call("", host="h", account="1", remote_key="k"),)),
    ApiRow(
        "pydmp:Backoff",
        make=lambda: importlib.import_module("pydmp").Backoff(),
        calls=(_call("delays"),),
        values=(("initial", 10.0), ("maximum", 300.0), ("factor", 2.0)),
    ),
    ApiRow("pydmp:Availability", members=("STOPPED", "AVAILABLE", "UNAVAILABLE", "AUTH_FAILED")),
    # Migration "Panel discovery": active search, its sync form, the passive listener and the result.
    ApiRow(
        "pydmp:discover",
        calls=(_call("", timeout=1.0, bind=_LAN_ADDRESS, target=_SDDP_TARGET),),
        awaited=frozenset({""}),
    ),
    ApiRow("pydmp:discover_sync", calls=(_call("", timeout=1.0, bind=_LAN_ADDRESS, target=_SDDP_TARGET),)),
    ApiRow(
        "pydmp:SddpListener",
        make=lambda: importlib.import_module("pydmp").SddpListener(bind=_LAN_ADDRESS),
        calls=(
            _call("", bind=_LAN_ADDRESS, port=1902, group="239.255.255.250", clock=None),
            _call("__aenter__"),
            _call("__aexit__", None, None, None),
            _call("__aiter__"),
            _call("__anext__"),
        ),
        awaited=frozenset({"__aenter__", "__aexit__", "__anext__"}),
        attrs=("panels",),
        holds=(_address_is_a_property,),
    ),
    # Migration "Panel discovery": what iterating a listener yields, and the group it joins.
    ApiRow("pydmp.discovery:ChangeKind", members=("JOINED", "CHANGED", "EXPIRED")),
    ApiRow(
        "pydmp.discovery:DiscoveryChange",
        make=_discovery_change,
        attrs=("kind", "panel"),
    ),
    ApiRow("pydmp.discovery:SDDP_GROUP", holds=(lambda group: group == "239.255.255.250",)),
    ApiRow(
        "pydmp.discovery:SDDP_PORT",
        make=lambda: importlib.import_module("pydmp.discovery").SDDP_PORT,
        values=(("real", 1902),),
    ),
    ApiRow(
        "pydmp:DiscoveredPanel",
        make=lambda: _discovered_panel(last_seen=1.0),
        calls=(_call("to_dict"),),
        attrs=("host", "mac", "model", "sddp_type", "max_age", "last_seen"),
        values=(("mac", "000b9402c5a9"), ("model", "XR150")),
        holds=(_hashable_without_refresh_fields,),
    ),
    ApiRow("pydmp:MonotonicClock", calls=(_call("monotonic"), _call("sleep", 1.0)), awaited=frozenset({"sleep"})),
    ApiRow("pydmp:Clock"),
    ApiRow(
        "pydmp:DMPPanelSync",
        calls=(
            _call("", port=2011),
            _call("", port=2011, allow_hazardous=True),
            _call("connect", "h", "1", "k"),
            _call("disconnect"),
            _call("update_status"),
            _call("get_areas"),
            _call("get_area", 1),
            _call("get_zones"),
            _call("get_zone", 1),
            _call("get_outputs"),
            _call("get_output", 1),
            # 2.0 outputs (migration: outputs).
            _call("silence_alarm"),
            _call("get_system_status"),
            _call("get_inventory"),
        ),
        attrs=("is_connected",),
    ),
    ApiRow(
        "pydmp:AreaSync",
        calls=(
            _call("", "area", "panel_sync"),
            _call("arm_sync"),
            _call("arm_sync", True, False),  # noqa: FBT003
            _call("disarm_sync"),
            _call("get_state_sync"),
        ),
        attrs=("number", "name", "state", "is_armed", "is_disarmed"),
    ),
    ApiRow(
        "pydmp:ZoneSync",
        calls=(_call("", "zone", "panel_sync"), _call("bypass_sync"), _call("restore_sync"), _call("get_state_sync")),
        attrs=("number", "name", "state", "is_open", "is_normal", "is_bypassed", "has_fault", "formatted_number"),
    ),
    ApiRow(
        "pydmp:OutputSync",
        calls=(
            _call("", "output", "panel_sync"),
            _call("turn_on_sync"),
            _call("turn_off_sync"),
            _call("pulse_sync"),
            _call("toggle_sync"),
        ),
        attrs=("number", "name", "state", "is_on", "is_off"),
    ),
)


# Where a caller may import a type that a public signature names: only a module's ``__all__`` counts, never
# membership in its namespace. ``pydmp.wire.replies``, ``pydmp.wire.codes`` and ``pydmp.wire.spec`` are the
# low-level paths the migration guide names (``Nak`` for command errors, the typed replies and the ``Request``
# of ``DMPTransportSync.request``). ``pydmp.events`` imports nothing, so it is no import point.
IMPORT_POINTS: Final = (
    *("pydmp", "pydmp.exceptions", "pydmp.const", "pydmp.discovery", "pydmp.safety"),
    *("pydmp.wire.replies", "pydmp.wire.codes", "pydmp.wire.spec"),
)
# pydmp types that appear in a public signature but need not be importable, one reason each.
SIGNATURE_TYPE_EXEMPT: Final = {
    "pydmp.session._supervision.SupervisedPanel": "structural Protocol; callers pass a DMPPanel",
    "pydmp.panel.events.EventSource": "structural Protocol for attach_status_server; callers pass a DMPStatusServer",
    "pydmp.entities.sender.CommandSender": "structural Protocol for the entity constructors; callers pass a DMPPanel",
    "pydmp.events.model.EventCallback": "alias of a callback signature; callers pass a function",
    "pydmp.events.model.MessageCallback": "alias of the register_callback signature; callers pass a function",
    "pydmp.panel.core.DisconnectCallback": "alias of the on_disconnect signature; callers pass a function",
    "pydmp.session._supervision.AvailabilityCallback": "alias of the availability signature; callers pass a function",
    "pydmp.session._expect._Requester": "annotates self of the expect_ack/expect_data mixin; callers never pass it",
    "pydmp.wire.fields.Field": "structural Protocol inside CommandSpec; callers build requests with CommandSpec.build",
    "pydmp.model.snapshot.FirmwareLevel": "NewType of int on PanelIdentity; callers read it as an int",
}


def _exported(module: ModuleType) -> dict[str, object]:
    """The names a caller imports from ``module``: its ``__all__``, which an import point must declare."""
    names = getattr(module, "__all__", None)
    assert names is not None, f"import point {module.__name__} has no __all__"
    return {name: getattr(module, name) for name in names}


type Named = type | typing.TypeAliasType | typing.NewType


def _type_names(hint: object) -> typing.Iterator[Named]:
    """Every pydmp-defined class, ``type`` alias or ``NewType`` named inside one annotation."""
    if isinstance(hint, type | typing.TypeAliasType | typing.NewType) and (hint.__module__ or "").startswith("pydmp"):
        yield hint
    if isinstance(hint, typing.TypeAliasType):
        yield from _type_names(hint.__value__)
    if typing.get_origin(hint) is not typing.Literal:
        for arg in typing.get_args(hint):
            for part in arg if isinstance(arg, list) else [arg]:
                yield from _type_names(part)


def _annotated_members(obj: object) -> typing.Iterator[tuple[str, object]]:
    """``obj`` itself and, for a class, every public pydmp-defined member that carries annotations."""
    yield "", obj
    if inspect.isclass(obj):
        for name in sorted(dir(obj)):
            if name.startswith("_") and name not in ("__init__", "__aenter__", "__anext__"):
                continue
            member = inspect.getattr_static(obj, name)
            func = member.fget if isinstance(member, property) else getattr(member, "__func__", member)
            if inspect.isfunction(func) and func.__module__.startswith("pydmp"):
                yield f".{name}", func


def _resolution_namespace() -> dict[str, object]:
    """Names imported only under ``TYPE_CHECKING``, resolved from the one pydmp module that defines each."""
    defined: dict[str, list[object]] = {}
    for info in pkgutil.walk_packages(pydmp.__path__, "pydmp."):
        if ".cli" in info.name:  # the optional click extra; no public signature names a CLI type
            continue
        for name, value in vars(importlib.import_module(info.name)).items():
            if isinstance(value, type | typing.TypeAliasType) and value.__module__ == info.name:
                defined.setdefault(name, []).append(value)
    return {name: values[0] for name, values in defined.items() if len(values) == 1}


def _signature_types(annotated: object, namespace: dict[str, object]) -> typing.Iterator[Named]:
    """The pydmp types in one class's public field annotations or one function's signature."""
    if not (inspect.isclass(annotated) or inspect.isfunction(annotated)):
        return
    hints = typing.get_type_hints(annotated, localns=namespace)
    # A class's own annotations are its fields; private attributes are not part of its signature.
    yield from (t for name, hint in hints.items() if not name.startswith("_") for t in _type_names(hint))


def test_public_signatures_name_only_exported_types() -> None:
    exported = {name: obj for point in IMPORT_POINTS for name, obj in _exported(importlib.import_module(point)).items()}
    reachable = {id(obj) for obj in exported.values()}
    namespace = _resolution_namespace()
    unreachable: dict[str, set[str]] = {}
    for name, obj in exported.items():
        for member, annotated in _annotated_members(obj):
            for found in _signature_types(annotated, namespace):
                key = f"{found.__module__}.{found.__qualname__ if isinstance(found, type) else found.__name__}"
                if id(found) not in reachable:
                    unreachable.setdefault(key, set()).add(f"{name}{member}")
    assert set(SIGNATURE_TYPE_EXEMPT) <= set(unreachable), "stale exemption"
    missing = {key: sorted(used) for key, used in sorted(unreachable.items()) if key not in SIGNATURE_TYPE_EXEMPT}
    assert not missing, missing


@pytest.mark.parametrize("row", [pytest.param(row, id=row.path) for row in CONTRACT])
def test_hass_dmp_contract(row: ApiRow) -> None:
    module, _, name = row.path.partition(":")
    target = getattr(importlib.import_module(module), name)
    subject = row.make() if row.make else target
    # Without an instance, methods are bound on the class, so ``self`` takes a placeholder.
    self_arg = (None,) if subject is target and inspect.isclass(target) else ()
    for member, args, kwargs in row.calls:
        func = getattr(subject, member) if member else target
        inspect.signature(func).bind(*(self_arg if member else ()), *args, **kwargs)
        assert inspect.iscoroutinefunction(func) == (member in row.awaited), f"{member}: awaitable mismatch"
    for attr in row.attrs:
        assert hasattr(subject, attr), attr
        assert not callable(getattr(subject, attr)), f"{attr} must be readable, not called"
    for attr, expected in row.values:
        actual = getattr(subject, attr)
        assert actual == expected, (attr, actual)
        assert isinstance(actual, type(expected)), (attr, type(actual))
    if isinstance(subject, BaseException):
        # pickle and copy rebuild an exception from its reduce value (multiprocessing, xdist).
        clone = pickle.loads(pickle.dumps(subject))  # noqa: S301 - round-trips a locally built exception
        assert type(clone) is type(subject)
        assert [(attr, getattr(clone, attr)) for attr, _ in row.values] == list(row.values)
    assert all(issubclass(target, base) for base in row.bases)
    assert set(row.members) <= set(getattr(target, "__members__", {}))
    for member, annotation in row.returns:
        assert typing.get_type_hints(getattr(target, member))["return"] is annotation, member
    assert all(hold(subject) for hold in row.holds)
