"""User codes and profiles (``?P=``, ``?U``) and the user-code cache behind ``check_code``."""

import functools
import logging
from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Final, override

from ..exceptions import DMPConnectionError, DMPInvalidResponseError
from ..model.snapshot import FirmwareLevel
from ..model.users import UserCode, UserProfile
from ..safety import sensitive
from ..session.paging import iter_numbered_rows
from ..session.session import Session
from ..wire import registry
from ..wire.layouts import NumberedPage
from ..wire.pages.profiles import decode_profile_page
from ..wire.pages.users import decode_user_page
from ..wire.replies import Data
from ..wire.spec import CommandSpec
from .core import _PanelCore

_LOGGER = logging.getLogger(__name__)

_LAST_USER: Final = 9999
_LAST_PROFILE: Final = 100
_CACHE_READS: Final = 3
"""Reads of the users a cache refresh makes before giving up when a write invalidates each one."""


async def _scan[T](
    session: Session,
    spec: CommandSpec,
    limit: int,
    decode: Callable[[Data], NumberedPage[T]],
    *,
    refuse_skips: str | None = None,
) -> list[T]:
    """Every record of a numbered query from 0; one count-only WARNING when rows were skipped.

    Raises:
        DMPInvalidResponseError: If rows were skipped and ``refuse_skips`` names the caller that cannot use a
            partial list.
    """
    records: list[T] = []
    skipped = 0
    async for page in iter_numbered_rows(session, spec, 0, limit=limit, decode=decode):
        records.extend(page.records)
        skipped += page.skipped
    if skipped and refuse_skips is not None:
        raise DMPInvalidResponseError(f"{refuse_skips}: {skipped} row(s) could not be read; refusing a partial list")
    if skipped:
        _LOGGER.warning("%s scan skipped %d malformed rows", "*" + min(spec.reply_codes), skipped)
    return records


