"""Ring announcements of the doorbells of the Tapo / Kasa integration.

When its button is pressed, a doorbell sends a datagram to UDP port 20005,
and a hub sends one for the doorbells paired with it. A single socket of the
client receives these announcements for every config entry of the
integration: it is kept in the data of Home Assistant, opened by the first
entry that registers the address of its device, and closed when the last one
withdraws it, or when Home Assistant stops. The announcement is a limited
broadcast, which the system hands to every socket bound to the port with
SO_REUSEPORT, and the socket is bound that way: the port is shared with the
other listeners of the host, another program waiting for the same rings
included, and each of them receives every announcement.

An entry registers the device reached directly while the entry holds a
doorbell: that device itself, or a doorbell paired with the hub. A doorbell
a hub lists apart from its child list does not count, since the hub relays
nothing to it: it has no ring to fire and no alarm to read. Nor does a
doorbell another entry owns: it keeps a coordinator in the entry of the hub,
which reads nothing and fires nothing, and the refreshes and announcements
of the entry that owns it fire its rings. A hub pairs and unpairs devices
while the entry runs, and leaves devices to their own entries or takes them
back, so the registration follows the devices of the entry: it is made when
the first doorbell comes, and withdrawn when the last one leaves or the
entry unloads. A port that cannot be opened, or an address that cannot be
resolved, does not fail the setup: a ring is then only learned from the last
alarm its doorbell reports at a refresh, and is missed when another alarm
followed it before that refresh. The entry tries again every half minute, as
it does once the socket is lost. The warning is logged by the first entry that
fails, and its end once none fails any more.

The announcements do not depend on the readings of the doorbell, so its ring
entity stays available without them while the announcements reach it at once:
the entity follows the registration for that.

An announcement reaches the event entity of the doorbell that rang by a
signal named after what identifies the device within its entry, never after
the product, which an entry of its own and the entry of a hub share: the
signal meant for one never reaches the entity of the other. The announcement
of a hub tells that one of its doorbells rang, not which one. The ring goes
at once to the doorbell the entry holds only when the device is or pairs no
other doorbell, not even one another entry holds. Otherwise the doorbells
the entry holds are read at once, and each fires the ring its last alarm
reports, which its entity tells back by another signal named the same way.
The ring of a doorbell another entry holds fires none of them, and that
entry learns it from the last alarm of its doorbell at its next refresh,
unless the doorbell announces it itself. Only the ring entity of a doorbell
fires the ring its last alarm reports, so each ring entity is known to
receive the rings of its doorbell while it exists. When every doorbell the
device is or pairs was read by a refresh that succeeded, each with its ring
entity, and none fired, the ring is lost, since the last alarm of the
doorbell that rang does not report it: that is warned about once per entry,
with the names and models of the device and of its doorbells. When a read
failed or a doorbell has no ring entity, as when the user disabled it,
nothing tells that the ring is lost, which is only logged at debug level.
One read runs at a time per entry, and the announcements that come during it
have the doorbells read once more when it ends. An announcement is a hint,
not a proof: anything on the local network can send a datagram from the
address of a device.
"""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
import logging
from typing import Final

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import CALLBACK_TYPE, Event, HassJob, HomeAssistant, callback
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)
from homeassistant.helpers.event import async_call_later
from homeassistant.util.hass_dict import HassKey
from homeassistant.util.signal_type import SignalType, SignalTypeFormat

from .client import (
    RING_PORT,
    TapoKasaConnectionError,
    TapoKasaDevice,
    TapoKasaDeviceKind,
    TapoKasaRingListener,
)
from .const import DOMAIN, SIGNAL_NEW_DEVICE
from .coordinator import TapoKasaConfigEntry, TapoKasaCoordinator, async_make_known

_LOGGER = logging.getLogger(__name__)

# Signal by which a ring announced for a device reaches its entity, formatted
# with what identifies the device within its config entry.
_RING_SIGNAL: Final = SignalTypeFormat[()](f"{DOMAIN}_ring_{{}}")

