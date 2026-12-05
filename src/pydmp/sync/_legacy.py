"""Deprecated 1.x sync entity wrappers (D19): thin views over the 2.0 handles, removed in 3.0.

Each shim is bound to one :class:`~pydmp.sync.DMPPanelSync`. Its read-only properties mirror the live
handle (and are not deprecated: ``Area``, ``Zone`` and ``Output`` have the same names); each ``*_sync``
action is one call to the facade method its warning names.
"""

import functools
from collections.abc import Callable, Coroutine
from typing import TYPE_CHECKING, Concatenate, Self, final

from .._compat import deprecated
from ..entities import Area, Output, Zone
from ..model.state import AreaState, OutputState, ZoneState, parse_state
from ..panel import DMPPanel
from ._adapter import _sync_property
from ._runner import LoopThread

if TYPE_CHECKING:
    from .panel import DMPPanelSync

type _Handle = Area | Zone | Output


def _number(handle: _Handle) -> int | None:
    """Entity number (``None`` for a door or favorite output)."""
    return handle.number


def _name(handle: _Handle) -> str:
    """Entity name."""
    return handle.name


class _EntityShim:
    """A sync view of one entity handle, bound to the facade that returned it."""

    __slots__ = ("_facade", "_runner", "_target")

    _facade: "DMPPanelSync"
    _runner: LoopThread
    _target: _Handle

    number = _sync_property(_number)
    name = _sync_property(_name)

    def _attach(self, handle: _Handle, facade: "DMPPanelSync") -> None:
        self._facade, self._target = facade, handle
        self._runner = facade._runner  # noqa: SLF001 - the facade's loop thread, shared by its shims

    @classmethod
    def _bind(cls, handle: _Handle, facade: "DMPPanelSync") -> Self:
        """Build a shim for the facade's getters (does not warn)."""
        shim = object.__new__(cls)
        shim._attach(handle, facade)
        return shim

    def __repr__(self) -> str:
        """1.x text, e.g. ``<AreaSync 1: Main (D)>``."""
        handle = self._target
        return f"<{type(self).__name__} {handle.number}: {handle.name} ({handle.state})>"


@final
@deprecated("Area with DMPPanelSync.arm_areas()/disarm_areas()")
class AreaSync(_EntityShim):
    """Synchronous wrapper for Area. Kept for 1.x sync scripts; removed in 3.0."""

    __slots__ = ()
    _target: Area

    def __init__(self, area: Area, panel_sync: "DMPPanelSync") -> None:
        """Wrap ``area`` for ``panel_sync``.

        Args:
            area: The panel's area handle.
            panel_sync: The facade that owns it.
        """
        self._attach(area, panel_sync)

    state = _sync_property(Area.state)
    is_armed = _sync_property(Area.is_armed)
    is_disarmed = _sync_property(Area.is_disarmed)

    @deprecated("DMPPanelSync.arm_areas([n])")
    def arm_sync(
        self,
        bypass_faulted: bool = False,  # noqa: FBT001, FBT002 - 1.x signature
        force_arm: bool = False,  # noqa: FBT001, FBT002 - 1.x signature
        *,
        instant: bool | None = None,
    ) -> None:
        """Arm this area (``!C``).

        Raises:
            DMPArmRefusedError: If faulted zones stopped the arm.
            DMPAreaError: If the panel refuses the command.
            DMPConnectionError: If not connected, or the connection fails.
        """
        area = self._target.number
        self._facade.arm_areas([area], bypass_faulted=bypass_faulted, force_arm=force_arm, instant=instant)

    @deprecated("DMPPanelSync.disarm_areas([n])")
    def disarm_sync(self) -> None:
        """Disarm this area (``!O``).

        Raises:
            DMPAreaError: If the panel refuses the command.
            DMPConnectionError: If not connected, or the connection fails.
        """
        self._facade.disarm_areas([self._target.number])

    @deprecated("DMPPanelSync.refresh() (also reads outputs), then read .state")
    def get_state_sync(self) -> AreaState | None:
        """Read areas and zones (``?WA`` + ``?WB``, the 1.x scope; no ``?WQ``) and return this area's state.

        Returns:
            The area state (``None`` if the panel does not list the area).

        Raises:
            DMPConnectionError: If not connected, or the connection fails.
            DMPCommandError: If the panel refuses a page.
            DMPInvalidResponseError: If a reply cannot be decoded or a scan does not end within its bound.
        """
        return self._runner.run(self._target.get_state())


@final
@deprecated("Zone with DMPPanelSync.bypass_zone()/restore_zone()")
class ZoneSync(_EntityShim):
    """Synchronous wrapper for Zone. Kept for 1.x sync scripts; removed in 3.0."""

    __slots__ = ()
    _target: Zone

    def __init__(self, zone: Zone, panel_sync: "DMPPanelSync") -> None:
        """Wrap ``zone`` for ``panel_sync``.

        Args:
            zone: The panel's zone handle.
            panel_sync: The facade that owns it.
        """
        self._attach(zone, panel_sync)

    state = _sync_property(Zone.state)
    is_open = _sync_property(Zone.is_open)
    is_normal = _sync_property(Zone.is_normal)
    is_bypassed = _sync_property(Zone.is_bypassed)
    has_fault = _sync_property(Zone.has_fault)
    formatted_number = _sync_property(Zone.formatted_number)

    @deprecated("DMPPanelSync.bypass_zone(n)")
    def bypass_sync(self) -> None:
        """Bypass this zone (``!X``).

        Raises:
            DMPZoneError: If the panel refuses the command.
            DMPConnectionError: If not connected, or the connection fails.
        """
        self._facade.bypass_zone(self._target.number)

    @deprecated("DMPPanelSync.restore_zone(n)")
    def restore_sync(self) -> None:
        """Restore this zone (``!Y``).

        Raises:
            DMPZoneError: If the panel refuses the command.
            DMPConnectionError: If not connected, or the connection fails.
        """
        self._facade.restore_zone(self._target.number)

    @deprecated("DMPPanelSync.refresh() (also reads outputs), then read .state")
    def get_state_sync(self) -> ZoneState | None:
        """Read areas and zones (``?WA`` + ``?WB``, the 1.x scope; no ``?WQ``) and return this zone's state.

        Returns:
            The zone state (``None`` if the panel does not list the zone).

        Raises:
            DMPConnectionError: If not connected, or the connection fails.
            DMPCommandError: If the panel refuses a page.
            DMPInvalidResponseError: If a reply cannot be decoded or a scan does not end within its bound.
        """
        return self._runner.run(self._target.get_state())


