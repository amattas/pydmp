"""Opt-in hazardous panel commands (docs/guide/safety.md): set time ``!D``, user and profile writes, forgive user."""

import logging
from dataclasses import replace
from datetime import datetime
from typing import Final

from ..exceptions import DMPInvalidParameterError, DMPInvalidResponseError
from ..model.users import UserCode, UserProfile
from ..safety import hazardous, sensitive
from ..wire import registry
from ..wire.encoders.profiles import encode_profile_row
from ..wire.encoders.users import encode_user_row, require_decoded, validate_user_write
from ..wire.fields import Digits
from ..wire.pages.users import decode_user_page
from ..wire.rows import EncodedRow
from ..wire.spec import Request
from .actions import read_clock
from .users import UsersMixin

_LOGGER = logging.getLogger(__name__)
_YEARS: Final = range(2000, 2100)  # !D sends YY; the panel reads it as 2000 + YY
_USER_NUMBER: Final = Digits("delete_user.number", 4, 1, 9999)  # users 0001-9999 ("Panel prerequisites")


class HazardousMixin(UsersMixin):
    """``set_clock()``, ``write_user()``, ``delete_user()``, ``write_profile()`` and ``forgive_user()``.

    Every member is in the hazardous tier: it needs ``allow_hazardous=True``.
    """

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

    def _user_row(self, user: UserCode) -> EncodedRow:
        """Encode ``user`` as a ``!P=`` row for this panel's firmware, account and key."""
        level, account, term = self._row_seed_inputs()
        return encode_user_row(user, level=level, account=account, key_term=term)

    async def _send_user_write(self, request: Request) -> None:
        """Send one ``!P=`` write and drop the user cache however the send ends (a lost ack may have landed)."""
        try:
            await self._require_session().expect_ack(request)
        finally:
            self._drop_user_cache()

    @hazardous(registry.WRITE_USER)
    @sensitive
    async def write_user(self, user: UserCode) -> None:
        """Add or replace one user: ``!P=<row>----`` (docs/protocol.md "Writes (hazardous)").

        On a ``!V2`` session the panel skips its own duplicate-code and forbidden-code checks, so the user is
        checked first, then every user is read (a full ``?P=`` scan, never the cache) and the code checked
        against them; a user row that cannot be read stops the write, since its code could be the duplicate.
        The read, the check, the encoding and the write run under one lock, on one connection, so two writes
        from this panel never both pass the check (writes from other clients cannot be excluded). The user
        cache behind :meth:`check_code` is dropped afterwards, even if the reply is lost.

        Args:
            user: The user; it must carry exactly the fields the panel's row layout has (``None`` for the
                others). Code 4-6 digits, PIN empty or 4-6 digits, at most 4 distinct profiles 0-100. The
                panel may store another PIN, or none (docs/protocol.md "Writes"): read the user back.

        Raises:
            DMPHazardousDisabledError: If the panel was built without ``allow_hazardous=True`` (raised first).
            DMPInvalidParameterError: If a field is invalid, or the code is forbidden or another user's
                (nothing is written; the message never carries a code, a PIN or another user).
            DMPCommandNAKError: If the panel refuses the write.
            DMPCommandRejectedError: If the panel answers ``--``.
            DMPConnectionError: If not connected, or the connection fails.
            DMPInvalidResponseError: If a reply is malformed or answers another command, a user row cannot
                be read or did not decode, or the panel has no user and the key is not 8 uppercase hex bytes
                (no row proves the row seed; open item 5 **[bench]**). Nothing is written.
            DMPUnsupportedFirmwareError: If no row layout covers the panel's firmware level.
        """
        self._require_session()
        validate_user_write(user, ())  # every check but the duplicate one, before the scan
        async with self._write_lock:
            existing = await self._user_codes(refuse_skips="write_user")
            validate_user_write(user, existing)
            if not existing and not self._key_term_proven:
                # Nothing proves the key term, and a read-back would decode with the same wrong keystream.
                raise DMPInvalidResponseError(
                    "write_user: no user row to check the row seed against; nothing is written"
                )
            # Encoded after the scan with no await before the send: one connection's seed, users and session.
            row = self._user_row(user)
            _LOGGER.info("Writing user %d", user.number)
            await self._send_user_write(registry.WRITE_USER.build(row=row))

    @hazardous(registry.WRITE_USER)
    @sensitive
    async def delete_user(self, number: int) -> None:
        """Delete one user: its ``!P=`` row with the code and PIN all ``F``, no profiles and a blank name.

        The user's current row is read first (one ``?P=<n>`` page) and every other field written back unchanged
        (docs/protocol.md "Writes (hazardous)"). Whether the panel still lists a deleted user is open item 9
        **[bench]**. The user cache behind :meth:`check_code` is dropped afterwards, even if the reply is lost.

        Args:
            number: The user, 1-9999.

        Raises:
            DMPHazardousDisabledError: If the panel was built without ``allow_hazardous=True`` (raised first).
            DMPInvalidParameterError: If ``number`` is not 1-9999 or the panel has no such user (nothing is
                written).
            DMPCommandNAKError: If the panel refuses the read or the write.
            DMPCommandRejectedError: If the panel answers ``--``.
            DMPConnectionError: If not connected, or the connection fails.
            DMPInvalidResponseError: If a reply is malformed or answers another command, or the page starting at
                the user has a row that cannot be read before any row of the user, or the user's row did not decode
                (a row seed mismatch would store other values than the delete fill; nothing is written).
            DMPUnsupportedFirmwareError: If no row layout covers the panel's firmware level.
        """
        self._require_session()
        _USER_NUMBER.render(number)
        async with self._write_lock:
            # Resolved under the lock: a delete queued across a reconnect reads and writes on the new connection.
            session = self._require_session()
            level, account, term = self._row_seed_inputs()
            data = await session.expect_data(registry.USER_CODES.build(user=number))
            page = decode_user_page(data, level=level, account=account, key_term=term)
            current = page.records[0] if page.records else None
            if page.skipped and (current is None or current.number != number):
                # The unreadable row may be user n's own: never report it as missing, never write past it.
                raise DMPInvalidResponseError("delete_user: the user's row could not be read; nothing is written")
            if current is None or current.number != number:
                raise DMPInvalidParameterError("delete_user.number: no such user")
            require_decoded((current,), "delete_user")
            row = self._user_row(replace(current, code="", pin="", profiles=(), name=""))
            _LOGGER.info("Deleting user %d", number)
            await self._send_user_write(registry.WRITE_USER.build(row=row))

    @hazardous(registry.WRITE_PROFILE)
    async def write_profile(self, profile: UserProfile) -> None:
        """Add or replace one profile: ``!U<row>---`` (docs/protocol.md "Writes (hazardous)").

        Args:
            profile: The profile; it must carry exactly the fields the panel's row layout has (``None`` for
                the others). Profile 1-100 (000 reads as all-zero; above 100 desynchronises), areas 1-32, private doors
                1-16. With no areas, menu options or audit days the panel clears it and stops listing it.

        Raises:
            DMPHazardousDisabledError: If the panel was built without ``allow_hazardous=True`` (raised first).
            DMPInvalidParameterError: If a field is out of range (nothing is written).
            DMPCommandNAKError: If the panel refuses the write.
            DMPCommandRejectedError: If the panel answers ``--``.
            DMPConnectionError: If not connected, or the connection fails.
            DMPInvalidResponseError: If a reply is malformed or answers another command.
            DMPUnsupportedFirmwareError: If no row layout covers the panel's firmware level.
        """
        session = self._require_session()
        row = encode_profile_row(profile, level=self.identity.firmware_level)
        _LOGGER.info("Writing profile %d", profile.number)
        await session.expect_ack(registry.WRITE_PROFILE.build(row=row))

    @hazardous(registry.FORGIVE_USER)
    async def forgive_user(self, number: int) -> None:
        """Forgive one user: ``!E009<p><uuuu>`` (docs/protocol.md "Do not send"; open item 10 **[bench]**).

        The firmware reads it as a volatile mask clear; user ``0000`` would clear every user, so it is refused.

        Args:
            number: The user, 1-9999.

        Raises:
            DMPHazardousDisabledError: If the panel was built without ``allow_hazardous=True`` (raised first).
            DMPInvalidParameterError: If ``number`` is not 1-9999 (nothing is sent).
            DMPCommandNAKError: If the panel answers ``-E``.
            DMPCommandRejectedError: If the panel answers ``--``.
            DMPConnectionError: If not connected, or the connection fails.
            DMPInvalidResponseError: If a reply is malformed or answers another command.
        """
        session = self._require_session()
        request = registry.FORGIVE_USER.build(user=number)
        _LOGGER.info("Forgiving user %d", number)
        await session.expect_ack(request)
