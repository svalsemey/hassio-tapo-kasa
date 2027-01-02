"""Coordinator of a device and runtime data of the Tapo / Kasa integration.

A config entry stands for one device reached directly, the root, together with
the devices paired with it when it is a hub: cameras, and the buttons, sensors,
switches and valves a hub pairs over its sub-GHz radio. Each of these devices
has its own coordinator, so that a battery powered device is read at its own
slow pace while the hub that relays for it is read often. The coordinators of
the children share the connection of the root: the client serialises what they
send. A scheduled refresh of a camera paired with a hub gives way to another
slow read of the hub, while a refresh asked for, after a write or a ring, waits
for its turn.

This module holds what every coordinator does. The coordinator of a hub is of a
class of its own, in the hub module, which also follows the devices the hub
lists: it gives each of them its coordinator and its registry device, and lets
them go.

A coordinator publishes the snapshot of its device, from the start: before the
first answer it publishes what the connection learned, so that a child that
sleeps through the setup has a device and gets its entities later, when its
reads start answering, and a sub-GHz device publishes at once the entry its hub
lists it with, which holds its readings. A sub-GHz device sends nothing at its
first refresh, so the setup of a hub costs the reads of the hub whatever the
number of its children. The coordinator of a device another entry owns sends
nothing either, and only publishes what the lists of the hub tell of it.

A hub of the SMART family is always read every few seconds, and a camera hub
once it relays for sub-GHz devices, whose state only the hub reports; any other
camera hub is read like any mains powered device. After each of its refreshes
the coordinators of its children follow it: each one publishes at once the
entry the hub lists its device with, that the hub reports the device out of
reach or back, and that the hub itself stops or starts answering, since a child
is only reached through its hub. This is pushed without touching the refresh
timer of the child, so that the reads of the child keep their own pace.

A device reads what its entities need: a read, once it answered, is only sent
again while an enabled entity listens to it, or while something else uses it,
such as the privacy mode that makes entities unavailable or the memory card of
its repair issue, since each read costs the device a request and wakes it when
it runs on battery. The entities listen with their read as context, which tells
the coordinator what they need, and the other reads an entity shows besides its
own are read together with it. The reads the client needs itself, such as the
identity of the device, go whatever listens.

A failure of the client is raised as a translated Home Assistant exception. A
single failed refresh started shortly after a successful one keeps the last
snapshot, so that a transient failure does not make the entities unavailable;
the next one in a row does. Refused credentials start the reauthentication of
the entry, suspended logins are not tried again before the device accepts them
and raise a repair issue meanwhile, which only a successful refresh of the
device reached directly deletes, since the refresh of a child may send nothing
at all, and a device that no longer accepts its login scheme has its entry
reloaded, once, which identifies it again, and so has a device reached directly
that a hub relays for once it stops answering, whose setup then waits while the
hub shows it. A refused login scheme met while the entry is set up reloads
nothing: at a first refresh, of the device reached directly or of a device
paired with a hub, it fails the setup, which Home Assistant tries again with
its backoff, and one met anywhere else before the entry is loaded, if it lasts,
is met again by a refresh once it is. A mains powered device reached directly
that stays unreachable for hours, met by its refreshes or by the setup attempts
of its entry, and an unhealthy memory card, raise their repair issue too, each
deleted on recovery, except while a hub relays for the device, which then
answers through the hub. The repair issues of a device paired with a hub leave
with its coordinator, however it goes, and a refresh of the device still
waiting for its answer as it goes takes nothing from that answer.

The coordinator of the entry that owns a registry device keeps it in step with
the identity the device reports: a firmware update or a new name shows on the
device page at the next refresh, and a name the user gave is kept. The registry
is only written with what the device reports that differs, and never on the
device of another entry. A device reached directly that runs another firmware
than the one the setup of its entry read has the entry reloaded, once, outside
its setup and its unload: the client reads the components of a device, which
decide its reads and entities, only when it connects, and a new firmware may
bring some. The devices a hub pairs need no reload, since the hub reads the
components of a device again once it lists it with another firmware.

The runtime data holds the coordinators of the devices of the entry and what
they share. The coordinator of the root starts their media service, which each
device is asked for through its own coordinator. The ONVIF access of a mains
powered camera or doorbell whose entry has the camera account is what creates a
client of its ONVIF service, which sets its clock, and the manager of the
subscription to its events, which the binary sensors listen to. The relay of
the video streams of such a device is what the cameras play. For a hub the
runtime data holds the poller of the trigger logs of its children, which the
event entities listen to, and the search of the network for the cameras it
lists without an entry of their own.
"""

import asyncio
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
import logging
from operator import attrgetter
from typing import Final, Protocol, override

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PASSWORD
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    HomeAssistantError,
)
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.entity_platform import async_get_platforms
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
    UpdateFailed,
)
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from .client import (
    SUB_GHZ_KINDS,
    JsonObject,
    TapoKasaCardStatus,
    TapoKasaChildOfflineError,
    TapoKasaCompatibilityError,
    TapoKasaConnectionError,
    TapoKasaDevice,
    TapoKasaDeviceInfo,
    TapoKasaDeviceKind,
    TapoKasaDialect,
    TapoKasaDroppedError,
    TapoKasaError,
    TapoKasaLockoutError,
    TapoKasaOnvifClient,
    TapoKasaOtherDeviceError,
    TapoKasaQuery,
    TapoKasaRelay,
    TapoKasaSnapshot,
    TapoKasaTriggerLog,
    TapoKasaUnsupportedError,
    as_object,
    catalog,
)
from .const import (
    BATTERY_UPDATE_INTERVAL,
    DOMAIN,
    HUB_UPDATE_INTERVAL,
    SIGNAL_NEW_DEVICE,
    UPDATE_INTERVAL,
    TapoKasaParameter,
)
from .events import TapoKasaEventManager
from .failures import (
    TapoKasaTranslation,
    credentials_refused,
    error_translation,
    retry_delay,
    transient,
    translation,
)
from .identity import link_identifier
from .issues import (
    TapoKasaIssue,
    async_clear_issue,
    async_follow_reachability,
    async_raise_issue,
    async_raise_lockout_issue,
    entry_scope,
)
from .media import TapoKasaDeviceMedia, TapoKasaMedia

