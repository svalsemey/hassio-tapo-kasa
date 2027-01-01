"""Clock synchronisation of a Tapo / Kasa config entry.

A device kept off the internet cannot reach a time server, and its clock
drifts away from the real time, which dates its recordings, its events and the
schedules it runs wrongly. With the time_sync option, the clock of the device
is set from the one of Home Assistant when the entry is set up, then every
hour and each time the device answers again after an outage: a device that
lost its power may restart with a wrong clock. A failed setting is tried again
after a minute, then less and less often, up to every hour.

A camera takes the time through ONVIF only, under the camera account: the
control channel of the camera vocabulary only sets the time zone. An entry
of a camera without the camera account therefore cannot have its clock set,
which is logged once. The time is sent in UTC and the time zone and daylight
saving flag of the device are left as they are.

A SMART hub takes the time through its own control channel, as Unix seconds
along with its offset from UTC and its time zone, which are read again just
before and sent back as the hub answers them: no other account is needed. A
chime only reads the time, so its clock is left alone.

The synchronisation runs as a background task of the config entry, started
by the entry setup, so that it ends when the entry is unloaded. A failure is
logged as a warning when the previous attempt succeeded, then at debug level
while it lasts, and so is a turn skipped because another device answers at the
address of the entry, whose clock is left alone. The clock button of the
device sets the clock once, through the same helpers, whatever the option says.
"""

from collections.abc import Awaitable, Callable
from functools import partial
import logging
from typing import TYPE_CHECKING, Final

from homeassistant.core import HomeAssistant, callback
from homeassistant.util import dt as dt_util

from .client import (
    TapoKasaDeviceInfo,
    TapoKasaDeviceKind,
    TapoKasaDialect,
    TapoKasaError,
    TapoKasaOnvifClient,
    TapoKasaOtherDeviceError,
    TapoKasaRequest,
    TapoKasaSnapshot,
    as_object,
    catalog,
)
from .const import CONF_TIME_SYNC, DEFAULT_TIME_SYNC, DOMAIN
from .coordinator import TapoKasaConfigEntry, TapoKasaCoordinator
from .retry import TapoKasaRetry

_LOGGER = logging.getLogger(__name__)

# Seconds between two settings of the clock, short enough for the drift of a
# device clock to stay below a second or two.
_SYNC_INTERVAL: Final = 3600

# Seconds to wait before a failed setting is tried again, by number of failures
# in a row since the device last came back; the last delay repeats while the
# failures last.
_RETRY_DELAYS: Final = (60, 120, 240, 480, 960, 1920, _SYNC_INTERVAL)


async def async_set_clock(
    entry: TapoKasaConfigEntry, client: TapoKasaOnvifClient
) -> None:
    """Set the clock of the device of an entry to the time of Home Assistant."""
    events = entry.runtime_data.events
    if TYPE_CHECKING:
        # An entry that reaches its device through ONVIF has both.
        assert events is not None
    async with events.async_setting_clock():
        await client.async_set_time(dt_util.utcnow())


def sets_own_clock(info: TapoKasaDeviceInfo) -> bool:
    """Tell whether a device takes the time through its control channel.

    Only a SMART hub with the time component does.
    """
    return (
        info.dialect is TapoKasaDialect.SMART
        and info.kind is TapoKasaDeviceKind.HUB
        and catalog.TIME_COMPONENT in info.components
    )


def _clock_request(snapshot: TapoKasaSnapshot) -> TapoKasaRequest:
    """Return the request that sets the clock of a SMART hub from Home Assistant.

    The offset from UTC and the time zone go back as the latest read of the
    clock in the snapshot answered them, and are left out when it did not.
    """
    return catalog.set_clock(
        int(dt_util.utcnow().timestamp()), as_object(snapshot.get(catalog.SMART_TIME))
    )


async def async_set_hub_clock(coordinator: TapoKasaCoordinator) -> None:
    """Set the clock of the SMART hub of a coordinator to the time of Home Assistant.

    The clock is only read at long intervals, and the offset from UTC and the
    time zone may have changed since: they are read again first. A hub whose
    snapshot holds no clock, because it never answered that read or refused it
    until it was given up, is sent the time alone.
    """
    device = coordinator.device
    if device.snapshot.get(catalog.SMART_TIME) is not None:
        await device.async_read_now(catalog.SMART_TIME)
    request = _clock_request(device.snapshot)
    await device.async_call(request.method, request.params)


async def _async_keep_clock(
    entry: TapoKasaConfigEntry,
    root: TapoKasaCoordinator,
    set_clock: Callable[[], Awaitable[None]],
) -> None:
    """Set the clock of the device now, every hour and after each outage."""
    failing = False
    with TapoKasaRetry(root.async_listen_recovery, _RETRY_DELAYS) as retry:
        while True:
            try:
                if root.displaced:
                    raise TapoKasaOtherDeviceError
                await set_clock()
            except TapoKasaError as err:
                _LOGGER.log(
                    logging.DEBUG if failing else logging.WARNING,
                    "Clock of %s not set: %s",
                    entry.title,
                    err,
                )
                failing = True
                delay = retry.async_failed()
            else:
                if failing:
                    _LOGGER.info("Clock of %s is set again", entry.title)
                failing = False
                retry.async_succeeded()
                delay = _SYNC_INTERVAL
            await retry.async_wait(delay)


@callback
def async_start_clock(hass: HomeAssistant, entry: TapoKasaConfigEntry) -> None:
    """Start keeping the clock of the device of an entry in step, if asked."""
    if not entry.options.get(CONF_TIME_SYNC, DEFAULT_TIME_SYNC):
        return
    runtime = entry.runtime_data
    root = runtime.coordinators[(info := runtime.device.info).device_id]
    if sets_own_clock(info):
        set_clock = partial(async_set_hub_clock, root)
    elif (factory := runtime.onvif) is not None:
        set_clock = partial(async_set_clock, entry, factory())
    else:
        _LOGGER.warning(
            "Clock of %s cannot be set: it needs the camera account of a mains"
            " powered camera or doorbell, or a hub that keeps a clock",
            entry.title,
        )
        return
    entry.async_create_background_task(
        hass,
        _async_keep_clock(entry, root, set_clock),
        f"{DOMAIN} clock of {entry.title}",
    )
