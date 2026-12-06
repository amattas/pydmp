"""Opt-in hazardous panel commands (docs/guide/safety.md): set time ``!D``."""

import logging
from datetime import datetime
from typing import Final

from ..exceptions import DMPInvalidParameterError
from ..safety import hazardous
from ..wire import registry
from .actions import read_clock
from .core import _PanelCore

_LOGGER = logging.getLogger(__name__)
_YEARS: Final = range(2000, 2100)  # !D sends YY; the panel reads it as 2000 + YY


class HazardousMixin(_PanelCore):
    """``set_clock()`` (hazardous tier: needs ``allow_hazardous=True``)."""

    @hazardous(registry.SET_CLOCK)
    async def set_clock(self, when: datetime, *, offset_code: int | None = None) -> None:
        """Set the panel clock: ``!D<hh><mm><ss><MM><DD><YY><w><zz>`` (docs/protocol.md "Set time ``!D``").

        The panel answers ``+D`` to every ``!D``, valid or not (open item 6 **[bench]**), so every field is
        checked here and a ``None`` return proves nothing: read the clock back with :meth:`get_clock` to
        confirm it. The weekday is computed from ``when`` (Sunday = 1). With no ``offset_code``, the panel's
        current one is read first (one ``?EM`` round trip) and echoed, so ``when`` is written unchanged.

        Args:
            when: Panel-local wall time, naive (no ``tzinfo``), year 2000-2099; seconds are sent, microseconds
                dropped.
            offset_code: The ``zz`` sent, 0-23. The panel never stores it: it shifts the written hour by
                f(``offset_code``) - f(its own ``?EM`` ``zz``), f(x) = x - 12 if x > 11 else x + 12, rolling the
                date with it. ``None`` (default) echoes the panel's code, so ``when`` is written unchanged.

        Raises:
            DMPHazardousDisabledError: If the panel was built without ``allow_hazardous=True`` (raised first).
            DMPInvalidParameterError: If ``when`` is not a naive ``datetime`` in 2000-2099 or ``offset_code``
                is not an ``int`` 0-23 (nothing is sent).
            DMPCommandNAKError: If the panel refuses the clock read.
            DMPCommandRejectedError: If the panel answers ``--``.
            DMPConnectionError: If not connected, or the connection fails.
            DMPInvalidResponseError: If a reply is malformed or answers another command.
        """
        if not isinstance(when, datetime) or when.tzinfo is not None:
            raise DMPInvalidParameterError("when: must be a naive datetime; pass panel-local wall time")
        if when.year not in _YEARS:
            raise DMPInvalidParameterError(f"when: year must be {_YEARS[0]}-{_YEARS[-1]}")
        session = self._require_session()
        if offset_code is None:
            offset_code = (await read_clock(session)).offset_code
        request = registry.SET_CLOCK.build(
            hh=when.hour,
            mm=when.minute,
            ss=when.second,
            month=when.month,
            day=when.day,
            yy=when.year % 100,
            w=when.isoweekday() % 7 + 1,
            zz=offset_code,
        )
        _LOGGER.info("Setting the panel clock to %s (offset code %d)", when.isoformat(timespec="seconds"), offset_code)
        await session.expect_ack(request)
