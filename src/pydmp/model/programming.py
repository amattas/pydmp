"""Programming pages (``?ZL``/``?Zl``, ``?Za``, ``?Zi``, ``?ZF``) as frozen values.

docs/protocol.md "Programming pages ``?Z…``". Each record carries typed attributes where the reference states
the encoding, and every other field of the row as its raw wire text in ``fields``, keyed by Remote Link's field
id in lower case (``ARMD_AREAS`` -> ``"armd_areas"``). ``fields`` is read-only and left out of the hash, so every
record is hashable. Code letters are the reference's; member names are Remote Link's **[name: L]**.

Field meanings follow Remote Link's field ids and are not yet checked against known programming (**[bench]**,
open item 7); widths and offsets are **[F+L]**.
"""

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Final, Literal, final

_ACCOUNT_FIELD: Final = "acct_num"


class ZoneType(StrEnum):
    """A zone's type code (``?ZL`` offset 3); the only source of zone type on the command port."""

    NIGHT = "NT"
    DAY = "DY"
    EXIT = "EX"
    FIRE = "FI"
    PANIC = "PN"
    EMERGENCY = "EM"
    SUPERVISORY = "SV"
    AUXILIARY_1 = "A1"
    AUXILIARY_2 = "A2"
    FIRE_VERIFY = "FV"
    ARMING = "AR"
    CARBON_MONOXIDE = "CO"
    INSTANT = "IN"
    DOORBELL = "DB"
    BLANK = "--"
    UNUSED = "UN"


class BadZones(StrEnum):
    """What an area does with faulted zones when armed (``?Za`` offset 8; meaning **[bench]**, open item 7)."""

    BYPASS = "B"
    FORCE = "F"
    REFUSE = "R"


class DualAuthority(StrEnum):
    """Which area actions need two users (``?Za`` offset 15, firmware 182 and later; **[bench]**, open item 7)."""

    NO = "N"
    ARM = "R"
    DISARM = "D"
    ALL = "A"


