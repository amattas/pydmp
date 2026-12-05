"""High-level async panel controller."""

import asyncio
import inspect
import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any

from .area import Area
from .const.events import DMPEventType
from .const.protocol import DEFAULT_PORT
from .exceptions import DMPAuthenticationError, DMPConnectionError, DMPInvalidResponseError
from .output import Output
from .profile import UserProfile
from .protocol import (
    DMPProtocol,
    OutputsResponse,
    StatusResponse,
    UserCodesResponse,
    UserProfilesResponse,
)
from .status_parser import parse_s3_message
from .transport import DMPTransport
from .user import UserCode
from .wire import registry
from .wire.codes import NakCode
from .wire.framing import encode_request
from .wire.replies import Nak
from .wire.spec import Request
from .zone import Zone

_LOGGER = logging.getLogger(__name__)

# Active connection guard: one connection per (host, port, account)
_ACTIVE_CONNECTIONS: set[tuple[str, int, str]] = set()

# Legacy NAK match kept unchanged; docs/protocol.md "Login !V2" lists the real
# replies (success +V0/+V1, failure -VC/-VA/-VB/-VU), pending the login rework.
_AUTH_NAK_RE = re.compile(rb"@[ 0-9]*-V2")


class DMPPanel:
    """High-level async interface to DMP panel."""

    def __init__(self, port: int = DEFAULT_PORT, timeout: float = 10.0):
        """Initialize panel.

        Args:
            port: TCP port (default: 2011)
            timeout: Connection timeout in seconds
        """
        self.port = port
        self.timeout = timeout

        self._connection: DMPTransport | None = None
        self._protocol: DMPProtocol | None = None
        self._active_key: tuple[str, int, str] | None = None
        self._areas: dict[int, Area] = {}
        self._zones: dict[int, Zone] = {}
        self._outputs: dict[int, Output] = {}
        self._keepalive_task: Any | None = None
        self._keepalive_interval: float = 10.0
        # User code cache
        self._user_cache_by_code: dict[str, UserCode] = {}
        self._user_cache_by_pin: dict[str, UserCode] = {}
        self._user_cache_lock = asyncio.Lock()
        self._status_callbacks: dict[Any, Any] = {}

        _LOGGER.debug("Panel initialized")

    @property
    def is_connected(self) -> bool:
        """Check if connected to panel."""
        return self._connection is not None and self._connection.is_connected

    async def connect(
        self,
        host: str,
        account: str,
        remote_key: str,
    ) -> None:
        """Connect to panel and authenticate.

        Args:
            host: Panel IP address or hostname
            account: 5-digit account number
            remote_key: Remote key for authentication

        Raises:
            DMPAuthenticationError: If the panel rejects the remote key
            DMPConnectionError: If connection fails
            DMPInvalidParameterError: If the remote key is not 8 printable ASCII bytes (before any I/O)
            DMPTimeoutError: If the connection attempt times out
        """
        if self.is_connected:
            _LOGGER.warning("Already connected")
            return
        login = registry.LOGIN.build(key=remote_key)

        _LOGGER.info(f"Connecting to panel at {host}:{self.port}")

        # Guard against multiple active connections to the same panel.
        # An entry left behind by this same instance (e.g. after an
        # unexpected socket drop) must not block its own reconnect; only a
        # registration owned by a different live instance is rejected.
        key = (host, self.port, account)
        if key in _ACTIVE_CONNECTIONS and key != self._active_key:
            raise DMPConnectionError(
                f"Active connection already exists for {host}:{self.port} account {account}. "
                "Only one connection is allowed."
            )

        self._connection = DMPTransport(host, self.port, self.timeout)
        self._protocol = DMPProtocol(account, remote_key)
        await self._connection.connect()
        _LOGGER.info("Authenticating panel session")
        response = await self._send_request(login)
        if _AUTH_NAK_RE.search(response):
            # Release the socket so a retry (e.g. after a reauth) can reconnect.
            _LOGGER.error("Panel rejected remote key for account %s", account)
            await self._connection.disconnect()
            self._connection = None
            raise DMPAuthenticationError(f"Panel rejected the remote key for account {account}")
        _LOGGER.info("Authentication successful")

        # Register active connection
        _ACTIVE_CONNECTIONS.add(key)
        self._active_key = key

        _LOGGER.info("Panel connected")

    async def disconnect(self) -> None:
        """Disconnect from panel.

        Always releases the active-connection registration and clears state,
        even when the transport has already dropped, so a later ``connect()``
        can succeed.
        """
        # Nothing to release and nothing to tear down.
        if self._connection is None and self._active_key is None:
            return

        _LOGGER.info("Disconnecting from panel")
        # Stop keep-alive loop if running
        await self.stop_keepalive()
        # Send panel disconnect command only if the link is still up.
        try:
            if self.is_connected and self._connection and self._protocol:
                _LOGGER.debug("Sending panel disconnect command")
                await self._send_request(registry.LOGOUT.build())
        except Exception as e:
            _LOGGER.debug("Panel disconnect send failed: %s", e)

        # Cleanup active connection guard (must happen even after a drop).
        if self._active_key is not None:
            _ACTIVE_CONNECTIONS.discard(self._active_key)
            self._active_key = None

        if self._connection is not None:
            try:
                await self._connection.disconnect()
            except Exception as e:
                _LOGGER.debug("Transport disconnect failed: %s", e)
        self._connection = None
        self._protocol = None

    async def update_status(self) -> None:
        """Update status of all areas and zones from panel.

        Raises:
            DMPConnectionError: If not connected or update fails
        """
        if not self.is_connected or not self._connection:
            raise DMPConnectionError("Not connected to panel")

        _LOGGER.debug("Updating panel status")

        # Request zone status (this returns both areas and zones)
        # First command: ?WB**Y001 (initial query)
        # Subsequent: ?WB (continuation)
        requests = [registry.ZONE_SCAN_START.build(start=1)] + [registry.ZONE_SCAN_NEXT.build()] * 10

        responses: list[StatusResponse] = []
        for request in requests:
            response = await self._send_command(request)
            if isinstance(response, StatusResponse):
                responses.append(response)

        # Merge all responses
        all_areas: dict[str, Any] = {}
        all_zones: dict[str, Any] = {}

        for response in responses:
            all_areas.update(response.areas)
            all_zones.update(response.zones)

        # Update areas
        for area_num_str, area_status in all_areas.items():
            area_num = int(area_num_str)
            if area_num not in self._areas:
                self._areas[area_num] = Area(self, area_num, area_status.name, area_status.state)
            else:
                self._areas[area_num].update_state(area_status.state, area_status.name)

        # Update zones
        for zone_num_str, zone_status in all_zones.items():
            zone_num = int(zone_num_str)
            if zone_num not in self._zones:
                self._zones[zone_num] = Zone(self, zone_num, zone_status.name, state=zone_status.state)
            else:
                self._zones[zone_num].update_state(zone_status.state, zone_status.name)

        _LOGGER.info(f"Status updated: {len(self._areas)} areas, {len(self._zones)} zones")

    async def get_areas(self) -> list[Area]:
        """Get all areas.

        Returns:
            List of Area objects

        Raises:
            DMPConnectionError: If not connected
        """
        if not self.is_connected:
            raise DMPConnectionError("Not connected to panel")

        if not self._areas:
            await self.update_status()

        return sorted(self._areas.values(), key=lambda a: a.number)

    async def get_area(self, number: int) -> Area:
        """Get specific area by number.

        Args:
            number: Area number (1-32)

        Returns:
            Area object

        Raises:
            DMPConnectionError: If not connected
            KeyError: If area not found
        """
        if not self.is_connected:
            raise DMPConnectionError("Not connected to panel")

        if not self._areas:
            await self.update_status()

        if number not in self._areas:
            raise KeyError(f"Area {number} not found")

        return self._areas[number]

    async def get_zones(self) -> list[Zone]:
        """Get all zones.

        Returns:
            List of Zone objects

        Raises:
            DMPConnectionError: If not connected
        """
        if not self.is_connected:
            raise DMPConnectionError("Not connected to panel")

        if not self._zones:
            await self.update_status()

        return sorted(self._zones.values(), key=lambda z: z.number)

    async def get_zone(self, number: int) -> Zone:
        """Get specific zone by number.

        Args:
            number: Zone number (1-999)

        Returns:
            Zone object

        Raises:
            DMPConnectionError: If not connected
            KeyError: If zone not found
        """
        if not self.is_connected:
            raise DMPConnectionError("Not connected to panel")

        if not self._zones:
            await self.update_status()

        if number not in self._zones:
            raise KeyError(f"Zone {number} not found")

        return self._zones[number]

    async def get_outputs(self) -> list[Output]:
        """Get all outputs.

        Note: Outputs are created on-demand; prefer calling update_output_status()
        first to populate real states from the panel.

        Returns:
            List of Output objects
        """
        # Ensure outputs 1-4 exist for convenience
        for i in range(1, 5):
            if i not in self._outputs:
                self._outputs[i] = Output(self, i, f"Output {i}")

        return sorted(self._outputs.values(), key=lambda o: o.number)

    async def get_output(self, number: int) -> Output:
        """Get specific output by number.

        Args:
            number: Output number (1-999)

        Returns:
            Output object

        Raises:
            KeyError: If output number invalid
        """
        if not 1 <= number <= 999:
            raise KeyError(f"Output number must be 1-999, got {number}")

        if number not in self._outputs:
            self._outputs[number] = Output(self, number, f"Output {number}")

        return self._outputs[number]

    async def update_output_status(self) -> None:
        """Fetch output status from panel (*WQ) and update known outputs.

        Requests the first page from output 001 (``?WQ001``, up to 11 rows); paging past it
        arrives with the ``?WQ`` resend loop.

        Note: Many residential installations only use outputs 1-4.
        """
        if not self.is_connected or not self._connection:
            raise DMPConnectionError("Not connected to panel")

        resp = await self._send_command(registry.OUTPUT_STATUS.build(output=1))
        outputs = resp.outputs if isinstance(resp, OutputsResponse) else {}

        # Update/create Output objects
        for num_str, out in outputs.items():
            try:
                num = int(num_str)
            except ValueError:
                continue
            if num not in self._outputs:
                self._outputs[num] = Output(self, num, out.name)
            else:
                if out.name:
                    self._outputs[num].name = out.name
            # Map mode to the Output state semantics used in Output
            mode = out.mode
            if mode == "O":
                self._outputs[num]._state = "OF"
            elif mode == "P":
                self._outputs[num]._state = "PL"
            elif mode == "S":
                self._outputs[num]._state = "ON"
            elif mode == "T":
                self._outputs[num]._state = "TP"
            elif mode in ("W", "A", "a", "t"):
                self._outputs[num]._state = "MO"
            else:
                self._outputs[num]._state = ""

    async def sensor_reset(self) -> None:
        """Send sensor reset command to the panel (!E001)."""
        if not self.is_connected or not self._connection:
            raise DMPConnectionError("Not connected to panel")
        await self._send_command(registry.SENSOR_RESET.build(selector="001"))

    async def get_user_codes(self) -> list[UserCode]:
        """Retrieve all user codes from the panel (decrypting entries)."""
        if not self.is_connected or not self._connection:
            raise DMPConnectionError("Not connected to panel")

        users: list[UserCode] = []
        start = 0
        max_pages = 200
        pages = 0
        while pages < max_pages:
            pages += 1
            resp = await self._send_command(registry.USER_CODES.build(user=start))
            if not isinstance(resp, UserCodesResponse):
                break

            users.extend(resp.users)

            # Determine continuation boundary (per Lua: last < 9999)
            if resp.has_more and resp.last_number:
                try:
                    last = int(resp.last_number)
                except ValueError:
                    break
                if last < 9999:
                    next_start = last + 1
                    # If the panel keeps returning the same page, stop
                    if next_start == start:
                        break
                    start = next_start
                    continue
            break
        return users

    async def get_user_profiles(self) -> list[UserProfile]:
        """Retrieve all user profiles from the panel."""
        if not self.is_connected or not self._connection:
            raise DMPConnectionError("Not connected to panel")

        profiles: list[UserProfile] = []
        start = 0
        max_pages = 50
        pages = 0
        while pages < max_pages:
            pages += 1
            resp = await self._send_command(registry.USER_PROFILES.build(profile=start))
            if not isinstance(resp, UserProfilesResponse):
                break

            profiles.extend(resp.profiles)

            if resp.has_more and resp.last_number:
                try:
                    last = int(resp.last_number)
                except ValueError:
                    break
                if last < 99:
                    next_start = last + 1
                    if next_start == start:
                        break
                    start = next_start
                    continue
            break
        return profiles

    async def _refresh_user_cache(self) -> None:
        """Refresh internal user code cache from panel."""
        async with self._user_cache_lock:
            users = await self.get_user_codes()
            # Build the replacement maps fully, then swap the references
            # atomically so a concurrent check_code() never observes a
            # partially-populated (or emptied) cache.
            by_code: dict[str, UserCode] = {}
            by_pin: dict[str, UserCode] = {}
            for u in users:
                code = (u.code or "").strip()
                pin = (u.pin or "").strip()
                if code:
                    by_code[code] = u
                if pin:
                    by_pin[pin] = u
            self._user_cache_by_code = by_code
            self._user_cache_by_pin = by_pin

    async def check_code(
        self, code: str, *, include_pin: bool = True, refresh_if_missing: bool = True
    ) -> UserCode | None:
        """Check if a user code (or PIN) exists in the panel.

        Args:
            code: The code/PIN string to validate
            include_pin: If True, also match against PIN codes
            refresh_if_missing: If True, refresh cache on miss and retry once

        Returns:
            Matching UserCode or None if not found
        """
        # Ensure cache is loaded at least once
        if not (self._user_cache_by_code or self._user_cache_by_pin):
            try:
                await self._refresh_user_cache()
            except Exception as e:
                _LOGGER.debug("Initial user cache refresh failed: %s", e)

        # First attempt
        user = self._user_cache_by_code.get(code)
        if not user and include_pin:
            user = self._user_cache_by_pin.get(code)
        if user or not refresh_if_missing:
            return user

        # Refresh and retry once
        try:
            await self._refresh_user_cache()
        except Exception as e:
            _LOGGER.debug("User cache refresh on miss failed: %s", e)
            return None

        user = self._user_cache_by_code.get(code)
        if not user and include_pin:
            user = self._user_cache_by_pin.get(code)
        return user

    def attach_status_server(self, server: Any) -> None:
        """Attach a DMPStatusServer to auto-refresh user cache on Zu events.

        When the server receives a User Codes (Zu) event, the panel will refresh
        its user cache in the background. Call detach_status_server to remove.
        """

        if server in self._status_callbacks:
            return

        async def _on_event(msg: Any) -> None:
            try:
                evt = parse_s3_message(msg)
                if evt.category is DMPEventType.USER_CODES:
                    await self._refresh_user_cache()
            except Exception as e:
                _LOGGER.debug("Status server callback error: %s", e)

        self._status_callbacks[server] = _on_event
        try:
            server.register_callback(_on_event)
        except Exception as e:
            _LOGGER.debug("Failed to register status callback: %s", e)

    def detach_status_server(self, server: Any) -> None:
        """Detach a previously attached DMPStatusServer."""
        cb = self._status_callbacks.pop(server, None)
        if cb is None:
            return
        try:
            server.remove_callback(cb)
        except Exception as e:
            _LOGGER.debug("Failed to remove status callback: %s", e)

    async def start_keepalive(
        self,
        interval: float = 10.0,
        on_disconnect: Callable[[Exception], Awaitable[None] | None] | None = None,
    ) -> None:
        """Start periodic keep-alive (!H) while connected.

        If a keep-alive send fails, the panel is disconnected (so
        ``is_connected`` becomes False and the active-connection guard is
        released), ``on_disconnect`` is invoked with the exception, and the
        loop ends.

        Args:
            interval: Seconds between keep-alive messages (default: 10)
            on_disconnect: Optional sync or async callback called with the
                send error after the panel has been disconnected. Exceptions
                raised by the callback are logged and swallowed.
        """
        if not self.is_connected or not self._connection:
            raise DMPConnectionError("Not connected to panel")

        await self.stop_keepalive()
        self._keepalive_interval = max(1.0, float(interval))
        keep_alive = registry.KEEP_ALIVE.build()

        async def _loop() -> None:
            _LOGGER.debug("Keep-alive loop started (%.1fs)", self._keepalive_interval)
            try:
                while self.is_connected and self._connection:
                    try:
                        if self._protocol and self._connection:
                            await self._send_request(keep_alive)
                    except Exception as e:
                        _LOGGER.warning("Keep-alive send failed, disconnecting: %s", e)
                        # Detach first so disconnect() does not cancel this task.
                        self._keepalive_task = None
                        await self.disconnect()
                        if on_disconnect is not None:
                            try:
                                result = on_disconnect(e)
                                if inspect.isawaitable(result):
                                    await result
                            except Exception:
                                _LOGGER.exception("Keep-alive on_disconnect callback failed")
                        return
                    await asyncio.sleep(self._keepalive_interval)
            finally:
                _LOGGER.debug("Keep-alive loop stopped")

        # Create background task
        self._keepalive_task = asyncio.create_task(_loop())

    async def stop_keepalive(self) -> None:
        """Stop periodic keep-alive if running."""
        task = self._keepalive_task
        self._keepalive_task = None
        if task and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                _LOGGER.debug("Keep-alive task cancelled")
            except Exception as e:
                _LOGGER.debug("Keep-alive stop error: %s", e)

    async def arm_areas(
        self,
        area_numbers: list[int] | tuple[int, ...],
        bypass_faulted: bool = False,
        force_arm: bool = False,
        instant: bool | None = None,
    ) -> None:
        """Arm one or more areas in a single command: ``!C<AA>[<AA>…],<B><F><I>``.

        All three flags are always sent; ``instant=None`` sends ``N``.

        Raises:
            DMPConnectionError: If not connected, or the panel rejects the command.
            DMPInvalidParameterError: If the areas are empty, repeat, or are not ``int`` areas 1-32
                (raised before anything is sent).
        """
        if not self.is_connected or not self._connection:
            raise DMPConnectionError("Not connected to panel")
        request = registry.ARM.build(areas=area_numbers, bypass=bypass_faulted, force=force_arm, instant=bool(instant))
        resp = await self._send_command(request)
        if resp == "NAK":
            raise DMPConnectionError("Panel rejected arm command")

    async def disarm_areas(self, area_numbers: list[int] | tuple[int, ...]) -> None:
        """Disarm one or more areas in a single command: ``!O<AA>[<AA>…]``.

        Raises:
            DMPConnectionError: If not connected, or the panel rejects the command.
            DMPInvalidParameterError: If the areas are empty, repeat, or are not ``int`` areas 1-32
                (raised before anything is sent).
        """
        if not self.is_connected or not self._connection:
            raise DMPConnectionError("Not connected to panel")
        resp = await self._send_command(registry.DISARM.build(areas=area_numbers))
        if resp == "NAK":
            raise DMPConnectionError("Panel rejected disarm command")

    async def __aenter__(self) -> "DMPPanel":
        """Async context manager entry."""
        # Panel is created unconnected, user must call connect()
        return self

    async def __aexit__(self, *args: Any) -> None:
        """Async context manager exit."""
        await self.disconnect()

    def __repr__(self) -> str:
        """String representation."""
        status = "connected" if self.is_connected else "disconnected"
        return f"<DMPPanel {status}, {len(self._areas)} areas, {len(self._zones)} zones>"

    async def _send_command(self, request: Request) -> Any:
        """Send one registry request and decode the reply."""
        response = await self._send_request(request)
        if not self._protocol:
            raise DMPConnectionError("Not connected to panel")
        return self._protocol.decode_response(response)

    def _last_nak(self) -> Nak:
        """The refusal behind the last ``"NAK"`` from ``_send_command``, typed (until the Session rework).

        Raises:
            DMPInvalidResponseError: If the refusal token is not a known ``NakCode``.
        """
        detail = (self._protocol.last_nak_detail or "").rstrip("\r") if self._protocol else ""
        if detail not in set(NakCode):
            raise DMPInvalidResponseError("undecodable refusal")
        return Nak(NakCode(detail))

    async def _send_request(self, request: Request) -> bytes:
        """Frame and send one registry request; return the raw reply bytes.

        Raises:
            DMPInvalidParameterError: If the request's spec is not in the registry, before any I/O.
            DMPConnectionError: If there is no transport or protocol.
        """
        registry.require_registered(request)
        if not self._connection or not self._protocol:
            raise DMPConnectionError("Not connected to panel")
        frame = encode_request(self._protocol.account_number, request.body)
        return await self._connection.send_and_receive(frame)