class UsersMixin(_PanelCore):
    """User codes, profiles and the code cache."""

    # Empty until the first refresh, which replaces both maps (never mutated in place).
    _user_cache_by_code: Mapping[str, UserCode] = MappingProxyType({})
    _user_cache_by_pin: Mapping[str, UserCode] = MappingProxyType({})

    @override
    def _reset_connection_state(self) -> None:
        """Also empty the user cache, so a code is never matched against another connection's users."""
        super()._reset_connection_state()
        self._user_cache_by_code, self._user_cache_by_pin = {}, {}
        self._user_cache_loaded = False

    def _require_ready(self) -> tuple[Session, int]:
        """Return the live session and the ``?P=`` seed term once ``connect()`` has finished (identity read).

        Raises:
            DMPConnectionError: If not connected, or a ``connect()`` is still logging in or reading the identity.
        """
        session, term = self._require_session(), self._key_term
        if term is None:
            raise DMPConnectionError("Not connected to panel")
        return session, term

    @sensitive
    async def get_user_codes(self) -> list[UserCode]:
        """Read every populated user (``?P=0000``, then ``?P=<last+1>`` up to user 9999), deobfuscated.

        Returns:
            The users, in number order; malformed rows are skipped (one WARNING gives their count).

        Raises:
            DMPConnectionError: If not connected, connect() has not finished, or the connection fails.
            DMPCommandRejectedError: If the panel answers a page ``--``.
            DMPCommandNAKError: If the panel refuses a page.
            DMPInvalidResponseError: If a reply is not a ``*P=`` page or the pager does not advance.
            DMPUnsupportedFirmwareError: If no row layout covers the panel's firmware level.
        """
        return await self._user_codes()

    async def _user_codes(self, *, refuse_skips: str | None = None) -> list[UserCode]:
        """:meth:`get_user_codes`; with ``refuse_skips``, an unreadable row raises instead of being skipped."""
        session, term = self._require_ready()
        level, account = self.identity.firmware_level, self._account_number
        decode = functools.partial(decode_user_page, level=level, account=account, key_term=term)
        return await _scan(session, registry.USER_CODES, _LAST_USER, decode, refuse_skips=refuse_skips)

    def _row_seed_inputs(self) -> tuple[FirmwareLevel, int, int]:
        """The firmware level, account number and key term a ``?P=``/``!P=`` row is coded with."""
        if self._key_term is None:
            raise DMPConnectionError("Not connected to panel")
        return self.identity.firmware_level, self._account_number, self._key_term

    @sensitive
    async def get_user_profiles(self) -> list[UserProfile]:
        """Read every populated profile (``?U000``, then ``?U<last+1>`` up to profile 100).

        Returns:
            The profiles, in number order; malformed rows are skipped (one WARNING gives their count).

        Raises:
            DMPConnectionError: If not connected, connect() has not finished, or the connection fails.
            DMPCommandRejectedError: If the panel answers a page ``--``.
            DMPCommandNAKError: If the panel refuses a page.
            DMPInvalidResponseError: If a reply is not a ``*U`` page or the pager does not advance.
            DMPUnsupportedFirmwareError: If no row layout covers the panel's firmware level.
        """
        session, _ = self._require_ready()
        decode = functools.partial(decode_profile_page, level=self.identity.firmware_level)
        return await _scan(session, registry.USER_PROFILES, _LAST_PROFILE, decode)

    async def _refresh_user_cache(self) -> None:
        """Refresh internal user code cache from panel.

        A read that a write invalidated while it ran (:meth:`_drop_user_cache`) is discarded and the users are
        read again, up to :data:`_CACHE_READS` reads, so a caller never takes an unloaded cache as "no such user".

        Raises:
            DMPConnectionError: If the connection the users were read on is no longer the panel's (a
                ``disconnect()`` or reconnect ran during the read); the cache stays
                as that call left it.
            DMPInvalidResponseError: If a write invalidated every read; the cache stays unloaded.
        """
        async with self._user_cache_lock:
            for _ in range(_CACHE_READS):
                session, generation = self._session, self._user_cache_generation
                users = await self.get_user_codes()
                if self._session is not session:
                    raise DMPConnectionError("Not connected to panel")
                if self._user_cache_generation == generation:
                    # Build the replacement maps fully, then swap the references atomically so a concurrent
                    # check_code() never observes a partially-populated (or emptied) cache.
                    self._user_cache_by_code, self._user_cache_by_pin = (
                        {user.code: user for user in users if user.code},
                        {user.pin: user for user in users if user.pin},
                    )
                    self._user_cache_loaded = True
                    return
        raise DMPInvalidResponseError(f"user cache: a write changed the users during each of {_CACHE_READS} reads")

    def _drop_user_cache(self) -> None:
        """Forget the cached users after a write; the next :meth:`check_code` reads them again.

        Synchronous, so a cancelled writer cannot skip it; a refresh already reading the users when it runs
        discards what it read instead of installing it.
        """
        self._user_cache_generation += 1
        self._forget_users()

    def _forget_users(self) -> None:
        self._user_cache_by_code, self._user_cache_by_pin = {}, {}
        self._user_cache_loaded = False

    def _cached(self, code: str, *, include_pin: bool) -> UserCode | None:
        user = self._user_cache_by_code.get(code)
        if not user and include_pin:
            user = self._user_cache_by_pin.get(code)
        return user

    @sensitive
    async def check_code(
        self, code: str, *, include_pin: bool = True, refresh_if_missing: bool = True
    ) -> UserCode | None:
        """Look a user code (or PIN) up in the user cache, reading the users first when it is not loaded yet.

        The cache is replaced in one step after a complete read, so a concurrent caller never sees it emptied.
        ``connect()`` and ``disconnect()`` empty it, so it never answers for another connection.

        Args:
            code: The code or PIN to look up.
            include_pin: Also match PINs.
            refresh_if_missing: On a miss, read the users again and look once more (not when this call
                has just read them).

        Returns:
            The matching user, or ``None`` when no user has it.

        Raises:
            DMPError: Whatever :meth:`get_user_codes` raises when the cache must be read (for example
                ``DMPCommandRejectedError`` or ``DMPTimeoutError``); a failed read leaves the cache as it was.
            DMPConnectionError: If a ``disconnect()`` or reconnect ran during the read.
            DMPInvalidResponseError: If a user write (``write_user()``, ``delete_user()``) landed during each of
                its three reads; the cache is then left unloaded, so the next call reads the users again.
        """
        refreshed = not self._user_cache_loaded
        if refreshed:
            await self._refresh_user_cache()
        user = self._cached(code, include_pin=include_pin)
        if user is not None or not refresh_if_missing or refreshed:
            return user
        await self._refresh_user_cache()
        return self._cached(code, include_pin=include_pin)
