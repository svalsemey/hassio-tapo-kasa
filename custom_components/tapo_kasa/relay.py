"""Live video relay of a Tapo / Kasa config entry.

A mains powered camera or doorbell serves its video over RTSP, under the
camera account of its entry, to a few viewers at once. The entry of such a
device starts a relay, which the client package provides: it holds one session
with the device for each stream that is watched, whatever the number of its
readers, and serves the stream on a port of the machine of Home Assistant. The
cameras hand the local addresses of the relay to what plays them, so that the
camera account stays within the client.

The relay starts with the entry, before its platforms, since Home Assistant
asks a camera for the source of its stream before it adds the entity. Starting
it opens the local port and calls nothing: a session with the device is only
opened when a reader asks for a stream. The sessions run as background tasks of
the entry, and the relay closes when the entry unloads, when its setup fails
and when Home Assistant stops. In that last case the background tasks are
cancelled first, and a stream component whose reader is not hung up on would
hold the stop until it gives the silent stream up. A device that refuses
everybody is left alone for minutes, which its return ends, since a restart may
be what it needed.

What keeps a stream from its readers is logged here, for the user to know why
the live video is missing. The relay tells each failure of a trouble that
lasts, then that it is over, and a camera may be full many times a day: each
kind of trouble of a stream is a warning the first time in a setup of the
entry, and is only logged at debug level after that. The end of a trouble is
told when a warning announced it. A camera may send no picture while privacy
mode masks its lens, which is what the user asked for: that is no warning,
unless it goes on once privacy mode is off. The text names the stream and the
entry, never an address nor an account.
"""

from functools import partial
import logging

from homeassistant.const import CONF_HOST, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady

from .client import (
    TapoKasaDeviceInfo,
    TapoKasaError,
    TapoKasaNoPictureError,
    TapoKasaRelay,
    TapoKasaStream,
)
from .coordinator import TapoKasaConfigEntry
from .entity import privacy_off
from .events import stream_credentials
from .failures import translation

_LOGGER = logging.getLogger(__name__)


class _TapoKasaTroubleLog:
    """Log what keeps the streams of an entry from their readers."""

    def __init__(self, entry: TapoKasaConfigEntry, device_id: str) -> None:
        """Start the log of the device an entry reaches directly."""
        self._entry = entry
        self._device_id = device_id
        # Kinds of trouble already told by a warning, by stream.
        self._told: set[tuple[TapoKasaStream, type[TapoKasaError]]] = set()
        # Streams whose current trouble was told by a warning.
        self._warned: set[TapoKasaStream] = set()

    @callback
    def async_tell(self, stream: TapoKasaStream, trouble: TapoKasaError | None) -> None:
        """Log the trouble a stream is in, or its end when there is none any more.

        The coordinator of the device is looked up here, since the relay starts
        before the entry has its runtime data, and calls this only once
        something reads a stream.
        """
        if trouble is None:
            _LOGGER.log(
                logging.INFO if stream in self._warned else logging.DEBUG,
                "Live video %s of %s is received again",
                stream,
                self._entry.title,
            )
            self._warned.discard(stream)
            return
        if warns := (kind := (stream, type(trouble))) not in self._told and not (
            isinstance(trouble, TapoKasaNoPictureError)
            and not privacy_off(
                self._entry.runtime_data.coordinators[self._device_id].data
            )
        ):
            self._told.add(kind)
            self._warned.add(stream)
        _LOGGER.log(
            logging.WARNING if warns else logging.DEBUG,
            "Live video %s of %s is not received: %s",
            stream,
            self._entry.title,
            trouble,
        )


async def async_start_relay(
    hass: HomeAssistant, entry: TapoKasaConfigEntry, info: TapoKasaDeviceInfo
) -> TapoKasaRelay | None:
    """Start the relay of the video streams of the device of an entry.

    The result is None unless the device serves streams and the entry has the
    camera account. The relay reaches the device at the address the entry has
    now: another address reloads the entry. A system that refuses a local port
    has the setup tried again later.
    """
    if not info.streams or (account := stream_credentials(entry.data)) is None:
        return None
    relay = TapoKasaRelay(
        entry.data[CONF_HOST],
        account,
        spawn=partial(entry.async_create_background_task, hass),
        on_trouble=_TapoKasaTroubleLog(entry, info.device_id).async_tell,
    )
    try:
        await relay.async_start()
    except OSError as err:
        raise ConfigEntryNotReady(
            **translation("live_video_unavailable", error=str(err))
        ) from err

    @callback
    def _async_stop(_event: Event) -> None:
        """Close the relay as Home Assistant stops."""
        relay.close()

    entry.async_on_unload(relay.close)
    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_stop)
    )
    return relay