_LOGGER = logging.getLogger(__name__)

# Facts of the identity of a device that its registry entry shows and that a
# device can change while it runs: its name, and its model, hardware and
# firmware versions.
_REGISTERED_IDENTITY: Final = attrgetter("name", "model", "hw_version", "sw_version")

# Refresh intervals the last successful refresh may date back, when a
# refresh starts, for a single failure of that refresh to keep the snapshot
# the successful one brought: beyond that, the readings are too old to be
# shown as current.
_KEPT_INTERVALS: Final = 2

# Path of the list of memory cards inside the answer of the storage read.
MEMORY_CARDS: Final = ("harddisk_manage", "hd_info")

# Reads something besides the entities listening to them uses, sent whenever
# due whatever listens: the privacy mode that makes entities unavailable, the
# capabilities, sounds and settings that decide which entities exist, what
# they offer and what their writes carry, the last alarm that announces a
# ring, the memory card of its repair issue, the presets and recording plan
# of the actions, the microphone settings the recordings are converted with,
# and the clock of a hub, which dates the trigger logs of its children.
SHARED_QUERIES: Final = frozenset(
    {
        catalog.LENS_MASK,
        catalog.NIGHT_VISION_CAPABILITY,
        catalog.WHITE_LAMP_CAPABILITY,
        catalog.FLOODLIGHT_CAPABILITY,
        catalog.FLOODLIGHT_CONFIG,
        catalog.VIDEO_CAPABILITY,
        catalog.LINKAGE_CAPABILITY,
        catalog.ALARM_CONFIG,
        catalog.ALERT_CONFIG,
        catalog.ALERT_CONFIG_BASIC,
        catalog.ALARM_INFO,
        catalog.ALERT_TYPES,
        catalog.SIREN_TYPES,
        catalog.SIREN_STATUS,
        catalog.HUB_SIREN_TYPES,
        catalog.HUB_SIREN_CONFIG,
        catalog.SMART_ALARM_TYPES,
        catalog.SMART_ALARM_CONFIG,
        catalog.CHIME_ALARMS,
        catalog.LAST_ALARM,
        catalog.STORAGE,
        catalog.PRESETS,
        catalog.RECORD_PLAN,
        catalog.AUDIO,
        catalog.CLOCK,
        catalog.SMART_TIME,
    }
)

# Read an entity listens to -> reads the same entity shows as well: the
# firmware offer comes with the progress of its installation, read one way
# by hubs and the devices they pair and another by chimes, and with the
# automatic update setting, and the music of a baby monitor with its tracks.
COMPANION_QUERIES: Final = {
    catalog.FIRMWARE_LATEST: frozenset({catalog.FIRMWARE_STATUS, catalog.AUTO_UPGRADE}),
    catalog.SMART_LATEST_FW: frozenset(
        {
            catalog.SMART_FW_DOWNLOAD,
            catalog.CHIME_FW_DOWNLOAD,
            catalog.SMART_AUTO_UPDATE,
        }
    ),
    catalog.MUSIC_CONFIG: frozenset({catalog.MUSIC_LIST}),
}

# Callback of a listener of a trigger log, called with the new entries of a
# read, oldest first.
type TapoKasaTriggerCallback = Callable[[Sequence[TapoKasaTriggerLog]], None]


class TapoKasaTriggerPoller(Protocol):
    """Poller of the trigger logs of the devices paired with a hub.

    The entry setup creates it for a hub, starts it once the platforms are
    set up and stops it when the entry unloads. The event entities register
    the devices they listen to, and the diagnostics read its state.
    """

    @property
    def delay(self) -> float:
        """Return the seconds between two cycles, as currently paced."""

    @property
    def last_cycle(self) -> float | None:
        """Return the seconds the latest cycle took, None before the first."""

    @property
    def batching(self) -> bool | None:
        """Return whether the pages travel together, None while untried."""

    def armed(self, child_id: str, /) -> bool:
        """Tell whether the log of a device is followed from a known entry."""

    def register(
        self, child_id: str, listener: TapoKasaTriggerCallback, /
    ) -> CALLBACK_TYPE:
        """Hand the new entries of the log of a device to a callback.

        The returned callable ends the registration.
        """

    def async_start(self) -> None:
        """Start the cycles in a background task of the entry."""

    async def async_stop(self) -> None:
        """Cancel the cycles and wait for them to end."""


class TapoKasaSearchState(Protocol):
    """State of the search of the network for the cameras a hub lists.

    The entry setup creates it for a hub, starts it once the platforms are
    set up and stops it when the entry unloads. The diagnostics read it.
    """

    @property
    def waiting(self) -> int:
        """Return how many listed cameras the latest look found unlocated."""

    @property
    def found(self) -> int:
        """Return how many listed cameras were offered in this setup."""

    @property
    def others(self) -> int:
        """Return how many other devices were offered in this setup."""

    @property
    def last_search(self) -> datetime | None:
        """Return when the latest search started, None before the first."""

    @property
    def swept(self) -> bool:
        """Return whether the latest search swept the network of the hub."""

    @property
    def offered(self) -> frozenset[str]:
        """Return the MAC addresses offered in this setup of the hub entry."""