# Signal by which the entity of a doorbell tells that it fired a ring its last
# alarm reported, formatted like the one of the announced rings.
_RING_FIRED_SIGNAL: Final = SignalTypeFormat[()](f"{DOMAIN}_ring_fired_{{}}")

# Signal by which the ring entities of an entry learn that its registration was
# made, lost or checked, formatted with the entry id.
_REGISTRATION_SIGNAL: Final = SignalTypeFormat[()](f"{DOMAIN}_ring_registration_{{}}")

# Seconds before the device of an entry is registered again after a failure, or
# once the socket is lost.
_RETRY_DELAY: Final = 30


@dataclass(slots=True, kw_only=True)
class _TapoKasaRings:
    """Ring listener shared by every config entry of the integration."""

    # Single socket on the ring port, open while a device is registered.
    listener: TapoKasaRingListener
    # What identifies within its entry each doorbell whose ring entity
    # receives its rings.
    receivers: set[str] = field(default_factory=set)


@dataclass(slots=True, kw_only=True)
class _TapoKasaRegistration:
    """Registration of the device of a config entry with the ring listener."""

    # Lock under which the registration changes: one change at a time, so
    # that two changes that overlap never register the device twice.
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # Function that withdraws the registration, None while there is none.
    unregister: Callable[[], None] | None = None
    # Removal of the timer of the next attempt, None while none is planned.
    retry: CALLBACK_TYPE | None = None
    # Whether the latest attempt to register the device failed.
    failing: bool = False
    # Task that reads the doorbells to learn which of them rang, None before
    # the first announcement that needs it.
    reads: asyncio.Task[None] | None = None
    # Whether an announcement waits for the doorbells to be read.
    pending: bool = False
    # Whether the warning about an announcement no doorbell fired was logged.
    warned: bool = False


# Key of the ring listener in the data of Home Assistant. It is a resource of
# the integration rather than of a config entry, since every doorbell needs
# the same socket.
_RINGS: Final = HassKey[_TapoKasaRings](f"{DOMAIN}_rings")

# Key of the registrations in the data of Home Assistant, by entry id.
_REGISTRATIONS: Final = HassKey[dict[str, _TapoKasaRegistration]](
    f"{DOMAIN}_ring_registrations"
)


def ring_signal(coordinator: TapoKasaCoordinator) -> SignalType[()]:
    """Return the signal of the rings announced for the device of a coordinator."""
    return _RING_SIGNAL.format(coordinator.scope)


def ring_fired_signal(coordinator: TapoKasaCoordinator) -> SignalType[()]:
    """Return the signal of the rings the last alarm of a device fired."""
    return _RING_FIRED_SIGNAL.format(coordinator.scope)


@callback
def async_receive_rings(
    hass: HomeAssistant,
    coordinator: TapoKasaCoordinator,
    target: Callable[[], None],
    follow: Callable[[], None],
) -> Callable[[], None]:
    """Hand the rings announced for the device of a coordinator to a target.

    Return the function that stops it. The ring entity of a doorbell
    receives its rings this way, which tells the reads that follow an
    announcement of a hub that the doorbell can fire the ring its last
    alarm reports. follow is called whenever rings_announced may have changed.
    """
    receivers = _rings(hass).receivers
    receivers.add(scope := coordinator.scope)
    return partial(
        _async_stop_receiving,
        receivers,
        scope,
        async_dispatcher_connect(hass, ring_signal(coordinator), target),
        async_dispatcher_connect(
            hass,
            _REGISTRATION_SIGNAL.format(coordinator.config_entry.entry_id),
            follow,
        ),
    )


@callback
def _async_stop_receiving(
    receivers: set[str], scope: str, *disconnects: Callable[[], None]
) -> None:
    """Stop handing the rings of a device to the target that received them."""
    receivers.discard(scope)
    for disconnect in disconnects:
        disconnect()


@callback
def rings_announced(hass: HomeAssistant, coordinator: TapoKasaCoordinator) -> bool:
    """Tell whether an announcement rings the doorbell of a coordinator at once.

    It does while the device of its entry is registered and is or pairs no
    other doorbell. Otherwise the ring is only learned from a read.
    """
    entry = coordinator.config_entry
    return (
        (registration := hass.data.get(_REGISTRATIONS, {}).get(entry.entry_id))
        is not None
        and registration.unregister is not None
        and _sole_doorbell(entry) is coordinator
    )


