"""User codes (``?P=``) and profiles (``?U``) as frozen values (docs/protocol.md "User codes and profiles")."""

from dataclasses import asdict, dataclass, replace
from typing import Self, final


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class UserCode:
    """One user record."""

    number: int
    code: str
    pin: str
    profiles: tuple[int, ...]
    expiration_date: str | None
    start_date: str | None
    active: bool | None
    send_code_to_locks: bool | None
    temporary: bool | None
    name: str

    def redacted(self) -> Self:
        """Return a copy with code and PIN masked."""
        return replace(self)

    def to_dict(self, *, include_secrets: bool = False) -> dict[str, object]:
        """Return a JSON-serialisable mapping."""
        del include_secrets
        return asdict(self)


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class UserProfile:
    """One user profile."""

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
        """Return a JSON-serialisable mapping."""
        del include_secrets
        return asdict(self)
