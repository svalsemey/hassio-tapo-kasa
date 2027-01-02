"""Random histories of the config entry of a hub, played through Home Assistant.

The device layer has a machine of its own, which checks the children of the
client against a model. This one sets up the config entry of a hub in Home
Assistant and plays the histories of the hub, of the cameras it lists and of
their user through it, against a model of the products: what each one is
known by, the entry of its own a camera may have, the lists the hub names it
in, and the registry device and entities it had first.

The hub lists devices out of reach and back, stops listing them and lists
them again, pairs new devices, lists a camera again under a new identifier,
as one paired again, serves truncated lists, loses sessions and connections,
stops answering, starts its log identifiers over and has its devices pressed.
A camera hub that lists cameras apart from its child list also lists new ones
there, answers that list cut short, without the list itself or not at all,
and moves cameras from one of its lists to the other. A second hub may list
the same cameras. A camera stops answering its own entry and answers again,
joins the child list of the hub, which then relays it, or goes back to the
network, is renamed, wears its memory card out and reports a new firmware.
The user adds an entry of its own for a camera, which knows the camera by the
MAC address the hub lists it with or by the identifier of the camera alone,
reloads, disables, enables and removes that entry or the one of the hub, adds
the hub again, unpairs devices through their button, asks Home Assistant to
remove their registry device through the device page, disables and enables
their event entities, installs a firmware through the entity of the entry
that owns the device, and restarts Home Assistant, which sets the entries up
in every order: one after the other or together, a camera or a hub that
answers late included.

After every step, what the step did and what it left are checked:

- A product has one registry device at most, found by any identifier or MAC
  address it was known by, which it keeps for good, and one exactly while a
  hub shows it or an entry of its own is loaded. Only the user, or the
  removal of the entry that owns it, takes the device of a camera away.
- The device of a camera goes to its own entry when that entry connects, and
  stays with it while it is enabled, but for a camera the hub relays within
  reach while that entry cannot reach it, which the hub then keeps, whichever
  entry starts again, and in whatever order, until that entry connects. It
  belongs to the hub otherwise. Only the entry that owns a device writes its
  name, model and versions.
- The device is linked to the hub that lists it, to one of them when two do,
  and no step links it back to a hub it left.
- Every entity is on a device that exists, under a unique id built on the key
  of its product, keeps its entity id, and is one its entry provides when it
  is alone: everything for the owner, what only a hub tells for the hub that
  lists the camera apart, nothing for a hub that relays a camera another
  entry owns and holds. Those references come from entries set up alone. What
  an entry provided before stays with it while its camera is away from it, and
  no step takes an entity out of the registry that the same step brings back.
- Each entity follows the entry that provides it: none of an entry is
  available while its device does not answer, and those of a child of the hub
  are while the hub lists it within reach and its latest refresh succeeded.
  The ring of a doorbell is available without any answer too, while it is the
  only doorbell the announcements of its entry can come from.
- A hub sends nothing to a camera another entry owns, and no two requests are
  ever on the wire of a device at once.
- Only the owner of a camera raises the repair issue of its memory card.
- No entry reloads unless the step asks for it, and no record tells of a
  unique id two entities share, of a coordinator failing on another entry or
  of an attribute of an entry read while it is not loaded.
- Every press handed to an event entity was made on its device after its
  reader last armed, in an earlier step, and is handed once and in order. One
  made while nothing disturbs the hub is handed within a bound of time,
  unless a step that may lose it lawfully comes first.
- An installation asks the device to install once at most, ends with the
  device shown running the firmware offered or raises a translated error, and
  leaves no installation shown under way.

A step that lets the hubs settle, without misbehaviour and for longer than
any device waits between its refreshes, then finds the exact picture: the
children of each client are the devices its hub lists and the client drives,
each camera has the owner, the link, the name, the repair issue and exactly
the entities its entries and the hubs call for, the record of the hub names
the cameras it lists apart, and further refreshes write nothing to the device
registry.

The histories run on a SMART hub and on camera hubs, whose relays and pages
differ: one that pairs sub-GHz devices and cameras, one that lists cameras
apart and answers its child list without the list itself, and one that does
both. Each history acts on a few of the devices the hub lists at the start and
on those it pairs or lists, so that its steps meet on the same devices. It sets
up a config entry of its own in the Home Assistant instance of the test, whose
event loop the machine drives between the steps, and removes it at its end,
with the entries that hold its cameras. Histories written by hand play the
steps of the machine that few random histories take in a row, and check its
invariants after each of them.

A request on the wire yields to the event loop before the wire fake of the
hub answers it, so that the machine sees two requests on the wire at once
whatever the wire fake: a test of its own sends two requests straight to
the transport of the hub, as queries the gate of the connection let through
together would be, and finds the invariant of one request at a time broken.
"""

import asyncio
from collections import Counter, defaultdict
from collections.abc import Callable, Coroutine, Generator, Iterator, Mapping, Sequence
from contextlib import suppress
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from functools import partial
from itertools import count
from json import dumps, loads
import logging
from math import ceil
import random
import sys
from traceback import format_exception
from types import SimpleNamespace
from typing import Any, Final, NamedTuple, override
from unittest.mock import AsyncMock, patch

from _pytest.mark import ParameterSet
from aiohttp import ClientConnectionError, ClientSession
from custom_components.tapo_kasa import update
from custom_components.tapo_kasa.client import (
    CAMERA_CATEGORIES,
    JsonObject,
    TapoKasaConnection,
    TapoKasaDevice,
    TapoKasaDeviceInfo,
    TapoKasaDeviceKind,
    TapoKasaDialect,
    TapoKasaEncryption,
    TapoKasaPriority,
    TapoKasaTriggerLog,
    as_object,
    async_connect,
    catalog,
)
from custom_components.tapo_kasa.const import (
    BATTERY_UPDATE_INTERVAL,
    CHILD_REMOVAL_LISTS,
    CONF_KIND,
    DOMAIN,
    EVENT_FAILURE_DELAY,
    EVENT_MAX_DELAY,
    EVENT_MAX_ENTRIES,
    EVENT_PAGE_SIZE,
    EVENT_STALE_SECONDS,
    HUB_UPDATE_INTERVAL,
    UPDATE_INTERVAL,
)
from custom_components.tapo_kasa.coordinator import (
    TapoKasaCoordinator,
    entry_key,
    listed_in_full,
)
from custom_components.tapo_kasa.event import (
    TapoKasaTriggerEvent,
    TapoKasaTriggerEventType,
)
from custom_components.tapo_kasa.hub import TapoKasaHubCoordinator
from custom_components.tapo_kasa.identity import link_identifier, mac_identifier
from custom_components.tapo_kasa.issues import TapoKasaIssue, entry_scope, issue_id
from custom_components.tapo_kasa.listing import TapoKasaHubListing
from custom_components.tapo_kasa.products import linked_ids
from freezegun import api as clock
from freezegun.api import FrozenDateTimeFactory
from hypothesis import settings, strategies as st
from hypothesis.stateful import (
    Bundle,
    RuleBasedStateMachine,
    consumes,
    initialize,
    invariant,
    multiple,
    precondition,
    rule,
    run_state_machine_as_test,
)
from hypothesis.vendor.pretty import RepresentationPrinter
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockUser,
    async_fire_time_changed,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components import network
from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, SERVICE_PRESS
from homeassistant.components.event import ATTR_EVENT_TYPE, DOMAIN as EVENT_DOMAIN
from homeassistant.components.homeassistant import (
    DOMAIN as HOMEASSISTANT_DOMAIN,
    SERVICE_UPDATE_ENTITY,
)
from homeassistant.components.update import (
    ATTR_IN_PROGRESS,
    ATTR_INSTALLED_VERSION,
    DOMAIN as UPDATE_DOMAIN,
    SERVICE_INSTALL,
)
from homeassistant.config_entries import (
    RELOAD_AFTER_UPDATE_DELAY,
    SETUP_RETRY_MAX_WAIT,
    SIGNAL_CONFIG_ENTRY_CHANGED,
    ConfigEntry,
    ConfigEntryChange,
    ConfigEntryDisabler,
    ConfigEntryState,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_RESTORED,
    CONF_DEVICE_ID,
    CONF_HOST,
    STATE_ON,
    STATE_UNAVAILABLE,
    Platform,
)
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from homeassistant.util.async_ import create_eager_task, get_scheduled_timer_handles

from .conftest import (
    GENERAL_HUB,
    HUB_FIXTURE,
    OWN_HOST,
    TURNS,
    UNKNOWN_CODE,
    UNLISTED_ID,
    TapoKasaReach,
    advance,
    config_entry_of,
    encryption_of,
    entry_data,
    forget_memory,
    identity,
    lensed_entries,
    own_camera,
    own_entry_of,
    serve_device,
)
from .doorbells import pair_doorbells
from .fake_device import (
    CHILD_LIST,
    COMPONENT_LIST,
    COMPONENT_LIST_KEY,
    FakeDevice,
    FakeResult,
    fixture_content,
    general_entries,
    listed_entries,
    smart_download,
    smart_offer,
)
from .wire_aes import REQUEST, AesWire
from .wire_passthrough import HOST, PassthroughWire

# Camera hub that pairs two doorbells, whose announcements tell neither apart.
# No fixture has this name: the doorbells are made from the one of a camera.
DOORBELLS_HUB: Final = "hub_h200_doorbells"

# Hubs the histories run on: a SMART hub and a camera hub, each pairing
# buttons and sensors whose trigger logs the hub keeps, a camera hub that
# pairs two doorbells, a camera hub that lists its cameras apart from its
# child list, which it answers without the list itself, and the same hub
# pairing the devices of the camera hub as well, cameras and sub-GHz devices,
# in a child list it answers in full. A name joins the fixture of the hub and
# those whose paired devices it takes, with their child list and their
# components, by plus signs. The in-depth workflow lists these names too.
HUBS: Final = (
    "hub_h100",
    "hub_h200_sensors",
    DOORBELLS_HUB,
    "hub_h500_cameras",
    "hub_h500_cameras+hub_h200_sensors",
)

# Unix seconds the hubs of the fixtures report as their time. The histories
# start then, so that the entries the hubs stamp are fresh by their clock.
HUB_TIME: Final = 1766239255

# Platforms of the entries: the event entities read the trigger logs, the
# buttons unpair the devices, the update entities install firmware, and the
# binary sensors show what only a hub tells of a camera it lists apart.
PLATFORMS: Final = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.EVENT,
    Platform.UPDATE,
]

# Adapter of Home Assistant, on the network of the hubs and of the cameras:
# a hub that lists cameras without entry then searches them with broadcasts
# alone, and never asks each address of its network in turn.
ADAPTER: Final = {
    "name": "eth0",
    "index": 0,
    "enabled": True,
    "auto": True,
    "default": True,
    "ipv4": [{"address": "192.0.2.5", "network_prefix": 24}],
    "ipv6": [],
}

# Methods of a device of the SMART vocabulary that answer the firmware it is
# offered and the state of its download, and that start the installation.
LATEST_FW: Final = catalog.SMART_LATEST_FW.method
DOWNLOAD_STATE: Final = catalog.SMART_FW_DOWNLOAD.method
INSTALL: Final = catalog.SMART_INSTALL.method

# Methods of a device of the camera dialect that answer its identity, the
# firmware it is offered, the state of its latest installation and the state
# of its memory card, and the verb that starts an installation.
CAMERA_IDENTITY: Final = "getDeviceInfo"
CAMERA_OFFER: Final = "getCloudConfig"
CAMERA_UPGRADE: Final = "getFirmwareUpdateStatus"
CAMERA_CARD: Final = "getSdCardStatus"
CAMERA_INSTALL: Final = "startFirmwareUpgrade"

# Key of the event entity of a doorbell.
RING: Final = "doorbell"

# State a camera reports for its latest installation once it failed.
UPGRADE_FAILED: Final = {
    "cloud_config": {
        "upgrade_status": {"state": "normal", "lastUpgradingSuccess": False}
    }
}

# States of a memory card: one that works, and one no working card reports.
HEALTHY_CARD: Final = "normal"
WORN_CARD: Final = "abnormal"

# States a device reports for the download of a firmware: downloading,
# installing, idle, and the failure of the download.
DOWNLOADING: Final = 1
INSTALLING: Final = 3
IDLE: Final = 0
DOWNLOAD_FAILED: Final = -1001

# Error code of a device that refuses the installation for a reason it keeps.
INSTALL_REFUSED: Final = -1

# Seconds the clock of the update platform moves at each of its readings
# during an installation, which polls at once: the grace period and the time
# limit of the installation pass after a known number of polls.
INSTALL_CLOCK_STEP: Final = 30

# Method a hub answers with the trigger log of a device, and component a
# device lists when its hub keeps one. The machine replaces the fixed answers
# some fixtures hold for that method by a log it writes to, for every device
# with the component, so that the hub serves the entries of the presses.
TRIGGER_LOGS: Final = "get_trigger_logs"
TRIGGER_LOG: Final = "trigger_log"

# Start of the categories of the devices a hub pairs over its sub-GHz radio,
# among which the machine takes the model of the devices it pairs, and a
# category of devices the client leaves to the hub.
PAIRED_PREFIX: Final = "subg."
UNDRIVEN_CATEGORY: Final = "ir.remote"

# Members of the entry of a camera that tell its identity, which a camera
# keeps when the hub moves it from one of its lists to the other.
IDENTITY: Final = ("device_id", "mac", "alias", "device_type", "device_model")

# Start of the identifiers of the entries of their own of the cameras, and of
# those of a hub added again, each followed by the number of the entry.
OWN_PREFIX: Final = "01KTAPOKASAOWNMACHIN"
HUB_PREFIX: Final = "01KTAPOKASAHUBMACHIN"

# Start of the MAC address a camera of its own answers with when the hub lists
# it with another one, followed by the number of the product: the entry then
# stands for the camera by the identifier the camera reports alone.
OWN_MAC: Final = "00-00-5E-00-53"

# Second camera hub of a history: its address, the MAC address it reports and
# its name.
SECOND_HOST: Final = "192.0.2.45"
SECOND_MAC: Final = "02-00-00-00-53-45"
SECOND_TITLE: Final = "Stair base"

# Part of a second past the fraction of a whole second at which Home Assistant
# refreshes a device, half a second at most.
PHASE: Final = timedelta(seconds=0.75)

# Most random numbers a history skips at its start, enough for the second hub
# to be refreshed before the first one in some histories, after it in others.
MOST_SKIPPED: Final = 7

# Seconds after which the registry reloads an entry one of whose entities was
# enabled, with a second of margin.
ENABLE_DELAY: Final = timedelta(seconds=RELOAD_AFTER_UPDATE_DELAY + 1)

# Time after which an entry that waits for its setup tried again, whatever
# the attempts it made, and every device was due for its reads, the longest
# interval being the one of a battery powered device, with a second for the
# random part of the wait.
RETRY_DELAY: Final = max(
    timedelta(seconds=SETUP_RETRY_MAX_WAIT), BATTERY_UPDATE_INTERVAL
) + timedelta(seconds=1)

# Such delays a step that lets the hub settle waits for: the hubs and the
# cameras connect in the first one, and a device that came within reach of
# its hub in it is read in the second one.
SETTLE_DELAYS: Final = 2

# Longest waits after which a hub that failed the read of the cameras it lists
# apart too often is asked for them again, an hour at most.
HELD_BACK_DELAYS: Final = 6

# Refreshes of the hub a step that lets the hub settle waits for, after it
# waited longer than any device waits between its refreshes: one more than
# the complete lists after which the client lets a device it no longer finds
# go, and the entry the registry devices it no longer stands for. Each comes
# after the interval of a hub that pairs no sub-GHz device, the longest one.
SETTLE_INTERVALS: Final = CHILD_REMOVAL_LISTS + 1

# Most devices listed at the start that the steps of a history act on, so
# that they meet on the same devices: a device is pressed, unpaired, left
# out of the list and listed again in one history.
MOST_ACTED_ON: Final = 3

# Most intervals of the hub a step lets pass, enough for the client to let a
# device the hub stopped listing go, and most presses a step makes on a
# device, more than a page of trigger log holds, so that the poller reads
# further back.
MOST_INTERVALS: Final = CHILD_REMOVAL_LISTS + 1
MOST_PRESSES: Final = EVENT_PAGE_SIZE + 2

# Longest time an event entity of a device the hub lists within reach waits
# to arm, and a press made on it once armed waits to be handed out, while the
# hub answers: the longest pause of the poller after failed cycles, then the
# longest pause of the log of a device, refused or kept empty, then the
# longest pause between two cycles, and an interval of the hub, the step by
# which time passes. It stays below the age beyond which an entry is no
# longer fired, so that no such press is dropped as stale.
DELIVERY_WINDOW: Final = (
    timedelta(seconds=2 * EVENT_FAILURE_DELAY + EVENT_MAX_DELAY) + HUB_UPDATE_INTERVAL
)

# Intervals of the hub after which such a press is handed out at the latest.
DELIVERY_INTERVALS: Final = ceil(DELIVERY_WINDOW / HUB_UPDATE_INTERVAL)

# Steps of a history: enough for a device to be paired, pressed, unpaired
# and listed again around a reload and a settled hub.
STEPS: Final = 40

# Seconds a run may last, beyond the time limit of a single test: the
# nightly profile plays thousands of histories, each setting up several
# entries, which takes twenty minutes on a recent processor and may take
# several times that on a shared runner, more so when a failure is shrunk. It
# stays below the time limit of the job that runs the profile.
MACHINE_TIMEOUT: Final = 9000

# Records no history may write: a unique id two entities share, a reload the
# entity registry asks for while no rule enabled an entity, a coordinator
# failing on another entry, and an attribute read on an entry that is not
# loaded. The second one is the record of a reload.
FORBIDDEN_RECORDS: Final = (
    "does not generate unique IDs",
    "Reloading configuration entries because disabled_by changed",
    "Unexpected error fetching",
    "AttributeError",
)
RELOAD_RECORD: Final = FORBIDDEN_RECORDS[1]

# Logger that writes the record of a reload the entity registry asks for, at
# info level.
CONFIG_ENTRIES_LOGGER: Final = "homeassistant.config_entries"

# Entries of their own a history keeps at a time, which bounds the time its
# steps take.
MOST_OWN: Final = 2

# Intervals of the hub after which the attempts of an entry that never
# connected are further apart than the time the hubs take to settle.
SILENT_INTERVALS: Final = 20

# Refreshes of a settled hub, without any change, that fire no update of the
# device registry.
STEADY_REFRESHES: Final = 2

# Refreshes of a lone hub after which each of its devices sent every read it
# has, a sub-GHz device sending its own from its second refresh, one device
# at a time.
REFERENCE_REFRESHES: Final = 3

# Members of a registry device that tell the identity its device reports.
REGISTERED_IDENTITY: Final = frozenset({"name", "model", "hw_version", "sw_version"})

# States of an entry of its own that cannot reach its camera.
UNABLE: Final = frozenset({ConfigEntryState.SETUP_RETRY, ConfigEntryState.SETUP_ERROR})


class Install(StrEnum):
    """How a device goes through the installation of a firmware it is offered."""

    DONE = "done"
    FAILED = "failed"
    REFUSED = "refused"


class Apart(StrEnum):
    """How a hub answers the read of the cameras it lists apart from its child list.

    In full, cut short by an element that names no device, without the
    section that holds the list, or failed for a reason of its own.
    """

    COMPLETE = "complete"
    CUT = "cut"
    MISSING = "missing"
    FAILED = "failed"


class Change(StrEnum):
    """What the user does with a config entry."""

    DISABLE = "disable"
    ENABLE = "enable"
    REMOVE = "remove"


class Cause(StrEnum):
    """Why an entry of its own is reloaded: its user, or the firmware its camera runs."""

    USER = "user"
    FIRMWARE = "firmware"


class Order(StrEnum):
    """Order in which a restart of Home Assistant sets the entries up again.

    The entries of their own first, each to the end of its setup while no
    entry of a hub is loaded yet, the entries of the hubs first, or all of
    them together, started with the hubs or with the entries of their own.
    Among those started together, the cameras may answer only once the hubs
    are set up and refreshed again, and so may the hub the cameras are
    linked to when there are two.
    """

    OWN_FIRST = "own_first"
    HUB_FIRST = "hub_first"
    TOGETHER = "together"
    TOGETHER_OWN_FIRST = "together_own_first"
    LATE_OWN = "late_own"
    LATE_HUB = "late_hub"


# What an entry provides on a registry device: the platform of an entity, and
# what its unique id tells beyond the key of the product.
type Provided = tuple[str, str]


class References(NamedTuple):
    """Entities an entry provides for each device when it is alone, as they show first.

    An entry of its own provides the same ones for every camera of a kind,
    and shows some of them unavailable while the camera has nothing to tell
    for them. A hub provides those it relays for each device of its child
    list, given by its identifier, and the same ones for every camera it
    lists apart.
    """

    direct: Mapping[TapoKasaDeviceKind, Mapping[Provided, bool]]
    relayed: Mapping[str, frozenset[Provided]]
    hub_only: frozenset[Provided]


# Removal of a registry device by hand, given by its id, which returns the
# answer of Home Assistant.
type Removal = Callable[[str], Coroutine[Any, Any, JsonObject]]


class Bench(NamedTuple):
    """What the histories of a test run on, which each history leaves as it found it."""

    hass: HomeAssistant
    aioclient_mock: AiohttpClientMocker
    freezer: FrozenDateTimeFactory
    storage: dict[str, Any]
    fixture_name: str
    remove: Removal
    references: References


