"""The ``?ZQ`` output options record (docs/protocol.md "Programming pages ``?Z…``", ``?ZQ`` output options).

Frozen values; the decoder is :func:`pydmp.wire.pages.programming.decode_output_options`.
"""

import dataclasses
from dataclasses import dataclass
from typing import final


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class OutputAssignments:
    """The output assigned to each panel condition, as an output selector (``001``, ``Dnn``, ``Gnn``, ``Fnn``).

    ``None`` means no output (``000``), unwritten (``-``), or a role the panel's firmware level does not send.

    Attributes:
        comm_fail: Communication failure.
        fire_alarm: Fire alarm.
        fire_trouble: Fire trouble.
        ambush: Ambush.
        entry: Entry delay.
        exit: Exit delay.
        ready: Ready.
        phone_trouble: Phone line trouble.
        late_to_close: Late to close.
        device_fail: Device fail (missing device).
        sensor_reset: Sensor reset.
        panic_alarm: Panic alarm.
        closing_wait: Closing wait.
        arm_alarm: Arm alarm.
        supervisory_alarm: Supervisory alarm.
        end_exit: End of exit delay.
        disarmed: Disarmed.
        burglary: Burglary (level 183 and later).
        ac_fail: AC power fail (level 183 and later).
        home_perimeter: Home or perimeter armed (level 114 and later).
        all_away: All or away armed (level 114 and later).
        sleep: Sleep armed (level 114 and later).
        carbon_monoxide: Carbon monoxide alarm (level 183 and later).
        lockdown: Lockdown (level 191 and later).
        zone_monitor: Zone monitor (level 192 and later).
    """

    comm_fail: str | None = None
    fire_alarm: str | None = None
    fire_trouble: str | None = None
    ambush: str | None = None
    entry: str | None = None
    exit: str | None = None
    ready: str | None = None
    phone_trouble: str | None = None
    late_to_close: str | None = None
    device_fail: str | None = None
    sensor_reset: str | None = None
    panic_alarm: str | None = None
    closing_wait: str | None = None
    arm_alarm: str | None = None
    supervisory_alarm: str | None = None
    end_exit: str | None = None
    disarmed: str | None = None
    burglary: str | None = None
    ac_fail: str | None = None
    home_perimeter: str | None = None
    all_away: str | None = None
    sleep: str | None = None
    carbon_monoxide: str | None = None
    lockdown: str | None = None
    zone_monitor: str | None = None

    def to_dict(self, *, include_secrets: bool = False) -> dict[str, object]:
        """Return a JSON-serialisable mapping.

        Args:
            include_secrets: Accepted for the value-type contract; output assignments carry no secret.

        Returns:
            Each role's selector (or ``None``) by role name.
        """
        del include_secrets
        return dataclasses.asdict(self)


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class OutputOptions:
    """The panel's ``?ZQ`` output options.

    Attributes:
        cutoff_outputs: The outputs (1-6) that turn off after the cutoff time, ascending.
        cutoff_minutes: The cutoff time in minutes.
        heat_saver_temperature: The heat saver temperature, or ``None`` when off (``00``).
        cool_saver_temperature: The cool saver temperature, or ``None`` when off (``00``).
        assignments: The output assigned to each panel condition.
    """

    cutoff_outputs: tuple[int, ...]
    cutoff_minutes: int
    heat_saver_temperature: int | None
    cool_saver_temperature: int | None
    assignments: OutputAssignments

    def to_dict(self, *, include_secrets: bool = False) -> dict[str, object]:
        """Return a JSON-serialisable mapping.

        Args:
            include_secrets: Accepted for the value-type contract; output options carry no secret.

        Returns:
            The attributes, the cutoff outputs as a list and the assignments as a mapping.
        """
        return {
            "cutoff_outputs": list(self.cutoff_outputs),
            "cutoff_minutes": self.cutoff_minutes,
            "heat_saver_temperature": self.heat_saver_temperature,
            "cool_saver_temperature": self.cool_saver_temperature,
            "assignments": self.assignments.to_dict(include_secrets=include_secrets),
        }