def _announced(device: TapoKasaDevice) -> bool:
    """Tell whether a device is a doorbell whose rings can be announced.

    A doorbell a hub lists apart from its child list is not, since the hub
    relays nothing to it.
    """
    return device.info.kind is TapoKasaDeviceKind.DOORBELL and not device.general


def _doorbells(entry: TapoKasaConfigEntry) -> list[TapoKasaCoordinator]:
    """Return the coordinators of the doorbells a config entry holds now.

    A doorbell another entry owns only has a held coordinator in the entry
    of the hub, which reads nothing, fires nothing and gives it no ring
    entity.
    """
    return [
        coordinator
        for coordinator in entry.runtime_data.coordinators.values()
        if _announced(coordinator.device) and not coordinator.held
    ]


def _paired(entry: TapoKasaConfigEntry) -> list[TapoKasaDevice]:
    """Return the doorbells the device of a config entry is or pairs now.

    A doorbell paired with the hub counts whichever entry holds it, since
    the announcements of the hub tell none of them apart.
    """
    device = entry.runtime_data.device
    return [doorbell for doorbell in (device, *device.children) if _announced(doorbell)]


def _sole_doorbell(entry: TapoKasaConfigEntry) -> TapoKasaCoordinator | None:
    """Return the doorbell an entry holds when its device is or pairs no other one.

    The doorbells the device pairs are those the client keeps now, which a
    coordinator may not follow yet while the hub is read: a doorbell that
    has no coordinator yet counts as another one.
    """
    return (
        doorbells[0]
        if len(paired := _paired(entry)) == 1
        and (doorbells := _doorbells(entry))
        and paired[0] is doorbells[0].device
        else None
    )


def _label(device: TapoKasaDevice) -> str:
    """Return the name and the model of a device, as the log tells them."""
    return f"{device.info.name} ({device.info.model})"


@callback
def _async_fired(fired: set[str], coordinator: TapoKasaCoordinator) -> None:
    """Note that the entity of a doorbell fired the ring its last alarm reported."""
    fired.add(coordinator.scope)


def _log_unfired(
    entry: TapoKasaConfigEntry,
    registration: _TapoKasaRegistration,
    doorbells: list[TapoKasaCoordinator],
    receiving: set[str],
) -> None:
    """Log an announced ring no doorbell of a config entry fired once read.

    The warning is logged once per entry, and only when every doorbell the
    device is or pairs was read: otherwise a doorbell another entry holds, or
    one that has no coordinator yet, may be the one that rang. A doorbell
    whose refresh failed, even one that kept its last snapshot, one whose hub
    still fails and one whose ring entity did not receive its rings when the
    reads started cannot fire the ring either: the ring is then only logged at
    debug level as not found, and the warning stays to be logged.
    """
    if (
        not doorbells
        or registration.warned
        or not {doorbell.info.device_id for doorbell in _paired(entry)}
        <= {coordinator.device.info.device_id for coordinator in doorbells}
    ):
        return
    if unread := [
        coordinator.device
        for coordinator in doorbells
        if coordinator.failures
        or not coordinator.online
        or coordinator.scope not in receiving
    ]:
        _LOGGER.debug(
            "Ring announced by %s not found: %s could not report it",
            _label(entry.runtime_data.device),
            ", ".join(map(_label, unread)),
        )
        return
    registration.warned = True
    _LOGGER.warning(
        "Ring announced by %s is lost: none of its doorbells (%s) reports it as"
        " its last alarm",
        _label(entry.runtime_data.device),
        ", ".join(_label(coordinator.device) for coordinator in doorbells),
    )


