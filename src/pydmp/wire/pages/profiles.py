"""``?U`` profile rows (1.x port; red stub)."""

from ...exceptions import DMPInvalidResponseError
from ...model.snapshot import FirmwareLevel
from ...model.users import UserProfile


def decode_areas_mask(text: str) -> tuple[int, ...]:
    """Areas of a mask read as one plain hex number (1.x)."""
    value = int(text, 16)
    return tuple(bit + 1 for bit in range(32) if value >> bit & 1)


def decode_profile_row(row: str, *, level: FirmwareLevel) -> UserProfile:
    """Decode one ``?U`` row (1.x: name at 49 for every level).

    Raises:
        DMPInvalidResponseError: If the row is malformed.
    """
    del level
    try:
        return UserProfile(
            number=int(row[0:3]),
            arm_disarm_areas=decode_areas_mask(row[3:11]),
            access_areas=decode_areas_mask(row[11:19]),
            output_group=int(row[19:22]),
            menu_options=(
                int(row[22:24], 16),
                int(row[24:26], 16),
                int(row[26:28], 16),
                int(row[28:30], 16),
            ),
            schedules=(),
            rearm_delay=int(row[46:49]),
            inactive_audit_days=None,
            private_doors=None,
            name=row[49:],
        )
    except ValueError as exc:
        raise DMPInvalidResponseError("malformed *U row") from exc