@dataclass(frozen=True, slots=True, kw_only=True)
class TapoKasaRuntimeData:
    """Objects shared by the platforms of one config entry."""

    # Device reached directly, which owns the connection.
    device: TapoKasaDevice
    # Device identifier -> coordinator, the one of the root first: the
    # mapping the coordinator of the root starts, to which the coordinator of
    # a hub adds and from which it removes those of its children as the hub
    # pairs and forgets devices.
    coordinators: dict[str, TapoKasaCoordinator]
    # Creates an ONVIF client of the device reached directly, under the
    # camera account; None unless the device serves ONVIF and the entry has
    # that account.
    onvif: Callable[[], TapoKasaOnvifClient] | None = None
    # Subscription to the ONVIF events of the device, None without ONVIF.
    events: TapoKasaEventManager | None = None
    # Relay of the video streams of the device, None unless the device serves
    # some and the entry has the camera account.
    relay: TapoKasaRelay | None = None
    # Poller of the trigger logs of the devices paired with a hub, None for
    # any other device.
    triggers: TapoKasaTriggerPoller | None = None
    # Search of the network for the cameras a hub lists without entry, None
    # for any other device.
    search: TapoKasaSearchState | None = None


type TapoKasaConfigEntry = ConfigEntry[TapoKasaRuntimeData]


def entry_key(entry: TapoKasaConfigEntry) -> str:
    """Return the key of the device an entry reaches directly, its unique id.

    The config flow gives every entry the MAC address of its device as
    unique id, which reauthentication and reconfiguration keep. An entry
    without one, which only storage edited by hand gives, has nothing to
    name its device by, and fails loudly.
    """
    if (key := entry.unique_id) is None:
        raise ConfigEntryError(**translation("missing_unique_id"))
    return key


@callback
def async_make_known[T](
    hass: HomeAssistant,
    entry: TapoKasaConfigEntry,
    key: HassKey[dict[str, T]],
    value: T,
) -> None:
    """Make an object of an entry known to the other ones, under its entry id.

    It stays known until its entry unloads or its setup fails, which Home
    Assistant follows with the unload callbacks of the entry alike.
    """
    known = hass.data.setdefault(key, {})
    known[entry.entry_id] = value

    @callback
    def _async_forget() -> None:
        """Forget the object as its entry unloads."""
        known.pop(entry.entry_id, None)

    entry.async_on_unload(_async_forget)


def memory_card(snapshot: TapoKasaSnapshot) -> JsonObject:
    """Return the description of the memory card of a device, empty without any.

    A device lists its single card as the only member of the first item of
    the list of cards, whatever the name of that member.
    """
    disks = snapshot.get(catalog.STORAGE, *MEMORY_CARDS)
    first = disks[0] if isinstance(disks, list) and disks else None
    return as_object(next(iter(as_object(first).values()), None))


def card_inserted(snapshot: TapoKasaSnapshot) -> bool:
    """Tell whether a memory card sits in the slot of a device, formatted or not.

    A device describes the card of an empty slot as offline, and one that
    describes no card has none either.
    """
    return (
        bool(card := memory_card(snapshot))
        and card.get("status") != TapoKasaCardStatus.NO_CARD
    )


def read_in_full(hub: TapoKasaDevice, *, general: bool) -> bool:
    """Tell whether the latest read of a list of a hub got the list in full.

    The list is the child list, or with general the list of the cameras the
    hub lists apart from it. A device that does not read the list never
    gets it in full.
    """
    return (
        state := hub.general_state if general else hub.list_state
    ) is not None and state.complete


def listed_in_full(hub: TapoKasaDevice, child: TapoKasaDevice) -> bool:
    """Tell whether the latest read of the list of a child, in full, holds the child.

    The list is the child list of the hub, or the list of the cameras the
    hub lists apart for a camera it lists so.
    """
    return read_in_full(hub, general=child.general) and child.info.device_id in (
        catalog.child_ids(hub.snapshot, general=child.general) or ()
    )


def _refresh_interval(device: TapoKasaDevice) -> timedelta:
    """Return the refresh interval of a device.

    A battery powered device is read rarely, since each read wakes it, and
    so is a sub-GHz device, whose state its hub reports, and a camera a hub
    lists apart from its child list, which reads nothing itself. A hub that
    relays for sub-GHz devices is read often, since it alone reports their
    state, and a hub of the SMART family always does.
    """
    info = device.info
    if info.battery_powered or info.kind in SUB_GHZ_KINDS or device.general:
        return BATTERY_UPDATE_INTERVAL
    if info.kind is TapoKasaDeviceKind.HUB and (
        info.dialect is TapoKasaDialect.SMART
        or any(child.info.kind in SUB_GHZ_KINDS for child in device.children)
    ):
        return HUB_UPDATE_INTERVAL
    return UPDATE_INTERVAL