@dataclass(slots=True, eq=False, kw_only=True)
class Hub:
    """Hub of a history: the device, how its lists answer, and its config entry.

    The cameras listed apart are None for a hub that has no such list. The
    entry is the latest one of the hub, present or removed.
    """

    fake: FakeDevice
    wire: AesWire | PassthroughWire
    reach: TapoKasaReach
    entry: MockConfigEntry
    apart: list[JsonObject] | None = None
    answer: Apart = Apart.COMPLETE

    def _repr_pretty_(self, printer: RepresentationPrinter, _cycle: bool) -> None:
        """Name the hub in the steps Hypothesis prints of a failing history."""
        printer.text(f"<{self.entry.title}>")

    @property
    def key(self) -> str:
        """Return the product key of the hub, whichever entry it has."""
        return entry_key(self.entry)

    @property
    def loaded(self) -> bool:
        """Tell whether the entry is loaded, with the objects its setup created."""
        return self.entry.state is ConfigEntryState.LOADED

    def inherits(self, device_id: str) -> bool:
        """Tell whether a child has yet to be read since it took entities over.

        Those an earlier coordinator of the device, or another entry, provided
        stay until then, under a key of the device. The entry is loaded, or
        about to unload.
        """
        return (
            (coordinator := self.coordinators().get(device_id)) is not None
            and (device := coordinator.async_device_entry()) is not None
            and not self.root.record.inherited.isdisjoint(
                value for _, value in device.identifiers
            )
        )

    @property
    def root(self) -> TapoKasaCoordinator:
        """Return the coordinator of the hub of the loaded entry."""
        runtime = self.entry.runtime_data
        root: TapoKasaCoordinator = runtime.coordinators[runtime.device.info.device_id]
        return root

    def coordinators(self) -> dict[str, TapoKasaCoordinator]:
        """Return the coordinators of the children of the loaded entry, by device."""
        return {
            device_id: coordinator
            for device_id, coordinator in self.entry.runtime_data.coordinators.items()
            if coordinator.hub is not None
        }

    def children(self) -> dict[str, TapoKasaDevice]:
        """Return the children of the client of the loaded entry, by device."""
        return {
            child.info.device_id: child
            for child in self.entry.runtime_data.device.children
        }

    def entries(self) -> dict[str, JsonObject]:
        """Return the entries of the child list of the fake hub, by device."""
        return {
            entry["device_id"]: entry
            for entry in listed_entries(self.fake.responses, self.fake.dialect)
        }

    def entries_apart(self) -> dict[str, JsonObject]:
        """Return the entries of the cameras the fake hub lists apart, by device."""
        return {entry["device_id"]: entry for entry in self.apart or ()}

    def answer_apart(self, _params: object) -> FakeResult:
        """Answer the read of the cameras the fake hub lists apart, as it does now."""
        entries = [*(self.apart or ())]
        match self.answer:
            case Apart.COMPLETE:
                return catalog.nest(*catalog.GENERAL_LIST_PATH, value=entries)
            case Apart.CUT:
                return catalog.nest(
                    *catalog.GENERAL_LIST_PATH, value=[*entries, "noise"]
                )
            case Apart.MISSING:
                return {}
            case Apart.FAILED:
                # Neither a method nor parameters the hub refuses: the read
                # tells nothing of the cameras listed apart, and the hub is
                # asked again at its next refresh.
                return UNKNOWN_CODE

    def faulty(self) -> bool:
        """Tell whether the hub is out of reach, or still to lose an exchange."""
        return not self.reach.on or bool(
            self.wire._faults.get(REQUEST)
            if isinstance(self.wire, AesWire)
            else self.wire._script
        )

    def heal(self) -> None:
        """Make the hub answer everything it is asked, its lists in full."""
        self.reach(True)
        self.answer = Apart.COMPLETE
        for misbehaviour in (self.fake.missing, self.fake.shifted, self.fake.duplicate):
            misbehaviour.clear()
        if isinstance(self.wire, AesWire):
            self.wire._faults.clear()
        else:
            self.wire._script.clear()


@dataclass(slots=True, eq=False, kw_only=True)
class Own:
    """Entry of its own of a camera a hub lists, with the camera it reaches."""

    entry: MockConfigEntry
    device: FakeDevice
    reach: TapoKasaReach
    product: str

    @property
    def key(self) -> str:
        """Return the product key of the camera, the unique id of its entry."""
        return entry_key(self.entry)

    @property
    def enabled(self) -> bool:
        """Tell whether the entry holds its camera, which a disabled one does not."""
        return self.entry.disabled_by is None

    @property
    def loaded(self) -> bool:
        """Tell whether the entry is loaded, its camera connected."""
        return self.entry.state is ConfigEntryState.LOADED

    @property
    def root(self) -> TapoKasaCoordinator:
        """Return the coordinator of the camera of the loaded entry."""
        (root,) = self.entry.runtime_data.coordinators.values()
        return root


class Records(logging.Handler):
    """Handler that keeps the records no history may write.

    The record of a reload the entity registry asks for is kept unless the
    step lets the registry reload the entry for an entity it enabled.
    """

    def __init__(self) -> None:
        """Keep no record yet."""
        super().__init__()
        self.found: list[str] = []
        self.reloading = False

    @override
    def emit(self, record: logging.LogRecord) -> None:
        """Keep a record that holds a forbidden text, with its exception."""
        text = " ".join(
            (
                record.getMessage(),
                *(
                    []
                    if record.exc_info is None
                    else format_exception(*record.exc_info)
                ),
            )
        )
        if any(
            forbidden in text
            for forbidden in FORBIDDEN_RECORDS
            if not (self.reloading and forbidden == RELOAD_RECORD)
        ):
            self.found.append(text)


class Placed(NamedTuple):
    """Entry a registry device was removed from, and its identifiers."""

    entry_id: str | None
    identifiers: frozenset[tuple[str, str]]


class Template(NamedTuple):
    """Entry a hub lists a device with, and the components it lists for the device.

    The machine copies them for the devices it makes the hub pair or move to
    its child list.
    """

    entry: JsonObject
    components: JsonObject


class Press(NamedTuple):
    """Entry a press writes in the trigger log of a device, and the event it fires."""

    event: str
    params: JsonObject
    event_type: TapoKasaTriggerEventType


# Press of the devices, by the start of their category: a button is pressed,
# a sensor detects, opens, leaks or gets too hot, and a battery light switch
# is turned on. The devices of other categories are not pressed.
PRESSES: Final = (
    (
        "subg.trigger.button",
        Press("singleClick", {}, TapoKasaTriggerEventType.SINGLE_PRESS),
    ),
    (
        "subg.trigger.motion-sensor",
        Press("motion", {}, TapoKasaTriggerEventType.MOTION),
    ),
    (
        "subg.trigger.contact-sensor",
        Press("open", {}, TapoKasaTriggerEventType.OPENED),
    ),
    (
        "subg.trigger.water-leak-sensor",
        Press("waterLeak", {}, TapoKasaTriggerEventType.LEAK_DETECTED),
    ),
    (
        "subg.trigger.temp-hmdt-sensor",
        Press("tooHot", {}, TapoKasaTriggerEventType.TOO_HOT),
    ),
    (
        "subg.plugswitch",
        Press("singleClick", {"on_off": True}, TapoKasaTriggerEventType.TURNED_ON),
    ),
)


class Pending(NamedTuple):
    """Press that must be handed out to the event entity of its device in time."""

    device_id: str
    pressed_at: datetime


class Delivery(NamedTuple):
    """Log entries the poller handed to an entity, and the event it then showed.

    The entries are given by the number of their press, the event by its
    type, None when the entity showed none.
    """

    entity: TapoKasaTriggerEvent
    presses: tuple[object, ...]
    shown: object


def _reachable(entry: JsonObject) -> bool:
    """Tell whether a hub lists a device within reach, in either family.

    The entry of a camera listed apart tells nothing of its reach, and the
    camera is within reach as long as the hub lists it.
    """
    return entry.get("online") is not False and entry.get("status") != "offline"


def _hub(name: str) -> FakeDevice:
    """Return the fake hub a name of HUBS stands for.

    The hub of the first fixture takes the child list, the component list
    and the paired devices of the next ones, of the same family, in turn.
    """
    if name == DOORBELLS_HUB:
        pair_doorbells(hub := FakeDevice.load(HUB_FIXTURE), 2)
        return hub
    first, *others = name.split("+")
    hub = FakeDevice.load(first)
    for other in map(FakeDevice.load, others):
        hub.adopt(other)
    return hub


def _memberless(hub: FakeDevice) -> bool:
    """Tell whether a hub answers its child list without the list itself, for good.

    Such a hub never lists a device in it, so that its child list is never
    read in full.
    """
    value = hub.responses[CHILD_LIST[hub.dialect]]
    return not any(
        catalog.CHILD_LIST_KEY in as_object(result)
        for result in (value if isinstance(value, list) else [value])
    )


def _press(entry: JsonObject) -> Press | None:
    """Return the press of a device by the category its hub lists it under, if any."""
    category = str(entry.get("category"))
    return next((press for start, press in PRESSES if category.startswith(start)), None)


async def _async_send_twice(
    send: Callable[[JsonObject], Coroutine[Any, Any, JsonObject]],
    request: JsonObject,
) -> None:
    """Send a request twice at once."""
    await asyncio.gather(send(request), send(request))


def _camera_offer(version: str) -> JsonObject:
    """Return what a camera answers once a firmware is offered to it."""
    return {
        "cloud_config": {
            "upgrade_info": {
                "type": 1,
                "version": version,
                "release_date": "2026-12-21",
                "release_log": "Improves stability.",
            }
        }
    }


def _wear(device: FakeDevice, state: str) -> None:
    """Make a camera report its memory card in a state."""
    card = deepcopy(as_object(device.responses[CAMERA_CARD]))
    ((slot,),) = (disk.values() for disk in card["harddisk_manage"]["hd_info"])
    slot["status"] = state
    device.set(CAMERA_CARD, card)


def _rewrite(device: FakeDevice, **members: str) -> None:
    """Change what a camera answers about itself when it is asked."""
    answer = deepcopy(as_object(device.responses[CAMERA_IDENTITY]))
    answer["device_info"]["basic_info"] |= members
    device.set(CAMERA_IDENTITY, answer)


def _run_firmware(device: FakeDevice, version: str) -> None:
    """Make a camera run a firmware, which its hub lists it with."""
    _rewrite(device, sw_version=version)
    device._merge({"sw_ver": version})


def _own_entities(
    hass: HomeAssistant, entry: ConfigEntry, device_id: str | None, key: str
) -> dict[Provided, bool]:
    """Return what an entry provides on a registry device, and whether it is available.

    An entity its user disabled provides nothing.
    """
    return {
        (entity.domain, entity.unique_id.removeprefix(f"{key}_")): (
            state := hass.states.get(entity.entity_id)
        )
        is not None
        and state.state != STATE_UNAVAILABLE
        for entity in er.async_entries_for_config_entry(
            er.async_get(hass), entry.entry_id
        )
        if entity.device_id == device_id and not entity.disabled
    }


def _ring_announced(
    hass: HomeAssistant, root: TapoKasaCoordinator, coordinator: TapoKasaCoordinator
) -> str | None:
    """Return the ring entity an announcement rings at once, None without any.

    The address of the device an entry reaches directly announces the rings:
    the doorbell must be within reach, its own to read, and the only one that
    device is or pairs. An entity only restored from the registry is none: no
    entry provides it before the doorbell answered once. No history has another
    device answer at the address of a hub, which test_rings.py covers.
    """
    entity_id = er.async_get(hass).async_get_entity_id(
        EVENT_DOMAIN, DOMAIN, f"{coordinator.identifier}_{RING}"
    )
    doorbells = [
        device
        for device in (root.device, *root.device.children)
        if device.info.kind is TapoKasaDeviceKind.DOORBELL and not device.general
    ]
    return (
        entity_id
        if coordinator.device.online
        and not (coordinator.held or coordinator.displaced)
        and doorbells == [coordinator.device]
        and entity_id is not None
        and (state := hass.states.get(entity_id)) is not None
        and not state.attributes.get(ATTR_RESTORED)
        else None
    )


async def _async_forget_registries(hass: HomeAssistant) -> None:
    """Forget the entities and the devices deleted, which a new entry would restore.

    Each deleted device is dropped through its container, which keeps the
    identifier and connection indexes in step: clear() pops the wrapped dict
    directly since Python 3.15 and leaves them behind, so that a device that
    is gone would still be restored.
    """
    await hass.async_block_till_done(wait_background_tasks=True)
    er.async_get(hass).deleted_entities.clear()
    for device_id in list(deleted := dr.async_get(hass)._deleted_devices):
        del deleted[device_id]


async def _async_references(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    fixture_name: str,
) -> References:
    """Return what a hub, then an entry of its own of each kind of camera, provides alone.

    Every device of the hub is within its reach, so that each one sends
    every read it has.
    """
    aioclient_mock.clear_requests()
    fake = _hub(fixture_name)
    for device_id in fake.children:
        fake.online(device_id)
    encryption = encryption_of(fake)
    serve_device(aioclient_mock, fake, encryption, HOST)
    await hass.config_entries.async_add(entry := config_entry_of(fake, encryption))
    for _ in range(REFERENCE_REFRESHES):
        await advance(hass, freezer, RETRY_DELAY)
    children = {
        device_id: (
            coordinator.device.general,
            frozenset(
                _own_entities(
                    hass, entry, coordinator.device_id, coordinator.identifier
                )
            ),
        )
        for device_id, coordinator in entry.runtime_data.coordinators.items()
        if coordinator.hub is not None
    }
    await hass.config_entries.async_remove(entry.entry_id)
    direct: dict[TapoKasaDeviceKind, dict[Provided, bool]] = {}
    for rank, listed in enumerate(lensed_entries(fake)):
        camera = own_camera(listed, device_id=UNLISTED_ID, mac=f"{OWN_MAC}-FF")
        serve_device(
            aioclient_mock,
            camera,
            TapoKasaEncryption.PASSTHROUGH,
            host := str(OWN_HOST + rank),
        )
        own = own_entry_of(camera, host=host, entry_id=f"{OWN_PREFIX}{rank:06d}")
        await hass.config_entries.async_add(own)
        await hass.async_block_till_done(wait_background_tasks=True)
        (root,) = own.runtime_data.coordinators.values()
        direct[root.device.info.kind] = _own_entities(
            hass, own, root.device_id, root.identifier
        )
        await hass.config_entries.async_remove(own.entry_id)
    await _async_forget_registries(hass)
    return References(
        direct=direct,
        relayed={
            device_id: provided
            for device_id, (general, provided) in children.items()
            if not general
        },
        hub_only=frozenset().union(
            *(provided for general, provided in children.values() if general)
        ),
    )


