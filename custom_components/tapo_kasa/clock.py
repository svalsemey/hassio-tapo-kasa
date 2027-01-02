"""Clock synchronisation of a Tapo / Kasa config entry.

A device kept off the internet drifts away from the real time, which dates
its recordings, its events and its schedules wrongly. With the time_sync
option, a background task of the entry reads the clock of the device at
setup, every hour and after each outage, and sets it when it is off. A right
clock is left alone: some cameras stop applying daylight saving time once
their clock is set, until they restart. The clock buttons always set it.

A camera takes the time in UTC through ONVIF, under the camera account, and
keeps its time zone and its daylight saving flag. A SMART hub takes it
through its control channel, with the offset from UTC and the time zone it
has. A chime only tells its time.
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
from .hub_events import hub_time
from .retry import TapoKasaRetry

_LOGGER = logging.getLogger(__name__)

# Seconds between two readings of the clock, short enough for the drift of a
# device clock meanwhile to stay below a second or two.
_SYNC_INTERVAL: Final = 3600

# Seconds a device clock may be off before the option sets it. A right clock
# reads up to two seconds late, since it is told and set in whole seconds and
# the time takes a moment to reach the device: a tolerance close to that would
# set it at every turn. The events and the recordings are dated by that clock,
# so a wide one would show in their dates.
_TOLERANCE: Final = 5

# Seconds to wait before a failed setting is tried again, by number of failures
# in a row since the device last came back; the last delay repeats while the
# failures last.
_RETRY_DELAYS: Final = (60, 120, 240, 480, 960, 1920, _SYNC_INTERVAL)


async def async_set_clock(
    entry: TapoKasaConfigEntry,
    client: TapoKasaOnvifClient,
    *,
    tolerance: float | None = None,
) -> bool:
    """Set the clock of the device of an entry to the time of Home Assistant.

    With a tolerance in seconds, a clock no further off is left alone. Tell
    whether the clock was set.
    """
    events = entry.runtime_data.events
    if TYPE_CHECKING:
        # An entry that reaches its device through ONVIF has both.
        assert events is not None
    return await events.async_set_clock(
        lambda: client.async_set_time(dt_util.utcnow(), tolerance=tolerance)
    )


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


async def async_set_hub_clock(
    coordinator: TapoKasaCoordinator, *, tolerance: float | None = None
) -> bool:
    """Set the clock of the SMART hub of a coordinator to the time of Home Assistant.

    The clock is only read at long intervals, and the offset from UTC and the
    time zone may have changed since: they are read again first. A hub whose
    snapshot holds no clock, because it never answered that read or refused it
    until it was given up, is sent the time alone. With a tolerance in seconds,
    a clock no further off is left alone. Tell whether the clock was set.
    """
    device = coordinator.device
    if device.snapshot.get(catalog.SMART_TIME) is not None:
        await device.async_read_now(catalog.SMART_TIME)
    if (
        tolerance is not None
        and (reported := hub_time(device.snapshot)) is not None
        and abs(reported - dt_util.utcnow().timestamp()) <= tolerance
    ):
        return False
    request = _clock_request(device.snapshot)
    await device.async_call(request.method, request.params)
    return True


async def _async_keep_clock(
    entry: TapoKasaConfigEntry,
    root: TapoKasaCoordinator,
    set_clock: Callable[[], Awaitable[bool]],
) -> None:
    """Keep the clock of the device in step now, every hour and after each outage."""
    failing = False
    with TapoKasaRetry(root.async_listen_recovery, _RETRY_DELAYS) as retry:
        while True:
            try:
                if root.displaced:
                    raise TapoKasaOtherDeviceError
                was_set = await set_clock()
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
                if not was_set:
                    _LOGGER.debug(
                        "Clock of %s left alone: it is right already", entry.title
                    )
                if failing:
                    _LOGGER.info("Clock of %s is in step again", entry.title)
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
        set_clock = partial(async_set_hub_clock, root, tolerance=_TOLERANCE)
    elif (factory := runtime.onvif) is not None:
        set_clock = partial(async_set_clock, entry, factory(), tolerance=_TOLERANCE)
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
