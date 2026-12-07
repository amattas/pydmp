"""PyDMP - Python library for controlling DMP alarm systems.

Platform-agnostic library for interfacing with DMP (Digital Monitoring Products)
alarm panels via TCP/IP.

Example (Async):
    >>> import asyncio
    >>> from pydmp import DMPPanel
    >>>
    >>> async def main():
    ...     panel = DMPPanel()
    ...     await panel.connect("192.168.1.100", "00001", "YOUR_KEY")
    ...     snapshot = await panel.refresh()
    ...     await panel.arm_areas([1])
    ...     await panel.disconnect()
    >>>
    >>> asyncio.run(main())

Example (Sync):
    >>> from pydmp import DMPPanelSync
    >>>
    >>> panel = DMPPanelSync()
    >>> panel.connect("192.168.1.100", "00001", "YOUR_KEY")
    >>> panel.arm_areas([1])
    >>> panel.disconnect()
    >>> panel.close()
"""

from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _dist_version

from . import _log as _log
from . import const, exceptions
from .discovery import DiscoveredPanel, SddpListener, discover
from .entities import Area, Output, Zone
from .events.model import EventHistory, ParsedEvent, S3Message, account_matches
from .events.parser import parse_s3_message
from .events.server import DMPStatusServer
from .exceptions import (
    DMPAreaError,
    DMPArmRefusedError,
    DMPAuthenticationError,
    DMPCommandError,
    DMPCommandNAKError,
    DMPCommandRejectedError,
    DMPConnectionError,
    DMPDiscoveryError,
    DMPError,
    DMPHazardousDisabledError,
    DMPInvalidParameterError,
    DMPInvalidResponseError,
    DMPOutputError,
    DMPProtocolError,
    DMPSessionExpiredError,
    DMPTimeoutError,
    DMPUnsupportedFirmwareError,
    DMPZoneError,
)
from .model.history import HistoryBuffer, HistoryWindow
from .model.output_options import OutputAssignments, OutputOptions
from .model.programming import (
    AreaProgramming,
    BadZones,
    DeviceProgramming,
    DualAuthority,
    FobButton,
    Holiday,
    KeyFob,
    KeyFobButton,
    OutputGroup,
    OutputProgramming,
    ProgrammingScan,
    ZoneProgramming,
    ZoneType,
)
from .model.results import ArmResult, FaultedZone
from .model.snapshot import (
    AreaInfo,
    Inventory,
    OutputInfo,
    PanelClock,
    PanelIdentity,
    PanelSnapshot,
    SystemStatus,
    ZoneInfo,
)
from .model.state import AreaState, OutputState, SystemItemState, ZoneState
from .model.types import Unsubscribe
from .model.users import UserCode, UserProfile
from .panel import DMPPanel
from .session.keepalive import Clock, MonotonicClock
from .session.supervisor import Availability, Backoff, PanelCredentials, PanelSupervisor
from .session.transport import DEFAULT_PORT
from .sync import DMPPanelSync, DMPStatusServerSync, DMPTransportSync, discover_sync
from .sync._legacy import AreaSync, OutputSync, ZoneSync
from .wire.codes import AuthFailure, NakCode


def _runtime_version() -> str:
    """Return the package version from the installed metadata, else from ``pyproject.toml``.

    pyproject's static version is the single source of truth (bumped by hand before tagging a release); an
    uninstalled source checkout reads it directly.

    Raises:
        RuntimeError: If neither the metadata nor a string ``project.version`` in pyproject can be read.
    """
    try:
        return _dist_version("pydmp")
    except PackageNotFoundError:
        import tomllib
        from pathlib import Path

        pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
        try:
            version = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["version"]
        except (OSError, tomllib.TOMLDecodeError, KeyError) as exc:
            raise RuntimeError(
                f"Cannot determine pydmp version: package metadata is unavailable and "
                f"{pyproject} could not be read. Install the package (pip install pydmp "
                f"or pip install -e .) or run from a complete source checkout."
            ) from exc
        if not isinstance(version, str):
            # One error type for every unreadable version, whatever the cause.
            raise RuntimeError(f"{pyproject} does not define a string project.version") from None  # noqa: TRY004
        return version


__version__ = _runtime_version()

__all__ = [
    "DEFAULT_PORT",
    "Area",
    "AreaInfo",
    "AreaProgramming",
    "AreaState",
    "AreaSync",
    "ArmResult",
    "AuthFailure",
    "Availability",
    "Backoff",
    "BadZones",
    "Clock",
    "DMPAreaError",
    "DMPArmRefusedError",
    "DMPAuthenticationError",
    "DMPCommandError",
    "DMPCommandNAKError",
    "DMPCommandRejectedError",
    "DMPConnectionError",
    "DMPDiscoveryError",
    "DMPError",
    "DMPHazardousDisabledError",
    "DMPInvalidParameterError",
    "DMPInvalidResponseError",
    "DMPOutputError",
    "DMPPanel",
    "DMPPanelSync",
    "DMPProtocolError",
    "DMPSessionExpiredError",
    "DMPStatusServer",
    "DMPStatusServerSync",
    "DMPTimeoutError",
    "DMPTransportSync",
    "DMPUnsupportedFirmwareError",
    "DMPZoneError",
    "DeviceProgramming",
    "DiscoveredPanel",
    "DualAuthority",
    "EventHistory",
    "FaultedZone",
    "FobButton",
    "HistoryBuffer",
    "HistoryWindow",
    "Holiday",
    "Inventory",
    "KeyFob",
    "KeyFobButton",
    "MonotonicClock",
    "NakCode",
    "Output",
    "OutputAssignments",
    "OutputGroup",
    "OutputInfo",
    "OutputOptions",
    "OutputProgramming",
    "OutputState",
    "OutputSync",
    "PanelClock",
    "PanelCredentials",
    "PanelIdentity",
    "PanelSnapshot",
    "PanelSupervisor",
    "ParsedEvent",
    "ProgrammingScan",
    "S3Message",
    "SddpListener",
    "SystemItemState",
    "SystemStatus",
    "Unsubscribe",
    "UserCode",
    "UserProfile",
    "Zone",
    "ZoneInfo",
    "ZoneProgramming",
    "ZoneState",
    "ZoneSync",
    "ZoneType",
    "__version__",
    "account_matches",
    "const",
    "discover",
    "discover_sync",
    "exceptions",
    "parse_s3_message",
]
