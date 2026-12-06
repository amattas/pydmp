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
    ...     areas = await panel.get_areas()
    ...     await areas[0].arm()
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
from .events.model import ParsedEvent, S3Message, account_matches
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
from .model.results import ArmResult, FaultedZone
from .model.snapshot import (
    AreaInfo,
    Inventory,
    OutputInfo,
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
    """pyproject's static version is the single source of truth (bumped by hand
    before tagging a release); derive from installed metadata, falling back to
    reading pyproject directly for uninstalled source checkouts."""
    try:
        return _dist_version("pydmp")
    except PackageNotFoundError:
        import tomllib
        from pathlib import Path

        pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
        try:
            version = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"][
                "version"
            ]
        except (OSError, tomllib.TOMLDecodeError, KeyError) as exc:
            raise RuntimeError(
                f"Cannot determine pydmp version: package metadata is unavailable and "
                f"{pyproject} could not be read. Install the package (pip install pydmp "
                f"or pip install -e .) or run from a complete source checkout."
            ) from exc
        if not isinstance(version, str):
            raise RuntimeError(
                f"{pyproject} does not define a string project.version"
            ) from None
        return version


__version__ = _runtime_version()

__all__ = [
    # High-level API (recommended)
    "DMPPanel",
    "DMPPanelSync",
    # Entity classes
    "Area",
    "AreaSync",
    "Zone",
    "ZoneSync",
    "Output",
    "OutputSync",
    # Areas, zones and outputs as the panel reports them
    "AreaState",
    "ZoneState",
    "OutputState",
    "PanelSnapshot",
    "AreaInfo",
    "ZoneInfo",
    "OutputInfo",
    # What the panel reports about itself
    "PanelIdentity",
    "SystemStatus",
    "SystemItemState",
    "Inventory",
    # User codes and profiles
    "UserCode",
    "UserProfile",
    # Results and reply codes
    "ArmResult",
    "FaultedZone",
    "AuthFailure",
    "NakCode",
    "DEFAULT_PORT",
    # Staying connected
    "PanelSupervisor",
    "PanelCredentials",
    "Backoff",
    "Availability",
    "Clock",
    "MonotonicClock",
    # Finding panels on the network (SDDP)
    "discover",
    "discover_sync",
    "SddpListener",
    "DiscoveredPanel",
    # Low-level API (advanced use)
    "DMPTransportSync",
    "DMPStatusServer",
    "DMPStatusServerSync",
    "S3Message",
    "ParsedEvent",
    "parse_s3_message",
    "account_matches",
    "Unsubscribe",
    # Exceptions
    "DMPError",
    "DMPConnectionError",
    "DMPAuthenticationError",
    "DMPSessionExpiredError",
    "DMPTimeoutError",
    "DMPCommandError",
    "DMPCommandRejectedError",
    "DMPCommandNAKError",
    "DMPAreaError",
    "DMPArmRefusedError",
    "DMPZoneError",
    "DMPOutputError",
    "DMPProtocolError",
    "DMPInvalidResponseError",
    "DMPUnsupportedFirmwareError",
    "DMPInvalidParameterError",
    "DMPHazardousDisabledError",
    "DMPDiscoveryError",
    # Submodules
    "const",
    "exceptions",
    # Version
    "__version__",
]

# Note: No backward-compatibility aliases are provided.