class TapoKasaCoordinator(DataUpdateCoordinator[TapoKasaSnapshot]):
    """Publish the snapshots of one device, root or child of a hub."""

    config_entry: TapoKasaConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: TapoKasaConfigEntry,
        device: TapoKasaDevice,
        *,
        key: str,
        hub: TapoKasaCoordinator | None = None,
        owner: str | None = None,
        relayed: Callable[[], bool] | None = None,
    ) -> None:
        """Initialize the coordinator of a device.

        The key is the product key of the device, the unique id of the entry
        for the device reached directly. The hub is the coordinator of the
        device that relays for a child, None for a device reached directly,
        whose coordinator starts the mapping of the coordinators of the entry.
        The owner is the id of the entry that owns the registry device of a
        child in place of the hub, None while the hub owns it: the coordinator
        then sends nothing, and only feeds what the lists of the hub tell of
        the device. What tells whether a hub relays for the device is given for
        a device reached directly that a hub may list.

        The base class is given the entry of the device reached directly
        only: given that of a child, it would have the entry shut the
        coordinator down as it unloads, and so keep every coordinator of a
        child the hub let go until then. The coordinator of the root shuts
        down those of the children it still holds with its own instead.
        """
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry if hub is None else None,
            name=device.info.name,
            update_interval=None if owner is not None else _refresh_interval(device),
            # Snapshots compare by content, so a refresh that brings nothing
            # new leaves the entities alone.
            always_update=False,
        )
        # The coordinator of a child acts for the entry all the same: its
        # refreshes run as tasks of the entry and start its reauthentication.
        self.config_entry = config_entry
        self.device = device
        # Product key of the device, the identifier of its registry device
        # and the base of the unique ids of its entities, whichever entry
        # reaches it.
        self.identifier = key
        # Link identifier of a child under its hub, None for the device
        # reached directly.
        self.link = (
            None
            if hub is None
            else link_identifier(hub.identifier, device.info.device_id)
        )
        # What identifies the device within the entry, in its repair issues
        # and its ring signals.
        self.scope = entry_scope(
            config_entry.entry_id,
            device.info.device_id if device.info.parent_id else None,
        )
        # Id of the entry that owns the registry device of a child in place
        # of the hub, None while the hub owns it.
        self.owner = owner
        # Id of the registry device of the device, as the latest placement
        # left it, None before the first one.
        self.device_id: str | None = None
        # Parameters of the actions of the entities of the device, as the user
        # set them on the entities that keep them, which send nothing.
        self.parameters: dict[TapoKasaParameter, int | str] = {}
        # Whether an entity waits for the device to install a firmware, which
        # stops answering while it restarts: the update entity stays available
        # meanwhile.
        self.installing = False
        # Read of a settings object -> lock an entity holds while it writes a
        # setting of the object, from the read of the object when it sends the
        # object back, so that two entities writing settings of one object at
        # once do not set back each other's setting.
        self.write_locks: defaultdict[TapoKasaQuery, asyncio.Lock] = defaultdict(
            asyncio.Lock
        )
        # Unique ids of the entities the platforms gave the device, those the
        # user disabled included.
        self.provided: set[str] = set()
        # What each platform gives the description keys of the entities that a
        # read the device has not answered yet may still bring with.
        self.awaited: list[Callable[[], Iterable[str]]] = []
        # Whether the entities of the device left Home Assistant while the
        # coordinator was kept, which calls for another coordinator.
        self.dropped = False
        # Refreshes that failed in a row since the latest successful one.
        self.failures = 0
        # Root only: whether another device answered a refresh, and the device
        # none since.
        self._displaced = False
        # What the connection learned stands in until the device answers, so
        # that the data is a snapshot from the start.
        self.data = device.snapshot
        # Coordinator of the hub that relays for the device, None for the
        # device reached directly.
        self.hub = hub
        # Device identifier -> coordinator of every device of the entry, the
        # one of the root first. The runtime data holds the same mapping,
        # which a refresh still running when the entry unloads finds here.
        self.coordinators: dict[str, TapoKasaCoordinator] = (
            {device.info.device_id: self} if hub is None else hub.coordinators
        )
        # Media service of the devices of the entry, the one of the root.
        self.media: TapoKasaMedia = TapoKasaMedia() if hub is None else hub.media
        # Device identifiers of the children the user removed, the set of the
        # root, which every coordinator of the entry shares: none of them
        # gets a coordinator again before a read of its list on the hub gets
        # the list in full, since the list the client keeps from before the
        # removal may still hold it.
        self.forgotten: set[str] = set() if hub is None else hub.forgotten
        # Whether the hub listed the device within reach at its latest
        # refresh, and the reach of the device the listeners last saw.
        self._listed = device.online
        self._published = self._reach
        # When the latest refresh succeeded.
        self._succeeded_at: datetime | None = None
        # Called once the device answers again after an outage.
        self._recovery_listeners: set[CALLBACK_TYPE] = set()
        # Queries the device had left without an answer at the latest success.
        self._silences = device.protocol.silences
        # Whether a refresh was asked for since the latest one started.
        self._asked = False
        # Root only: whether the reload of the entry is scheduled.
        self._reloading = False
        # Root only: what tells whether a hub relays for the device, None for a
        # hub, which no other one lists.
        self._relayed = relayed
        # Root only: whether the reload that hands the device to the hub
        # relaying for it was scheduled since the latest successful refresh.
        self._relayed_reload = False
        # Root only: the firmware version the running setup read last, at
        # the connection, which read the components, or at a refresh of the
        # setup, and whether the device then ran on its battery.
        self._firmware = device.info.sw_version
        self._battery_powered = device.info.battery_powered

    @property
    def online(self) -> bool:
        """Tell whether the device can be reached.

        A child of a hub is only reached while its hub answers and reports
        it reachable.
        """
        return self.device.online and (self.hub is None or self.hub.last_update_success)

    @property
    def displaced(self) -> bool:
        """Tell whether another device answers at the address of the entry.

        A refresh of the device reached directly, the hub for a child, met
        it, and none reached the device since: one that nothing answered
        does not tell that the other device left.
        """
        return self._displaced if self.hub is None else self.hub.displaced

    @property
    def unlisted(self) -> bool:
        """Tell whether the latest complete list of the device on its hub misses it.

        The list is the child list of the hub, or the list of the cameras it
        lists apart for a camera it lists so. The client keeps such a device,
        out of reach, until enough lists in a row miss it, even when the
        other list of the hub holds it: a camera moving from one list to the
        other is another device of the client in each. A device reached
        directly, and a child of a hub whose list was never read in full,
        whose read was given up after refusals in a row or that refused the
        list for good, are never missed.
        """
        return (
            self.hub is not None
            and (
                listed := catalog.child_ids(
                    self.hub.device.snapshot, general=self.device.general
                )
            )
            is not None
            and self.device.info.device_id not in listed
        )

    @property
    def reloading(self) -> bool:
        """Tell whether the entry is due to reload, which reads every device again."""
        return self._reloading if self.hub is None else self.hub.reloading

    @property
    def kept(self) -> bool:
        """Tell whether the entry still stands for the device with this coordinator.

        The entry lets the coordinator of a child go as the hub stops listing
        the child or as the user removes it. The coordinator of a device the
        client puts in its place under the same identifier then takes over
        its entry in the mapping.
        """
        return self.coordinators.get(self.device.info.device_id) is self

    @property
    def settled(self) -> bool:
        """Tell whether the entities of the values the device answered are known.

        Its entry is loaded, so that its platforms follow the device, which
        answered a refresh since.
        """
        return (
            self.config_entry.state is ConfigEntryState.LOADED
            and self._succeeded_at is not None
        )

    @property
    def held(self) -> bool:
        """Tell whether another entry owns the device.

        The coordinator then only feeds what the hub lists of the device,
        and sends nothing to it.
        """
        return self.owner is not None

    @callback
    def async_listen_recovery(self, listener: CALLBACK_TYPE) -> CALLBACK_TYPE:
        """Call a listener each time the device answers again; return its removal.

        It follows a single failed refresh as well, which the other listeners are
        not told of, and a read that ran out of time before the device answered it:
        a device that restarts quickly may miss no more than that. A session lost
        is no sign of a restart, since each login of another client ends it: a
        restart that only shows this way is not told.
        """
        self._recovery_listeners.add(listener)
        return partial(self._recovery_listeners.discard, listener)

    def removal_refusal(self, device: str, hub: str) -> TapoKasaTranslation | None:
        """Return the error with which the hub refuses the deletion of the device.

        The hub refuses it only while it can tell that it still lists the
        device: its latest read of the list of the device, the child list or
        the list of the cameras it lists apart, got the list in full, which
        holds the device. The error tells so, with the names given for the
        device and its hub, and what to do instead: a device the hub lists
        is unpaired first, with the Unpair device button of a sub-GHz device
        or in the Tapo app for a camera or a doorbell, which have no such
        button, and a camera the hub lists apart from its child list is
        removed from the hub in the Tapo app. None stands for no refusal:
        the list read in full misses the device, the latest read did not get
        the list in full, as from a camera hub that answers without any list
        once its last device is unpaired or that refuses the read, which
        tells nothing of the device, or the device has no hub, being the
        device reached directly, which the entry stands for.
        """
        if self.hub is None or not listed_in_full(self.hub.device, self.device):
            return None
        return translation(
            "remove_listed_camera"
            if self.device.general
            else "remove_paired_device"
            if self.device.info.kind in SUB_GHZ_KINDS
            else "remove_paired_camera",
            device=device,
            hub=hub,
        )

    def failure_translation(self, err: TapoKasaError) -> TapoKasaTranslation:
        """Return the arguments that translate a failure of the client on the device.

        A request refused because the hub lists the device out of reach is
        translated as a device no longer paired while the latest complete
        child list of the hub misses it, since the hub then does not list
        the device at all.
        """
        return (
            translation("child_removed")
            if isinstance(err, TapoKasaChildOfflineError) and self.unlisted
            else error_translation(err)
        )

    @property
    def _reach(self) -> tuple[bool, bool, bool]:
        """Return whether the device is reached, its hub answers and it is displaced.

        The hub counts on its own for the entities that act through it, such
        as the button that unpairs a device the hub lists out of reach, and
        so does another device at the address for the ring of a doorbell.
        """
        return (
            self.online,
            self.hub is None or self.hub.last_update_success,
            self.displaced,
        )

    @override
    async def async_refresh(self) -> None:
        """Refresh the device at once, as an entity or a ring asks.

        A refresh asked for reads a camera paired with a hub even behind
        other slow reads of the hub, unlike a scheduled refresh, which
        leaves the camera for its next turn when its turn at the hub comes
        late: its caller needs the state at once, to show what a write
        changed or to tell which doorbell rang.
        """
        self._asked = True
        await super().async_refresh()

    @override
    async def async_request_refresh(self) -> None:
        """Request a refresh, which reads the device as any refresh asked for does."""
        self._asked = True
        await super().async_request_refresh()

    @override
    async def _async_update_data(self) -> TapoKasaSnapshot:
        """Read the device and return its snapshot.

        The device is only asked for the reads its enabled entities need,
        beyond those something else uses, those the client needs itself and
        those that never answered. A refresh asked for since the latest one
        started reads a camera paired with a hub even behind other slow
        reads of the hub, and so does a refresh after a failed one. Any
        other refresh of such a camera whose turn at the hub does not come
        in time reads nothing: it keeps the data as they are and counts
        neither as a success nor as a failure, so that the entities never
        become available again without an answer of the camera, and so does
        a refresh the unload of the entry overtakes. A device
        another entry owns is sent nothing: its snapshot follows the lists of
        its hub.
        """
        if self.held:
            return self.device.snapshot
        started, asked, self._asked = dt_util.utcnow(), self._asked, False
        try:
            snapshot = await self.device.async_refresh(
                self._wanted(), wait=asked or not self.last_update_success
            )
        except TapoKasaDroppedError:
            _LOGGER.debug("Nothing read from %s, its requests were dropped", self.name)
            return self.data
        except TapoKasaError as err:
            return self._async_failed(err, started)
        await self._async_succeeded(snapshot)
        return snapshot

    def _wanted(self) -> frozenset[TapoKasaQuery]:
        """Return the reads the device is to be asked for when they are due.

        These are the reads of the enabled entities, which listen with their
        read as context, those their entities show besides, and the reads
        something else uses as well. A read nobody wants is still sent until
        it answered once, so that the entities it brings get created.
        """
        listened = {
            context
            for context in self.async_contexts()
            if isinstance(context, TapoKasaQuery)
        }
        return SHARED_QUERIES.union(
            listened, *(COMPANION_QUERIES.get(query, ()) for query in listened)
        )

    async def _async_succeeded(self, snapshot: TapoKasaSnapshot) -> None:
        """Take what a successful refresh tells beyond its snapshot.

        The repair issue of the memory card follows its state, and the
        registry entry the identity of the device. The device reached
        directly answered its identity read, which every one of its
        refreshes sends, so the repair issues of suspended logins and of an
        unreachable device are deleted, its coordinator follows the children
        the client keeps for it, then the firmware the device runs and its
        power source. The refresh of a child proves nothing of the logins of
        its hub: a sub-GHz device sends nothing at all while none of its
        reads is due. A child is read at the interval its power source calls
        for, which a hybrid doorbell can change.

        A coordinator the entry no longer holds, as that of a child the hub
        let go while the refresh waited for its answer, takes nothing from
        it: the repair issues and the entities of the device left with it,
        and an answer that comes afterwards brings neither back.
        """
        if not self.kept:
            return
        silences = self.device.protocol.silences
        recovered = self.failures > 0 or silences != self._silences
        self.failures, self._silences = 0, silences
        self._succeeded_at = dt_util.utcnow()
        self._displaced = False
        if recovered:
            for listener in tuple(self._recovery_listeners):
                listener()
        self._async_follow_card(snapshot)
        if _REGISTERED_IDENTITY(snapshot.info) != _REGISTERED_IDENTITY(self.data.info):
            self._async_update_device(snapshot.info)
        if self.hub is None:
            self._relayed_reload = False
            async_clear_issue(
                self.hass, TapoKasaIssue.DEVICE_LOCKED, self.config_entry.entry_id
            )
            async_follow_reachability(
                self.hass,
                None,
                entry_id=self.config_entry.entry_id,
                name=self.config_entry.title,
            )
            await self._async_follow_children()
            self._async_follow_firmware(snapshot.info.sw_version)
            self._async_follow_power(snapshot.info.battery_powered)
        self.update_interval = _refresh_interval(self.device)

    async def _async_follow_children(self) -> None:
        """Follow the devices paired with the device, which only a hub has.

        It runs within each successful refresh of the device reached directly,
        before a new firmware or power source reloads the entry.
        """

    @callback
    def _async_follow_firmware(self, version: str | None) -> None:
        """Reload the entry once the device reached directly runs another firmware.

        The client reads the components of the device, which select its
        reads and its entities, only when it connects, so a firmware that
        brings one, whether Home Assistant, the Tapo app or the device
        itself installed it, gates nothing until the entry is set up again:
        the reload connects anew, which reads them and starts over whatever
        the client keeps per firmware. The devices paired with a hub need no
        reload, since the hub reads the components of each one again once
        it lists it with a new firmware.

        The version compared is the one the running setup read last, as
        _async_taken_by_setup tells; the first version of a device that
        reported none is taken without a reload, and a read without a version
        changes nothing.
        """
        if version is None or version == self._firmware:
            return
        if self._firmware is None or self._async_taken_by_setup(
            f"its firmware changed from {self._firmware} to {version}"
        ):
            self._firmware = version

    @callback
    def _async_follow_power(self, battery_powered: bool) -> None:
        """Reload the entry once the device reached directly changes its power source.

        A hybrid doorbell runs on its battery or is kept awake on its wiring,
        which can change while it runs, and the entry sets up the stream, the
        events and the interval of the device by that source: the reload sets
        them up again. The source compared is the one the running setup read
        last, as _async_taken_by_setup tells.
        """
        if battery_powered is not self._battery_powered and self._async_taken_by_setup(
            "it runs on its battery" if battery_powered else "it runs on its wiring"
        ):
            self._battery_powered = battery_powered

    @callback
    def _async_taken_by_setup(self, reason: str) -> bool:
        """Tell whether the setup under way takes a change, else reload for it.

        A change read while the entry is set up, at the connection or at the
        first refresh, is the setup's own, so that the reloaded entry starts
        equal and a change leads to a single reload. A change read once the
        entry is loaded schedules its reload, for the reason given, and one
        met while the entry is unloaded is left to the next setup.
        """
        if self.config_entry.state is ConfigEntryState.SETUP_IN_PROGRESS:
            return True
        if self.config_entry.state is ConfigEntryState.LOADED:
            self.async_schedule_reload(reason)
        return False

    @callback
    def _async_failed(self, err: TapoKasaError, started: datetime) -> TapoKasaSnapshot:
        """Return the snapshot kept through a failed refresh, or raise the failure.

        Refused credentials start the reauthentication. The first failure
        that may clear by itself, of a refresh started while the latest
        successful one was recent, keeps the last snapshot, so that the
        entities stay available, and is only logged at debug level; any
        other failure is raised, and Home Assistant logs that the device
        became unavailable, once. The age is taken when the refresh started,
        since one that runs out of time ends well after the interval of a
        device read every few seconds. Suspended or crossed logins put the
        next refresh off, as retry_delay tells. A mains powered device reached
        directly that has not answered at all for hours raises its repair
        issue; a battery powered one sleeps most of the time, which is no
        problem.

        The listeners learn that another device answers in place of the
        device even when the device was out of reach already, since Home
        Assistant only tells them of the first failure in a row.
        """
        self.async_handle_failure(err)
        self.failures += 1
        if isinstance(err, TapoKasaOtherDeviceError) and not self._displaced:
            self._displaced = True
            if not self.last_update_success:
                self.async_update_listeners()
        if self.hub is None and not self.device.info.battery_powered:
            async_follow_reachability(
                self.hass,
                err,
                entry_id=self.config_entry.entry_id,
                name=self.config_entry.title,
            )
        if credentials_refused(err):
            raise ConfigEntryAuthFailed(**error_translation(err)) from err
        if (
            self.failures == 1
            and transient(err)
            and self._succeeded_at is not None
            and started - self._succeeded_at
            <= _KEPT_INTERVALS * _refresh_interval(self.device)
        ):
            _LOGGER.debug("Keeping the last readings of %s through: %s", self.name, err)
            self.last_exception = err
            return self.data
        raise UpdateFailed(
            **error_translation(err),
            retry_after=retry_delay(
                err, _refresh_interval(self.device).total_seconds()
            ),
        ) from err

    @callback
    def _async_follow_card(self, snapshot: TapoKasaSnapshot) -> None:
        """Raise the repair issue of an unhealthy memory card, or delete it.

        A card in any state the client knows works, and a device without a
        card has no problem with it either, since many run without one by
        design. Any other state is a card in trouble, and a state that is
        not reported leaves the issue as it is. The built-in disk some hubs
        have in place of a card is reported the same way, hence a text that
        suits both.
        """
        if not isinstance(state := memory_card(snapshot).get("status"), str):
            return
        if state in TapoKasaCardStatus:
            async_clear_issue(self.hass, TapoKasaIssue.SD_CARD, self.scope)
            return
        async_raise_issue(
            self.hass,
            TapoKasaIssue.SD_CARD,
            entry_id=self.config_entry.entry_id,
            identifier=self.scope,
            name=self.config_entry.title if self.hub is None else snapshot.info.name,
        )

    @callback
    def async_drop(self) -> None:
        """Take the entities of the device out of Home Assistant, not of its registry.

        Their registry entries stay with what the user set on them and with
        the helpers that follow them, unavailable until another coordinator
        adds them again: the one of the entry the device went to, or the one
        the next relay replaces this one by, even when the device came back
        meanwhile.
        """
        self.dropped = True
        for platform in async_get_platforms(self.hass, DOMAIN):
            for entity_id, entity in [*platform.entities.items()]:
                if isinstance(entity, CoordinatorEntity) and entity.coordinator is self:
                    self.hass.async_create_task(
                        entity.async_remove(), f"Removal of {entity_id}"
                    )

    @override
    async def async_shutdown(self) -> None:
        """Stop the refreshes of the device, and leave the media session of a child.

        The entry shuts down only the coordinator of the root as it unloads,
        and does not keep those of the children, so that the coordinator of a
        child the hub lets go, shut down at that moment, can be collected. A
        child leaves its media session as well, which closes the connection the
        hub keeps for it: a device the hub lists again gets a new one.
        """
        await super().async_shutdown()
        if self.hub is not None:
            await self.media.async_forget(self.device.info.device_id)

    @callback
    def async_follow(self, hub: TapoKasaCoordinator) -> None:
        """Publish what the latest refresh of the hub tells about the device.

        The hub lists the device within reach or out of it, with the entry
        a sub-GHz device takes its readings from, and the hub itself may
        stop answering, which matters even for a device out of reach. A
        change is published without touching the refresh timer of the
        device, so that its own reads keep their pace, and a change in
        whether the hub lists the device within reach is logged once.
        """
        if (listed := self.device.online) is not self._listed:
            self._listed = listed
            if listed:
                _LOGGER.info("%s is within reach of %s again", self.name, hub.name)
            else:
                _LOGGER.info("%s is out of reach of %s", self.name, hub.name)
        snapshot, reach = self.device.snapshot, self._reach
        if snapshot == self.data and reach == self._published:
            return
        if _REGISTERED_IDENTITY(snapshot.info) != _REGISTERED_IDENTITY(self.data.info):
            self._async_update_device(snapshot.info)
        self.data, self._published = snapshot, reach
        self.async_update_listeners()

    @callback
    def async_handle_failure(self, err: TapoKasaError) -> None:
        """Start what a failure of the client calls for, beyond reporting it.

        Suspended logins raise their repair issue. A device that no longer
        accepts its login scheme, or refuses the logins of local
        applications, has its entry reloaded, which identifies it again,
        unless the entry is being set up, as async_schedule_reload tells. A
        device reached directly that stops answering while a hub relays for
        it has its entry reloaded once per failures in a row, so that its
        setup waits while the hub shows it in full: once the entry is loaded,
        since Home Assistant tries a setup that failed again at its own pace,
        and not while the device installs a firmware, which restarts it.
        Refused credentials are left to the caller, which starts the
        reauthentication the way its context requires.
        """
        match err:
            case TapoKasaLockoutError():
                async_raise_lockout_issue(
                    self.hass,
                    err,
                    entry_id=self.config_entry.entry_id,
                    name=self.config_entry.title,
                )
            case TapoKasaUnsupportedError() | TapoKasaCompatibilityError():
                self.async_schedule_reload("it no longer accepts its login scheme")
            case TapoKasaConnectionError() if (
                self._relayed is not None
                and self.config_entry.state is ConfigEntryState.LOADED
                and not (self._relayed_reload or self.installing)
                and self._relayed()
            ):
                self._relayed_reload = True
                self.async_schedule_reload("a hub relays it")

    @callback
    def async_schedule_reload(self, reason: str) -> None:
        """Schedule the reload of the entry, which connects the device again.

        The coordinator of the root schedules it once, whichever device of
        the entry asks for it and however often: the entry gets new
        coordinators with it.

        Nothing is scheduled while the entry is set up: a device that takes
        the login of each setup and refuses the next one would have its
        entry reloaded again and again without a pause. A failure at a first
        refresh, of the device reached directly or of a device paired with a
        hub, fails the setup, which Home Assistant tries again with its
        backoff; one met otherwise before the entry is loaded is met again,
        if it lasts, by a refresh once it is, which schedules the reload.
        """
        if self.hub is not None:
            self.hub.async_schedule_reload(reason)
            return
        if (
            self._reloading
            or self.config_entry.state is ConfigEntryState.SETUP_IN_PROGRESS
        ):
            return
        self._reloading = True
        _LOGGER.info("Reloading %s because %s", self.config_entry.title, reason)
        self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)

    async def async_media(self) -> TapoKasaDeviceMedia:
        """Return the media service of the device, created on first use.

        It is the one of the setup of the entry the coordinator belongs to,
        refused with a translated HomeAssistantError once that entry unloaded,
        and once the coordinator was dropped: the device went to another entry,
        left the hub or gets another coordinator. So is a call while another
        device answers at the address of the entry, which would give what that
        one films and records as those of the device: both take the same
        credentials when they belong to one account.
        """
        if self.displaced:
            raise HomeAssistantError(**translation("unexpected_device"))
        return await self.media.async_get(
            self.device,
            self.data,
            host=self.config_entry.data[CONF_HOST],
            password=self.config_entry.data[CONF_PASSWORD],
            dropped=lambda: self.dropped,
        )

    @callback
    def async_device_entry(self) -> dr.DeviceEntry | None:
        """Return the registry device of the device, None before its placement.

        The id the latest placement left never changes, whichever entry
        owns the device, so the device is found after a move as well. A
        device gone from the registry gives None until the next placement.
        """
        return (
            None
            if self.device_id is None
            else dr.async_get(self.hass).async_get(
                self.device_id, include_child_devices=False
            )
        )

    @callback
    def async_placed(self, device_entry: dr.DeviceEntry) -> None:
        """Stand for the registry device a placement gave the device.

        The identity the device reports is then written where it differs, on a
        device the entry owns.
        """
        self.device_id = device_entry.id
        self._async_update_device(self.device.info)

    async def async_forget(self) -> None:
        """Let go of a child the user removed, until its hub lists it again.

        Its entities leave Home Assistant, its reads stop, its media session
        is left and the platforms are told, so that they stop watching it;
        the caller deletes its repair issues with its registry device. The
        client keeps the device until enough complete lists miss it, and the
        list read in full that the client keeps may still hold it: a list
        read in full after the removal that holds it again gives it a new
        coordinator and entities, even before its media session is left, and
        a new registry device unless the caller finds the hub lists it again.
        """
        del self.coordinators[self.device.info.device_id]
        self.forgotten.add(self.device.info.device_id)
        self.async_drop()
        await self.async_shutdown()
        async_dispatcher_send(
            self.hass, SIGNAL_NEW_DEVICE.format(self.config_entry.entry_id)
        )

    @callback
    def _async_update_device(self, info: TapoKasaDeviceInfo) -> None:
        """Show the identity of the device on its registry device.

        Only the coordinator of the entry that owns the device writes it, and
        only what the identity holds that differs: a list of the hub that
        leaves out the versions, as for a camera listed apart, never erases
        what the entry of the camera wrote. Nothing is written before the
        device is placed, and a name the user gave the device stays, since
        it is kept apart from this one.
        """
        if (
            self.held
            or (device := self.async_device_entry()) is None
            or device.config_entry_id != self.config_entry.entry_id
        ):
            return
        current = _REGISTERED_IDENTITY(device)
        name, model, hw_version, sw_version = (
            known if reported is None else reported
            for known, reported in zip(current, _REGISTERED_IDENTITY(info), strict=True)
        )
        if (name, model, hw_version, sw_version) != current:
            dr.async_get(self.hass).async_update_device(
                device.id,
                name=name,
                model=model,
                hw_version=hw_version,
                sw_version=sw_version,
            )