async def _async_attribute(
    hass: HomeAssistant,
    entry: TapoKasaConfigEntry,
    registration: _TapoKasaRegistration,
) -> None:
    """Read the doorbells a config entry holds at once, to learn which of them rang.

    They share the connection of their hub, so they are read one after the
    other. Each read starts at once, even within the cooldown of a refresh
    asked for just before, so that it follows the announcement.

    A hub whose failed refreshes left its doorbells unavailable is read
    first: they stay so until it answers, whatever their own reads tell. Its
    answer fires the ring a doorbell already reported, so the rings are noted
    from before that read.
    """
    runtime = entry.runtime_data
    root = runtime.coordinators[runtime.device.info.device_id]
    fired: set[str] = set()
    disconnects = [
        async_dispatcher_connect(
            hass,
            ring_fired_signal(coordinator),
            partial(_async_fired, fired, coordinator),
        )
        for coordinator in _doorbells(entry)
    ]
    try:
        if not root.last_update_success:
            await root.async_refresh()
        doorbells = _doorbells(entry)
        receiving = _rings(hass).receivers.intersection(
            coordinator.scope for coordinator in doorbells
        )
        for coordinator in doorbells:
            await coordinator.async_refresh()
    finally:
        for disconnect in disconnects:
            disconnect()
    if not fired:
        _log_unfired(entry, registration, doorbells, receiving)


async def _async_read(
    hass: HomeAssistant,
    entry: TapoKasaConfigEntry,
    registration: _TapoKasaRegistration,
) -> None:
    """Read the doorbells of a config entry for each announcement that waits."""
    while registration.pending:
        registration.pending = False
        await _async_attribute(hass, entry, registration)


@callback
def _async_ring(
    hass: HomeAssistant,
    entry: TapoKasaConfigEntry,
    registration: _TapoKasaRegistration,
) -> None:
    """Handle a ring announced by the device of a config entry.

    The ring goes at once to the doorbell the entry holds when it is the
    only doorbell the device is or pairs. Otherwise the doorbells the entry
    holds are read instead, each firing the ring its last alarm reports, so
    that the ring of a doorbell another entry holds fires none of them: the
    coordinator of a doorbell the client no longer keeps is read as well. An
    announcement that arrives while the doorbells are read for an earlier one
    waits for the end of that read. An announcement that arrives while the
    entry unloads, or once its last doorbell left and before the registration
    is withdrawn, is dropped.
    """
    if entry.state is not ConfigEntryState.LOADED or not _doorbells(entry):
        return
    if (doorbell := _sole_doorbell(entry)) is not None:
        async_dispatcher_send(hass, ring_signal(doorbell))
        return
    registration.pending = True
    if registration.reads is None or registration.reads.done():
        registration.reads = entry.async_create_background_task(
            hass, _async_read(hass, entry, registration), f"{DOMAIN} doorbell ring"
        )


async def _async_stop(listener: TapoKasaRingListener, _event: Event) -> None:
    """Close the ring socket when Home Assistant stops."""
    await listener.async_stop()


def _rings(hass: HomeAssistant) -> _TapoKasaRings:
    """Return the ring listener of the integration, created on first use.

    The listener is stopped when Home Assistant stops, which withdraws every
    registration and closes its socket.
    """
    if (rings := hass.data.get(_RINGS)) is None:
        rings = hass.data[_RINGS] = _TapoKasaRings(listener=TapoKasaRingListener())
        hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_STOP, partial(_async_stop, rings.listener)
        )
    return rings


def _failing(hass: HomeAssistant) -> bool:
    """Tell whether the device of a config entry could not be registered."""
    return any(
        registration.failing for registration in hass.data[_REGISTRATIONS].values()
    )


async def _async_register(
    hass: HomeAssistant,
    entry: TapoKasaConfigEntry,
    registration: _TapoKasaRegistration,
) -> None:
    """Register the device of a config entry, or plan another attempt.

    The port may be impossible to open, which every entry meets, or the
    address of this device to resolve: that is logged once while an entry
    fails, whatever the others do.
    """
    _async_cancel_retry(registration)
    try:
        registration.unregister = await _rings(hass).listener.async_register(
            entry.runtime_data.device.connection.host,
            partial(_async_ring, hass, entry, registration),
            partial(_async_lost, hass, entry, registration),
        )
    except TapoKasaConnectionError:
        if not _failing(hass):
            _LOGGER.warning(
                "Doorbell rings cannot be received on UDP port %s, they may come"
                " late or be missed",
                RING_PORT,
            )
        registration.failing = True
        _async_plan(hass, entry, registration)
    else:
        failed, registration.failing = registration.failing, False
        if failed and not _failing(hass):
            _LOGGER.info("Doorbell rings are received again on UDP port %s", RING_PORT)


