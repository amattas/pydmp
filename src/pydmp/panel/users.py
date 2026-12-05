"""User codes and profiles (``?P=``, ``?U``) and the user-code cache behind ``check_code``."""

import asyncio
import logging
from typing import Final

from ..profile import UserProfile
from ..session.transport import DEFAULT_PORT
from ..user import UserCode
from ..wire import registry
from ..wire.pages._legacy import (
    UserCodesResponse,
    UserProfilesResponse,
    parse_user_codes,
    parse_user_profiles,
)
from .core import _PanelCore

_LOGGER = logging.getLogger(__name__)

_MAX_USER_PAGES: Final = 200
_LAST_USER: Final = 9999
_MAX_PROFILE_PAGES: Final = 50
_LAST_PROFILE: Final = 100


def _next_start(page: UserCodesResponse | UserProfilesResponse, start: int, last_allowed: int) -> int | None:
    """The next page's start number, or ``None`` when the walk is done (1.x continuation rule).

    The walk ends at the top of the range (``last_allowed``), and on a page whose last number is below
    its start (a corrupt reply), so it never walks backwards.
    """
    if not (page.has_more and page.last_number and page.last_number.isdigit()):
        return None
    last = int(page.last_number)
    if not start <= last < last_allowed:
        return None
    return last + 1


class UsersMixin(_PanelCore):
    """User codes, profiles and the code cache."""

    def __init__(self, port: int = DEFAULT_PORT, timeout: float = 10.0) -> None:
        """Initialize panel.

        Args:
            port: TCP port (default: 2011)
            timeout: Connection and reply timeout in seconds
        """
        super().__init__(port, timeout)
        self._user_cache_by_code: dict[str, UserCode] = {}
        self._user_cache_by_pin: dict[str, UserCode] = {}
        self._user_cache_lock = asyncio.Lock()

    async def get_user_codes(self) -> list[UserCode]:
        """Retrieve all user codes from the panel (de-obfuscating entries).

        Returns:
            The user codes, in panel order.

        Raises:
            DMPConnectionError: If not connected or the connection fails.
            DMPCommandError: If the panel refuses a page.
            DMPInvalidResponseError: If a reply or a row cannot be decoded.
        """
        session = self._require_session()
        users: list[UserCode] = []
        start: int | None = 0
        for _ in range(_MAX_USER_PAGES):
            crypto = self._crypto
            if start is None or crypto is None:
                break
            reply = await session.expect_data(registry.USER_CODES.build(user=start))
            page = parse_user_codes(reply.payload, crypto)
            users.extend(page.users)
            start = _next_start(page, start, _LAST_USER)
        return users

    async def get_user_profiles(self) -> list[UserProfile]:
        """Retrieve all user profiles from the panel.

        Returns:
            The profiles, in panel order.

        Raises:
            DMPConnectionError: If not connected or the connection fails.
            DMPCommandError: If the panel refuses a page.
            DMPInvalidResponseError: If a reply cannot be decoded.
        """
        session = self._require_session()
        profiles: list[UserProfile] = []
        start: int | None = 0
        for _ in range(_MAX_PROFILE_PAGES):
            if start is None:
                break
            page = parse_user_profiles((await session.expect_data(registry.USER_PROFILES.build(profile=start))).payload)
            profiles.extend(page.profiles)
            start = _next_start(page, start, _LAST_PROFILE)
        return profiles

    async def _refresh_user_cache(self) -> None:
        """Refresh internal user code cache from panel."""
        async with self._user_cache_lock:
            users = await self.get_user_codes()
            # Build the replacement maps fully, then swap the references atomically so a concurrent
            # check_code() never observes a partially-populated (or emptied) cache.
            by_code = {code: u for u in users if (code := (u.code or "").strip())}
            by_pin = {pin: u for u in users if (pin := (u.pin or "").strip())}
            self._user_cache_by_code = by_code
            self._user_cache_by_pin = by_pin

    def _cached(self, code: str, *, include_pin: bool) -> UserCode | None:
        user = self._user_cache_by_code.get(code)
        if not user and include_pin:
            user = self._user_cache_by_pin.get(code)
        return user

    async def check_code(
        self, code: str, *, include_pin: bool = True, refresh_if_missing: bool = True
    ) -> UserCode | None:
        """Check if a user code (or PIN) exists in the panel.

        Args:
            code: The code/PIN string to validate
            include_pin: If True, also match against PIN codes
            refresh_if_missing: If True, refresh cache on miss and retry once

        Returns:
            Matching UserCode or None if not found (also when a refresh fails).
        """
        if not (self._user_cache_by_code or self._user_cache_by_pin):
            try:
                await self._refresh_user_cache()
            except Exception as e:  # noqa: BLE001 - a failed refresh reads as "not found" (1.x contract)
                _LOGGER.debug("Initial user cache refresh failed: %s", e)
        user = self._cached(code, include_pin=include_pin)
        if user or not refresh_if_missing:
            return user
        try:
            await self._refresh_user_cache()
        except Exception as e:  # noqa: BLE001 - a failed refresh reads as "not found" (1.x contract)
            _LOGGER.debug("User cache refresh on miss failed: %s", e)
            return None
        return self._cached(code, include_pin=include_pin)