class HubEntryMachine(RuleBasedStateMachine):
    """Random histories of the config entry of a hub, played through Home Assistant.

    The model of the machine holds the presses made, by number, with the
    device each was made on and the event it fires, the last press handed
    out for each device, for each event entity the presses made before its
    reader last armed, and the devices the latest complete list misses. It
    also holds the presses that must be handed out in time, with when they
    were made, the event entities that wait to arm, with since when, those
    armed before the hub last started its identifiers over that were handed
    nothing since, and the devices the history acts on.

    A product is a device a hub lists, known by the first identifier the hub
    listed it under, which a camera paired again changes. The model holds
    for each one the identifier it has now, every identifier its registry
    device may be known by, the key its entities are built on, the registry
    device it has, the entry the hub lists it with, and, for a device of the
    child list, the device of the fixture whose entities it has. The devices
    the client drives are those it adopted at the first setup, those of a
    sub-GHz category the hub paired since and the cameras it listed since,
    in either list. The model holds as well the entry each camera moved out
    of the child list had there, the entries of their own of the cameras,
    the cameras whose memory card is worn, and the second hub, if any.

    During a step, it notes when they happen the registry devices created,
    removed and moved to another entry, the roots a device is linked to in
    turn, who writes the identity of a device and which entries unload, and
    keeps what no step may do. It holds at last the devices the record of
    the cameras listed apart named as the hub read it, until the steps
    observe the setup that did, the registry devices the latest setup left,
    and those of them the record named, which the entry owes: it must remove
    them, unless it stands for them again first.
    """

    listed = Bundle("listed")
    vanished = Bundle("vanished")

    def __init__(self, bench: Bench) -> None:
        """Set the entry of the hub of the fixture up, watching what it does."""
        super().__init__()
        self.bench = bench
        self.hass = hass = bench.hass
        self.freezer = bench.freezer
        self.references = bench.references
        self.fake = fake = _hub(bench.fixture_name)
        components = fake.responses[COMPONENT_LIST[fake.dialect]]
        assert isinstance(components, dict)
        for item in components.get(COMPONENT_LIST_KEY, ()):
            child = fake.children[item["device_id"]]
            child.responses.pop(TRIGGER_LOGS, None)
            if child.trigger_logs is None and any(
                component.get("id") == TRIGGER_LOG
                for component in item["component_list"]
            ):
                child.trigger_logs = []
        bench.aioclient_mock.clear_requests()
        encryption = encryption_of(fake)
        wire, reach = serve_device(bench.aioclient_mock, fake, encryption, HOST)
        assert isinstance(wire, AesWire | PassthroughWire)
        self.main = Hub(
            fake=fake,
            wire=wire,
            reach=reach,
            entry=config_entry_of(fake, encryption),
            apart=[*general_entries(fake.responses)]
            if catalog.GENERAL_CAMERAS.method in fake.responses
            else None,
        )
        if self.main.apart is not None:
            fake.set(catalog.GENERAL_CAMERAS.method, self.main.answer_apart)
        self.second: Hub | None = None
        self.template = self._template(
            components,
            lambda entry: (
                str(entry.get("category")).startswith(PAIRED_PREFIX)
                and fake.children[entry["device_id"]].trigger_logs is not None
            ),
        )
        self.model: FakeDevice | None = None
        if self.template is not None:
            self.model = deepcopy(
                fake.children[self.template.entry["device_id"]], {id(fake): fake}
            )
            self.model.trigger_logs = []
        self.camera = self._template(
            components, lambda entry: entry.get("category") in CAMERA_CATEGORIES
        )
        self.memberless = _memberless(fake)
        self.apart_template = next(iter(self.main.apart or ()), None)
        # Device id -> product, for every identifier a hub listed it under.
        self.products: dict[str, str] = {}
        # Product -> the identifier the hub has it under now, the entry it
        # lists it with, the key of its entities, the device of the fixture
        # whose entities the hub relays for it, every identifier its registry
        # device may carry, and the id of that registry device.
        self.current: dict[str, str] = {}
        self.sheets: dict[str, JsonObject] = {}
        self.bases: dict[str, str] = {}
        self.sources: dict[str, str] = {}
        self.identities: dict[str, set[tuple[str, str]]] = {}
        self.device_ids: dict[str, str] = {}
        for entry in (
            *self.main.entries().values(),
            *self.main.entries_apart().values(),
        ):
            self._meet(entry, entry["device_id"])
        self.own: dict[str, Own] = {}
        self.ranks: dict[str, int] = {}
        self.worn: set[str] = set()
        self.numbers = count(1)
        self.presses: dict[int, tuple[str, TapoKasaTriggerEventType]] = {}
        self.delivered: dict[str, int] = {}
        self.deliveries: list[Delivery] = []
        self.readers: dict[str, TapoKasaTriggerEvent] = {}
        self.armed_at: dict[TapoKasaTriggerEvent, int] = {}
        self.unlisted: set[str] = set()
        # Coordinators whose device the latest complete list of its hub missed.
        self.missed: set[TapoKasaCoordinator] = set()
        self.pending: dict[int, Pending] = {}
        self.unarmed: dict[TapoKasaTriggerEvent, datetime] = {}
        self.rebooted: set[TapoKasaTriggerEvent] = set()
        self.acted: set[str] = set()
        self.vanished: dict[str, JsonObject] = {}
        self.vanished_apart: dict[str, JsonObject] = {}
        self.moved: dict[str, JsonObject] = {}
        self.mute: set[str] = set()
        self.paired = 0
        self.installs = 0
        self.in_flight: Counter[str] = Counter()
        self.most_in_flight: Counter[str] = Counter()
        # The devices the record named as the hub read it in a setup the steps
        # have yet to observe, None once they did.
        self.recorded: set[str] | None = None
        self.entity_ids: dict[tuple[str, str], str] = {}
        # Products whose own entry was removed, with its keys: the hub that
        # relays them holds its entities until it reads the camera, in this
        # setup or in a later one.
        self.inherited: defaultdict[str, set[str]] = defaultdict(set)
        self.updates: list[dr.EventDeviceRegistryUpdatedData] = []
        # What a step did, as it happened.
        self.unlawful: list[str] = []
        self.created: set[str] = set()
        self.dropped: set[tuple[str, str]] = set()
        self.lost: dict[str, Placed] = {}
        self.orphaned: set[str] = set()
        self.transferred: set[str] = set()
        self.links: dict[str, list[str | None]] = {}
        self.unloaded: set[str] = set()
        self.relisted: set[str] = set()
        self.owned: dict[str, str] = {}
        # Entries of their own whose camera runs a firmware they have yet to read.
        self.unread: set[str] = set()
        self.deleting: str | None = None
        self.writer: TapoKasaCoordinator | None = None
        self.unloads: Counter[str] = Counter()
        self.reloadable: Counter[str] = Counter()
        self.states: dict[str, ConfigEntryState] = {}
        self.records = Records()
        self.logger = logging.getLogger(CONFIG_ENTRIES_LOGGER)
        self.level = self.logger.level
        self.logger.setLevel(logging.INFO)
        logging.getLogger().addHandler(self.records)
        self.unsubscribe = (
            hass.bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, self._updated),
            hass.bus.async_listen(
                er.EVENT_ENTITY_REGISTRY_UPDATED, self._registered_one
            ),
            async_dispatcher_connect(
                hass, SIGNAL_CONFIG_ENTRY_CHANGED, self._entry_changed
            ),
        )
        self.patchers: list[Any] = [
            patch(
                f"custom_components.{DOMAIN}.async_connect",
                partial(self._async_connect, async_connect),
            ),
            patch.object(
                TapoKasaTriggerEvent,
                "async_added_to_hass",
                self._watched_addition(TapoKasaTriggerEvent.async_added_to_hass),
            ),
            patch.object(
                TapoKasaTriggerEvent,
                "_async_logged",
                self._watched_delivery(TapoKasaTriggerEvent._async_logged),
            ),
            patch.object(
                TapoKasaHubCoordinator,
                "_async_setup",
                self._watched_setup(TapoKasaHubCoordinator._async_setup),
            ),
            patch.object(
                TapoKasaHubListing,
                "async_keys",
                self._watched_keys(TapoKasaHubListing.async_keys),
            ),
            patch.object(
                TapoKasaCoordinator,
                "_async_update_device",
                self._watched_write(TapoKasaCoordinator._async_update_device),
            ),
        ]
        for patcher in self.patchers:
            patcher.start()
        # Every history starts on a whole second, whatever the one before it did.
        bench.freezer.move_to(
            dt_util.utcnow().replace(microsecond=0) + timedelta(seconds=1)
        )
        assert self._run(async_setup_component(hass, HOMEASSISTANT_DOMAIN, {}))
        self._run(hass.config_entries.async_add(self.entry))
        self._run(hass.async_block_till_done())
        self.runtime = self.entry.runtime_data
        self.driven = set(self.main.children())
        self.stale: set[str] = set()
        self.owed: set[str] = set()
        self._observe()
        self._advance(HUB_UPDATE_INTERVAL)

    @override
    def teardown(self) -> None:
        """Let the presses waited for come and the hubs settle, then remove the entries.

        The hubs settle at the end of a history no step of which failed, so
        that every history ends with its entries checked against its model,
        and a failure is never hidden by what follows from it. The entries of
        their own are removed first, then those of the hubs, even when a press
        waited for never comes. The entities and the devices the history
        deleted are forgotten with the entries, so that the next history
        restores none of them.
        """
        try:
            self._await()
            if sys.exception() is None:
                self.settle()
                self.keeps_its_promises()
        finally:
            for entry in (
                *(own.entry for own in self.own.values()),
                *(hub.entry for hub in self._hubs() if self._present(hub)),
            ):
                self._run(self.hass.config_entries.async_remove(entry.entry_id))
            self._run(_async_forget_registries(self.hass))
            for patcher in reversed(self.patchers):
                patcher.stop()
            for unsubscribe in self.unsubscribe:
                unsubscribe()
            logging.getLogger().removeHandler(self.records)
            self.logger.setLevel(self.level)

    @property
    def entry(self) -> MockConfigEntry:
        """Return the latest entry of the hub of the fixture."""
        return self.main.entry

    def _hubs(self) -> list[Hub]:
        """Return the hubs of the history, whether their entry is there or removed."""
        return [self.main] if self.second is None else [self.main, self.second]

    def _present(self, hub: Hub) -> bool:
        """Tell whether the entry of a hub was not removed."""
        return self.hass.config_entries.async_get_entry(hub.entry.entry_id) is not None

    def _loaded_hubs(self) -> list[Hub]:
        """Return the hubs whose entry is loaded."""
        return [hub for hub in self._hubs() if hub.loaded]

    def _meet(self, entry: JsonObject, source: str | None) -> None:
        """Take a device a hub lists for the first time as a product of the history.

        The source is the device of the fixture whose entities the hub
        relays for it from its child list, None for a camera it lists apart
        that never was there. A camera is keyed by the address the hub
        lists it with, and any other device by its link to the hub.
        """
        device_id = entry["device_id"]
        self.products[device_id] = device_id
        self.current[device_id] = device_id
        self.sheets[device_id] = entry
        self.bases[device_id] = (
            mac_identifier(entry["mac"])
            if entry.get("category") in CAMERA_CATEGORIES
            else link_identifier(self.main.key, device_id)
        )
        self.identities[device_id] = {
            (DOMAIN, self.bases[device_id]),
            (DOMAIN, link_identifier(self.main.key, device_id)),
        }
        if source is not None and source in self.references.relayed:
            self.sources[device_id] = source
        elif self.camera is not None:
            self.sources[device_id] = self.camera.entry["device_id"]

    def _cameras(self) -> list[str]:
        """Return the products that are cameras or doorbells, in a fixed order."""
        return sorted(
            product
            for product, sheet in self.sheets.items()
            if sheet.get("category") in CAMERA_CATEGORIES
        )

    def _own_of(self, product: str) -> Own | None:
        """Return the enabled entry of its own of a camera, if any."""
        return next(
            (
                own
                for own in self.own.values()
                if own.product == product and own.enabled
            ),
            None,
        )

    def _device(self, product: str) -> dr.DeviceEntry | None:
        """Return the registry device of a product, by any identifier it was known by.

        The devices are looked up by the MAC address among these identifiers
        as well, and number at most one, whichever entries own them.
        """
        identifiers = self.identities[product]
        devices = dr.async_get(self.hass).async_get_devices(
            identifiers=identifiers,
            connections={
                (dr.CONNECTION_NETWORK_MAC, value)
                for _, value in identifiers
                if "_" not in value
            },
        )
        assert len(devices) <= 1
        return next(iter(devices), None)

    def _relays(self, product: str) -> bool:
        """Tell whether a connected hub relays a camera within reach, in its child list."""
        return any(
            child.online and not child.general and self.products[device_id] == product
            for hub in self._hubs()
            if hub.loaded or hub.entry.state is ConfigEntryState.SETUP_IN_PROGRESS
            if hasattr(hub.entry, "runtime_data")
            for device_id, child in hub.children().items()
        )

    @callback
    def _updated(self, event: Event[dr.EventDeviceRegistryUpdatedData]) -> None:
        """Note an update of the device registry, and what it does that no step may do."""
        self.updates.append(data := event.data)
        registry = dr.async_get(self.hass)
        device_id = data["device_id"]
        if data["action"] == "remove":
            self._removed(registry._deleted_devices[device_id])
            return
        assert (device := registry.async_get(device_id)) is not None
        if data["action"] == "create":
            self._added(device)
            return
        changes = data["changes"]
        if "config_entry_id" in changes:
            self._handed(device, changes["config_entry_id"])
        if "via_device_id" in changes:
            if (left := changes["via_device_id"]) is not None and (
                registry.async_get(left) is None
            ):
                # Home Assistant clears the link to a hub it removes.
                self.links.pop(device_id, None)
            else:
                self.links.setdefault(device_id, [left]).append(device.via_device_id)
        if changes.keys() & REGISTERED_IDENTITY and (
            self.writer is None
            or self.writer.held
            or self.writer.config_entry.entry_id != device.config_entry_id
        ):
            self.unlawful.append(f"identity of {device.name} not written by its owner")

    def _added(self, device: dr.DeviceEntry) -> None:
        """Note a registry device created, and whether its product had one to come back.

        Home Assistant restores the device deleted that any identifier of the
        new one names, unless another entry still keeps it as its own. When
        several were deleted, as one the user deleted and the one another
        entry gave the product since, it restores any of them.
        """
        self.created.add(device.id)
        for product, known in self.device_ids.items():
            if (
                known != device.id
                and device.id not in self.lost
                and (lost := self.lost.get(known)) is not None
                and not lost.identifiers.isdisjoint(device.identifiers)
                and (
                    lost.entry_id == device.config_entry_id
                    or self.hass.config_entries.async_get_entry(str(lost.entry_id))
                    is None
                )
            ):
                self.unlawful.append(f"{product} not given its device again")

    def _removed(self, device: dr.DeletedDeviceEntry) -> None:
        """Note a registry device removed, and whether anything but its step removed it.

        A device leaves with its entry, unless an entry of its own stands for
        the camera, or when the user deletes it. The hub also removes the
        device of a product it pairs over its sub-GHz radio once the client no
        longer keeps it, never the one of a camera.
        """
        self.lost[device.id] = Placed(
            device.config_entry_id, frozenset(device.identifiers)
        )
        self.owned.pop(device.id, None)
        if device.id == self.deleting or (
            self.hass.config_entries.async_get_entry(str(device.config_entry_id))
            is None
        ):
            self.orphaned.update(
                product
                for product, known in self.device_ids.items()
                if known == device.id
            )
        if device.id == self.deleting:
            return
        if any(
            self.device_ids.get(own.product) == device.id for own in self.own.values()
        ):
            self.unlawful.append("device of a camera with its own entry removed")
        hub = next(
            (
                hub
                for hub in self._hubs()
                if hub.entry.entry_id == device.config_entry_id and self._present(hub)
            ),
            None,
        )
        if (hub is not None or device.config_entry_id in self.own) and (
            hub is None
            or device.connections
            or not linked_ids(hub.key, device).isdisjoint(hub.children())
        ):
            self.unlawful.append(f"device of {sorted(device.identifiers)} removed")

    def _handed(self, device: dr.DeviceEntry, left: str) -> None:
        """Note a registry device given to another entry, and whether its owner may lose it.

        An enabled entry of its own loses its device to a hub alone, which
        relays its camera within reach while the entry cannot reach it. A hub
        loses the device of a camera to an entry of its own that reaches it,
        or to any one as the entry of the hub is removed.
        """
        self.transferred.add(device.id)
        if (
            (own := self.own.get(str(device.config_entry_id))) is not None
            and not own.reach.on
            and any(
                hub.entry.entry_id == left and self._present(hub)
                for hub in self._hubs()
            )
        ):
            self.unlawful.append(f"{device.name} given to an entry out of reach of it")
        if (
            (own := self.own.get(left)) is not None
            and own.enabled
            and not (own.entry.state in UNABLE and self._relays(own.product))
        ):
            self.unlawful.append(f"{device.name} taken from its own entry")

    @callback
    def _registered_one(self, event: Event[er.EventEntityRegistryUpdatedData]) -> None:
        """Note an entity removed from the registry, and check one that comes back.

        The helpers of the user that follow an entity, such as a switch shown
        as a light, delete themselves once it leaves the registry: no step
        may bring back an entity it removed, but for one of an entry removed,
        whose entities go with it, of a product whose device left as well, of
        a camera paired again, which the hub lets go before it stands for it
        under its new identifier, or of a product its hub lets go before
        another one that lists it has read it.

        Home Assistant gives an entity restored by its unique id the entity
        id it had only while no registry entry holds that entity id, and
        generates another one otherwise: a twin of the same name may take it
        while the product is out of the registry with its device. Only that
        case is let through; any other change of entity id still fails the
        histories.
        """
        entities = er.async_get(self.hass)
        if event.data["action"] == "remove":
            self.dropped.update(
                (entity.domain, entity.unique_id)
                for entity in entities.deleted_entities.values()
                if entity.platform == DOMAIN
                and entity.entity_id == event.data["entity_id"]
                and self.hass.config_entries.async_get_entry(
                    str(entity.config_entry_id)
                )
                is not None
                and not any(
                    entity.unique_id.startswith(f"{self.bases[product]}_")
                    for hub in self._loaded_hubs()
                    if hub.entry.entry_id != entity.config_entry_id
                    for product in self._unread(hub)
                )
            )
            return
        if (
            entity := entities.async_get(event.data["entity_id"])
        ) is None or entity.platform != DOMAIN:
            return
        key = entity.domain, entity.unique_id
        if event.data["action"] == "update":
            if (former := event.data["changes"].get("unique_id")) is not None:
                self.entity_ids[key] = self.entity_ids.pop(
                    (entity.domain, former), entity.entity_id
                )
            return
        if (
            key in self.dropped
            and entity.device_id not in self.created
            and entity.device_id
            not in {self.device_ids.get(product) for product in self.relisted}
        ):
            self.unlawful.append(f"{entity.entity_id} removed, then created again")
        if (
            (first := self.entity_ids.get(key)) is not None
            and first != entity.entity_id
            and entities.async_is_registered(first)
        ):
            self.entity_ids[key] = entity.entity_id

    @callback
    def _entry_changed(self, _change: ConfigEntryChange, entry: ConfigEntry) -> None:
        """Note an entry that unloads, and whether the step asked for it.

        Beside the unloads a step asks for, an entry of its own that stops
        reaching its camera while a hub relays it reloads by itself, to wait
        for its setup while the hub shows the camera, and so does one that
        first reads the new firmware of its camera.
        """
        if entry.domain != DOMAIN or self.states.get(entry.entry_id) is entry.state:
            return
        self.states[entry.entry_id] = entry.state
        if entry.state is not ConfigEntryState.UNLOAD_IN_PROGRESS:
            return
        self.unloads[entry.entry_id] += 1
        self.unloaded.add(entry.entry_id)
        unread = entry.entry_id in self.unread
        self.unread.discard(entry.entry_id)
        if self.reloadable[entry.entry_id]:
            self.reloadable[entry.entry_id] -= 1
        elif not unread and (
            (own := self.own.get(entry.entry_id)) is None
            or own.reach.on
            or not self._relays(own.product)
        ):
            self.unlawful.append(f"{entry.title} unloaded")

    async def _async_connect(
        self,
        connect: Callable[..., Coroutine[Any, Any, TapoKasaDevice]],
        session: ClientSession,
        connection: TapoKasaConnection,
        **kwargs: Any,
    ) -> TapoKasaDevice:
        """Open the device of an entry, counting the requests on its wire."""
        device = await connect(session, connection, **kwargs)
        transport = device.protocol.transport
        patcher = patch.object(
            transport,
            "async_send",
            partial(self._async_send, connection.host, transport.async_send),
        )
        patcher.start()
        self.patchers.append(patcher)
        return device

    async def _async_send(
        self,
        host: str,
        send: Callable[[JsonObject], Coroutine[Any, Any, JsonObject]],
        request: JsonObject,
    ) -> JsonObject:
        """Send a request, counting those on the wire of the host at the same time.

        The request yields to the event loop before it is sent, so that a
        request sent meanwhile is seen on the wire with it, although the wire
        fakes of the hubs answer most requests without yielding.
        """
        self.in_flight[host] += 1
        self.most_in_flight[host] = max(self.most_in_flight[host], self.in_flight[host])
        try:
            await asyncio.sleep(0)
            return await send(request)
        finally:
            self.in_flight[host] -= 1

    def _watched_addition(
        self, added: Callable[[TapoKasaTriggerEvent], Coroutine[Any, Any, None]]
    ) -> Callable[[TapoKasaTriggerEvent], Coroutine[Any, Any, None]]:
        """Return the addition of an event entity, which notes it as a reader."""

        async def async_added(entity: TapoKasaTriggerEvent) -> None:
            """Note an event entity added as the reader of the log of its device."""
            self.readers[entity.coordinator.device.info.device_id] = entity
            await added(entity)

        return async_added

    def _watched_delivery(
        self,
        logged: Callable[[TapoKasaTriggerEvent, Sequence[TapoKasaTriggerLog]], None],
    ) -> Callable[[TapoKasaTriggerEvent, Sequence[TapoKasaTriggerLog]], None]:
        """Return the delivery of log entries to an event entity, which notes them."""

        def async_logged(
            entity: TapoKasaTriggerEvent, logs: Sequence[TapoKasaTriggerLog]
        ) -> None:
            """Hand entries to an event entity, noting them and the event it shows."""
            logged(entity, logs)
            state = self.hass.states.get(entity.entity_id)
            self.deliveries.append(
                Delivery(
                    entity,
                    tuple(log.params.get("press") for log in logs),
                    None if state is None else state.attributes.get(ATTR_EVENT_TYPE),
                )
            )

        return async_logged

    def _watched_setup(
        self, setup: Callable[[TapoKasaHubCoordinator], Coroutine[Any, Any, None]]
    ) -> Callable[[TapoKasaHubCoordinator], Coroutine[Any, Any, None]]:
        """Return the setup of a hub, which notes the record the main one reads."""

        async def async_setup(coordinator: TapoKasaHubCoordinator) -> None:
            """Note the devices the record names as the coordinator of the hub reads it."""
            if coordinator.config_entry.entry_id == self.entry.entry_id:
                self.recorded = self._recorded(self.main)
            await setup(coordinator)

        return async_setup

    def _watched_keys(
        self,
        choose: Callable[
            [TapoKasaHubListing, Mapping[str, str]],
            tuple[dict[str, str], frozenset[str]],
        ],
    ) -> Callable[
        [TapoKasaHubListing, Mapping[str, str]],
        tuple[dict[str, str], frozenset[str]],
    ]:
        """Return the choice of the keys of a relay, which checks who waits and why.

        A child waits only while the hub keeps the product under another
        identifier, in its client or through a coordinator, so that it gets a
        coordinator at the latest at the second relay after its client
        dropped the earlier one.
        """

        def async_keys(
            listing: TapoKasaHubListing, held: Mapping[str, str]
        ) -> tuple[dict[str, str], frozenset[str]]:
            """Choose the keys, noting a child that waits for nothing."""
            keys, waiting = choose(listing, held)
            kept = Counter(
                self.products.get(device_id)
                for device_id in {
                    child.info.device_id for child in listing.device.children
                }
                | held.keys()
            )
            self.unlawful.extend(
                f"{device_id} waits for nothing"
                for device_id in waiting
                if kept[self.products[device_id]] < 2
            )
            return keys, waiting

        return async_keys

    def _watched_write(
        self, write: Callable[[TapoKasaCoordinator, TapoKasaDeviceInfo], None]
    ) -> Callable[[TapoKasaCoordinator, TapoKasaDeviceInfo], None]:
        """Return the write of the identity of a device, which notes who writes it."""

        def async_update_device(
            coordinator: TapoKasaCoordinator, info: TapoKasaDeviceInfo
        ) -> None:
            """Write the identity of a device, noted as the writer meanwhile."""
            self.writer = coordinator
            try:
                write(coordinator, info)
            finally:
                self.writer = None

        return async_update_device

    def _recorded(self, hub: Hub) -> set[str]:
        """Return the devices the stored record of a hub names as listed apart."""
        return {
            device_id
            for device_id, product in (
                self.bench.storage.get(f"{DOMAIN}.{hub.entry.entry_id}", {})
                .get("data", {})
                .get("products", {})
            ).items()
            if product["apart"]
        }

    def _run(self, operation: Coroutine[Any, Any, Any]) -> Any:
        """Run a coroutine on the event loop of Home Assistant and return its result.

        The timers that are due fire in the order the event loop holds them,
        which what the histories before left there would change: they are
        sorted by time first, then by the order they were set in, which the
        event loop allows, so that a history played twice does the same twice.
        """
        get_scheduled_timer_handles(self.hass.loop).sort()
        return self.hass.loop.run_until_complete(operation)

    def _advance(self, interval: timedelta) -> None:
        """Let time pass, run what it schedules, then check what the step did."""
        self._run(advance(self.hass, self.freezer, interval))
        self._observe()

    def _finish(self) -> None:
        """Run what is pending, then check what the step did."""
        self._run(self.hass.async_block_till_done(wait_background_tasks=True))
        self._observe()

    def _entries(self) -> list[JsonObject]:
        """Return the entries the fake hub lists now, in order."""
        return list(listed_entries(self.fake.responses, self.fake.dialect))

    def _listed(self) -> dict[str, JsonObject]:
        """Return the entries the fake hub lists now, by device."""
        return self.main.entries()

    def _edit_list(self, edit: Callable[[list[JsonObject]], list[JsonObject]]) -> None:
        """Make the fake hub serve an edited copy of its child list."""
        self.fake._edit(CHILD_LIST[self.fake.dialect], catalog.CHILD_LIST_KEY, edit)

    def _template(
        self, components: JsonObject, chosen: Callable[[JsonObject], bool]
    ) -> Template | None:
        """Return the first device of the child list a test chooses, as a template.

        None stands for a hub that lists no such device at the start.
        """
        if (entry := next(filter(chosen, self._entries()), None)) is None:
            return None
        return Template(
            entry,
            next(
                item
                for item in components[COMPONENT_LIST_KEY]
                if item["device_id"] == entry["device_id"]
            ),
        )

    def _loaded(self) -> bool:
        """Tell whether the entry of the hub is loaded, with the objects of its setup."""
        return self.main.loaded

    def _registered(self) -> dict[str, dr.DeviceEntry]:
        """Return the registry devices of the entry linked to its hub, by identifier.

        Each carries the link identifier of the hub and of its child. A
        device another entry owns, or one the hub let go, is left out.
        """
        return {
            device_id: device
            for device in dr.async_entries_for_config_entry(
                dr.async_get(self.hass), self.entry.entry_id
            )
            if device.via_device_id == self.main.root.device_id
            for device_id in linked_ids(self.main.key, device)
        }

    def _base(self, device_id: str) -> str:
        """Return the key the entry of the hub builds the entities of a device on.

        A device the client leaves to the hub, which is no product, has none.
        """
        return self.bases.get(
            self.products.get(device_id, ""), link_identifier(self.main.key, device_id)
        )

    def _event_entity_ids(self, device_id: str) -> list[str]:
        """Return the event entities the entry of the hub holds for a child."""
        prefix = f"{self._base(device_id)}_"
        return [
            entry.entity_id
            for entry in er.async_entries_for_config_entry(
                er.async_get(self.hass), self.entry.entry_id
            )
            if entry.domain == EVENT_DOMAIN and entry.unique_id.startswith(prefix)
        ]

    def _current_readers(self) -> dict[str, TapoKasaTriggerEvent]:
        """Return the event entity of each device that shows a state, by device.

        The state must be the one of that entity: an entity removed with the
        registry device of its device leaves its entity id free, which the
        event entity of another device may take, such as one the hub paired
        since under the same name.
        """
        registry = er.async_get(self.hass)
        return {
            device_id: entity
            for device_id, entity in self.readers.items()
            if self.hass.states.get(entity.entity_id) is not None
            and (entry := registry.async_get(entity.entity_id)) is not None
            and entry.unique_id == entity.unique_id
        }

    def _calm_reader(self, device_id: str) -> TapoKasaTriggerEvent | None:
        """Return the event entity of a device whose log the poller must read, if any.

        It must while the entry is loaded and the hub answers with no
        exchange to lose, listing the device within reach, which its
        coordinator shows reachable. A truncated list changes none of that,
        since it leaves the devices it misses as they were.
        """
        if (
            not self._loaded()
            or self.main.faulty()
            or (entry := self._listed().get(device_id)) is None
            or not _reachable(entry)
            or (coordinator := self.entry.runtime_data.coordinators.get(device_id))
            is None
            or not coordinator.online
        ):
            return None
        return self._current_readers().get(device_id)

    def _forget(self, device_id: str | None = None) -> None:
        """Stop waiting for the presses and the arming of a device, or of every one.

        A step that may lawfully lose the entries of a log, or keep its event
        entity from arming for a while, calls it before it acts.
        """
        self.pending = {
            number: pending
            for number, pending in self.pending.items()
            if device_id is not None and pending.device_id != device_id
        }
        self.unarmed = {
            entity: since
            for entity, since in self.unarmed.items()
            if device_id is not None
            and entity.coordinator.device.info.device_id != device_id
        }

    def _observe(self) -> None:
        """Check the entries handed to the event entities, then note what changed.

        A reader hands out nothing before a step that follows the one in
        which it last armed: every press made before then is history. The
        reader of a device that a complete list starts to miss is no longer
        armed, so that it arms anew once the hub lists the device again, the
        presses made meanwhile being history, and no longer counts as armed
        before the hub last started its identifiers over. A press that must
        be handed out in time is, and an event entity whose log the poller
        must read arms in time. The registry devices an entry set up anew
        does not stand for are noted as left by the earlier setup, and those
        of them the record named when the setup read it as owed: the entry
        must remove them, unless it stands for them again first.
        """
        now = dt_util.utcnow()
        for entity, presses, shown in self.deliveries:
            device_id = entity.coordinator.device.info.device_id
            assert entity in self.armed_at
            for number in presses:
                assert isinstance(number, int)
                pressed, event_type = self.presses[number]
                assert pressed == device_id
                assert number > self.armed_at[entity]
                assert number > self.delivered.get(device_id, 0)
                self.delivered[device_id] = number
                self.pending.pop(number, None)
                self.rebooted.discard(entity)
                if event_type in entity.event_types:
                    assert shown == event_type
        self.deliveries.clear()
        assert all(
            now - pending.pressed_at < DELIVERY_WINDOW
            for pending in self.pending.values()
        )
        if not self._loaded():
            return
        runtime = self.entry.runtime_data
        assert runtime.triggers is not None
        readers = self._current_readers()
        unlisted = {
            device_id
            for device_id, coordinator in runtime.coordinators.items()
            if coordinator.unlisted
        }
        for device_id in unlisted - self.unlisted if runtime is self.runtime else ():
            assert not runtime.triggers.armed(device_id)
            if (entity := readers.get(device_id)) is not None:
                self.armed_at.pop(entity, None)
                self.rebooted.discard(entity)
        self.unlisted = unlisted
        for device_id, entity in readers.items():
            if entity not in self.armed_at and runtime.triggers.armed(device_id):
                self.armed_at[entity] = len(self.presses)
        self.unarmed = {
            entity: self.unarmed.get(entity, now)
            for device_id, entity in readers.items()
            if not runtime.triggers.armed(device_id)
            and self._calm_reader(device_id) is entity
        }
        assert all(now - since < DELIVERY_WINDOW for since in self.unarmed.values())
        coordinated = {
            coordinator.device_id for coordinator in self.main.coordinators().values()
        }
        left = {
            device_id
            for device_id, device in self._registered().items()
            if device.id not in coordinated
        }
        if runtime is not self.runtime:
            self.runtime = runtime
            self.stale = left
            assert self.recorded is not None
            self.owed = left & self.recorded
            self.recorded = None
        else:
            self.stale &= left
            self.owed &= self.stale

    @initialize(target=listed, data=st.data())
    def start(self, data: st.DataObject) -> Any:
        """Offer a few of the devices listed at the start, in either list, to the rules.

        The other devices stay listed as they are, so that the steps of a
        history meet on the same devices. Home Assistant refreshes devices
        at a random fraction of a whole second, so the history also draws how
        many random numbers go before the next ones, which Hypothesis makes
        the same in every history, and whether it starts before or after the
        fraction of the hub: both decide which of two entries meets a change
        first.
        """
        for _ in range(data.draw(st.integers(0, MOST_SKIPPED))):
            random.random()
        if data.draw(st.booleans()):
            self._advance(PHASE)
        acted = data.draw(
            st.lists(
                st.sampled_from(sorted(self.current.values())),
                min_size=1,
                max_size=MOST_ACTED_ON,
                unique=True,
            )
        )
        self.acted.update(acted)
        return multiple(*acted)

    @rule(intervals=st.integers(1, MOST_INTERVALS))
    def tick(self, intervals: int) -> None:
        """Let intervals of the hub pass, one at a time.

        The interval is the one the hub is read at, as long as the entry is
        loaded, which is longer for a camera hub that relays for no sub-GHz
        device, and the shortest one otherwise.
        """
        for _ in range(intervals):
            self._advance(self._interval())

    @rule()
    def wait(self) -> None:
        """Let enough time pass for every entry to try its setup again and every read to come."""
        self._forget()
        self._advance(RETRY_DELAY)

    def _interval(self) -> timedelta:
        """Return the interval at which the hub of the loaded entry is read.

        An entry that is not loaded waits for its setup, at the shortest
        interval of a hub.
        """
        if not self._loaded():
            return HUB_UPDATE_INTERVAL
        runtime = self.entry.runtime_data
        interval = runtime.coordinators[runtime.device.info.device_id].update_interval
        assert interval is not None
        return interval

    @rule(device_id=listed, presses=st.integers(1, MOST_PRESSES))
    def press(self, device_id: str, presses: int) -> None:
        """Press a device whose trigger log the hub keeps, listed or not, in a row."""
        self._press_device(device_id, presses)

    @rule(data=st.data(), presses=st.integers(1, MOST_PRESSES))
    def press_and_tick(self, data: st.DataObject, presses: int) -> None:
        """Press a device, then let intervals of the hub pass until it is handed out.

        The device is one the history acts on that can be pressed, so that
        most histories hand presses out. One interval passes at least.
        """
        if not (
            pressable := sorted(
                device_id
                for device_id in self.acted
                if self._pressable(device_id) is not None
            )
        ):
            return
        self._press_device(device_id := data.draw(st.sampled_from(pressable)), presses)
        self._advance(HUB_UPDATE_INTERVAL)
        self._await(device_id)

    def _await(self, device_id: str | None = None) -> None:
        """Let intervals of the hub pass until no press of a device, or of any, waits.

        The check of every step fails on a press that waited too long to be
        handed out.
        """
        for _ in range(DELIVERY_INTERVALS):
            if not any(
                device_id is None or pending.device_id == device_id
                for pending in self.pending.values()
            ):
                return
            self._advance(HUB_UPDATE_INTERVAL)

    def _pressable(self, device_id: str) -> Press | None:
        """Return the press of a device whose trigger log the hub keeps, if any.

        The hub keeps the log of a device it still pairs, listed or not.
        """
        if (
            (child := self.fake.children.get(device_id)) is None
            or child.trigger_logs is None
            or (entry := self._listed().get(device_id, self.vanished.get(device_id)))
            is None
        ):
            return None
        return _press(entry)

    def _press_device(self, device_id: str, presses: int) -> None:
        """Press a device whose trigger log the hub keeps, listed or not, in a row.

        The presses must be handed out in time when the poller must read the
        log of the device for an event entity that armed in an earlier step,
        unless the hub started its identifiers over since and the entity was
        handed nothing after. A log that then holds more new entries than the
        poller hands out at once loses the oldest ones, and no press of the
        device is waited for.
        """
        if (press := self._pressable(device_id)) is None:
            return
        reader = self._calm_reader(device_id)
        # Presses made before the event entity armed, None when the presses
        # need not be handed out in time.
        armed = (
            None
            if reader is None or reader in self.rebooted
            else self.armed_at.get(reader)
        )
        first = len(self.presses) + 1
        for number in range(first, first + presses):
            self.presses[number] = (device_id, press.event_type)
            self.fake.log(device_id, press.event, press.params | {"press": number})
        if armed is None:
            return
        if (
            sum(
                pressed == device_id
                for number, (pressed, _) in self.presses.items()
                if number > max(armed, self.delivered.get(device_id, 0))
            )
            > EVENT_MAX_ENTRIES
        ):
            self._forget(device_id)
        else:
            self.pending |= dict.fromkeys(
                range(first, first + presses), Pending(device_id, dt_util.utcnow())
            )

    @rule(device_id=listed, reachable=st.booleans())
    def reach(self, device_id: str, reachable: bool) -> None:
        """Make the hub list a device within or out of reach.

        The entries of a device out of reach wait until it is back.
        """
        if device_id in self._listed():
            if not reachable:
                self._forget(device_id)
            (self.fake.online if reachable else self.fake.offline)(device_id)

    @rule(target=vanished, device_id=listed)
    def vanish(self, device_id: str) -> Any:
        """Make the hub stop listing a device, in either list, so it may come back."""
        if (entry := self._unlist_apart(device_id)) is not None:
            self.vanished_apart[device_id] = entry
            return device_id
        if (entry := self._listed().get(device_id)) is None:
            return multiple()
        self._forget(device_id)
        self.vanished[device_id] = entry
        self._edit_list(
            lambda entries: [item for item in entries if item["device_id"] != device_id]
        )
        return device_id

    def _unlist_apart(self, device_id: str) -> JsonObject | None:
        """Make the fake hub stop listing a camera apart, returning its entry if any."""
        if (entry := self.main.entries_apart().get(device_id)) is not None:
            self.main.apart = [
                item for item in self.main.apart or () if item is not entry
            ]
        return entry

    @rule(device_id=consumes(vanished))
    def come_back(self, device_id: str) -> None:
        """Make the hub list again a device it stopped listing and did not forget.

        A camera listed apart comes back to that list. A device of a category
        the client leaves to the hub is never one of the children of the fake
        hub. The reader of the log of a device a complete list missed arms
        anew once the hub lists the device again, so that none of the presses
        made while it was not listed is handed out.
        """
        if (entry := self.vanished_apart.pop(device_id, None)) is not None:
            self.main.apart = [*(self.main.apart or ()), entry]
            return
        if (entry := self.vanished.pop(device_id, None)) is not None and (
            device_id in self.fake.children
            or entry.get("category") == UNDRIVEN_CATEGORY
        ):
            self._edit_list(lambda entries: [*entries, entry])

    @precondition(lambda self: self.template is not None)
    @rule(target=listed, driven=st.booleans())
    def pair(self, driven: bool) -> Any:
        """Make the hub pair a new device, of a category the client drives or not.

        A driven device is a copy of a sub-GHz device of the fixture as it was
        at the start, with an empty trigger log, and has its components. A
        hub whose child list holds no such device at the start, such as one
        that answers it without the list itself, pairs nothing.
        """
        template, model = self.template, self.model
        assert template is not None
        assert model is not None
        self.paired += 1
        device_id = f"{self.paired:040X}"
        entry = template.entry | {
            "device_id": device_id,
            "mac": f"0200FF{self.paired:06X}",
        }
        if driven:
            self.fake.children[device_id] = deepcopy(model, {id(self.fake): self.fake})
            self._add_components(template, device_id)
            self._meet(entry, template.entry["device_id"])
            self.driven.add(device_id)
        else:
            entry |= {"category": UNDRIVEN_CATEGORY}
        self._edit_list(lambda entries: [*entries, entry])
        self.acted.add(device_id)
        return device_id

    def _add_components(self, template: Template, device_id: str) -> None:
        """Make the fake hub list the components of a template for a device."""
        self.fake._edit(
            COMPONENT_LIST[self.fake.dialect],
            COMPONENT_LIST_KEY,
            lambda items: [
                *(item for item in items if item["device_id"] != device_id),
                template.components | {"device_id": device_id},
            ],
        )

    @precondition(lambda self: self.apart_template is not None)
    @rule(target=listed)
    def list_apart(self) -> Any:
        """Make the hub list a new camera apart from its child list.

        Only a hub that lists cameras apart at the start does, each new one a
        copy of the first of them with an identifier, an address and a name
        of its own.
        """
        assert self.apart_template is not None
        self.paired += 1
        device_id = f"{self.paired:040X}"
        entry = self.apart_template | {
            "device_id": device_id,
            "mac": f"0200FE{self.paired:06X}",
            "alias": f"Camera {self.paired}",
        }
        self.main.apart = [*(self.main.apart or ()), entry]
        self._meet(entry, None)
        self.driven.add(device_id)
        self.acted.add(device_id)
        return device_id

    @precondition(lambda self: self.apart_template is not None)
    @rule(
        hub=st.runner().flatmap(lambda self: st.sampled_from(self._hubs())),
        answer=st.sampled_from(Apart),
    )
    def misreport_apart(self, hub: Hub, answer: Apart) -> None:
        """Make a hub answer the read of the cameras it lists apart another way.

        The answer stays until another one, or until the hubs settle.
        """
        hub.answer = answer

    @precondition(lambda self: self._moving())
    @rule(device_id=listed)
    def move(self, device_id: str) -> None:
        """Make the hub move a camera it lists from one of its lists to the other.

        Only a hub that lists cameras apart and holds a camera in a child list
        it answers in full moves cameras, between two refreshes.
        """
        if (entry := self._unlist_apart(device_id)) is not None:
            self._join_child_list(entry)
        elif (entry := self._listed().get(device_id)) is not None and self.products.get(
            device_id
        ) in self._cameras():
            self.moved[device_id] = entry
            self._edit_list(
                lambda entries: [
                    item for item in entries if item["device_id"] != device_id
                ]
            )
            assert self.apart_template is not None
            self.main.apart = [
                *(self.main.apart or ()),
                self.apart_template | {key: entry[key] for key in IDENTITY},
            ]

    def _moving(self) -> bool:
        """Tell whether the hub may move a camera from one of its lists to the other."""
        return self.main.apart is not None and self.camera is not None

    def _join_child_list(self, entry: JsonObject) -> None:
        """Make the hub list a camera it listed apart in its child list.

        The camera joins it with the entry it had there, or else with the
        entry and the components of the camera of the child list, under its
        own identity, the hub relaying to it a device that answers nothing,
        as a camera asleep.
        """
        assert self.camera is not None
        device_id = entry["device_id"]
        if (moved := self.moved.pop(device_id, None)) is None:
            self.mute.add(self.products[device_id])
            self.fake.children[device_id] = FakeDevice(self.fake.dialect)
            self.fake.children[device_id].parent = self.fake
            self._add_components(self.camera, device_id)
            moved = self.camera.entry
        self._edit_list(
            lambda entries: [*entries, moved | {key: entry[key] for key in IDENTITY}]
        )

    def _renewable(self) -> list[str]:
        """Return the cameras the hub may list again under a new identifier.

        A camera another hub lists, or whose own entry stands for it by the
        identifier it had alone, is known by a new identifier only through a
        registry device that carries both, which that entry gave it.
        """
        return [
            product
            for product in self._cameras()
            if (current := self.current[product]) in self.driven
            and current
            in self._listed().keys()
            | self.main.entries_apart().keys()
            | self.vanished.keys()
            | self.vanished_apart.keys()
            and all(
                (device := self._device(product)) is not None
                and (DOMAIN, own.key) in device.identifiers
                and (DOMAIN, link_identifier(self.main.key, current))
                in device.identifiers
                for own in self.own.values()
                if own.product == product
            )
        ]

    @precondition(lambda self: bool(self._renewable()))
    @rule(
        target=listed,
        product=st.runner().flatmap(lambda self: st.sampled_from(self._renewable())),
    )
    def pair_again(self, product: str) -> Any:
        """Make the hub list a camera again under a new identifier, as when paired again.

        The client may still keep the camera under the identifier it had, or
        have dropped it when the hub did not list it for a while. The camera
        comes back to the list it was in, answering as before.
        """
        earlier, self.paired = self.current[product], self.paired + 1
        device_id = f"{self.paired:040X}"
        renamed = {"device_id": device_id}
        if (entry := self.vanished_apart.pop(earlier, None)) is not None or (
            entry := self._unlist_apart(earlier)
        ) is not None:
            self.main.apart = [*(self.main.apart or ()), entry | renamed]
        else:
            entry = self.vanished.pop(earlier, None) or self._listed()[earlier]
            self._edit_list(
                lambda entries: [
                    *(item for item in entries if item["device_id"] != earlier),
                    entry | renamed,
                ]
            )
        if (moved := self.moved.pop(earlier, None)) is not None:
            self.moved[device_id] = moved | renamed
        if (child := self.fake.children.pop(earlier, None)) is not None:
            self.fake.children[device_id] = child
            if CAMERA_IDENTITY in child.responses:
                _rewrite(child, dev_id=device_id)
            self.fake._edit(
                COMPONENT_LIST[self.fake.dialect],
                COMPONENT_LIST_KEY,
                lambda items: [
                    item | renamed if item["device_id"] == earlier else item
                    for item in items
                ],
            )
        self.products[device_id] = product
        self.current[product] = device_id
        self.relisted.add(product)
        self.sheets[product] = self.sheets[product] | renamed
        self.identities[product].add(
            (DOMAIN, link_identifier(self.main.key, device_id))
        )
        self.driven.add(device_id)
        self.acted.add(device_id)
        return device_id

    def _ownable(self) -> list[str]:
        """Return the cameras an entry of its own may be added for.

        Each one was listed by a hub and has no such entry, disabled ones
        included.
        """
        owned = {own.product for own in self.own.values()}
        return [product for product in self._cameras() if product not in owned]

    @precondition(lambda self: len(self.own) < MOST_OWN and bool(self._ownable()))
    @rule(
        product=st.runner().flatmap(lambda self: st.sampled_from(self._ownable())),
        by_id=st.booleans(),
        reachable=st.booleans(),
    )
    def add_own(self, product: str, by_id: bool, reachable: bool = True) -> None:
        """Add an entry of its own for a camera of the hub, as the config flow does.

        The entry knows the camera by the MAC address the hub lists it with,
        under an identifier the hub lists for no device, as when the hub
        lists the camera under another identifier than the one the camera
        reports, or by the identifier of the camera, which it keeps from the
        login, under a MAC address the hub lists for no device. The latter
        needs a registry device that carries the link of the hub to that
        identifier: nothing else tells that the two are one camera before
        the hub lists it. The camera answers the entry, or is out of its
        reach, and the entry then waits for its setup.
        """
        number, current = next(self.numbers), self.current[product]
        by_id = (
            by_id
            and (device := self._device(product)) is not None
            and (DOMAIN, link_identifier(self.main.key, current)) in device.identifiers
        )
        camera = own_camera(
            self.sheets[product],
            device_id=current if by_id else UNLISTED_ID,
            mac=f"{OWN_MAC}-{self.ranks.setdefault(product, len(self.ranks) + 1):02X}"
            if by_id
            else self.bases[product].replace(":", "-").upper(),
        )
        if product in self.worn:
            _wear(camera, WORN_CARD)
        _, reach = serve_device(
            self.bench.aioclient_mock,
            camera,
            TapoKasaEncryption.PASSTHROUGH,
            host := str(OWN_HOST + number),
            reachable=reachable,
        )
        entry = own_entry_of(camera, host=host, entry_id=f"{OWN_PREFIX}{number:06d}")
        self.own[entry.entry_id] = own = Own(
            entry=entry, device=camera, reach=reach, product=product
        )
        self.identities[product].add((DOMAIN, own.key))
        self._run(self.hass.config_entries.async_add(entry))
        self._finish()

    def _changes_of(self, entry: ConfigEntry) -> list[Change]:
        """Return what the user may do with an entry of Home Assistant."""
        return [
            Change.DISABLE if entry.disabled_by is None else Change.ENABLE,
            Change.REMOVE,
        ]

    def _changes(self) -> list[tuple[str, Change]]:
        """Return what the user may do with each entry of its own."""
        return [
            (entry_id, change)
            for entry_id, own in self.own.items()
            for change in self._changes_of(own.entry)
        ]

    @precondition(lambda self: bool(self.own))
    @rule(change=st.runner().flatmap(lambda self: st.sampled_from(self._changes())))
    def change_own(self, change: tuple[str, Change]) -> None:
        """Disable, enable again or remove the entry of its own of a camera.

        A disabled entry holds nothing, so that the hub relays for the camera
        until the entry, enabled again, connects, and a removed one is gone
        for good.
        """
        entry_id, action = change
        entry = self.own[entry_id].entry
        if action is Change.REMOVE:
            own = self.own.pop(entry_id)
            self.inherited[own.product].add(own.key)
        self._change_entry(entry, action)

    def _change_entry(self, entry: ConfigEntry, change: Change) -> None:
        """Disable, enable again or remove an entry, as the user does."""
        entries = self.hass.config_entries
        if entry.state is ConfigEntryState.LOADED:
            self.reloadable[entry.entry_id] += 1
        if change is Change.REMOVE:
            self._run(entries.async_remove(entry.entry_id))
        else:
            self._run(
                entries.async_set_disabled_by(
                    entry.entry_id,
                    ConfigEntryDisabler.USER if change is Change.DISABLE else None,
                )
            )
        self._finish()

    @precondition(lambda self: bool(self.own))
    @rule(
        entry_id=st.runner().flatmap(lambda self: st.sampled_from([*self.own])),
        cause=st.sampled_from(Cause),
    )
    def reload_own(self, entry_id: str, cause: Cause) -> None:
        """Reload the entry of its own of a camera, for its user or for a new firmware.

        A camera that runs another firmware has its entry reloaded, once, at
        the first refresh that reads it, which waits for the camera to be
        reached.
        """
        own = self.own[entry_id]
        if cause is Cause.USER:
            if not own.enabled:
                return
            if own.loaded:
                self.reloadable[entry_id] += 1
            self._run(self.hass.config_entries.async_reload(entry_id))
            self._finish()
            return
        self.installs += 1
        reloads = own.loaded and own.reach.on
        _run_firmware(own.device, f"8.{self.installs}.0 Build 261221 Rel.1n")
        self.reloadable[entry_id] += reloads
        if own.loaded and not reloads:
            self.unread.add(entry_id)
        self._forget()
        unloads = self.unloads[entry_id]
        self._advance(RETRY_DELAY)
        assert not reloads or self.unloads[entry_id] == unloads + 1

    @precondition(lambda self: bool(self.own))
    @rule(
        entry_id=st.runner().flatmap(lambda self: st.sampled_from([*self.own])),
        reachable=st.booleans(),
        noticed=st.booleans(),
    )
    def own_reach(self, entry_id: str, reachable: bool, noticed: bool) -> None:
        """Make a camera answer its own entry, or stop answering it.

        The entry may notice it at once, or go on with what it last read. One
        whose camera the hub relays then reloads, once, to wait for its setup
        while the hub shows the camera, and takes it back once the camera
        answers.
        """
        self.own[entry_id].reach(reachable)
        if noticed:
            self._forget()
            self._advance(RETRY_DELAY)

    def _pairable(self) -> list[str]:
        """Return the entries of their own whose camera the hub may relay again."""
        return (
            []
            if self.camera is None
            else [
                entry_id
                for entry_id, own in self.own.items()
                if self.current[own.product]
                in self._listed().keys()
                | self.main.entries_apart().keys()
                | self.vanished.keys()
                | self.vanished_apart.keys()
            ]
        )

    @precondition(lambda self: bool(self._pairable()))
    @rule(
        target=vanished,
        entry_id=st.runner().flatmap(lambda self: st.sampled_from(self._pairable())),
        relayed=st.booleans(),
        noticed=st.booleans(),
    )
    def relay(self, entry_id: str, relayed: bool, noticed: bool) -> Any:
        """Pair the camera of an entry with the hub again, or give it back to the network.

        A camera paired through the hub answers through it alone, in its
        child list and within reach, and one back on the network leaves the
        lists of the hub and answers its own entry.
        """
        own = self.own[entry_id]
        device_id = self.current[own.product]
        gone: Any = multiple()
        if relayed:
            if (entry := self._unlist_apart(device_id)) is not None or (
                entry := self.vanished_apart.pop(device_id, None)
            ) is not None:
                self._join_child_list(entry)
            elif (entry := self.vanished.pop(device_id, None)) is not None:
                self._edit_list(lambda entries: [*entries, entry])
            self.fake.online(device_id)
        else:
            gone = self.vanish(device_id)
        own.reach(not relayed)
        if noticed:
            self._forget()
            self._advance(RETRY_DELAY)
        return gone

    @precondition(lambda self: bool(self._cameras()))
    @rule(product=st.runner().flatmap(lambda self: st.sampled_from(self._cameras())))
    def rename(self, product: str) -> None:
        """Rename a camera in the Tapo app, which its hub and the camera itself tell."""
        self.paired += 1
        self._relabel(product, f"Renamed {self.paired}")

    def _relabel(self, product: str, name: str) -> None:
        """Make a camera and every hub that lists it tell another name."""
        self.sheets[product] = self.sheets[product] | {"alias": name}
        device_id = self.current[product]
        self.fake._relist(device_id, lambda entry: entry | {"alias": name})
        for hub in self._hubs():
            hub.apart = hub.apart and [
                entry | {"alias": name}
                if self.products[entry["device_id"]] == product
                else entry
                for entry in hub.apart
            ]
        for entries in (self.vanished, self.vanished_apart, self.moved):
            if device_id in entries:
                entries[device_id] = entries[device_id] | {"alias": name}
        child = self.fake.children.get(device_id)
        for device in (
            *([] if child is None else [child]),
            *(own.device for own in self.own.values() if own.product == product),
        ):
            if CAMERA_IDENTITY in device.responses:
                _rewrite(device, device_alias=name)

    @precondition(lambda self: bool(self._cameras()))
    @rule(product=st.runner().flatmap(lambda self: st.sampled_from(self._cameras())))
    def wear_card(self, product: str) -> None:
        """Wear the memory card of a camera, or replace a worn one."""
        self.worn ^= {product}
        child = self.fake.children.get(self.current[product])
        for device in (
            *([] if child is None else [child]),
            *(own.device for own in self.own.values() if own.product == product),
        ):
            if CAMERA_CARD in device.responses:
                _wear(device, WORN_CARD if product in self.worn else HEALTHY_CARD)

    @rule(device_id=listed)
    def unpair(self, device_id: str) -> None:
        """Press the button that makes the hub forget a device, which may fail.

        Only a device the hub pairs over its sub-GHz radio has that button.
        """
        if (
            entity_id := er.async_get(self.hass).async_get_entity_id(
                BUTTON_DOMAIN, DOMAIN, f"{self._base(device_id)}_unpair"
            )
        ) is None:
            return
        self._forget(device_id)
        with suppress(HomeAssistantError):
            self._run(
                self.hass.services.async_call(
                    BUTTON_DOMAIN,
                    SERVICE_PRESS,
                    {ATTR_ENTITY_ID: entity_id},
                    blocking=True,
                )
            )
        self._finish()

    @rule(device_id=listed)
    def remove_by_hand(self, device_id: str) -> None:
        """Ask Home Assistant to remove the registry device of a product, as the user does.

        Home Assistant asks the entry that owns the device, which removes it
        or refuses with the text of the integration that tells the user why.
        A removed device leaves the product without a device until an entry
        stands for it again, and the presses not handed out yet are lost.
        """
        if (product := self.products.get(device_id)) is None or (
            device := self._device(product)
        ) is None:
            return
        refusal, self.deleting = self._refusal(device), device.id
        if refusal is None:
            self._forget(device_id)
        answer = self._run(self.bench.remove(device.id))
        self.deleting = None
        if refusal is None:
            assert answer["success"]
            assert dr.async_get(self.hass).async_get(device.id) is None
        else:
            assert not answer["success"]
            assert answer["error"]["translation_domain"] == DOMAIN
            assert answer["error"]["translation_key"] == refusal
        self._finish()

    def _refusal(self, device: dr.DeviceEntry) -> str | None:
        """Return the text that refuses the deletion of a device by hand, None if allowed.

        The device of an entry of its own stands for that entry, whether a
        hub lists it or not, as last known by its link. A hub refuses the
        device it lists for sure: while it is loaded, the one its latest
        list read in full holds, which it may have taken from another hub
        without a coordinator for it yet, and otherwise the one linked to it. A
        device that stands for another entry, which the hub owns while that
        one is disabled or cannot reach its camera, is refused as well: it is
        known by the key of that entry, or by the identifier under which the
        entry knows its camera, as a hub lists it. So is one another loaded
        hub showed at its latest relay, which takes it over.
        """
        registry = dr.async_get(self.hass)
        if device.config_entry_id in self.own:
            return (
                "remove_root_device"
                if device.via_device_id is None
                else "remove_listed_root_device"
            )
        hub = next(
            hub for hub in self._hubs() if hub.entry.entry_id == device.config_entry_id
        )
        product = next(
            product for product, known in self.device_ids.items() if known == device.id
        )
        paired = (
            "remove_paired_camera"
            if product in self._cameras()
            else "remove_paired_device"
        )
        if hub.loaded:
            for coordinator in hub.coordinators().values():
                if coordinator.device_id == device.id and listed_in_full(
                    hub.root.device, coordinator.device
                ):
                    return (
                        "remove_listed_camera" if coordinator.device.general else paired
                    )
            linked = device.id in (hub.root.listing.shown or {}).values() and not any(
                coordinator.device_id == device.id
                for coordinator in hub.coordinators().values()
            )
        else:
            linked = (
                root := registry.async_get_device_by_identifier(
                    (DOMAIN, hub.key), hub.entry.entry_id
                )
            ) is not None and device.via_device_id == root.id
        if linked:
            return (
                paired
                if self._recorded(hub).isdisjoint(linked_ids(hub.key, device))
                else "remove_listed_camera"
            )
        return (
            "remove_root_device"
            if any(
                not device.identifiers.isdisjoint(
                    {
                        (DOMAIN, own.key),
                        *(
                            (
                                DOMAIN,
                                link_identifier(
                                    hub.key, own.entry.data[CONF_DEVICE_ID]
                                ),
                            )
                            for hub in self._hubs()
                        ),
                    }
                )
                for own in self.own.values()
            )
            else "remove_listed_camera"
            if any(
                device.id in (other.root.listing.shown or {}).values()
                for other in self._loaded_hubs()
                if other is not hub
            )
            else None
        )

    @rule(device_id=listed)
    def disable_events(self, device_id: str) -> None:
        """Disable the event entities of a device, which stop reading its log."""
        self._forget(device_id)
        registry = er.async_get(self.hass)
        for entity_id in self._event_entity_ids(device_id):
            registry.async_update_entity(
                entity_id, disabled_by=er.RegistryEntryDisabler.USER
            )
        self._finish()

    @precondition(lambda self: self.entry.disabled_by is None)
    @rule(device_id=listed)
    def enable_events(self, device_id: str) -> None:
        """Enable the event entities of a device, and let the reload they call for come.

        The entities set up anew arm on the logs as they are then.
        """
        self._forget()
        registry = er.async_get(self.hass)
        for entity_id in self._event_entity_ids(device_id):
            if registry.entities[entity_id].disabled:
                self.reloadable[self.entry.entry_id] = 1
            registry.async_update_entity(entity_id, disabled_by=None)
        self.records.reloading = True
        try:
            self._advance(ENABLE_DELAY)
        finally:
            self.records.reloading = False

    @rule(device_id=listed, outcome=st.sampled_from(Install))
    def install(self, device_id: str, outcome: Install) -> None:
        """Offer a device a firmware, look for it, then install it through its entity.

        The entity is the one of the entry that owns the device, which sends
        the installation to the camera itself while its own entry reaches it,
        and through the hub otherwise. Only a device whose firmware entity
        shows the offer and no installation under way is asked to install. It
        installs the firmware, which its hub then lists, fails to, or refuses
        to. The installation polls at once on a clock that moves at each
        reading. Once it ends, the device answers about its installations as
        before, the new firmware kept when it installed it, for which the
        entry of a camera reloads once.
        """
        if (product := self.products.get(device_id)) is None:
            return
        own = self._own_of(product)
        base, device = (
            (self.bases[product], self.fake.children.get(device_id))
            if own is None or not own.loaded
            else (own.key, own.device)
        )
        entity_id = er.async_get(self.hass).async_get_entity_id(
            UPDATE_DOMAIN, DOMAIN, f"{base}_firmware"
        )
        if (
            entity_id is None
            or device is None
            or device.responses.keys().isdisjoint((DOWNLOAD_STATE, CAMERA_OFFER))
        ):
            return
        self.installs += 1
        version = f"9.{self.installs}.0 Build 261221 Rel.000001"
        smart = device.dialect is TapoKasaDialect.SMART
        if smart:
            device.set(LATEST_FW, smart_offer(version))
        else:
            device.set(CAMERA_OFFER, _camera_offer(version))
        with suppress(HomeAssistantError):
            self._run(
                self.hass.services.async_call(
                    HOMEASSISTANT_DOMAIN,
                    SERVICE_UPDATE_ENTITY,
                    {ATTR_ENTITY_ID: entity_id},
                    blocking=True,
                )
            )
        self._finish()
        if (
            (state := self.hass.states.get(entity_id)) is None
            or state.state != STATE_ON
            or state.attributes[ATTR_IN_PROGRESS] is not False
        ):
            return
        request, status = (
            (INSTALL, DOWNLOAD_STATE) if smart else (CAMERA_INSTALL, CAMERA_UPGRADE)
        )
        answers = {method: device.responses[method] for method in (request, status)}
        if smart:
            if outcome is Install.REFUSED:
                device.set(INSTALL, INSTALL_REFUSED)
            device.set(DOWNLOAD_STATE, self._downloads(device, version, outcome))
        else:
            device.set(CAMERA_INSTALL, self._upgrade(device, version, outcome))
        if own is not None and own.loaded and outcome is Install.DONE:
            self.reloadable[own.entry.entry_id] += 1
        sent = len(device.requests(request))
        error: HomeAssistantError | None = None
        with (
            patch.object(update, "_INSTALL_POLL", 0),
            patch.object(
                update, "monotonic", partial(next, count(step=INSTALL_CLOCK_STEP))
            ),
        ):
            try:
                self._run(
                    self.hass.services.async_call(
                        UPDATE_DOMAIN,
                        SERVICE_INSTALL,
                        {ATTR_ENTITY_ID: entity_id},
                        blocking=True,
                    )
                )
            except HomeAssistantError as raised:
                error = raised
        for method, answer in answers.items():
            device.set(method, answer)
        self._finish()
        assert len(device.requests(request)) <= sent + 1
        state = self.hass.states.get(entity_id)
        if error is None:
            assert state is not None
            assert state.attributes[ATTR_INSTALLED_VERSION] == version
        else:
            assert error.translation_domain == DOMAIN
            assert error.translation_key is not None
        assert state is None or state.attributes.get(ATTR_IN_PROGRESS) is not True

    def _upgrade(
        self, device: FakeDevice, version: str, outcome: Install
    ) -> Callable[[object], FakeResult]:
        """Return how a camera answers the request to install a firmware, and goes on.

        One that succeeds runs the new firmware at once, one that fails tells
        so with the state of its latest installation.
        """

        def answer(_params: object) -> FakeResult:
            """Answer the request, with what becomes of the installation."""
            match outcome:
                case Install.REFUSED:
                    return UNKNOWN_CODE
                case Install.FAILED:
                    device.set(CAMERA_UPGRADE, UPGRADE_FAILED)
                case Install.DONE:
                    _run_firmware(device, version)
            return {}

        return answer

    def _downloads(
        self, child: FakeDevice, version: str, outcome: Install
    ) -> Callable[[object], JsonObject]:
        """Return the states of the download of a firmware a device reports in turn.

        The device downloads, then installs. One that fails reports the
        failure from then on. One that succeeds runs the new firmware, which
        its hub lists at its next refresh, the time of which comes at once,
        and reports its download idle.
        """
        states = iter(
            (smart_download(DOWNLOADING, 30), smart_download(INSTALLING, 100))
        )

        def answer(_params: object) -> JsonObject:
            """Answer the next state of the download."""
            if (state := next(states, None)) is not None:
                return state
            if outcome is Install.FAILED:
                return smart_download(DOWNLOAD_FAILED)
            child._merge({"fw_ver": version})
            self.freezer.tick(HUB_UPDATE_INTERVAL)
            async_fire_time_changed(self.hass)
            return smart_download(IDLE)

        return answer

    def _hub_changes(self) -> list[tuple[Hub, Change]]:
        """Return what the user may do with the entry of each hub.

        The entry of a hub removed is added again.
        """
        return [
            (hub, change)
            for hub in self._hubs()
            for change in (
                self._changes_of(hub.entry) if self._present(hub) else [Change.ENABLE]
            )
        ]

    @rule(change=st.runner().flatmap(lambda self: st.sampled_from(self._hub_changes())))
    def change_hub(self, change: tuple[Hub, Change]) -> None:
        """Disable, enable again, remove or add again the entry of a hub.

        The registry devices of a disabled entry are disabled with it, and
        those an entry of its own holds stay as they are. A hub added again
        finds the devices it left under a new entry.
        """
        hub, action = change
        self._forget()
        if not self._present(hub):
            hub.entry = MockConfigEntry(
                domain=DOMAIN,
                entry_id=f"{HUB_PREFIX}{next(self.numbers):06d}",
                unique_id=hub.entry.unique_id,
                title=hub.entry.title,
                data=dict(hub.entry.data),
            )
            self._run(self.hass.config_entries.async_add(hub.entry))
            self._finish()
            return
        self._change_entry(hub.entry, action)
        if action is Change.DISABLE:
            assert hub.entry.state is ConfigEntryState.NOT_LOADED
            assert all(
                device.disabled_by is dr.DeviceEntryDisabler.CONFIG_ENTRY
                for device in dr.async_entries_for_config_entry(
                    dr.async_get(self.hass), hub.entry.entry_id
                )
            )

    def _reloadable_hubs(self) -> list[Hub]:
        """Return the hubs whose entry is enabled."""
        return [
            hub
            for hub in self._hubs()
            if self._present(hub) and hub.entry.disabled_by is None
        ]

    @precondition(lambda self: bool(self._reloadable_hubs()))
    @rule(
        hub=st.runner().flatmap(lambda self: st.sampled_from(self._reloadable_hubs()))
    )
    def reload(self, hub: Hub) -> None:
        """Reload the entry of a hub, which connects it again.

        The entities set up anew arm on the logs as they are then.
        """
        self._forget()
        if hub.loaded:
            self.reloadable[hub.entry.entry_id] += 1
        self._run(self.hass.config_entries.async_reload(hub.entry.entry_id))
        self._finish()

    @rule(
        hub=st.runner().flatmap(lambda self: st.sampled_from(self._hubs())),
        reachable=st.booleans(),
    )
    def hub_reach(self, hub: Hub, reachable: bool) -> None:
        """Unplug a hub, or plug it again."""
        self._forget()
        hub.reach(reachable)

    def _shareable(self) -> list[str]:
        """Return the cameras a second hub may list apart as well."""
        return (
            []
            if self.apart_template is None or self.second is None
            else [
                product
                for product in self._cameras()
                if self.current[product] not in self._listed()
            ]
        )

    @precondition(lambda self: self.apart_template is not None and self.second is None)
    @rule(shared=st.booleans())
    def add_second_hub(self, shared: bool) -> None:
        """Set a second hub up, which lists the cameras of the first one apart, or none.

        It is of the model that lists cameras apart from a child list it
        answers without the list itself.
        """
        fake = FakeDevice.from_content(
            loads(
                dumps(content := fixture_content(GENERAL_HUB))
                .replace(
                    dumps((first := identity(FakeDevice.from_content(content)))["mac"]),
                    dumps(SECOND_MAC),
                )
                .replace(dumps(first["device_alias"]), dumps(SECOND_TITLE))
            )
        )
        encryption = encryption_of(fake)
        wire, reach = serve_device(
            self.bench.aioclient_mock, fake, encryption, SECOND_HOST
        )
        assert isinstance(wire, PassthroughWire)
        self.second = hub = Hub(
            fake=fake,
            wire=wire,
            reach=reach,
            entry=MockConfigEntry(
                domain=DOMAIN,
                entry_id=f"{HUB_PREFIX}{next(self.numbers):06d}",
                unique_id=mac_identifier(SECOND_MAC),
                title=SECOND_TITLE,
                data=entry_data(fake, encryption, **{CONF_HOST: SECOND_HOST}),
            ),
            apart=[*(self.main.apart or ())] if shared else [],
        )
        fake.set(catalog.GENERAL_CAMERAS.method, hub.answer_apart)
        for entry in hub.apart or ():
            self._link_to_second(self.products[entry["device_id"]])
        self._run(self.hass.config_entries.async_add(hub.entry))
        self._finish()

    def _link_to_second(self, product: str) -> None:
        """Know a product by its link to the second hub as well."""
        assert self.second is not None
        self.identities[product].add(
            (DOMAIN, link_identifier(self.second.key, self.current[product]))
        )

    @precondition(lambda self: bool(self._shareable()))
    @rule(product=st.runner().flatmap(lambda self: st.sampled_from(self._shareable())))
    def share(self, product: str) -> None:
        """Make the second hub list a camera apart, or stop listing it."""
        assert self.second is not None
        assert self.apart_template is not None
        entries = self.second.apart or []
        self.second.apart = [
            entry for entry in entries if self.products[entry["device_id"]] != product
        ]
        if len(self.second.apart) == len(entries):
            self.second.apart.append(
                self.apart_template
                | {key: self.sheets[product][key] for key in IDENTITY}
            )
            self._link_to_second(product)

    @rule(target=vanished, data=st.data(), order=st.sampled_from(Order))
    def restart(self, data: st.DataObject, order: Order) -> Any:
        """Stop the entries, then start them again, as a restart of Home Assistant does.

        While the entries are stopped, the hub may stop listing apart some of
        the cameras it lists there, which no refresh then sees go.
        """
        gone = (
            data.draw(st.lists(st.sampled_from(sorted(apart)), unique=True))
            if (apart := self.main.entries_apart())
            else []
        )
        self._restart(order, gone)
        return multiple(*gone)

    def _restart(self, order: Order, gone: Sequence[str]) -> None:
        """Stop the entries, unlist cameras listed apart, then start the entries again.

        The entry of a hub starts again from the registry and from the
        record of the cameras it stored, which outlive it, and from nothing
        kept in memory. The entities set up anew arm on the logs as they are
        then.
        """
        self._forget()
        entries = self.hass.config_entries
        own = [own for own in self.own.values() if own.enabled]
        hubs = self._reloadable_hubs()
        for entry in [side.entry for side in (*own, *hubs)]:
            if entry.state is ConfigEntryState.LOADED:
                self.reloadable[entry.entry_id] += 1
            assert self._run(entries.async_unload(entry.entry_id))
        self._run(self.hass.async_block_till_done(wait_background_tasks=True))
        forget_memory(self.hass)
        apart = self.main.entries_apart()
        for device_id in gone:
            self._unlist_apart(device_id)
        self.vanished_apart |= {device_id: apart[device_id] for device_id in gone}
        match order:
            case Order.OWN_FIRST | Order.HUB_FIRST:
                for side in (
                    (*own, *hubs) if order is Order.OWN_FIRST else (*hubs, *own)
                ):
                    self._run(entries.async_setup(side.entry.entry_id))
            case Order.TOGETHER:
                self._run(self._async_start([*hubs, *own]))
            case Order.TOGETHER_OWN_FIRST:
                self._run(self._async_start([*own, *hubs]))
            case Order.LATE_OWN:
                self._run(self._async_start([*own, *hubs], late=own))
            case Order.LATE_HUB:
                self._run(self._async_start([*hubs, *own], late=self._linkers()))
        self._finish()

    def _linkers(self) -> list[Hub]:
        """Return the hub cameras are linked to when there are two, else none."""
        registry = dr.async_get(self.hass)
        hubs = self._reloadable_hubs()
        if len(hubs) < len(self._hubs()) or self.second is None:
            return []
        linked = Counter(
            device.via_device_id
            for product in self._cameras()
            if (device := self._device(product)) is not None
        )
        return [
            max(
                hubs,
                key=lambda hub: (
                    linked[root.id]
                    if (
                        root := registry.async_get_device_by_identifier(
                            (DOMAIN, hub.key), hub.entry.entry_id
                        )
                    )
                    else 0
                ),
            )
        ]

    async def _async_start(
        self, sides: Sequence[Hub | Own], late: Sequence[Hub | Own] = ()
    ) -> None:
        """Set entries up together, each started at once, in the order given.

        Those that are late answer only once the others are set up and time
        for a refresh of theirs passed.
        """
        gate = asyncio.Event()
        for side in late:
            side.reach.held = gate
        setups = [
            create_eager_task(self.hass.config_entries.async_setup(side.entry.entry_id))
            for side in sides
        ]
        await asyncio.gather(
            *(
                setup
                for side, setup in zip(sides, setups, strict=True)
                if side not in late
            )
        )
        if late:
            self.freezer.tick(UPDATE_INTERVAL)
            async_fire_time_changed(self.hass)
            for _ in range(TURNS):
                await asyncio.sleep(0)
        gate.set()
        for side in late:
            side.reach.held = None
        await asyncio.gather(*setups)

    @rule()
    def reboot_hub(self) -> None:
        """Make the hub start its log identifiers over, every log emptied.

        A tracker armed before then that first reads the log once it holds
        new entries takes it for a log cleared again and fires none of them.
        It follows the new identifiers once its event entity is handed an
        entry.
        """
        self._forget()
        self.rebooted = set(self.armed_at)
        self.fake.last_log_id = 0
        for child in self.fake.children.values():
            if child.trigger_logs is not None:
                child.trigger_logs = []

    @rule()
    def lose_session(self) -> None:
        """Make the hub forget the session of the client."""
        self.main.wire.expire()

    @rule()
    def lose_connection(self) -> None:
        """Make the next exchange with the hub fail on the network."""
        self._forget()
        match self.main.wire:
            case AesWire():
                self.main.wire.fail(REQUEST, ClientConnectionError())
            case PassthroughWire():
                self.main.wire.fail(ClientConnectionError())

    @rule(size=st.integers(1, 15))
    def resize(self, size: int) -> None:
        """Make the hub serve pages of another size."""
        self.fake.page_size = size

    @rule(misbehaviour=st.sampled_from(["missing", "shifted", "duplicate"]))
    def truncate(self, misbehaviour: str) -> None:
        """Make the child lists come truncated in a way hubs were seen to."""
        getattr(self.fake, misbehaviour).add(CHILD_LIST[self.fake.dialect])

    @rule()
    def settle(self) -> None:
        """Let the hubs settle without misbehaviour, then check the entries against them.

        The hubs answer, both lists come in full, and every device is
        refreshed again before the hubs list enough complete lists in a row,
        which the read of the cameras listed apart does not do before the
        client, which held it back after enough failures, tries it again.
        The children of each client are then the devices its hub lists, in
        either list, that the client drives; its coordinators are those of
        the children it does not leave to the other hub, which links them,
        each reachable as the hub lists it, its event entities available the
        same way. The entry of a hub has no entity on a device none of its
        coordinators stands for, but on the one of a camera whose own entry,
        not loaded yet, takes over those the hub relayed. The registry devices an earlier setup left
        that the record of the cameras listed apart named when the entry was
        set up are gone, whatever the child list. A hub that answers its child
        list without the list itself never reads it in full, so that the other
        registry devices an earlier setup left stay with their entities,
        until the user removes them or another entry holds them. The record
        names the cameras listed apart with a coordinator, and no other camera
        with one, and every other camera it names keeps a registry device that
        carries the link identifier of the hub and of the camera. Every camera
        has the owner, the link, the entities, the name and the repair issues
        its entries and the hubs call for. The entries made before are too old
        by then to be fired. Further refreshes fire no update of the device
        registry, once every entry of its own that waits for its setup made
        the attempt that follows the last change: it adds the MAC address of
        its camera to a device the hub let go.
        """
        self._forget()
        for hub in self._hubs():
            hub.heal()
        for _ in range(SETTLE_DELAYS):
            self._advance(RETRY_DELAY)
        for _ in range(HELD_BACK_DELAYS):
            if any(
                catalog.GENERAL_CAMERAS.key in hub.root.device.backoff
                for hub in self._loaded_hubs()
            ):
                # A camera gone from the child list meanwhile comes back with
                # the list read again, so each wait is checked by itself.
                self.keeps_its_promises()
                self.wait()
        for _ in range(SETTLE_INTERVALS):
            self._advance(UPDATE_INTERVAL)
        self._advance(RETRY_DELAY)
        self._check_devices()
        for hub in self._hubs():
            assert hub.loaded is (hub in self._reloadable_hubs())
        for hub in self._loaded_hubs():
            self._check_settled_hub(hub)
        for product in self._cameras():
            self._check_settled_camera(product)
        settled = len(self.updates)
        for _ in range(STEADY_REFRESHES):
            self._advance(UPDATE_INTERVAL)
        assert self.updates[settled:] == []

    def _check_settled_hub(self, hub: Hub) -> None:
        """Check the children, the coordinators and the record of a settled hub."""
        listed = hub.entries() | hub.entries_apart()
        expected = listed.keys() & (self.driven if hub is self.main else listed.keys())
        coordinators = hub.coordinators()
        assert hub.children().keys() == expected
        assert coordinators.keys() == expected - hub.root.listing.elsewhere.keys()
        assert not hub.root.listing.waiting
        for device_id, coordinator in coordinators.items():
            assert coordinator.online is _reachable(listed[device_id])
        assert {
            entity.device_id
            for entity in er.async_entries_for_config_entry(
                er.async_get(self.hass), hub.entry.entry_id
            )
        } <= {
            coordinator.device_id for coordinator in hub.root.coordinators.values()
        } | {
            self.device_ids.get(own.product)
            for own in self.own.values()
            if not own.loaded
        } or (hub is self.main and self.memberless)
        recorded = self._recorded(hub)
        assert coordinators.keys() & hub.entries_apart().keys() <= recorded
        assert recorded & coordinators.keys() <= hub.entries_apart().keys()
        assert all(
            dr.async_get(self.hass).async_get_devices(
                identifiers={(DOMAIN, link_identifier(hub.key, device_id))}
            )
            for device_id in recorded - coordinators.keys()
        )
        if hub is not self.main:
            return
        assert not self.owed
        kept = {
            device_id
            for device_id, coordinator in coordinators.items()
            if not coordinator.held
        }
        registered = self._registered()
        assert {device.id for device in registered.values()} == {
            self.device_ids[self.products[device_id]] for device_id in kept
        } | {
            registered[device_id].id
            for device_id in (self.stale if self.memberless else ())
        }
        registry = er.async_get(self.hass)
        for device_id in kept:
            if coordinators[device_id].device.general:
                continue
            assert self._events_follow(device_id, _reachable(listed[device_id]))
            assert all(
                self.hass.states.get(entity_id) is not None
                for entity_id in self._event_entity_ids(device_id)
                if (entry := registry.async_get(entity_id)) is not None
                and not entry.disabled
            )

    def _check_settled_camera(self, product: str) -> None:
        """Check the owner, the link, the entities and the name of a camera at rest.

        A camera linked to a hub that is not loaded keeps that link, and one
        no entry stands for any more keeps its last owner. A camera out of
        reach of its own entry is the hub's when the hub relays it within
        reach in its child list, and stays with the one of the two that had
        it last otherwise. The entities of an entry of its own removed stay
        with the hub until it reads the camera, for good when it never does.
        What a hub relayed of a camera it lists apart since waits for the
        entry of its own of the camera, disabled or not.
        """
        listing = {
            hub.root.device_id: (hub, device_id, entry)
            for hub in self._loaded_hubs()
            for device_id, entry in (hub.entries() | hub.entries_apart()).items()
            if self.products.get(device_id) == product
        }
        own = self._own_of(product)
        if (device := self._device(product)) is None:
            assert own is None or not own.loaded
            assert not listing
            return
        provided = self._provided(device)
        linked = listing.get(device.via_device_id)
        if linked is None:
            assert not listing
            assert device.via_device_id is None or device.via_device_id not in {
                hub.root.device_id for hub in self._loaded_hubs()
            }
        relayed = (
            linked is not None
            and linked[1] in linked[0].entries()
            and _reachable(linked[2])
        )
        if own is not None:
            assert not own.reach.on or own.loaded
            assert own.reach.on or not (relayed and own.loaded)
            if not own.reach.on and (
                relayed or device.config_entry_id != own.entry.entry_id
            ):
                own = None
        if own is not None:
            assert device.config_entry_id == own.entry.entry_id
            if own.loaded and own.reach.on:
                assert device.name == self.sheets[product]["alias"]
                assert self._issue(own.entry.entry_id) is (product in self.worn)
        if linked is None:
            assert own is not None or not listing
            return
        hub, device_id, entry = linked
        found = provided.get(hub.entry.entry_id, set())
        if device_id in hub.entries_apart():
            assert found == self.references.hub_only or (
                self._waits_for_own(product) and found > self.references.hub_only
            )
        elif own is not None and own.loaded:
            # What the hub alone relays waits for a camera out of reach of both.
            assert not found or (not own.reach.on and hub.inherits(device_id))
        else:
            relayable = self.references.relayed[self.sources[product]]
            assert found <= relayable or hub.inherits(device_id)
            assert (
                found == relayable
                or not relayed
                or product in self.mute
                or (hub.inherits(device_id) and found >= relayable)
            )
        if own is None:
            assert device.config_entry_id == hub.entry.entry_id
            child = self.fake.children.get(device_id)
            if device_id in hub.entries_apart() or (
                relayed and child is not None and CAMERA_IDENTITY in child.responses
            ):
                assert device.name == entry["alias"]
            if relayed and CAMERA_CARD in self.fake.children[device_id].responses:
                assert self._issue(hub.entry.entry_id, device_id) is (
                    product in self.worn
                )

    def _issue(self, entry_id: str, device_id: str | None = None) -> bool:
        """Tell whether the repair issue of a worn memory card is raised for a device."""
        return (
            ir.async_get(self.hass).async_get_issue(
                DOMAIN,
                issue_id(TapoKasaIssue.SD_CARD, entry_scope(entry_id, device_id)),
            )
            is not None
        )

    def _provided(self, device: dr.DeviceEntry) -> dict[str, set[Provided]]:
        """Return what each entry provides on the registry device of a product.

        Each entity is built on the key of the product, or on the one of the
        entry of its own that provides it, or that the user removed since.
        """
        provided: defaultdict[str, set[Provided]] = defaultdict(set)
        product = next(
            product for product, known in self.device_ids.items() if known == device.id
        )
        for entity in er.async_entries_for_device(
            er.async_get(self.hass), device.id, include_disabled_entities=True
        ):
            assert entity.config_entry_id is not None
            own = self.own.get(entity.config_entry_id)
            assert own is None or own.product == product
            (base,) = (
                base
                for base in (
                    {self.bases[product], *self.inherited.get(product, ())}
                    if own is None
                    else {own.key}
                )
                if entity.unique_id.startswith(f"{base}_")
            )
            provided[entity.config_entry_id].add(
                (entity.domain, entity.unique_id.removeprefix(f"{base}_"))
            )
        return provided

    @invariant()
    def keeps_its_promises(self) -> None:
        """Check what a step did, then every entry, device and entity as they are.

        No step did what none may do. The checks follow the order in which
        one relies on the other, and the notes of the step are dropped last.
        """
        assert not self.unlawful
        assert not self.records.found
        self._check_devices()
        self._check_owners()
        self._check_links()
        self._check_entities()
        self._check_availability()
        self._check_relays()
        self._check_issues()
        self.one_request_at_a_time()
        self.updates.clear()
        self.created.clear()
        self.dropped.clear()
        self.transferred.clear()
        self.links.clear()
        self.unloaded.clear()
        self.reloadable.clear()
        self.relisted = self._relisted()
        self.owned = {
            device.id: device.config_entry_id
            for device in (self._device(product) for product in self._cameras())
            if device is not None
        }
        for hub in self._hubs():
            hub.fake.wire.clear()

    def _check_devices(self) -> None:
        """Check that each product the history met has one registry device, which it keeps.

        The devices of the integration that stand for a product number at
        most one, and exactly one for a child with a coordinator and for a
        camera whose own entry is loaded, unless its device left with the
        entry that owned it or was deleted by the user: the next setup of the
        entry of its own or the next relay of a hub then gives it one.
        A product keeps its device, or gets one created. An entry whose setup
        failed waits for its next attempt.
        """
        for hub in self._hubs():
            assert hub.loaded or hub.entry.state is (
                ConfigEntryState.SETUP_RETRY
                if hub in self._reloadable_hubs()
                else ConfigEntryState.NOT_LOADED
            )
        for own in self.own.values():
            assert own.loaded or own.entry.state is (
                ConfigEntryState.SETUP_RETRY
                if own.enabled
                else ConfigEntryState.NOT_LOADED
            )
        standing = {own.product for own in self.own.values() if own.loaded}.union(
            self.products[device_id]
            for hub in self._loaded_hubs()
            for device_id in hub.coordinators()
        )
        for product, identifiers in self.identities.items():
            if (device := self._device(product)) is None:
                assert product not in standing or product in self.orphaned
                continue
            assert (
                self.device_ids.get(product, device.id) == device.id
                or device.id in self.created
            )
            self.device_ids[product] = device.id
            self.orphaned.discard(product)
            identifiers.update(
                identifier
                for identifier in device.identifiers
                if identifier[0] == DOMAIN
            )

    def _check_owners(self) -> None:
        """Check that the registry device of each camera is its owner's.

        An entry of its own that is loaded owns the device of its camera, and
        keeps it when it is not, unless it is disabled, but for a camera the
        hub relays within reach in its child list, which goes to the hub
        while that entry cannot reach it. Such an entry leaves with the hub a
        device the hub owns, whether the camera is within its reach or not.
        The hub owns the device of every other child with a coordinator,
        linked to it, and the coordinator it keeps for a camera an entry of
        its own owns is held for that entry. Only a hub whose link another
        one took keeps a coordinator for a camera linked elsewhere, until its
        next refresh.
        """
        for own in self.own.values():
            device = self._device(own.product)
            assert (
                device is not None and device.config_entry_id == own.entry.entry_id
            ) or not own.loaded
        for hub in self._loaded_hubs():
            assert (root := hub.root.async_device_entry()) is not None
            for device_id, coordinator in hub.coordinators().items():
                if (product := self.products[device_id]) in self.orphaned:
                    continue
                device = coordinator.async_device_entry()
                assert device is not None
                assert device == self._device(product)
                own = self._own_of(product)
                owner = (
                    None
                    if own is None
                    or (
                        not coordinator.device.general
                        and coordinator.device.online
                        and own.entry.state in UNABLE
                    )
                    or (device.config_entry_id == hub.entry.entry_id and not own.loaded)
                    else own.entry.entry_id
                )
                if device.via_device_id == root.id:
                    assert coordinator.owner == owner
                    assert device.config_entry_id == (owner or hub.entry.entry_id)
                else:
                    assert self.second is not None
                    assert device.via_device_id in {
                        other.root.device_id
                        for other in self._loaded_hubs()
                        if other is not hub
                    }

    def _check_links(self) -> None:
        """Check that no device was linked back to a hub it left during the step.

        A hub that no longer lists a camera clears its link, which another
        hub that lists it may then take, or takes over directly, until it no
        longer lists the camera either. A hub that connects again takes the
        camera back once the other one, which took it on what its list was,
        finds that it lists it no more, or stopped during the step as well,
        as in a restart. A camera paired again under a new identifier comes
        back to the same hub once the client dropped the earlier one.
        """
        renewed = {
            self.device_ids.get(product) for product in self.relisted | self._relisted()
        }
        for device_id, (first, *links) in self.links.items():
            roots = [root for root in links if root is not None]
            assert device_id in renewed or len(set(roots)) == len(roots)
            assert (
                device_id in renewed
                or first not in roots
                or (
                    first == roots[-1]
                    and (between := set(roots[:-1]))
                    and between <= self._releasing_roots(device_id)
                )
            )

    def _releasing_roots(self, device_id: str) -> set[str]:
        """Return the devices of the hubs that may give a registry device up.

        These are the hubs that no longer list it, and those that stopped
        during the step.
        """
        listed = {
            self.current.get(product)
            for product, known in self.device_ids.items()
            if known == device_id
        }
        return {
            root.id
            for hub in self._hubs()
            if (
                hub.entry.entry_id in self.unloaded
                or listed.isdisjoint(hub.entries().keys() | hub.entries_apart().keys())
            )
            and (
                root := dr.async_get(self.hass).async_get_device_by_identifier(
                    (DOMAIN, hub.key), hub.entry.entry_id
                )
            )
            is not None
        }

    def _relisted(self) -> set[str]:
        """Return the products the hub still keeps under an identifier they had before."""
        return {
            product
            for hub in self._loaded_hubs()
            for device_id in hub.children().keys() | hub.coordinators().keys()
            if self.current.get(product := self.products.get(device_id, ""))
            != device_id
        }

    def _unread(self, hub: Hub) -> set[str]:
        """Return the products a loaded hub lists that its client has not read yet."""
        return {
            self.products[device_id]
            for device_id in (hub.entries() | hub.entries_apart()).keys()
            - hub.children().keys()
        }

    def _check_entities(self) -> None:
        """Check that every entity is one its entry provides, on the device of its product.

        Every entity of the integration is on a device that exists, under a
        unique id that starts with the key of the product, and keeps the
        entity id it first had, or the one Home Assistant gave it when it
        came back to the registry while another entity held that entity id.
        An entry of its own that is loaded provides every entity it has
        alone, and keeps at most those while it is not, whichever entry owns
        the device. A hub has at most those it has alone: all of them for a
        device it owns, those only it tells of a camera it lists apart,
        whichever entry owns it, and none for a camera it relays that another
        entry owns and holds. A device no hub links and no entry of its own
        owns has no entity at all, but what a hub that has no coordinator for
        it since another one took it left there, or what a disabled entry of
        its own keeps. What a hub left stays without a device when that device
        leaves the registry with another hub, until this one has a coordinator
        for the product again.
        """
        registry = dr.async_get(self.hass)
        for entity in er.async_get(self.hass).entities.values():
            if entity.platform != DOMAIN:
                continue
            if entity.device_id is None:
                (hub,) = (
                    hub
                    for hub in self._hubs()
                    if hub.entry.entry_id == entity.config_entry_id
                )
                assert not hub.loaded or not any(
                    entity.unique_id.startswith(f"{coordinator.identifier}_")
                    for coordinator in hub.coordinators().values()
                )
            else:
                assert registry.async_get(entity.device_id) is not None
            assert (
                self.entity_ids.setdefault(
                    (entity.domain, entity.unique_id), entity.entity_id
                )
                == entity.entity_id
            )
        for product in self.identities:
            if (device := self._device(product)) is None:
                continue
            provided = self._provided(device)
            own = self.own.get(device.config_entry_id)
            for entry_id, entities in provided.items():
                if (side := self.own.get(entry_id)) is None:
                    assert entities <= self._providable(entry_id, product, own)
                else:
                    assert entities <= self._direct(side).keys()
                    assert entities == self._direct(side).keys() or not side.loaded
            assert own is None or not own.loaded or own.entry.entry_id in provided
            assert (
                device.via_device_id is not None
                or own is not None
                or not any(
                    self.products[device_id] == product
                    for hub in self._loaded_hubs()
                    if hub.entry.entry_id in provided
                    for device_id in hub.coordinators()
                )
            )

    def _waits_for_own(self, product: str) -> bool:
        """Tell whether an entry of its own of a camera, disabled or not, is not loaded."""
        return any(
            own.product == product and not own.loaded for own in self.own.values()
        )

    def _direct(self, own: Own) -> Mapping[Provided, bool]:
        """Return what the entry of its own of a camera provides when it is alone."""
        return self.references.direct[TapoKasaDeviceKind(own.entry.data[CONF_KIND])]

    def _providable(
        self, entry_id: str, product: str, own: Own | None
    ) -> frozenset[Provided]:
        """Return what the entry of a hub may provide for a product, as it last read it.

        A hub that has no coordinator for the product, or is not loaded,
        leaves what it provided when it last had one, and one that relays the
        camera of an entry removed holds the entities of that entry until it
        reads the camera, in this setup or in a later one. What a hub relayed
        of a camera another entry took, or of one it lists apart since whose
        own entry waits, stays until that entry is loaded.
        """
        hub = next(hub for hub in self._hubs() if hub.entry.entry_id == entry_id)
        apart = self.references.hub_only if product in self._cameras() else frozenset()
        relayed = self.references.relayed.get(
            self.sources.get(product, ""), frozenset()
        )
        if product in self.inherited:
            relayed = relayed.union(*self.references.direct.values())
        coordinator = (
            next(
                (
                    coordinator
                    for device_id, coordinator in hub.coordinators().items()
                    if self.products[device_id] == product
                ),
                None,
            )
            if hub.loaded
            else None
        )
        if coordinator is None or hub.inherits(coordinator.device.info.device_id):
            return apart | relayed
        if coordinator.device.general:
            return apart | relayed if self._waits_for_own(product) else apart
        return frozenset() if own is not None and own.loaded else relayed

    def _check_availability(self) -> None:
        """Check the availability of the entities against what each entry last read.

        While a hub does not answer, no entity of its entry is available,
        whatever its device, but the ring of a doorbell its announcements
        ring at once. While it answers, a child the hub listed last
        out of reach is unreachable, one it listed last within reach is
        reachable unless the latest complete list it comes from misses it,
        whatever the other list holds, and the event entities of each child
        are available exactly while the child is reachable and its own
        latest refresh succeeded, or its announcements ring it at once,
        those only the hub tells of a camera listed
        apart as long as it lists the camera, whose other ones are not. A list
        that is not complete changes none of that for a child it misses, and
        neither does a list given up after failures in a row, which tells of
        no child any more: one the list missed before stays unreachable. A hub
        shows nothing more of a device another entry took from it, until it
        lets its coordinator go. The entities of an entry of its own follow that entry alone: they
        are available exactly while its camera answered its latest refresh,
        but the ring of a doorbell, available while it is announced as well.
        """
        for hub in self._loaded_hubs():
            if not hub.root.last_update_success:
                shown = {
                    entity_id: available
                    for (entity_id, _), available in self._shown(hub.entry).items()
                }
                announced = {
                    _ring_announced(self.hass, hub.root, coordinator)
                    for coordinator in hub.coordinators().values()
                }
                assert shown == {
                    entity_id: entity_id in announced for entity_id in shown
                }
                continue
            for device_id, coordinator in hub.coordinators().items():
                listed = _reachable(as_object(coordinator.device.entry))
                online, general = coordinator.device.online, coordinator.device.general
                if coordinator.unlisted:
                    self.missed.add(coordinator)
                elif (
                    catalog.child_ids(hub.root.device.snapshot, general=general)
                    is not None
                ):
                    self.missed.discard(coordinator)
                assert listed or not online
                assert online or not listed or coordinator in self.missed
                if general:
                    told = {
                        er.async_get(self.hass).async_get_entity_id(
                            domain, DOMAIN, f"{coordinator.identifier}_{value}"
                        )
                        for domain, value in self.references.hub_only
                    }
                    assert all(
                        available
                        is (online and not coordinator.dropped and entity_id in told)
                        for (entity_id, device), available in self._shown(
                            hub.entry
                        ).items()
                        if device == coordinator.device_id
                    )
                elif hub is self.main:
                    assert self._events_follow(
                        device_id,
                        online
                        and coordinator.last_update_success
                        and not coordinator.dropped,
                        _ring_announced(self.hass, hub.root, coordinator),
                    )
        for own in self.own.values():
            if not own.loaded:
                assert not any(self._shown(own.entry).values())
                continue
            root = own.root
            shown = _own_entities(self.hass, own.entry, root.device_id, own.key)
            direct = self._direct(own)
            announced = _ring_announced(self.hass, root, root)
            assert shown == {
                provided: direct[provided]
                and (
                    root.last_update_success
                    or (provided == (EVENT_DOMAIN, RING) and announced is not None)
                )
                for provided in shown
            }

    def _shown(self, entry: ConfigEntry) -> dict[tuple[str, str | None], bool]:
        """Return whether each entity of an entry that shows a state is available.

        An entity is given by its entity id and its registry device.
        """
        return {
            (entity.entity_id, entity.device_id): state.state != STATE_UNAVAILABLE
            for entity in er.async_entries_for_config_entry(
                er.async_get(self.hass), entry.entry_id
            )
            if (state := self.hass.states.get(entity.entity_id)) is not None
        }

    def _events_follow(
        self, device_id: str, available: bool, announced: str | None = None
    ) -> bool:
        """Tell whether the event entities of a child that show a state are as told.

        The one whose ring is announced is available either way.
        """
        return all(
            (state.state != STATE_UNAVAILABLE) is (available or entity_id == announced)
            for entity_id in self._event_entity_ids(device_id)
            if (state := self.hass.states.get(entity_id)) is not None
        )

    def _check_relays(self) -> None:
        """Check that the hub sent nothing to a camera an entry of its own owns.

        Its device belonged to that entry before and after the step, and
        never moved meanwhile: the hub then only reads its own lists. A
        camera listed apart is sent nothing either.
        """
        relayed = {
            as_object(as_object(request["params"]).get("childControl")).get("device_id")
            for request in self.fake.relays()
            if self.fake.dialect is TapoKasaDialect.CAMERA
        }
        for product in self._cameras():
            if (device := self._device(product)) is None:
                continue
            if (
                self.owned.get(device.id) == device.config_entry_id
                and device.config_entry_id in self.own
                and device.id not in self.transferred
            ):
                assert relayed.isdisjoint(
                    device_id
                    for device_id, known in self.products.items()
                    if known == product
                )

    def _check_issues(self) -> None:
        """Check that only the owner of a camera raises an issue about its memory card.

        The issue of a hub is the one of the coordinator that stands for the
        camera, or the one its earlier setup left while none does yet.
        """
        lawful: set[str] = set()
        for product in self._cameras():
            if (device := self._device(product)) is None:
                continue
            if (own := self.own.get(str(device.config_entry_id))) is not None:
                lawful.add(entry_scope(own.entry.entry_id))
            for hub in self._hubs():
                if hub.entry.entry_id == device.config_entry_id:
                    lawful |= {
                        coordinator.scope
                        for coordinator in (
                            hub.coordinators().values() if hub.loaded else ()
                        )
                        if coordinator.device_id == device.id
                    } or {
                        entry_scope(hub.entry.entry_id, device_id)
                        for device_id in linked_ids(hub.key, device)
                    }
        assert {
            identifier
            for domain, identifier in ir.async_get(self.hass).issues
            if domain == DOMAIN and identifier.startswith(f"{TapoKasaIssue.SD_CARD}_")
        } <= {issue_id(TapoKasaIssue.SD_CARD, scope) for scope in lawful}

    def one_request_at_a_time(self) -> None:
        """Check that no two requests were ever on the wire of a device at the same time."""
        assert max(self.most_in_flight.values(), default=0) <= 1