@callback
def _async_cancel_retry(registration: _TapoKasaRegistration) -> None:
    """Cancel the next attempt to register the device of an entry, if one is planned."""
    if (retry := registration.retry) is not None:
        registration.retry = None
        retry()


@callback
def _async_withdraw(registration: _TapoKasaRegistration) -> None:
    """Withdraw the registration of a config entry with the ring listener, if any."""
    _async_cancel_retry(registration)
    registration.failing = False
    if (unregister := registration.unregister) is not None:
        registration.unregister = None
        unregister()


@callback
def _async_plan(
    hass: HomeAssistant,
    entry: TapoKasaConfigEntry,
    registration: _TapoKasaRegistration,
) -> None:
    """Plan the next attempt to register the device of a config entry."""

    @callback
    def _async_retry(_now: datetime) -> None:
        """Try again, as after a change of the devices of the entry."""
        registration.retry = None
        _async_devices_changed(hass, entry, registration)

    registration.retry = async_call_later(
        hass,
        _RETRY_DELAY,
        HassJob(
            _async_retry,
            f"{DOMAIN} doorbell ring registration",
            cancel_on_shutdown=True,
        ),
    )


@callback
def _async_lost(
    hass: HomeAssistant,
    entry: TapoKasaConfigEntry,
    registration: _TapoKasaRegistration,
) -> None:
    """Plan a new registration once the listener lost its socket.

    The wait keeps a socket lost again and again from being opened in a loop.
    """
    registration.unregister = None
    _async_plan(hass, entry, registration)
    async_dispatcher_send(hass, _REGISTRATION_SIGNAL.format(entry.entry_id))


async def _async_follow(
    hass: HomeAssistant,
    entry: TapoKasaConfigEntry,
    registration: _TapoKasaRegistration,
) -> None:
    """Keep the device of a config entry registered while the entry holds a doorbell.

    The changes are made one at a time, each from the doorbells the entry
    holds when its turn comes. The ring entities are told even when the
    registration stays, since another doorbell may have come or left.
    """
    async with registration.lock:
        if not _doorbells(entry):
            _async_withdraw(registration)
        elif registration.unregister is None:
            await _async_register(hass, entry, registration)
    async_dispatcher_send(hass, _REGISTRATION_SIGNAL.format(entry.entry_id))


@callback
def _async_devices_changed(
    hass: HomeAssistant,
    entry: TapoKasaConfigEntry,
    registration: _TapoKasaRegistration,
) -> None:
    """Follow a change of the devices of a config entry, as a background task of it.

    The task ends with the entry, so that nothing is registered once it
    unloads.
    """
    entry.async_create_background_task(
        hass,
        _async_follow(hass, entry, registration),
        f"{DOMAIN} doorbell ring registration",
    )


async def async_start_rings(hass: HomeAssistant, entry: TapoKasaConfigEntry) -> None:
    """Receive the rings announced for the doorbells of a loaded config entry.

    The device is registered now if the entry holds a doorbell, and the
    registration follows each change of the devices of the entry: a doorbell
    paired later rings at once, and the registration is withdrawn once the
    last doorbell left. It is withdrawn when the entry unloads.
    """
    registration = _TapoKasaRegistration()
    async_make_known(hass, entry, _REGISTRATIONS, registration)
    entry.async_on_unload(partial(_async_withdraw, registration))
    await _async_follow(hass, entry, registration)
    entry.async_on_unload(
        async_dispatcher_connect(
            hass,
            SIGNAL_NEW_DEVICE.format(entry.entry_id),
            partial(_async_devices_changed, hass, entry, registration),
        )
    )
