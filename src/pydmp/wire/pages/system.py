"""System pages: STUB for the red run."""

from datetime import date

from ...model.snapshot import FirmwareLevel, Inventory, PanelIdentity, SystemStatus
from ..replies import Data


def build_identity(version: Data, zx1: Data) -> PanelIdentity:
    """Stub."""
    del version, zx1
    return PanelIdentity(
        mac="",
        serial="",
        model="",
        firmware_level=FirmwareLevel(0),
        build_date=date.min,
    )


def decode_system_status(data: Data) -> SystemStatus:
    """Stub."""
    del data
    return SystemStatus()


def decode_inventory(data: Data) -> Inventory:
    """Stub."""
    del data
    return Inventory(areas=0, zones=0, users=0, unlabelled=(0, 0))
