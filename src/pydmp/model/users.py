"""User codes (``?P=``) and profiles (``?U``) as frozen values (docs/protocol.md "User codes and profiles").

A :class:`UserCode` carries secrets: its code and PIN never appear in ``repr`` or in the default
:meth:`UserCode.to_dict`.
"""

from dataclasses import dataclass, field, replace
from typing import Final, Self, final

_MASK: Final = "****"


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class UserCode:
    """One ``?P=`` user record, deobfuscated.

    Attributes:
        number: The user number, 0-9999.
        code: The user code, hex digits with the ``F`` fill stripped; ``""`` when none (secret).
        pin: The user PIN, same form (secret).
        profiles: The assigned profile numbers in slot order; empty slots (255) are dropped.
        expiration_date: The 6-digit expiration date as sent (its calendar format is not established).
        start_date: The 6-digit start date as sent; ``None`` when the firmware's row lacks it.
        active: The active-user flag; ``None`` when the firmware's row lacks it.
        send_code_to_locks: The send-code-to-locks flag; ``None`` when the row lacks it.
        temporary: The temporary-user flag; ``None`` when the row lacks it.
        name: The user name.
    """

    number: int
    code: str = field(repr=False)
    pin: str = field(repr=False)
    profiles: tuple[int, ...]
    expiration_date: str | None
    start_date: str | None
    active: bool | None
    send_code_to_locks: bool | None
    temporary: bool | None
    name: str

    def redacted(self) -> Self:
        """Return a copy whose non-empty code and PIN read ``****``.

        Returns:
            The masked copy.
        """
        return replace(self, code=_masked(self.code), pin=_masked(self.pin))

    def to_dict(self, *, include_secrets: bool = False) -> dict[str, object]:
        """Return a JSON-serialisable mapping.

        Args:
            include_secrets: Include the code and PIN; by default both keys are left out.

        Returns:
            The fields, profiles as a list.
        """
        secrets: dict[str, object] = {"code": self.code, "pin": self.pin} if include_secrets else {}
        return {
            "number": self.number,
            **secrets,
            "profiles": list(self.profiles),
            "expiration_date": self.expiration_date,
            "start_date": self.start_date,
            "active": self.active,
            "send_code_to_locks": self.send_code_to_locks,
            "temporary": self.temporary,
            "name": self.name,
        }


def _masked(secret: str) -> str:
    return _MASK if secret else ""


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class UserProfile:
    """One ``?U`` user profile.

    Attributes:
        number: The profile number, 0-100.
        arm_disarm_areas: The areas the profile may arm and disarm, ascending (bit-to-area mapping
            unconfirmed, docs/protocol.md open item 5 **[bench]**).
        access_areas: The areas the profile has access to, ascending (bit-to-area mapping unconfirmed,
            docs/protocol.md open item 5 **[bench]**).
        output_group: The output group number.
        menu_options: The four menu-option masks.
        schedules: The assigned schedule numbers in slot order; empty slots (``--``) are dropped.
        rearm_delay: The re-arm delay.
        inactive_audit_days: Inactive user audit days; ``None`` when the firmware's row lacks it.
        private_doors: The private door numbers in slot order (``000`` dropped); ``None`` when the row
            lacks them.
        name: The profile name.
    """

    number: int
    arm_disarm_areas: tuple[int, ...]
    access_areas: tuple[int, ...]
    output_group: int
    menu_options: tuple[int, int, int, int]
    schedules: tuple[int, ...]
    rearm_delay: int
    inactive_audit_days: int | None
    private_doors: tuple[int, ...] | None
    name: str

    def to_dict(self, *, include_secrets: bool = False) -> dict[str, object]:
        """Return a JSON-serialisable mapping.

        Args:
            include_secrets: Accepted for the value-type contract; a profile carries no secret.

        Returns:
            The fields, tuples as lists.
        """
        del include_secrets
        return {
            "number": self.number,
            "arm_disarm_areas": list(self.arm_disarm_areas),
            "access_areas": list(self.access_areas),
            "output_group": self.output_group,
            "menu_options": list(self.menu_options),
            "schedules": list(self.schedules),
            "rearm_delay": self.rearm_delay,
            "inactive_audit_days": self.inactive_audit_days,
            "private_doors": (None if self.private_doors is None else list(self.private_doors)),
            "name": self.name,
        }
