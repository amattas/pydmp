"""User codes and profiles (``?P=``, ``?U``) and the user-code cache behind ``check_code``."""

import asyncio
import functools
import logging
from collections.abc import Callable
from typing import Final

from ..exceptions import DMPConnectionError, DMPInvalidResponseError
from ..model.snapshot import FirmwareLevel
from ..model.users import UserCode, UserProfile
from ..safety import sensitive
from ..session.paging import iter_numbered_rows
from ..session.session import Session
from ..session.transport import DEFAULT_PORT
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

    def __init__(self, port: int = DEFAULT_PORT, timeout: float = 10.0, *, allow_hazardous: bool = False) -> None:
        """Initialize panel.

        Args:
            port: TCP port (default: 2011)
            timeout: Connection and reply timeout in seconds
            allow_hazardous: Allow hazardous commands (docs/guide/safety.md).
        """
        super().__init__(port, timeout, allow_hazardous=allow_hazardous)
        self._user_cache_by_code: dict[str, UserCode] = {}
        self._user_cache_by_pin: dict[str, UserCode] = {}
        self._user_cache_lock = asyncio.Lock()
        self._user_cache_loaded = False

    @sensitive
    async def get_user_codes(self) -> list[UserCode]:
        """Read every populated user (``?P=0000``, then ``?P=<last+1>`` up to user 9999), deobfuscated.

        Returns:
            The users, in number order; malformed rows are skipped (one WARNING gives their count).

        Raises:
            DMPConnectionError: If not connected or the connection fails.
            DMPCommandRejectedError: If the panel answers a page ``--``.
            DMPCommandNAKError: If the panel refuses a page.
            DMPInvalidResponseError: If a reply is not a ``*P=`` page or the pager does not advance.
            DMPUnsupportedFirmwareError: If no row layout covers the panel's firmware level.
        """
        return await self._user_codes()

    async def _user_codes(self, *, refuse_skips: str | None = None) -> list[UserCode]:
        """:meth:`get_user_codes`; with ``refuse_skips``, an unreadable row raises instead of being skipped."""
        session = self._require_session()
        level, account, term = self._row_seed_inputs()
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
            DMPConnectionError: If not connected or the connection fails.
            DMPCommandRejectedError: If the panel answers a page ``--``.
            DMPCommandNAKError: If the panel refuses a page.
            DMPInvalidResponseError: If a reply is not a ``*U`` page or the pager does not advance.
            DMPUnsupportedFirmwareError: If no row layout covers the panel's firmware level.
        """
        session = self._require_session()
        decode = functools.partial(decode_profile_page, level=self.identity.firmware_level)
        return await _scan(session, registry.USER_PROFILES, _LAST_PROFILE, decode)

    async def _refresh_user_cache(self) -> None:
        """Refresh internal user code cache from panel."""
        async with self._user_cache_lock:
            users = await self.get_user_codes()
            # Build the replacement maps fully, then swap the references atomically so a concurrent
            # check_code() never observes a partially-populated (or emptied) cache.
            self._user_cache_by_code, self._user_cache_by_pin = (
                {user.code: user for user in users if user.code},
                {user.pin: user for user in users if user.pin},
            )
            self._user_cache_loaded = True

    async def _drop_user_cache(self) -> None:
        """Forget the cached users after a write; the next :meth:`check_code` reads them again.

        They are forgotten at once (even if this task is cancelled while it waits for the lock), then again under
        the lock, after any refresh that read the panel before the write.
        """
        self._forget_users()
        async with self._user_cache_lock:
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
        """Look a user code (or PIN) up in the user cache, reading the users first when the cache is empty.

        The cache is replaced in one step after a complete read, so a concurrent caller never sees it emptied.

        Args:
            code: The code or PIN to look up.
            include_pin: Also match PINs.
            refresh_if_missing: On a miss, read the users again and look once more.

        Returns:
            The matching user, or ``None`` when no user has it.

        Raises:
            DMPError: Whatever :meth:`get_user_codes` raises when the cache must be read (for example
                ``DMPCommandRejectedError`` or ``DMPTimeoutError``); a failed read leaves the cache as it was.
        """
        if not (self._user_cache_by_code or self._user_cache_by_pin):
            await self._refresh_user_cache()
        user = self._cached(code, include_pin=include_pin)
        if user is not None or not refresh_if_missing:
            return user
        await self._refresh_user_cache()
        return self._cached(code, include_pin=include_pin)