def _plain(fields: Mapping[str, str], *, drop: frozenset[str] = frozenset()) -> dict[str, str]:
    return {key: value for key, value in fields.items() if key not in drop}


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class ZoneProgramming:
    """One ``?ZL``/``?Zl`` zone row.

    Field meanings follow Remote Link's field ids and are not yet checked against known programming
    (**[bench]**, open item 7); widths and offsets are **[F+L]**.

    Attributes:
        number: The zone number, 1-999.
        name: The zone name, trimmed.
        zone_type: The zone type.
        area: The zone's area (``AR`` zones always read 1).
        armed_areas: The areas an arming zone arms, ascending; empty for other zones (the cell reads ``-``).
            Mask bit ``a-1`` is read as area ``a`` (**[bench]**, open item 5).
        wireless: The wireless flag (written for zones above 137 only; ``False`` when unwritten).
        wireless_serial: The wireless serial number as sent.
        fields: Every field of the row as its raw text.
    """

    number: int
    name: str
    zone_type: ZoneType
    area: int
    armed_areas: tuple[int, ...]
    wireless: bool
    wireless_serial: str
    fields: Mapping[str, str] = field(hash=False)

    def to_dict(self, *, include_secrets: bool = False) -> dict[str, object]:
        """Return a JSON-serialisable mapping.

        Args:
            include_secrets: Accepted for the value-type contract; a zone row carries no secret.

        Returns:
            The attributes, tuples as lists, the type as its code and ``fields`` as a dict.
        """
        del include_secrets
        return {
            "number": self.number,
            "name": self.name,
            "zone_type": str(self.zone_type),
            "area": self.area,
            "armed_areas": list(self.armed_areas),
            "wireless": self.wireless,
            "wireless_serial": self.wireless_serial,
            "fields": _plain(self.fields),
        }


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class AreaProgramming:
    """One ``?Za`` area row.

    Field meanings follow Remote Link's field ids and are not yet checked against known programming
    (**[bench]**, open item 7); widths and offsets are **[F+L]**.

    Attributes:
        number: The area number, 1-32.
        name: The area name, trimmed.
        account: The area's 5-digit account number as sent; it identifies the panel, so :meth:`to_dict` leaves
            it out by default.
        bad_zones: What arming does with faulted zones.
        dual_authority: The dual-authority setting; ``None`` below firmware 182, where the position is the
            two-man-rule flag (``fields["two_man"]``).
        late_arm_delay: The late-to-close / arm delay.
        fields: Every field of the row as its raw text.
    """

    number: int
    name: str
    account: str
    bad_zones: BadZones
    dual_authority: DualAuthority | None
    late_arm_delay: int
    fields: Mapping[str, str] = field(hash=False)

    def to_dict(self, *, include_secrets: bool = False) -> dict[str, object]:
        """Return a JSON-serialisable mapping.

        Args:
            include_secrets: Include the account number (attribute and ``fields`` key); left out by default.

        Returns:
            The attributes, enums as their codes and ``fields`` as a dict.
        """
        account: dict[str, object] = {"account": self.account} if include_secrets else {}
        drop = frozenset() if include_secrets else frozenset({_ACCOUNT_FIELD})
        return {
            "number": self.number,
            "name": self.name,
            **account,
            "bad_zones": str(self.bad_zones),
            "dual_authority": None if self.dual_authority is None else str(self.dual_authority),
            "late_arm_delay": self.late_arm_delay,
            "fields": _plain(self.fields, drop=drop),
        }


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class OutputProgramming:
    """One ``?Zi`` output row.

    Field meanings follow Remote Link's field ids and are not yet checked against known programming
    (**[bench]**, open item 7); widths and offsets are **[F+L]**.

    Attributes:
        number: The output number, 1-999.
        name: The output name, trimmed.
        serial: The wireless serial number as sent (unwritten for wired outputs).
        fields: Every field of the row as its raw text.
    """

    number: int
    name: str
    serial: str
    fields: Mapping[str, str] = field(hash=False)

    def to_dict(self, *, include_secrets: bool = False) -> dict[str, object]:
        """Return a JSON-serialisable mapping.

        Args:
            include_secrets: Accepted for the value-type contract; an output row carries no secret.

        Returns:
            The attributes and ``fields`` as a dict.
        """
        del include_secrets
        return {"number": self.number, "name": self.name, "serial": self.serial, "fields": _plain(self.fields)}


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class DeviceProgramming:
    """One ``?ZF`` device row.

    Field meanings follow Remote Link's field ids and are not yet checked against known programming
    (**[bench]**, open item 7); widths and offsets are **[F+L]**.

    Attributes:
        number: The device number, 1-96.
        name: The device name, trimmed.
        access_areas: The access areas, ascending.
        egress_areas: The egress areas, ascending. Both read mask bit ``a-1`` as area ``a`` (**[bench]**,
            open item 5).
        serial: The serial number as sent.
        fields: Every field of the row as its raw text.
    """

    number: int
    name: str
    access_areas: tuple[int, ...]
    egress_areas: tuple[int, ...]
    serial: str
    fields: Mapping[str, str] = field(hash=False)

    def to_dict(self, *, include_secrets: bool = False) -> dict[str, object]:
        """Return a JSON-serialisable mapping.

        Args:
            include_secrets: Accepted for the value-type contract; a device row carries no secret.

        Returns:
            The attributes, tuples as lists and ``fields`` as a dict.
        """
        del include_secrets
        return {
            "number": self.number,
            "name": self.name,
            "access_areas": list(self.access_areas),
            "egress_areas": list(self.egress_areas),
            "serial": self.serial,
            "fields": _plain(self.fields),
        }


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class OutputGroup:
    """One ``?ZG`` output group row.

    Attributes:
        number: The output group number, 1-20.
        outputs: The group's output selectors as sent (``001``, ``Dnn``, ``Gnn``, ``Fnn``), in slot order;
            empty (``000``) slots are left out.
        name: The group name, trimmed.
    """

    number: int
    outputs: tuple[str, ...]
    name: str

    def to_dict(self, *, include_secrets: bool = False) -> dict[str, object]:
        """Return a JSON-serialisable mapping.

        Args:
            include_secrets: Accepted for the value-type contract; an output group carries no secret.

        Returns:
            The attributes, the outputs as a list.
        """
        del include_secrets
        return {"number": self.number, "outputs": list(self.outputs), "name": self.name}


