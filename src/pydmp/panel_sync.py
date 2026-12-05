"""High-level synchronous panel controller."""

import asyncio
import logging
from typing import Any, cast

from .entities import Area, Output, Zone
from .panel import DMPPanel
from .session.transport import DEFAULT_PORT

_LOGGER = logging.getLogger(__name__)


class AreaSync:
    """Synchronous wrapper for Area."""

    def __init__(self, area: Area, panel_sync: "DMPPanelSync"):
        """Initialize sync area.

        Args:
            area: Async Area instance
            panel_sync: Sync panel instance
        """
        self._area = area
        self._panel_sync = panel_sync

    @property
    def number(self) -> int:
        """Get area number."""
        return self._area.number

    @property
    def name(self) -> str:
        """Get area name."""
        return self._area.name

    @property
    def state(self) -> str:
        """Get current state."""
        return self._area.state

    @property
    def is_armed(self) -> bool:
        """Check if area is armed."""
        return self._area.is_armed

    @property
    def is_disarmed(self) -> bool:
        """Check if area is disarmed."""
        return self._area.is_disarmed

    def arm_sync(self, bypass_faulted: bool = False, force_arm: bool = False) -> None:
        """Arm area (sync)."""
        self._panel_sync._run(self._area.arm(bypass_faulted, force_arm))

    def disarm_sync(self) -> None:
        """Disarm area (sync)."""
        self._panel_sync._run(self._area.disarm())

    def get_state_sync(self) -> str:
        """Get current state from panel (sync)."""
        return cast("str", self._panel_sync._run(self._area.get_state()))

    def __repr__(self) -> str:
        """String representation."""
        return f"<AreaSync {self._area.number}: {self._area.name} ({self._area.state})>"


class ZoneSync:
    """Synchronous wrapper for Zone."""

    def __init__(self, zone: Zone, panel_sync: "DMPPanelSync"):
        """Initialize sync zone.

        Args:
            zone: Async Zone instance
            panel_sync: Sync panel instance
        """
        self._zone = zone
        self._panel_sync = panel_sync

    @property
    def number(self) -> int:
        """Get zone number."""
        return self._zone.number

    @property
    def name(self) -> str:
        """Get zone name."""
        return self._zone.name

    @property
    def state(self) -> str:
        """Get current state."""
        return self._zone.state

    @property
    def is_open(self) -> bool:
        """Check if zone is open."""
        return self._zone.is_open

    @property
    def is_normal(self) -> bool:
        """Check if zone is normal."""
        return self._zone.is_normal

    @property
    def is_bypassed(self) -> bool:
        """Check if zone is bypassed."""
        return self._zone.is_bypassed

    @property
    def has_fault(self) -> bool:
        """Check if zone has fault."""
        return self._zone.has_fault

    @property
    def formatted_number(self) -> str:
        """Get formatted number."""
        return self._zone.formatted_number

    def bypass_sync(self) -> None:
        """Bypass zone (sync)."""
        self._panel_sync._run(self._zone.bypass())

    def restore_sync(self) -> None:
        """Restore zone (sync)."""
        self._panel_sync._run(self._zone.restore())

    def get_state_sync(self) -> str:
        """Get current state from panel (sync)."""
        return cast("str", self._panel_sync._run(self._zone.get_state()))

    def __repr__(self) -> str:
        """String representation."""
        return f"<ZoneSync {self._zone.number}: {self._zone.name} ({self._zone.state})>"


class OutputSync:
    """Synchronous wrapper for Output."""

    def __init__(self, output: Output, panel_sync: "DMPPanelSync"):
        """Initialize sync output.

        Args:
            output: Async Output instance
            panel_sync: Sync panel instance
        """
        self._output = output
        self._panel_sync = panel_sync

    @property
    def number(self) -> int:
        """Get output number."""
        return self._output.number

    @property
    def name(self) -> str:
        """Get output name."""
        return self._output.name

    @property
    def state(self) -> str:
        """Get current state."""
        return self._output.state

    @property
    def is_on(self) -> bool:
        """Check if output is on."""
        return self._output.is_on

    @property
    def is_off(self) -> bool:
        """Check if output is off."""
        return self._output.is_off

    def turn_on_sync(self) -> None:
        """Turn output on (sync)."""
        self._panel_sync._run(self._output.turn_on())

    def turn_off_sync(self) -> None:
        """Turn output off (sync)."""
        self._panel_sync._run(self._output.turn_off())

    def pulse_sync(self) -> None:
        """Pulse output (sync)."""
        self._panel_sync._run(self._output.pulse())

    def toggle_sync(self) -> None:
        """Toggle output (sync)."""
        self._panel_sync._run(self._output.toggle())

    def __repr__(self) -> str:
        """String representation."""
        return f"<OutputSync {self._output.number}: {self._output.name} ({self._output.state})>"