@pytest.fixture(name="remove_by_hand")
async def remove_by_hand_fixture(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_admin_user: MockUser,
) -> Removal:
    """Return the removal of a registry device by hand, as the device page asks for it.

    The websocket command of the page asks the entry that owns the device.
    Each removal connects with an access token made at that time, so that
    the time the histories move on never makes the token expire.
    """
    assert await async_setup_component(hass, "config", {})
    (refresh_token,) = hass_admin_user.refresh_tokens.values()

    async def async_remove(device_id: str) -> JsonObject:
        """Ask Home Assistant to remove a registry device, returning its answer."""
        client = await hass_ws_client(
            hass, hass.auth.async_create_access_token(refresh_token)
        )
        await client.send_json_auto_id(
            {"type": "config/device_registry/remove", "device_id": device_id}
        )
        answer: JsonObject = await client.receive_json()
        await client.close()
        return answer

    return async_remove


def _run_at_once[*Ts, T](
    loop: asyncio.AbstractEventLoop,
    _executor: object,
    function: Callable[[*Ts], T],
    *args: *Ts,
) -> asyncio.Future[T]:
    """Run a function an event loop would hand to a thread, and return its outcome."""
    future: asyncio.Future[T] = loop.create_future()
    try:
        future.set_result(function(*args))
    except Exception as err:  # noqa: BLE001
        future.set_exception(err)
    return future