type FobButton = Literal["top", "bottom", "left", "right"]
"""A key-fob button by position (Remote Link's B1 top, B4 bottom, B2 left, B3 right)."""


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class KeyFobButton:
    """One button of a ``?ZK`` key fob.

    Attributes:
        position: Which button.
        action: The button action code as sent (2 digits; ``00`` unused).
        areas: The areas the action applies to, ascending.
        press_time: The press-time code as sent (``0`` short, ``1`` long).
        output: The output selector as sent (``001``, ``Dnn``, ``Gnn``, ``Fnn``), or ``None`` for none.
        output_action: The output action letter, one of ``OPSMFT`` (``O`` off, ``P`` pulse, ``S`` steady,
            ``M`` momentary, ``T`` toggle; ``F`` is unnamed).
    """

    position: FobButton
    action: str
    areas: tuple[int, ...]
    press_time: str
    output: str | None
    output_action: str

    def to_dict(self, *, include_secrets: bool = False) -> dict[str, object]:
        """Return a JSON-serialisable mapping.

        Args:
            include_secrets: Accepted for the value-type contract; a button carries no secret.

        Returns:
            The attributes, the areas as a list.
        """
        del include_secrets
        return {**asdict(self), "areas": list(self.areas)}


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class KeyFob:
    """One ``?ZK`` key-fob record.

    Attributes:
        number: The key-fob number.
        user_number: The user the fob belongs to, or ``None`` (``32000``) for none.
        serial: The 8-digit serial number as sent, or ``None`` (``00000000``) when unset.
        supervision: The supervision-time code as sent (1 digit).
        button_count: How many buttons the fob has.
        buttons: The four buttons, top, bottom, left, right.
    """

    number: int
    user_number: int | None
    serial: str | None
    supervision: str
    button_count: int
    buttons: tuple[KeyFobButton, ...]

    def to_dict(self, *, include_secrets: bool = False) -> dict[str, object]:
        """Return a JSON-serialisable mapping.

        Args:
            include_secrets: Accepted for the value-type contract; a key fob carries no secret.

        Returns:
            The attributes, the buttons as a list of mappings.
        """
        return {
            "number": self.number,
            "user_number": self.user_number,
            "serial": self.serial,
            "supervision": self.supervision,
            "button_count": self.button_count,
            "buttons": [button.to_dict(include_secrets=include_secrets) for button in self.buttons],
        }


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class Holiday:
    """One programmed ``?ZH`` holiday slot.

    Attributes:
        number: The slot, 1-40.
        holiday_class: The holiday class letter as sent (``A``, ``B``, ``C``).
        month: The month, 1-12.
        day: The day of the month, 1-31.
    """

    number: int
    holiday_class: str
    month: int
    day: int

    def to_dict(self, *, include_secrets: bool = False) -> dict[str, object]:
        """Return a JSON-serialisable mapping.

        Args:
            include_secrets: Accepted for the value-type contract; a holiday carries no secret.

        Returns:
            The attributes.
        """
        del include_secrets
        return {"number": self.number, "holiday_class": self.holiday_class, "month": self.month, "day": self.day}


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class ProgrammingScan[T]:
    """The result of one programming read.

    A row missing from ``records`` is not proof that it is unprogrammed: it may have been malformed and
    skipped. Treat a zone as stale only when it reads :attr:`ZoneType.UNUSED` in a scan with ``skipped == 0``;
    a read that returns no row proves nothing.

    Attributes:
        records: The decoded rows, in panel order.
        skipped: How many malformed rows were dropped; when not 0, ``records`` may be incomplete.
    """

    records: tuple[T, ...]
    skipped: int = 0