@final
@deprecated("Output with DMPPanelSync.set_output()")
class OutputSync(_EntityShim):
    """Synchronous wrapper for Output. Kept for 1.x sync scripts; removed in 3.0."""

    __slots__ = ()
    _target: Output

    def __init__(self, output: Output, panel_sync: "DMPPanelSync") -> None:
        """Wrap ``output`` for ``panel_sync``.

        Args:
            output: The panel's output handle.
            panel_sync: The facade that owns it.
        """
        self._attach(output, panel_sync)

    state = _sync_property(Output.state)
    is_on = _sync_property(Output.is_on)
    is_off = _sync_property(Output.is_off)

    @deprecated("DMPPanelSync.set_output(selector, OutputState.STEADY)")
    def turn_on_sync(self) -> None:
        """Turn this output on (steady, ``!Q<SSS>S``).

        Raises:
            DMPOutputError: If the panel refuses the command.
            DMPConnectionError: If not connected, or the connection fails.
        """
        self._facade.set_output(self._target.selector, OutputState.STEADY)

    @deprecated("DMPPanelSync.set_output(selector, OutputState.OFF)")
    def turn_off_sync(self) -> None:
        """Turn this output off (``!Q<SSS>O``).

        Raises:
            DMPOutputError: If the panel refuses the command.
            DMPConnectionError: If not connected, or the connection fails.
        """
        self._facade.set_output(self._target.selector, OutputState.OFF)

    @deprecated("DMPPanelSync.set_output(selector, OutputState.PULSE)")
    def pulse_sync(self) -> None:
        """Pulse this output (``!Q<SSS>P``).

        Raises:
            DMPOutputError: If the panel refuses the command.
            DMPConnectionError: If not connected, or the connection fails.
        """
        self._facade.set_output(self._target.selector, OutputState.PULSE)

    @deprecated("DMPPanelSync.set_output(selector, mode)")
    def set_mode_sync(self, mode: str) -> None:
        """Set this output's mode (``!Q<SSS><M>``).

        Args:
            mode: ``O`` off, ``S`` steady, ``P`` pulse, ``M`` momentary, ``T`` temporal.

        Raises:
            DMPInvalidParameterError: If the mode is not an output letter or not a command mode (nothing is sent).
            DMPOutputError: If the panel refuses the command.
            DMPConnectionError: If not connected, or the connection fails.
        """
        self._facade.set_output(self._target.selector, parse_state(OutputState, mode))

    @deprecated("DMPPanelSync.set_output(selector, …) with the mode chosen from output.state")
    def toggle_sync(self) -> None:
        """Turn this output off when it is active, on (steady) when it is off.

        Raises:
            DMPInvalidParameterError: If the state is unknown or a panic state (nothing is sent).
            DMPOutputError: If the panel refuses the command.
            DMPConnectionError: If not connected, or the connection fails.
        """
        self._runner.run(self._target.toggle())


def _cached[S: _EntityShim](cache: dict[int, _EntityShim], cls: type[S], handle: _Handle, facade: "DMPPanelSync") -> S:
    """The facade's one shim for ``handle`` (handles live as long as the panel, so ``id`` is stable)."""
    found = cache.get(id(handle))
    if isinstance(found, cls):
        return found
    shim = cache[id(handle)] = cls._bind(handle, facade)
    return shim


def _shim_one[**P, H: _Handle, S: _EntityShim](
    fn: Callable[Concatenate[DMPPanel, P], Coroutine[object, object, H]], cls: type[S]
) -> Callable[Concatenate["DMPPanelSync", P], S]:
    """Mirror a ``DMPPanel`` getter of one handle as a sync getter of its cached shim."""

    @functools.wraps(fn)
    def getter(self: "DMPPanelSync", /, *args: P.args, **kwargs: P.kwargs) -> S:
        return _cached(self._shims, cls, self._runner.run(fn(self._target, *args, **kwargs)), self)

    return getter


def _shim_list[**P, H: _Handle, S: _EntityShim](
    fn: Callable[Concatenate[DMPPanel, P], Coroutine[object, object, list[H]]], cls: type[S]
) -> Callable[Concatenate["DMPPanelSync", P], list[S]]:
    """Mirror a ``DMPPanel`` getter of a handle list as a sync getter of their cached shims."""

    @functools.wraps(fn)
    def getter(self: "DMPPanelSync", /, *args: P.args, **kwargs: P.kwargs) -> list[S]:
        handles = self._runner.run(fn(self._target, *args, **kwargs))
        return [_cached(self._shims, cls, handle, self) for handle in handles]

    return getter