@pytest.fixture(name="bench")
def bench_fixture(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    hass_storage: dict[str, Any],
    fixture_name: str,
    remove_by_hand: Removal,
    entity_registry_enabled_by_default: None,
) -> Generator[Bench]:
    """Return what the histories of a test run on, at the time of the hub.

    The event loop leaves its debug mode, which keeps the stack of every
    callback it schedules: it takes half of the time of a history, and the
    tests of the integration run in that mode already. Hypothesis measures
    the time it shrinks a failing history for on the real clock, read from
    the module that keeps it, since the freezer replaces it in every other
    one: the time a history moves on would end that search at once. It also
    needs the same steps to always lead to the same state, hence the timers
    due at the same time run in the order they were set, and no thread
    decides which of two entries goes first: what threads would run, such as
    the preparation of a record to store, runs on the event loop.
    """
    freezer.move_to(datetime.fromtimestamp(HUB_TIME, UTC))
    hass.loop.set_debug(False)
    with (
        patch(
            "hypothesis.internal.conjecture.engine.time",
            SimpleNamespace(
                monotonic=clock.real_monotonic, perf_counter=clock.real_perf_counter
            ),
        ),
        patch(f"custom_components.{DOMAIN}._PLATFORMS", PLATFORMS),
        patch.object(network, "async_get_adapters", AsyncMock(return_value=[ADAPTER])),
        patch.object(hass.loop, "run_in_executor", partial(_run_at_once, hass.loop)),
    ):
        yield Bench(
            hass,
            aioclient_mock,
            freezer,
            hass_storage,
            fixture_name,
            remove_by_hand,
            hass.loop.run_until_complete(
                _async_references(hass, aioclient_mock, freezer, fixture_name)
            ),
        )