class DMPPanelSync:
    """High-level synchronous interface to DMP panel."""

    def __init__(self, port: int = DEFAULT_PORT, timeout: float = 10.0):
        """Initialize sync panel.

        Args:
            port: TCP port (default: 2011)
            timeout: Connection timeout in seconds
        """
        self._panel = DMPPanel(port, timeout)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._area_sync_cache: dict[int, AreaSync] = {}
        self._zone_sync_cache: dict[int, ZoneSync] = {}
        self._output_sync_cache: dict[int, OutputSync] = {}

        _LOGGER.debug("Sync panel initialized")

    def _get_loop(self) -> asyncio.AbstractEventLoop:
        """Get or create event loop."""
        if self._loop is None or self._loop.is_closed():
            try:
                self._loop = asyncio.get_running_loop()
            except RuntimeError:
                self._loop = asyncio.new_event_loop()
                asyncio.set_event_loop(self._loop)
        return self._loop

    def _run(self, coro: Any) -> Any:
        """Run coroutine synchronously."""
        loop = self._get_loop()
        return loop.run_until_complete(coro)

    @property
    def is_connected(self) -> bool:
        """Check if connected to panel."""
        return self._panel.is_connected

    def connect(self, host: str, account: str, remote_key: str) -> None:
        """Connect to panel and authenticate.

        Args:
            host: Panel IP address or hostname
            account: 5-digit account number
            remote_key: Remote key for authentication
        """
        self._run(self._panel.connect(host, account, remote_key))

    def disconnect(self) -> None:
        """Disconnect from panel."""
        self._run(self._panel.disconnect())

    def update_status(self) -> None:
        """Update status of all areas and zones from panel."""
        self._run(self._panel.update_status())

    def get_areas(self) -> list[AreaSync]:
        """Get all areas.

        Returns:
            List of AreaSync objects
        """
        areas = self._run(self._panel.get_areas())
        return [self._wrap_area(area) for area in areas]

    def get_area(self, number: int) -> AreaSync:
        """Get specific area by number.

        Args:
            number: Area number (1-32)

        Returns:
            AreaSync object
        """
        area = self._run(self._panel.get_area(number))
        return self._wrap_area(area)

    def get_zones(self) -> list[ZoneSync]:
        """Get all zones.

        Returns:
            List of ZoneSync objects
        """
        zones = self._run(self._panel.get_zones())
        return [self._wrap_zone(zone) for zone in zones]

    def get_zone(self, number: int) -> ZoneSync:
        """Get specific zone by number.

        Args:
            number: Zone number (1-999)

        Returns:
            ZoneSync object
        """
        zone = self._run(self._panel.get_zone(number))
        return self._wrap_zone(zone)

    def get_outputs(self) -> list[OutputSync]:
        """Get all outputs.

        Returns:
            List of OutputSync objects
        """
        outputs = self._run(self._panel.get_outputs())
        return [self._wrap_output(output) for output in outputs]

    def get_output(self, number: int) -> OutputSync:
        """Get specific output by number.

        Args:
            number: Output number (1-4)

        Returns:
            OutputSync object
        """
        output = self._run(self._panel.get_output(number))
        return self._wrap_output(output)

    # Emergency trigger helpers were previously wired to non-existent async methods.
    # If needed in the future, map to configured output pulses instead.

    def _wrap_area(self, area: Area) -> AreaSync:
        """Wrap async Area in AreaSync."""
        if area.number not in self._area_sync_cache:
            self._area_sync_cache[area.number] = AreaSync(area, self)
        return self._area_sync_cache[area.number]

    def _wrap_zone(self, zone: Zone) -> ZoneSync:
        """Wrap async Zone in ZoneSync."""
        if zone.number not in self._zone_sync_cache:
            self._zone_sync_cache[zone.number] = ZoneSync(zone, self)
        return self._zone_sync_cache[zone.number]

    def _wrap_output(self, output: Output) -> OutputSync:
        """Wrap async Output in OutputSync."""
        if output.number not in self._output_sync_cache:
            self._output_sync_cache[output.number] = OutputSync(output, self)
        return self._output_sync_cache[output.number]

    def __enter__(self) -> "DMPPanelSync":
        """Context manager entry."""
        # Panel is created unconnected, user must call connect()
        return self

    def __exit__(self, *args: Any) -> None:
        """Context manager exit."""
        self.disconnect()

    def __repr__(self) -> str:
        """String representation."""
        return f"<DMPPanelSync {self._panel}>"
