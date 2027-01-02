"""Media service of the devices of a config entry.

The media service of a device serves stills, recordings, the live preview and
the speaker on a port apart from the control channel. The coordinator of the
device reached directly starts the one of its entry, which the coordinators of
the devices paired with it share.

A device serves one media connection at a time, so each device has a single
media session, created on first use together with the listing of its
recordings, which keeps the playback client identifier the operations of the
session take. The session of a child is left as its coordinator shuts down, so
that a device the hub lets go keeps no connection of the hub open, and every
session is left when the entry unloads, which the entry setup arranges.

The platforms ask the coordinator of a device for its media service, which
refuses it while another device answers in its place, and once the coordinator
was let go.
"""

import asyncio
from collections.abc import Callable
from contextlib import AsyncExitStack, suppress
from dataclasses import dataclass
from datetime import tzinfo

from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from .client import (
    TapoKasaDevice,
    TapoKasaError,
    TapoKasaMediaSession,
    TapoKasaRecordings,
    TapoKasaSnapshot,
    catalog,
)
from .const import DOMAIN


@dataclass(frozen=True, slots=True, kw_only=True)
class TapoKasaDeviceMedia:
    """Media service of one device."""

    # Session with the media port of the device, which every user of the
    # media service of the device shares.
    session: TapoKasaMediaSession
    # Listing of the recordings of the device, which also keeps the playback
    # client identifier that stills and downloads take.
    recordings: TapoKasaRecordings


async def _async_time_zone(snapshot: TapoKasaSnapshot) -> tzinfo:
    """Return the time zone a device is set to.

    A device that tells no time zone, or one unknown here, is taken to be
    in the time zone of Home Assistant.
    """
    return (
        isinstance(
            name := snapshot.get(catalog.TIMEZONE, "system", "basic", "zone_id"), str
        )
        and await dt_util.async_get_time_zone(name)
    ) or dt_util.get_default_time_zone()


class TapoKasaMedia:
    """Media service of the devices of one config entry.

    The media service of a device is created on first use and the same one
    is returned afterwards, until the device is let go: its session is then
    left, and the next use creates another. A session opens no connection
    before its first operation, and every session is left when the entry
    unloads; nothing is created after that.
    """

    def __init__(self) -> None:
        """Start without the media service of any device."""
        # Device identifier -> media service of the device.
        self._devices: dict[str, TapoKasaDeviceMedia] = {}
        # Device identifier -> what leaves the session of the device, one
        # each, so that the session of a device let go is left on its own.
        self._exits: dict[str, AsyncExitStack] = {}
        # Held while a media service is created or a session is left, so
        # that concurrent first calls create one media service per device
        # and none is created for a device whose session is being left.
        self._lock = asyncio.Lock()
        self._closed = False

    async def async_get(
        self,
        device: TapoKasaDevice,
        snapshot: TapoKasaSnapshot,
        *,
        host: str,
        password: str,
        dropped: Callable[[], bool],
    ) -> TapoKasaDeviceMedia:
        """Return the media service of a device, reached at a host with a password.

        A camera paired with a hub is reached through the hub, at the host of
        the entry, by its device identifier. The day searches of the recordings
        carry the identity of the client the media session holds, and their
        time zone follows the snapshot, the latest one of the device. A call
        once the entry unloaded raises a translated HomeAssistantError instead
        of creating a session that nobody would leave: the entry setup
        registers the closing of the media service with the unload of the
        entry. So does a call whose coordinator was dropped, even while the
        call waited for its turn: the session would stay after that
        coordinator, and serve the device the hub lists next under the same
        identifier.
        """
        time_zone = await _async_time_zone(snapshot)
        info = device.info
        async with self._lock:
            if self._closed:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="media_closed"
                )
            if dropped():
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="request_failed"
                )
            if (media := self._devices.get(info.device_id)) is None:
                exits = self._exits[info.device_id] = AsyncExitStack()
                session = await exits.enter_async_context(
                    TapoKasaMediaSession(
                        host,
                        password,
                        child_id=info.device_id if info.parent_id else None,
                        mac=info.mac,
                    )
                )
                media = self._devices[info.device_id] = TapoKasaDeviceMedia(
                    session=session,
                    recordings=TapoKasaRecordings(
                        device, time_zone, player=session.player
                    ),
                )
        media.recordings.time_zone = time_zone
        return media

    async def async_forget(self, device_id: str) -> None:
        """Leave the session of a device let go, which closes its connection.

        A device whose media service was never used has nothing to leave.
        """
        async with self._lock:
            await self._async_leave(device_id)

    async def async_close(self) -> None:
        """Leave every session, which closes its connection, and refuse new ones."""
        async with self._lock:
            self._closed = True
            for device_id in [*self._exits]:
                await self._async_leave(device_id)

    async def _async_leave(self, device_id: str) -> None:
        """Forget the media service of a device and leave its session, if any.

        The caller holds the lock. A failure while the connection closes is
        not raised, since the connection is gone either way.
        """
        self._devices.pop(device_id, None)
        if (exits := self._exits.pop(device_id, None)) is not None:
            with suppress(TapoKasaError):
                await exits.aclose()