@pytest.mark.hypothesis
@pytest.mark.long
@pytest.mark.timeout(MACHINE_TIMEOUT)
@pytest.mark.parametrize("fixture_name", HUBS)
def test_random_histories_of_a_hub_entry(bench: Bench) -> None:
    """Test the config entry of a hub over random histories of the hub and its user.

    The test is synchronous, so that the machine drives the event loop of
    Home Assistant between its steps.
    """
    run_state_machine_as_test(
        partial(HubEntryMachine, bench), settings=settings(stateful_step_count=STEPS)
    )


# History written by hand, for a camera of the hub, whose own entry knows it by
# its identifier or by its MAC address. It gives control back after each step,
# so that every promise is checked there as after each step of a random one.
type History = Callable[[HubEntryMachine, str, bool], Iterator[object]]


def _own_id(machine: HubEntryMachine) -> str:
    """Return the id of the only entry of its own of a history."""
    (entry_id,) = machine.own
    return entry_id


def _own_added_to_an_unlisted_camera(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Hold a camera the hub does not list on the connection of its entry.

    The hub answers the list of the camera not in full while its entry is
    reloaded: the client connected anew keeps no child from that list, and
    the camera is known by the registry device the earlier connection left.
    """
    if camera in machine.main.entries_apart():
        yield machine.misreport_apart(machine.main, Apart.CUT)
    else:
        yield machine.truncate("missing")
    yield machine.reload(machine.main)
    assert camera not in machine.main.children()
    assert camera in machine._registered()
    yield machine.add_own(camera, by_id)
    assert camera not in machine._registered()


def _own_removed(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Add an entry of its own, then remove it."""
    yield machine.add_own(camera, by_id)
    yield machine.change_own((_own_id(machine), Change.REMOVE))


def _own_disabled_then_unlisted(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Disable an entry of its own while the hub stops listing its camera."""
    yield machine.add_own(camera, by_id)
    yield machine.change_own((_own_id(machine), Change.DISABLE))
    yield machine.vanish(camera)
    yield machine.settle()
    yield machine.change_own((_own_id(machine), Change.ENABLE))
    yield machine.change_own((_own_id(machine), Change.REMOVE))


def _relayed_then_removed_once_unlisted(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Remove the disabled entry of a camera its hub relayed, then lists no more.

    The device leaves the registry with its entry, and the entities the hub
    has on it, which the disabled device kept so, leave without any reload of
    the hub.
    """
    yield machine.add_own(camera, by_id)
    yield machine.own_reach(_own_id(machine), reachable=False, noticed=True)
    yield machine.vanish(camera)
    yield machine.settle()
    yield machine.change_own((_own_id(machine), Change.DISABLE))
    yield machine.change_own((_own_id(machine), Change.REMOVE))
    yield machine._advance(ENABLE_DELAY)


def _device_deleted_while_the_hub_is_disabled(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Remove the entry that owns a camera of a disabled hub, which then lists it again.

    The hub still waits for what an earlier entry of the camera provided, and
    did not get since: those entities join the new device of the camera at
    once, with the ones the hub provides.
    """
    yield machine.add_own(camera, by_id)
    yield machine.settle()
    yield machine.change_own((_own_id(machine), Change.REMOVE))
    yield machine.add_own(camera, by_id, reachable=False)
    yield machine.vanish(camera)
    yield machine.settle()
    yield machine.change_hub((machine.main, Change.DISABLE))
    yield machine.change_own((_own_id(machine), Change.REMOVE))
    yield machine.come_back(camera)
    yield machine.change_hub((machine.main, Change.ENABLE))
    yield machine.settle()


def _restarted_in_every_order(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Restart Home Assistant in every order, the camera within reach, then not."""
    yield machine.add_own(camera, by_id)
    for order in Order:
        yield machine._restart(order, ())
    yield machine.own_reach(_own_id(machine), reachable=False, noticed=True)
    for order in Order:
        yield machine._restart(order, ())


def _hub_disabled(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Disable the hub, whose cameras stay with their entries, then enable it."""
    yield machine.add_own(camera, by_id)
    yield machine.change_hub((machine.main, Change.DISABLE))
    yield machine.remove_by_hand(camera)
    yield machine.change_own((_own_id(machine), Change.DISABLE))
    yield machine.change_hub((machine.main, Change.ENABLE))


def _hub_added_again(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Remove the hub of a camera with an entry of its own, then add it again."""
    yield machine.add_own(camera, by_id)
    yield machine.change_hub((machine.main, Change.REMOVE))
    yield machine.change_hub((machine.main, Change.ENABLE))
    yield machine.settle()


def _hub_removed_once_paired_again(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Remove the hub that owns a camera paired again, then add the hub again.

    The entry of the camera, which cannot reach it, knows it by the
    identifier it had before: only the registry device tells that the hub
    lists that same camera, so that it goes to the entry with the hub.
    """
    yield machine.add_own(camera, by_id)
    yield machine.own_reach(_own_id(machine), reachable=False, noticed=True)
    yield machine.pair_again(camera)
    for _ in range(CHILD_REMOVAL_LISTS + 1):
        yield machine.tick(1)
    yield machine.change_hub((machine.main, Change.REMOVE))
    assert (device := machine._device(camera)) is not None
    assert device.config_entry_id == _own_id(machine)
    yield machine.change_hub((machine.main, Change.ENABLE))
    yield machine.settle()


def _deleted_while_its_entry_waits(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Ask to delete the device a hub owns in place of an entry that never connected.

    The hub starts again with a list of the camera it answers not in full, so
    that it has no coordinator for it: only the entry stands for the device,
    then keeps doing so while it is disabled and no list holds the camera.
    """
    yield machine.add_own(camera, by_id, reachable=False)
    if camera in machine.main.entries_apart():
        yield machine.misreport_apart(machine.main, Apart.CUT)
    else:
        yield machine.truncate("missing")
    yield machine._restart(Order.OWN_FIRST, ())
    assert camera not in machine.main.coordinators()
    yield machine.remove_by_hand(camera)
    yield machine.change_own((_own_id(machine), Change.DISABLE))
    yield machine.vanish(camera)
    yield machine.settle()
    yield machine.remove_by_hand(camera)
    assert machine._device(camera) is not None


def _deleted_while_a_child_is_listed_twice(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Ask to delete the device of a camera while the child list repeats a child.

    The hub pairs one more device than its first page holds, and lists one of
    them twice, so that the camera of an entry that never connected is missed
    by lists that look complete.
    """
    yield machine.resize(7)
    if machine.template is not None:
        yield machine.pair(driven=False)
    yield machine.add_own(camera, by_id, reachable=False)
    yield machine.truncate("duplicate")
    for _ in range(MOST_INTERVALS):
        yield machine.tick(1)
        yield machine.remove_by_hand(camera)


def _let_go_while_its_entry_waits(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Let the hub let a camera go long before the next attempt of its own entry.

    The attempts of an entry that never connected are ten minutes apart by
    then, and the next one adds the MAC address of the entry to the device.
    """
    yield machine.add_own(camera, by_id, reachable=False)
    for _ in range(SILENT_INTERVALS):
        yield machine.tick(1)
    yield machine.vanish(camera)
    yield machine.settle()


def _own_added_once_unpaired(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Set a camera the hub let go up on its own, remove it, then pair it again."""
    yield machine.vanish(camera)
    yield machine.settle()
    yield machine.add_own(camera, by_id)
    yield machine.change_own((_own_id(machine), Change.REMOVE))
    yield machine.come_back(camera)
    yield machine.settle()
    yield machine.pair_again(camera)


def _paired_again_while_kept(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Pair a camera again while the client keeps it, then lose the camera.

    Its own entry knows the camera by the identifier it had before, so that
    only the registry device tells that the hub lists and relays it.
    """
    yield machine.add_own(camera, by_id)
    yield machine.pair_again(camera)
    for _ in range(CHILD_REMOVAL_LISTS + 1):
        yield machine.tick(1)
    yield machine.own_reach(_own_id(machine), reachable=False, noticed=True)
    yield machine.reload(machine.main)
    for order in Order:
        yield machine._restart(order, ())
    yield machine.wait()


def _renamed_before_both_entries_go(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Rename a camera, then remove its two entries and add the hub again.

    The entry of a camera may know it by another MAC address than the one its
    hub lists: its entities then change unique id as the entry takes them.
    """
    yield machine.rename(machine.products[camera])
    yield machine.add_own(camera, by_id)
    yield machine.change_hub((machine.main, Change.REMOVE))
    yield machine.change_own((_own_id(machine), Change.REMOVE))
    yield machine.change_hub((machine.main, Change.ENABLE))
    yield machine.settle()


def _own_removed_before_the_hub_reads(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Remove the entry of a camera, then reload the hub before it reads the camera.

    The entities of the entry removed that the hub does not provide stay with
    the hub, whichever key they are built on.
    """
    yield machine.add_own(camera, by_id)
    yield machine.change_own((_own_id(machine), Change.REMOVE))
    yield machine.reload(machine.main)
    yield machine.settle()


def _worn_card_of_a_camera_paired_again(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Pair a camera with a worn memory card again just before a restart."""
    yield machine.wear_card(camera)
    yield machine.settle()
    yield machine.pair_again(camera)
    yield machine._restart(Order.HUB_FIRST, ())


def _worn_card_of_a_camera_taken(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Give a camera with a worn memory card to its own entry while the hub is disabled."""
    yield machine.wear_card(camera)
    yield machine.settle()
    yield machine.change_hub((machine.main, Change.DISABLE))
    yield machine.add_own(camera, by_id)
    yield machine.change_hub((machine.main, Change.ENABLE))


def _listed_otherwise_while_disabled(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Move a camera from one list of the hub to the other while it is disabled.

    The entities the hub adds for a camera depend on the list it is in.
    """
    for _ in range(2):
        yield machine.change_hub((machine.main, Change.DISABLE))
        yield machine.move(camera)
        yield machine.change_hub((machine.main, Change.ENABLE))
        yield machine.settle()


def _paired_again_in_the_other_list(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Pair a camera again in the other list while the list it leaves comes cut short.

    Nothing then tells whether the hub still lists the earlier identifier,
    under which the latest complete list held the camera.
    """
    if camera in machine.main.entries_apart():
        yield machine.misreport_apart(machine.main, Apart.CUT)
    else:
        yield machine.truncate("missing")
    machine.move(machine.pair_again(camera))
    yield machine.tick(1)
    yield machine.settle()


def _paired_again_twice(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Pair a camera again twice, the second time in the other list.

    The client just dropped the first identifier, and the camera, which waited
    for that under the second one, has no coordinator yet when the hub lists
    it under the third one: the list that held the second one comes cut short,
    so that nothing tells whether the hub still lists it.
    """
    apart = camera in machine.main.entries_apart()
    second = machine.pair_again(camera)
    while camera in machine.main.children():
        yield machine.tick(1)
    assert machine.main.root.listing.waiting == {second}
    machine.move(machine.pair_again(camera))
    if apart:
        yield machine.misreport_apart(machine.main, Apart.CUT)
    else:
        yield machine.truncate("missing")
    yield machine.tick(1)
    yield machine.settle()


def _paired_again_until_a_list_is_given_up(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Pair a camera again and move it to the other list, then fail the list apart.

    The read of the cameras listed apart fails so often in a row that the
    client gives it up: its latest answer leaves the snapshot, and nothing
    tells any more whether the hub still lists a camera in that list.
    """
    paired = machine.pair_again(camera)
    yield machine.tick(1)
    machine.move(paired)
    yield machine.misreport_apart(machine.main, Apart.FAILED)
    while (
        catalog.child_ids(machine.main.root.device.snapshot, general=True) is not None
    ):
        yield machine.wait()
    yield machine.tick(1)
    yield machine.settle()


def _relayed_then_back_on_the_network(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Pair the camera of an entry with the hub, then give it back to the network.

    The hub shows the camera while its own entry cannot reach it, across a
    restart in every order, a reload of the hub and the attempts of the
    entry, which takes the camera back once it answers.
    """
    yield machine.add_own(camera, by_id)
    entry_id = _own_id(machine)
    yield machine.relay(entry_id, relayed=True, noticed=True)
    for order in Order:
        yield machine._restart(order, ())
    yield machine.reload(machine.main)
    yield machine.wait()
    yield machine.relay(entry_id, relayed=False, noticed=True)
    yield machine.settle()


def _listed_by_two_hubs(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """List a camera with an entry of its own by two hubs, then remove one of them."""
    yield machine.add_second_hub(shared=True)
    yield machine.add_own(camera, by_id)
    yield machine.vanish(camera)
    yield machine.settle()
    yield machine.come_back(camera)
    yield machine._restart(Order.LATE_HUB, ())
    yield machine.change_own((_own_id(machine), Change.REMOVE))
    yield machine.change_hub((machine.main, Change.REMOVE))
    yield machine.settle()


def _taken_by_a_hub_then_removed(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Let a second hub take a camera the first one misses once, then remove it.

    The first hub keeps standing for the camera meanwhile, and lists it again.
    """
    yield machine.add_second_hub(shared=True)
    assert (second := machine.second) is not None
    yield machine.vanish(camera)
    for hub in (machine.main, second):
        machine._run(hub.root.async_refresh())
        yield machine._finish()
    assert (device := machine._device(camera)) is not None
    assert device.config_entry_id == second.entry.entry_id
    assert camera in machine.main.coordinators()
    yield machine.change_hub((second, Change.REMOVE))
    yield machine.come_back(camera)
    yield machine.settle()


def _take_then_stop_listing(
    machine: HubEntryMachine, second: Hub, camera: str
) -> Iterator[object]:
    """Let a second hub take a camera just paired again, then list it no longer.

    The first hub waits for the end of the earlier listing, so that it does
    not show the camera, yet keeps the coordinator under its key: the second
    one takes the camera before it can have a coordinator for it, and starts
    again before its next refresh, when no hub lists the camera any more.
    """
    for hub in (machine.main, second):
        machine._run(hub.root.async_refresh())
        yield machine._finish()
    assert (device := machine._device(camera)) is not None
    assert device.config_entry_id == second.entry.entry_id
    assert second.coordinators().keys().isdisjoint({camera, machine.current[camera]})
    yield machine.share(camera)
    yield machine.vanish(machine.current[camera])
    yield machine.reload(second)
    yield machine.settle()


def _taken_by_a_hub_that_stops_listing_it(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Let a second hub take a camera it never showed, then list it no longer."""
    yield machine.add_second_hub(shared=True)
    assert (second := machine.second) is not None
    yield machine.pair_again(camera)
    yield from _take_then_stop_listing(machine, second, camera)


def _taken_again_by_a_hub_that_stops_listing_it(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Let a second hub take a camera it showed before, then list it no longer.

    The hub recorded the camera under its earlier identifier, with the key it
    takes the camera under when it lists it under the new one.
    """
    yield machine.add_second_hub(shared=True)
    assert (second := machine.second) is not None
    yield machine.change_hub((machine.main, Change.DISABLE))
    yield machine.change_hub((machine.main, Change.ENABLE))
    assert camera in second.coordinators()
    yield machine.share(camera)
    yield machine.settle()
    assert camera in machine.main.coordinators()
    yield machine.pair_again(camera)
    yield machine.share(camera)
    yield from _take_then_stop_listing(machine, second, camera)


def _taken_by_a_hub_from_its_own_entry(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Remove a hub that took a camera from its own entry while another tells of it.

    The device goes back to the entry of the camera, with what the hub left
    tells of it.
    """
    yield machine.add_second_hub(shared=True)
    assert (second := machine.second) is not None
    yield machine.change_hub((machine.main, Change.DISABLE))
    yield machine.change_hub((machine.main, Change.ENABLE))
    yield machine.share(camera)
    yield machine.add_own(camera, by_id, reachable=False)
    yield machine.relay(_own_id(machine), relayed=True, noticed=True)
    assert (device := machine._device(camera)) is not None
    assert device.config_entry_id == machine.main.entry.entry_id
    assert camera in second.coordinators()
    yield machine.change_hub((machine.main, Change.REMOVE))
    yield machine.settle()


def _leave_a_disabled_hub(
    machine: HubEntryMachine, second: Hub, camera: str, by_id: bool
) -> Iterator[object]:
    """Let the first hub relay a camera whose entities the second one left.

    The second hub alone listed the camera of an entry, then the user
    disabled both, and the camera was paired with the first hub, which owns
    its device from then on.
    """
    yield machine.vanish(camera)
    yield machine.settle()
    assert camera in second.coordinators()
    yield machine.add_own(camera, by_id)
    yield machine.change_hub((second, Change.DISABLE))
    yield machine.change_own((_own_id(machine), Change.DISABLE))
    yield machine.relay(_own_id(machine), relayed=True, noticed=True)
    assert (device := machine._device(camera)) is not None
    assert device.config_entry_id == machine.main.entry.entry_id
    assert second.entry.entry_id in machine._provided(device)


def _left_by_two_hubs(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Enable a hub again once neither it nor the one that took its camera lists it."""
    yield machine.add_second_hub(shared=True)
    assert (second := machine.second) is not None
    yield from _leave_a_disabled_hub(machine, second, camera, by_id)
    yield machine.relay(_own_id(machine), relayed=False, noticed=True)
    yield machine.settle()
    yield machine.share(camera)
    yield machine.change_hub((second, Change.ENABLE))
    yield machine.settle()


def _removed_while_a_hub_is_disabled(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Enable a hub again once the other hub gave its camera back to its disabled entry."""
    yield machine.add_second_hub(shared=True)
    assert (second := machine.second) is not None
    yield from _leave_a_disabled_hub(machine, second, camera, by_id)
    yield machine.change_hub((machine.main, Change.REMOVE))
    assert (device := machine._device(camera)) is not None
    assert device.config_entry_id == _own_id(machine)
    yield machine.share(camera)
    yield machine.change_hub((second, Change.ENABLE))
    yield machine.settle()


def _relayed_by_a_hub_while_another_restarts(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Pair a camera a second hub tells of with the first one, then start them again.

    The first hub starts before the second one, and takes the link of the
    camera of an entry, for which the second one added entities before.
    """
    yield machine.add_second_hub(shared=True)
    assert (second := machine.second) is not None
    yield machine.vanish(camera)
    yield machine.settle()
    yield machine.add_own(camera, by_id)
    yield machine.settle()
    assert (device := machine._device(camera)) is not None
    assert second.entry.entry_id in machine._provided(device)
    machine._join_child_list(machine.vanished_apart.pop(camera))
    yield machine._restart(Order.OWN_FIRST, ())
    yield machine.settle()
    assert (device := machine._device(camera)) is not None
    assert device.via_device_id == machine.main.root.device_id


def _link_taken_back(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Let two hubs take the link of a camera from each other, neither lists in full."""
    yield machine.add_own(camera, by_id, reachable=False)
    yield machine.lose_connection()
    yield machine.lose_connection()
    yield machine.add_second_hub(shared=True)
    assert (second := machine.second) is not None
    yield machine.reload(machine.main)
    yield machine.settle()
    yield machine.misreport_apart(second, Apart.CUT)
    yield machine.wait()


def _left_to_a_hub_that_stops_listing_it(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Leave a camera to a second hub that stops listing it before it stands for it.

    The first hub, whose list comes cut short, takes the camera up again from
    the latest list it read in full, with every entity it added for it.
    """
    yield machine.add_second_hub(shared=True)
    assert (second := machine.second) is not None
    yield machine.misreport_apart(machine.main, Apart.CUT)
    yield machine.wait()
    yield machine.wait()
    assert camera in machine.main.root.listing.elsewhere
    assert camera not in second.coordinators()
    yield machine.share(camera)
    while camera not in machine.main.coordinators():
        yield machine.wait()


def _given_to_a_hub_while_paired_again(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Drop the earlier listing of a camera paired again while a second hub lists it.

    The entities stay with the first hub, which still lists the camera under
    its new identifier and stands for it once it starts again.
    """
    yield machine.pair_again(camera)
    yield machine.add_second_hub(shared=True)
    while camera in machine.main.coordinators():
        yield machine.tick(1)
    assert (device := machine._device(camera)) is not None
    assert machine._provided(device).keys() == {machine.main.entry.entry_id}
    yield machine.reload(machine.main)
    yield machine.settle()


def _relayed_before_the_hub_reads(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Reload a hub that took a camera from its own entry before it reads the camera.

    The second hub listed the camera apart until then: what it told of it
    goes to the first hub, which relays the camera and provides none of it.
    """
    yield machine.add_second_hub(shared=True)
    yield machine.vanish(camera)
    yield machine.settle()
    yield machine.add_own(camera, by_id)
    yield machine.settle()
    yield machine.share(camera)
    yield machine.relay(_own_id(machine), relayed=True, noticed=True)
    while not machine.main.inherits(camera):
        yield machine.tick(1)
    yield machine.reload(machine.main)
    yield machine.settle()


def _deleted_once_taken_by_a_hub(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Ask to delete the device of a camera a second hub just took.

    The first hub still keeps a coordinator under the key of the camera, paired
    again since, so that the second one has none for it yet.
    """
    paired = machine.pair_again(camera)
    yield machine.wait()
    yield machine.add_second_hub(shared=True)
    yield machine.remove_by_hand(paired)
    assert machine._device(camera) is not None


def _moved_while_its_entry_waits(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Move a camera to the other list of the hub while its own entry waits for it.

    What the hub relayed for the camera waits for that entry too.
    """
    yield machine.add_own(camera, by_id, reachable=False)
    yield machine.move(camera)
    yield machine.settle()
    yield machine.reload(machine.main)
    yield machine.settle()
    yield machine.own_reach(_own_id(machine), reachable=True, noticed=True)
    yield machine.settle()


def _paired_again_until_let_go(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Pair a camera again until the hub lets its earlier identifier go.

    The same relay lets the camera go under that identifier and stands for it
    under the new one, which provides the same entities.
    """
    machine.pair_again(machine.products[camera])
    for _ in range(CHILD_REMOVAL_LISTS):
        yield machine.wait()
    yield machine.settle()


def _moved_then_unlisted_over_a_restart(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Unlist a camera asleep over a restart, which another hub lists as well.

    The hub that moved the camera to its child list, where nothing was read of
    it, still holds what it told of the camera in the other one. The second
    hub takes that over once Home Assistant started again.
    """
    yield machine.add_second_hub(shared=True)
    yield machine.move(camera)
    yield machine.settle()
    yield machine.vanish(camera)
    yield machine._restart(Order.OWN_FIRST, ())
    yield machine.settle()


def _let_go_while_another_hub_misreads(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Unpair a camera from a hub while the other one that lists it answers cut short.

    Nothing tells that the other hub lists the camera when the first one lets
    it go: its entities come back once the other hub answers in full.
    """
    yield machine.misreport_apart(machine.main, Apart.CUT)
    yield machine.tick(1)
    yield machine.add_second_hub(shared=True)
    yield machine.share(machine.products[camera])
    yield machine.wait()
    yield machine.reload(machine.main)
    yield machine.tick(1)
    yield machine.settle()


def _moved_then_taken_by_a_hub(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Move a camera to the list another hub takes it from just before a restart.

    That hub holds what the first one relayed of the camera until it has read
    it, which it does once Home Assistant started again.
    """
    yield machine.move(camera)
    yield machine.wait()
    yield machine.add_second_hub(shared=True)
    yield machine._restart(Order.TOGETHER, ())
    yield machine.settle()


def _moved_then_left_to_another_hub(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Remove the entry of a moved camera, whose hub then leaves it to another one.

    What that entry gave the first hub, under a name the first hub does not
    know the camera by, goes on to the other one.
    """
    yield machine.move(camera)
    yield machine.add_own(camera, by_id)
    yield machine.add_second_hub(shared=True)
    yield machine.change_own((_own_id(machine), Change.REMOVE))
    yield machine.settle()


def _moved_then_left_while_the_hub_is_disabled(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Let another hub take a moved camera, whose entry went, from a disabled hub.

    What that entry gave the disabled hub goes on to the other one as the
    entry of the hub is set up again.
    """
    yield machine.move(camera)
    yield machine.add_own(camera, by_id)
    yield machine.change_own((_own_id(machine), Change.REMOVE))
    yield machine.change_hub((machine.main, Change.DISABLE))
    yield machine.add_second_hub(shared=True)
    yield machine.change_hub((machine.main, Change.ENABLE))
    yield machine.settle()


def _paired_again_then_own_removed(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Pair a camera again, then remove its entry before its hub lets the former go."""
    product = machine.products[camera]
    yield machine.add_own(camera, by_id)
    yield machine.pair_again(product)
    yield machine.change_own((_own_id(machine), Change.REMOVE))
    yield machine.settle()


def _listed_by_another_hub_once_unlisted(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Pair a camera with another hub, which reads it just after its hub lets it go."""
    yield machine._restart(Order.OWN_FIRST, [camera])
    yield machine.wait()
    yield machine.add_second_hub(shared=False)
    yield machine.share(machine.products[camera])
    yield machine.settle()


def _left_to_a_hub_set_up_again(
    machine: HubEntryMachine, camera: str, by_id: bool
) -> Iterator[object]:
    """Leave a camera to a hub that stops listing it, then set that hub up again.

    The hub that lets the camera go gives what it told of it to the other one,
    which is set up again before it relays anything else.
    """
    yield machine.add_own(camera, by_id)
    yield machine.add_second_hub(shared=False)
    yield machine.settle()
    yield machine.share(machine.products[camera])
    yield machine.relay(_own_id(machine), relayed=False, noticed=True)
    yield machine.share(machine.products[camera])
    yield machine.tick(2)
    yield machine.reload(machine.second)
    yield machine.settle()


def _place(fixture_name: str, *, general: bool) -> ParameterSet:
    """Return the parameters of a test that play a history on a camera of a hub."""
    return pytest.param(
        fixture_name, general, id="listed_apart" if general else "child_list"
    )


def _play(bench: Bench, history: History, *, general: bool, by_id: bool) -> None:
    """Play a history written by hand on a camera of a list of the hub, step by step."""
    machine = HubEntryMachine(bench)
    try:
        machine.keeps_its_promises()
        listed = machine.main.entries_apart() if general else machine.main.entries()
        for _ in history(machine, min(listed.keys() & {*machine._cameras()}), by_id):
            machine.keeps_its_promises()
    finally:
        machine.teardown()


@pytest.mark.parametrize("by_id", [False, True], ids=["mac", "device_id"])
@pytest.mark.parametrize(
    ("fixture_name", "general"),
    [
        _place("hub_h200_sensors", general=False),
        _place("hub_h500_cameras", general=True),
    ],
)
@pytest.mark.parametrize(
    "history",
    [
        _own_added_to_an_unlisted_camera,
        _own_removed,
        _own_disabled_then_unlisted,
        _relayed_then_removed_once_unlisted,
        _device_deleted_while_the_hub_is_disabled,
        _restarted_in_every_order,
        _hub_disabled,
        _hub_added_again,
        _hub_removed_once_paired_again,
        _deleted_while_its_entry_waits,
        _deleted_while_a_child_is_listed_twice,
        _let_go_while_its_entry_waits,
        _own_added_once_unpaired,
        _paired_again_while_kept,
        _paired_again_then_own_removed,
        _renamed_before_both_entries_go,
        _own_removed_before_the_hub_reads,
        _worn_card_of_a_camera_paired_again,
        _worn_card_of_a_camera_taken,
    ],
)
def test_history_of_a_camera_with_its_own_entry(
    bench: Bench, history: History, general: bool, by_id: bool
) -> None:
    """Test the histories of a camera of either list, which few random ones play in a row.

    The hub relays for a camera of its child list, which it takes over while
    the entry of its own cannot reach it, and only lists the others.
    """
    _play(bench, history, general=general, by_id=by_id)


@pytest.mark.parametrize("by_id", [False, True], ids=["mac", "device_id"])
@pytest.mark.parametrize(
    ("fixture_name", "general"),
    [
        _place("hub_h500_cameras+hub_h200_sensors", general=False),
        _place("hub_h500_cameras+hub_h200_sensors", general=True),
    ],
)
@pytest.mark.parametrize(
    "history",
    [
        _listed_otherwise_while_disabled,
        _paired_again_in_the_other_list,
        _paired_again_twice,
        _paired_again_until_a_list_is_given_up,
        _relayed_then_back_on_the_network,
        _moved_while_its_entry_waits,
        _moved_then_taken_by_a_hub,
        _moved_then_left_to_another_hub,
        _moved_then_left_while_the_hub_is_disabled,
        _moved_then_unlisted_over_a_restart,
        _paired_again_until_let_go,
    ],
)
def test_history_of_a_camera_that_changes_lists(
    bench: Bench, history: History, general: bool, by_id: bool
) -> None:
    """Test the histories of a camera a hub with both lists moves from one to the other."""
    _play(bench, history, general=general, by_id=by_id)


@pytest.mark.parametrize("by_id", [False, True], ids=["mac", "device_id"])
@pytest.mark.parametrize("fixture_name", ["hub_h500_cameras+hub_h200_sensors"])
@pytest.mark.parametrize(
    "history",
    [
        _link_taken_back,
        _listed_by_two_hubs,
        _taken_by_a_hub_then_removed,
        _taken_by_a_hub_that_stops_listing_it,
        _taken_again_by_a_hub_that_stops_listing_it,
        _taken_by_a_hub_from_its_own_entry,
        _left_by_two_hubs,
        _removed_while_a_hub_is_disabled,
        _relayed_by_a_hub_while_another_restarts,
        _left_to_a_hub_that_stops_listing_it,
        _given_to_a_hub_while_paired_again,
        _relayed_before_the_hub_reads,
        _deleted_once_taken_by_a_hub,
        _let_go_while_another_hub_misreads,
        _listed_by_another_hub_once_unlisted,
        _left_to_a_hub_set_up_again,
    ],
)
def test_history_of_a_camera_of_two_hubs(
    bench: Bench, history: History, by_id: bool
) -> None:
    """Test the histories of a camera two hubs list, one of which links and shows it."""
    _play(bench, history, general=True, by_id=by_id)


@pytest.mark.parametrize("fixture_name", HUBS)
def test_requests_past_the_gate_are_seen_together(bench: Bench) -> None:
    """Test that the machine sees two requests on the wire at once when they skip the gate.

    Both are sent straight to the transport of the hub, as queries the gate
    of the connection let through together would be: the machine counts
    them on the wire at the same time, whatever the wire fake of the hub,
    and its check of one request at a time fails.
    """
    machine = HubEntryMachine(bench)
    try:
        machine._run(
            _async_send_twice(
                machine.runtime.device.protocol.transport.async_send,
                {"method": CHILD_LIST[machine.fake.dialect]},
            )
        )

        assert machine.most_in_flight[HOST] == 2
        with pytest.raises(AssertionError):
            machine.one_request_at_a_time()
        machine.most_in_flight.clear()
    finally:
        machine.teardown()


async def _async_reload_during_a_refresh(hub: Hub) -> None:
    """Reload the entry of a hub while a refresh nothing cancels has only begun.

    The refresh waits for its first turn on the connection until the entry
    closes it, so that the close comes between two of its queries.
    """
    root, closing = hub.root, asyncio.Event()
    protocol = root.device.protocol
    close = protocol.async_close

    async def _async_close() -> None:
        closing.set()
        await close()

    with patch.object(protocol, "async_close", _async_close):
        async with protocol.gate.async_hold(TapoKasaPriority.STATE):
            refresh = root.hass.async_create_task(root.async_refresh())
            reload = root.hass.async_create_task(
                root.hass.config_entries.async_reload(hub.entry.entry_id)
            )
            await closing.wait()
        await asyncio.gather(refresh, reload)
    assert hub.root is not root


@pytest.mark.parametrize("fixture_name", HUBS)
def test_reload_overtakes_a_refresh(bench: Bench) -> None:
    """Test that a refresh under way sends nothing more once its entry unloaded.

    Nothing cancels a refresh an entity or the user asked for: its next
    queries would meet those of the entry set up again on the wire.
    """
    machine = HubEntryMachine(bench)
    try:
        machine.reloadable[machine.main.entry.entry_id] = 1
        machine._run(_async_reload_during_a_refresh(machine.main))
        machine.keeps_its_promises()
    finally:
        machine.teardown()


def test_presses_are_handed_out_before_they_go_stale() -> None:
    """Test that the bound of a delivery stays below the age of a stale entry.

    The invariant that every press is handed out within the bound holds only
    while no such press can be dropped as stale, which few histories meet:
    the constants are compared here so that any change to them that breaks
    the bound fails at once.
    """
    assert DELIVERY_WINDOW.total_seconds() < EVENT_STALE_SECONDS
