"""Tests of the one registry device of each product, scenario by scenario.

A product a hub lists keeps one registry device whatever moves: its own
config entry added, disabled, enabled or removed, the hub disabled, removed
or added again, the product unpaired and paired again, under the same or
another identifier, two hubs listing it, Home Assistant restarted in any
order or stopped before it wrote one of its two registries, or both. Each
case of this module plays one scenario, named after what happens in it, from its
start state through its event, and checks what the scenario expects: the
entry that owns the device, the device id, the hub its device is linked to,
the entities each entry provides on it, their entity ids, and the records
and messages of the integration.

The hubs are the camera hub of the fixtures that lists two cameras apart
from its child list, whose cameras keep their own address on the network,
and the camera hub that relays a battery camera and a sub-GHz sensor in
its child list. A camera of either gets an entry of its own as the config
flow creates it, served at an address of its own that the case makes
reachable or not. A second camera hub, listing the same cameras with the
same MAC addresses, stands for a hub the user adds next to the first one or
replaces it with.

Every case ends with the invariants that hold after any scenario: one
registry device per product, found by its identifiers and its MAC address,
every unique id on it starting with the key of the product, no entity of
the domain without its device, and none of the records of a unique id
provided twice, of an entry reloaded because a disable changed, or of a
coordinator failing on another entry.
"""

import asyncio
from collections.abc import Awaitable, Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import timedelta
from enum import StrEnum
from functools import partial
from json import dumps, loads
import logging
from typing import Any, Final, NamedTuple
from unittest.mock import ANY, AsyncMock, patch

from aiohttp import ClientConnectionError
import custom_components.tapo_kasa as integration
from custom_components.tapo_kasa import (
    async_end_removals,
    async_remove_config_entry_device,
    media_player,
    placement,
)
from custom_components.tapo_kasa.client import (
    JsonObject,
    TapoKasaConnectionError,
    TapoKasaDevice,
    TapoKasaQuery,
    TapoKasaSnapshot,
    catalog,
)
from custom_components.tapo_kasa.const import (
    CHILD_REMOVAL_LISTS,
    DOMAIN,
    HUB_UPDATE_INTERVAL,
    UPDATE_INTERVAL,
)
from custom_components.tapo_kasa.coordinator import (
    TapoKasaConfigEntry,
    TapoKasaCoordinator,
    entry_key,
)
from custom_components.tapo_kasa.identity import link_identifier, mac_identifier
from custom_components.tapo_kasa.issues import entry_scope
from custom_components.tapo_kasa.media import TapoKasaMedia
from custom_components.tapo_kasa.placement import async_apply_placement
from custom_components.tapo_kasa.record import (
    TapoKasaRecord,
    async_load_record,
    async_remove_record,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_capture_events
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.homeassistant import DOMAIN as HOMEASSISTANT_DOMAIN
from homeassistant.components.media_player import MediaPlayerState
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.components.switch_as_x.const import (
    CONF_INVERT,
    CONF_TARGET_DOMAIN,
    DOMAIN as SWITCH_AS_X_DOMAIN,
)
from homeassistant.config_entries import (
    SOURCE_IGNORE,
    SOURCE_REAUTH,
    ConfigEntry,
    ConfigEntryDisabler,
    ConfigEntryState,
)
from homeassistant.const import (
    ATTR_RESTORED,
    CONF_DEVICE_ID,
    CONF_ENTITY_ID,
    CONF_HOST,
    CONF_PASSWORD,
    EVENT_STATE_CHANGED,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
)
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.json import json_bytes
from homeassistant.helpers.storage import Store
from homeassistant.setup import async_setup_component
from homeassistant.util.async_ import create_eager_task
from homeassistant.util.json import json_loads_object

from .conftest import (
    ENTRY_ID,
    GARDEN_APART,
    GENERAL_HUB,
    GIVE_UP_REFUSALS,
    HUB_CAMERA_ID,
    HUB_FIXTURE,
    HUB_SENSOR_ID,
    INTEGRATION_LOGGER,
    OWN_HOST,
    PORCH_APART,
    REFUSED,
    REQUEST_REFUSALS,
    TapoKasaOwnEntry,
    Wire,
    advance,
    async_add_own_entry,
    encryption_of,
    entry_data,
    flow_sources,
    forget_memory,
    identity,
    logged,
    own_camera,
    product_keys,
    setup_integration,
    wire_of,
)
from .fake_device import (
    CHILD_LIST,
    FakeDevice,
    fixture_content,
    general_entries,
    listed_entries,
)
from .test_coordinator import _card
from .test_event import DOORBELL_MODEL, _report_alarm
from .test_media_player import FakeFfmpeg, _play
from .wire_media import MediaWire
from .wire_passthrough import HOST, PassthroughWire
from .wire_ring import RingWire

# Platforms of the entries: the entities only a hub list provides are binary
# sensors, and the cameras, the hubs and the sub-GHz devices have switches
# and sensors of their own.
PLATFORMS: Final = [Platform.BINARY_SENSOR, Platform.SENSOR, Platform.SWITCH]

# Keys of the descriptions only a hub list provides, which the unique ids of
# those entities end with.
HUB_ONLY: Final = frozenset({"hub_recording", "continuous_recording", "backup_wifi"})

# Second camera hub of the model of the first: its entry, its address and the
# MAC address it reports, its lists those of the first hub.
SECOND_ENTRY_ID: Final = "01KTAPOKASATESTENTRY000003"
SECOND_HOST: Final = "192.0.2.45"
SECOND_MAC: Final = "02-00-00-00-53-45"
SECOND_TITLE: Final = "Stair base"

# Identifier under which a hub lists a camera paired with it again, or another
# camera with the MAC address of the first, or that a camera reports once reset.
OTHER_ID: Final = "0E" * 20

# Entry the config flow creates for the first hub added again.
AGAIN_ENTRY_ID: Final = "01KTAPOKASATESTENTRY000004"

# MAC address no device of the fixtures has.
SPARE_MAC: Final = "00-00-5E-00-53-7E"

# Firmware version a device reports once updated.
NEW_FIRMWARE: Final = "9.9.9 Build 261222 Rel.12345"

# Step of the time in the scenarios of an outage, short enough for every
# failure to extend the outage, long enough for a setup tried again to run.
OUTAGE_STEP: Final = timedelta(minutes=10)

# Step of the time between the setups an entry tries again in the scenarios
# where a hub relays its camera, three of which outlast the outage after
# which the device of an entry counts as out of reach.
RETRY_STEP: Final = timedelta(minutes=50)

# Steps of OUTAGE_STEP after which an outage raises its repair issue.
OUTAGE_STEPS: Final = 13

# Seconds a scenario waits at most for the setup of a hub to reach the step
# it holds, which runs without any wait of its own once its imports are done.
HOLD_LIMIT: Final = 10

# Refreshes of a hub after which its client lets a device go that a complete
# list no longer holds, with one more for the relay that follows.
LETTING_GO: Final = CHILD_REMOVAL_LISTS + 1

# Logger of the websocket commands, which logs the deletions Home Assistant
# refuses.
WEBSOCKET_LOGGER: Final = "homeassistant.components.websocket_api"

# Start of the message by which Home Assistant names the entries it reloads
# for the entities enabled in the registry.
RELOADED_FOR_ENTITIES: Final = (
    "Reloading configuration entries because disabled_by changed in entity registry"
)

# Records no scenario may leave in the log: a unique id provided twice, an
# entry reloaded because a disable changed, a coordinator that failed on an
# entry not set up yet.
FORBIDDEN_RECORDS: Final = (
    "does not generate unique IDs",
    RELOADED_FOR_ENTITIES,
    "Unexpected error fetching",
    "AttributeError",
)

# Messages the device model logs at info level, by what they tell.
HANDED_TO_OWN: Final = (
    "Handing {product} to its own entry, {hub} keeps adding what it lists of it"
)
TAKEN_BACK: Final = "Taking {product} back from its own entry, {hub} lists it"
HANDED_BACK: Final = "Handing {product} back to {hub}, which lists it"
GIVEN_BACK: Final = "Handing {product} back to its own entry, {own}"
LET_GO: Final = "Letting {product} go, which {hub} no longer lists"
LEAVING: Final = "Leaving {product} to another hub, which already shows it"
SHOWING: Final = "Showing {product}, which no other hub shows any more"
SET_UP_AGAIN: Final = "Setting {product} up again, which {hub} now lists another way"
LEFT_MEANWHILE: Final = "Setting {product} up again, whose device left {hub} meanwhile"
WAITING: Final = "Showing {product} again once {hub} drops its earlier listing"

# Registries of Home Assistant with what it stored of each at some moment.
type Stored = Sequence[tuple[dr.DeviceRegistry | er.EntityRegistry, JsonObject]]


class Order(StrEnum):
    """Order in which Home Assistant sets the entries up at a start."""

    OWN_FIRST = "own_first"
    HUBS_FIRST = "hubs_first"
    TOGETHER = "together"


class Picture(NamedTuple):
    """What the registries hold of a product at one moment.

    The device is the one registry device of the product, the owner the
    config entry it belongs to and the via the config entry whose root
    device it is linked to, if any. The entities are given by the config
    entry that provides them, each by the key of its description, the
    unique id without the key of the product, and the entity ids by unique
    id, for every registry entity of the product, on its device or not.
    """

    device: str
    owner: str
    via: str | None
    provided: dict[str, frozenset[str]]
    entity_ids: dict[str, str]


@dataclass(kw_only=True, slots=True)
class Hub:
    """Config entry of a hub, with the simulated hub behind it."""

    fake: FakeDevice
    wire: Wire
    entry: MockConfigEntry
    keys: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Note the key of each product the hub lists at the start."""
        self.keys |= product_keys(self.fake)

    @property
    def key(self) -> str:
        """Return the key of the hub, the unique id of its entry."""
        return entry_key(self.entry)


@dataclass(kw_only=True, slots=True)
class World:
    """Home Assistant with the hubs and the entries of their own of one scenario."""

    hass: HomeAssistant
    aioclient_mock: AiohttpClientMocker
    freezer: FrozenDateTimeFactory
    caplog: pytest.LogCaptureFixture
    hass_ws_client: WebSocketGenerator
    hub: Hub
    listing: FakeDevice
    hubs: list[Hub] = field(default_factory=list)
    owns: dict[str, TapoKasaOwnEntry] = field(default_factory=dict)
    events: list[Event[dr.EventDeviceRegistryUpdatedData]] = field(default_factory=list)
    entity_events: list[Event[er.EventEntityRegistryUpdatedData]] = field(
        default_factory=list
    )
    held: asyncio.Event | None = None
    pending: list[asyncio.Future[None]] = field(default_factory=list)
    seen: int = 0
    warned: list[str] = field(default_factory=list)

    def key(self, device_id: str, hub: Hub | None = None) -> str:
        """Return the key a hub keys a product it lists by."""
        return (hub or self.hub).keys[device_id]

    def link(self, device_id: str, hub: Hub | None = None) -> str:
        """Return the link identifier of a product under a hub."""
        return link_identifier((hub or self.hub).key, device_id)

    def identifiers(self, device_id: str) -> set[tuple[str, str]]:
        """Return the identifiers by which any hub of the scenario knows a product."""
        return {
            (DOMAIN, identifier)
            for hub in self.hubs
            if device_id in hub.keys
            for identifier in (self.key(device_id, hub), self.link(device_id, hub))
        } | {
            (DOMAIN, entry_key(own.entry))
            for listed, own in self.owns.items()
            if listed == device_id
        }

    def devices(self, device_id: str) -> list[dr.DeviceEntry]:
        """Return the registry devices of a product, by identifiers and MAC address."""
        key = self.key(device_id)
        return dr.async_get(self.hass).async_get_devices(
            identifiers=self.identifiers(device_id),
            connections=set() if "_" in key else {(dr.CONNECTION_NETWORK_MAC, key)},
        )

    def device(self, device_id: str) -> dr.DeviceEntry:
        """Return the one registry device of a product."""
        (device,) = self.devices(device_id)
        return device

    def picture(self, device_id: str) -> Picture:
        """Return what the registries hold of a product now."""
        device = self.device(device_id)
        devices = dr.async_get(self.hass)
        entities = er.async_get(self.hass)
        keys = sorted(
            (value for domain, value in device.identifiers if domain == DOMAIN),
            key=len,
            reverse=True,
        )
        provided: dict[str, set[str]] = {}
        for entity in er.async_entries_for_device(
            entities, device.id, include_disabled_entities=True
        ):
            if entity.platform != DOMAIN:
                continue
            key = next(key for key in keys if entity.unique_id.startswith(f"{key}_"))
            provided.setdefault(entity.config_entry_id or "", set()).add(
                entity.unique_id.removeprefix(f"{key}_")
            )
        via = (
            None
            if device.via_device_id is None
            else devices.async_get(device.via_device_id)
        )
        return Picture(
            device=device.id,
            owner=device.config_entry_id or "",
            via=None if via is None else via.config_entry_id,
            provided={entry_id: frozenset(keys) for entry_id, keys in provided.items()},
            entity_ids={
                entity.unique_id: entity.entity_id
                for entity in entities.entities.values()
                if entity.platform == DOMAIN
                and any(entity.unique_id.startswith(f"{key}_") for key in keys)
            },
        )

    async def own(
        self,
        device_id: str,
        *,
        reachable: bool = True,
        by_id: bool = False,
        setup: bool = True,
        held: asyncio.Event | None = None,
    ) -> TapoKasaOwnEntry:
        """Add the entry of its own of a camera the hub lists, set up unless told."""
        own = await async_add_own_entry(
            self.hass,
            self.aioclient_mock,
            self.listing,
            device_id,
            reachable=reachable,
            by_id=by_id,
            held=held,
        )
        self.owns[device_id] = own
        if setup:
            await self.hass.config_entries.async_setup(own.entry.entry_id)
            await self.settle()
        return own

    async def add(
        self,
        device_id: str,
        *,
        reachable: bool = True,
        by_id: bool = False,
        wait: bool = True,
        device: FakeDevice | None = None,
    ) -> TapoKasaOwnEntry:
        """Add the entry of its own of a camera as a config flow does, which sets it up.

        Home Assistant tells the other entries of the entry added before it
        sets it up. Told not to wait, the setup runs in the background, for
        the scenario to act while it waits for the device.
        """
        own = await async_add_own_entry(
            self.hass,
            self.aioclient_mock,
            self.listing,
            device_id,
            reachable=reachable,
            by_id=by_id,
            add=False,
            held=self.held,
            device=device,
        )
        self.owns[device_id] = own
        if not wait:
            self.pending.append(
                asyncio.ensure_future(self.hass.config_entries.async_add(own.entry))
            )
            await _until(lambda: own.entry.state is ConfigEntryState.SETUP_IN_PROGRESS)
            return own
        await self.hass.config_entries.async_add(own.entry)
        await self.settle()
        return own

    async def start(self) -> None:
        """Set up the entries added so far, the first hub among them."""
        await setup_integration(self.hass, self.hub.entry)
        await self.settle()

    def stored(self, *, devices: bool = False, entities: bool = True) -> Stored:
        """Return the entity registry as Home Assistant would store it now.

        The device registry comes with it when asked for, first, as Home
        Assistant reads it, or without it.
        """
        return [
            (registry, json_loads_object(json_bytes(registry._data_to_save())))
            for registry in (
                *((dr.async_get(self.hass),) if devices else ()),
                *((er.async_get(self.hass),) if entities else ()),
            )
        ]

    async def restart(self, order: Order, stored: Stored = ()) -> None:
        """Stop every enabled entry of the domain, then start them in an order.

        The entries of their own come first, each set up to its end while
        the hubs are not loaded yet, or the hubs come first, or all are set
        up at once as Home Assistant starts them, each setup started in the
        order of the entries. Given the registries stored at an earlier moment,
        Home Assistant reads them back, as after a stop before it wrote them
        again: one not given stays as it is, as after a stop between the writes
        of the two. It sets the integration up before any entry, and cleans its
        registries soon after a start, which deletes the devices of the entries
        it does not know.
        """
        entries = self.hass.config_entries
        ids = [
            entry.entry_id
            for entry in entries.async_entries(DOMAIN)
            if entry.disabled_by is None
        ]
        for entry_id in ids:
            assert await entries.async_unload(entry_id)
        await self.hass.async_block_till_done(wait_background_tasks=True)
        forget_memory(self.hass)
        if stored:
            await _read_back(self.hass, stored)
        await async_end_removals(self.hass)
        hubs = {hub.entry.entry_id for hub in self.hubs}
        match order:
            case Order.OWN_FIRST | Order.HUBS_FIRST:
                for entry_id in sorted(
                    ids,
                    key=lambda entry_id: (
                        (entry_id in hubs) is (order is Order.OWN_FIRST)
                    ),
                ):
                    await entries.async_setup(entry_id)
            case Order.TOGETHER:
                await asyncio.gather(
                    *(
                        create_eager_task(entries.async_setup(entry_id))
                        for entry_id in ids
                    )
                )
        dr.async_cleanup(self.hass, dr.async_get(self.hass), er.async_get(self.hass))
        await self.settle()

    async def reload(self, entry_id: str) -> None:
        """Reload an entry, as a reauthentication or a reconfiguration does."""
        await self.hass.config_entries.async_reload(entry_id)
        await self.settle()

    async def disable(self, entry_id: str, disabled: bool = True) -> None:
        """Disable an entry as the user does, or enable it again."""
        await self.hass.config_entries.async_set_disabled_by(
            entry_id, ConfigEntryDisabler.USER if disabled else None
        )
        await self.settle()

    async def remove(self, entry_id: str) -> None:
        """Remove an entry as the user does."""
        await self.hass.config_entries.async_remove(entry_id)
        await self.settle()

    def again(self) -> Hub:
        """Return a new entry of the first hub, as the config flow adds it again."""
        entry = self.hub.entry
        hub = Hub(
            fake=self.hub.fake,
            wire=self.hub.wire,
            entry=MockConfigEntry(
                domain=DOMAIN,
                entry_id=AGAIN_ENTRY_ID,
                unique_id=entry.unique_id,
                title=entry.title,
                data=dict(entry.data),
            ),
        )
        self.hubs.append(hub)
        return hub

    def second(self, fixture: str) -> Hub:
        """Return a second hub of the model of a fixture, listing what it lists."""
        hub = _second_hub(self.aioclient_mock, fixture)
        self.hubs.append(hub)
        return hub

    def root(self, hub: Hub | None = None) -> str:
        """Return the registry device of a hub."""
        (device,) = dr.async_get(self.hass).async_get_devices(
            identifiers={(DOMAIN, (hub or self.hub).key)}
        )
        return device.id

    def states(self, picture: Picture, keys: Iterable[str]) -> set[str]:
        """Return the states of the entities of a product whose descriptions are given."""
        device = dr.async_get(self.hass).async_get(picture.device)
        assert device is not None
        prefixes = sorted(
            (f"{value}_" for domain, value in device.identifiers if domain == DOMAIN),
            key=len,
            reverse=True,
        )
        wanted = frozenset(keys)
        return {
            state.state
            for unique_id, entity_id in picture.entity_ids.items()
            if next(
                (
                    unique_id.removeprefix(prefix)
                    for prefix in prefixes
                    if unique_id.startswith(prefix)
                ),
                None,
            )
            in wanted
            and (state := self.hass.states.get(entity_id)) is not None
        }

    async def add_hub(self, hub: Hub | None = None) -> None:
        """Add the entry of a hub as a config flow does, which sets it up."""
        await self.hass.config_entries.async_add((hub or self.hub).entry)
        await self.settle()

    async def refresh(
        self, count: int = 1, interval: timedelta = UPDATE_INTERVAL
    ) -> None:
        """Let refreshes of the hubs pass."""
        for _ in range(count):
            await advance(self.hass, self.freezer, interval)

    async def spread(self) -> None:
        """Let the hubs refresh at the pace of a hub with children for a minute.

        A hub whose setup is tried again sets up in the same moment as the
        refresh of another hub when the time moves by whole refresh periods;
        at this pace, the other hub also relays between two attempts.
        """
        await self.refresh(12, HUB_UPDATE_INTERVAL)

    async def give_up(self) -> None:
        """Let the clients give up every read the devices keep refusing."""
        await self.refresh(GIVE_UP_REFUSALS, OUTAGE_STEP)

    async def settle(self) -> None:
        """Run what is pending, then let two refreshes of the hubs pass."""
        await self.hass.async_block_till_done(wait_background_tasks=True)
        await self.refresh(2)

    def infos(self) -> list[str]:
        """Return the messages the integration logged at info level since the last call."""
        records = [
            record
            for record in logged(self.caplog)
            if record.name.startswith(INTEGRATION_LOGGER)
            and record.levelno == logging.INFO
        ]
        found, self.seen = records[self.seen :], len(records)
        return [record.getMessage() for record in found]

    def removed(self) -> list[str]:
        """Return the entities removed from the registry since the last call.

        A removal tells whatever follows an entity, such as a helper of
        the user, that it is gone for good, even when Home Assistant gives
        the next entity of the same unique id its settings back.
        """
        removed = [
            event.data["entity_id"]
            for event in self.entity_events
            if event.data["action"] == "remove"
        ]
        self.entity_events.clear()
        return removed

    def disablers(
        self, device_id: str
    ) -> dict[str | None, set[er.RegistryEntryDisabler | None]]:
        """Return what disables the entities of a product, by config entry."""
        found: dict[str | None, set[er.RegistryEntryDisabler | None]] = {}
        for entity in er.async_entries_for_device(
            er.async_get(self.hass),
            self.device(device_id).id,
            include_disabled_entities=True,
        ):
            found.setdefault(entity.config_entry_id, set()).add(entity.disabled_by)
        return found

    def warnings(self) -> list[str]:
        """Return the records at warning level or above but the refused deletions.

        Home Assistant logs a deletion it refuses as the failure of its
        websocket command, which the scenarios check on its answer.
        """
        return [
            record.getMessage()
            for record in logged(self.caplog)
            if record.levelno >= logging.WARNING
            and not record.name.startswith(WEBSOCKET_LOGGER)
        ]

    async def remove_by_hand(self, device_id: str) -> JsonObject:
        """Ask Home Assistant to delete the device of a product as its page does."""
        assert await async_setup_component(self.hass, "config", {})
        client = await self.hass_ws_client(self.hass)
        await client.send_json_auto_id(
            {
                "type": "config/device_registry/remove",
                "device_id": self.device(device_id).id,
            }
        )
        answer: JsonObject = await client.receive_json()
        await self.hass.async_block_till_done()
        return answer

    def down(self, hub: Hub | None = None) -> None:
        """Make every exchange with a hub fail on the network from now on."""
        wire = (hub or self.hub).wire
        assert isinstance(wire, PassthroughWire)
        wire.fail(*(ClientConnectionError() for _ in range(10_000)))

    def up(self, hub: Hub | None = None) -> None:
        """Make a hub answer again."""
        wire = (hub or self.hub).wire
        assert isinstance(wire, PassthroughWire)
        wire._script.clear()

    def check(self) -> None:
        """Check the invariants every scenario keeps.

        Each product has one registry device at most, every unique id on it
        starts with the key of the product or of its own entry, every entity
        of the domain is of an entry and on a device that Home Assistant
        knows, and none of the forbidden records was logged.
        """
        devices = dr.async_get(self.hass)
        for device_id in self.products():
            found = self.devices(device_id)
            assert len(found) <= 1
            for device in found:
                keys = {
                    value for domain, value in device.identifiers if domain == DOMAIN
                }
                assert all(
                    any(entity.unique_id.startswith(f"{key}_") for key in keys)
                    for entity in er.async_entries_for_device(
                        er.async_get(self.hass),
                        device.id,
                        include_disabled_entities=True,
                    )
                    if entity.platform == DOMAIN
                )
        assert all(
            entity.config_entry_id is not None
            and self.hass.config_entries.async_get_entry(entity.config_entry_id)
            and entity.device_id is not None
            and devices.async_get(entity.device_id) is not None
            for entity in er.async_get(self.hass).entities.values()
            if entity.platform == DOMAIN
        )
        assert self.warnings() == self.warned
        text = "\n".join(
            f"{record.getMessage()} {record.exc_text or ''}"
            for record in logged(self.caplog)
        )
        assert not [record for record in FORBIDDEN_RECORDS if record in text]

    async def end(self) -> None:
        """Let what follows the scenario run, then check the invariants."""
        await self.settle()
        self.check()

    def products(self) -> set[str]:
        """Return the products the hubs of the scenario list at the start."""
        return {device_id for hub in self.hubs for device_id in product_keys(hub.fake)}


async def _until(condition: Callable[[], bool]) -> None:
    """Let the event loop run until a condition holds, a bounded number of times."""
    for _ in range(1000):
        if condition():
            return
        await asyncio.sleep(0)
    pytest.fail("The condition never held")


async def _read_back(hass: HomeAssistant, stored: Stored) -> None:
    """Load registries again from what was stored of them.

    No state outlives a stop of Home Assistant: one left here would keep the
    entity id of an entity the registry does not know taken.
    """
    for entity_id in hass.states.async_entity_ids():
        hass.states.async_remove(entity_id)
    for registry, data in stored:
        registry._loaded_event.clear()
        with patch.object(registry._store, "async_load", AsyncMock(return_value=data)):
            await registry.async_load()


def _second_hub(aioclient_mock: AiohttpClientMocker, fixture: str) -> Hub:
    """Return a second hub of the model of a fixture, listing its devices.

    It answers at an address of its own with a MAC address of its own and
    a name of its own; its lists are those of the hub of the fixture.
    """
    content = fixture_content(fixture)
    first = identity(FakeDevice.from_content(content))
    second = FakeDevice.from_content(
        loads(
            dumps(content)
            .replace(dumps(first["mac"]), dumps(SECOND_MAC))
            .replace(dumps(first["device_alias"]), dumps(SECOND_TITLE))
        )
    )
    wire = wire_of(aioclient_mock, second, encryption_of(second), SECOND_HOST)
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id=SECOND_ENTRY_ID,
        unique_id=mac_identifier(SECOND_MAC),
        title=SECOND_TITLE,
        data=entry_data(second, encryption_of(second), **{CONF_HOST: SECOND_HOST}),
    )
    return Hub(fake=second, wire=wire, entry=entry)


# Name of each hub of the fixtures, as the entry of its fixture is titled, and
# the names of the products they list.
HUB_TITLES: Final = {GENERAL_HUB: "Hallway base", HUB_FIXTURE: "Hallway hub"}
GARDEN: Final = "Garden camera"
PORCH: Final = "Porch camera"
HUB_CAMERA: Final = "Garden camera"

# Name the user gave the device of a hub, which its entry does not have.
NAMED: Final = "Attic relay"

# Names of the cameras the camera hub lists apart, in the order of their
# device ids, in which the moves of a relay are logged.
BOTH: Final = (GARDEN, PORCH)

# Entry of its own the first camera of a scenario gets.
OWN_ENTRY_ID: Final = "01KTAPOKASAOWNENTRY0000001"

# Reason an entry of its own is not ready while a hub relays its camera.
RELAYED: Final = (
    "{hub} relays this device through its own radio link, so it cannot be "
    "reached on the network: it is shown through {hub} until it joins the "
    "network again"
)

# Warning Home Assistant logs when an entry disabled during its setup unloads:
# it skips the platforms of an entry disabled meanwhile, then unloads them.
UNLOAD_IGNORED: Final = (
    "Ignored unload request for config entry Garden camera ({entry_id}) in "
    "tapo_kasa.{platform}; no platform is loaded, it was never set up or has "
    "already been unloaded"
)

# Any one registry event, where only the count of the events matters.
ANY_EVENT: Final = ANY

# Start of the message of a reload of an entry, whatever the reason.
ANY_REASON: Final = "Reloading {title} because"


class Scenario(NamedTuple):
    """Scenario of this module: the hub it starts from and what it plays."""

    fixture: str
    play: Callable[[World], Awaitable[None]]


# Registries a power cut finds as they were stored before the latest change, by
# the end of the name of its scenarios: that of the entities alone, or that of
# the devices as well when told.
CUTS: Final = {"": False, "_of_both_registries": True}

# Camera of each way a hub lists one, apart from its child list or in it, after
# the fixture of its hub, by the end of the name of the scenarios played on both.
LISTED: Final = {
    "apart": (GENERAL_HUB, GARDEN_APART),
    "as_a_child": (HUB_FIXTURE, HUB_CAMERA_ID),
}

# Scenarios by the name of their play, which tells what happens in them.
SCENARIOS: Final = dict[str, Scenario]()


def _scenario(
    fixture: str = GENERAL_HUB,
) -> Callable[[Callable[[World], Awaitable[None]]], Callable[[World], Awaitable[None]]]:
    """Register the play of a scenario under its name, on the hub of a fixture."""

    def register(
        play: Callable[[World], Awaitable[None]],
    ) -> Callable[[World], Awaitable[None]]:
        """Keep the play of the scenario."""
        SCENARIOS[play.__name__.removeprefix("_")] = Scenario(fixture, play)
        return play

    return register


def _moves(infos: Iterable[str]) -> list[str]:
    """Return the messages of the moves and the reloads among messages."""
    return [
        message
        for message in infos
        if message.startswith(
            (
                "Handing",
                "Taking",
                "Letting",
                "Leaving",
                "Showing",
                "Setting",
                "Reloading",
            )
        )
    ]


def _told(world: World) -> list[str]:
    """Return the moves the device model logged since the last call."""
    return [
        message
        for message in _moves(world.infos())
        if not message.startswith("Reloading")
    ]


def _unlist(world: World, device_id: str, hub: Hub | None = None) -> JsonObject:
    """Make a hub stop listing a product, returning the entry it listed it with."""
    fake = (hub or world.hub).fake
    if (
        found := next(
            (
                entry
                for entry in general_entries(fake.responses)
                if entry["device_id"] == device_id
            ),
            None,
        )
    ) is not None:
        _relist_apart(
            fake,
            [entry for entry in general_entries(fake.responses) if entry is not found],
        )
        return found
    (found,) = [entry for entry in _child_list(fake) if entry["device_id"] == device_id]
    fake._edit(
        CHILD_LIST[fake.dialect],
        catalog.CHILD_LIST_KEY,
        lambda entries: [item for item in entries if item["device_id"] != device_id],
    )
    return found


def _child_list(fake: FakeDevice) -> list[JsonObject]:
    """Return the entries of the child list of a hub."""
    return list(listed_entries(fake.responses, fake.dialect))


def _relist_apart(fake: FakeDevice, entries: Iterable[JsonObject]) -> None:
    """Make a hub list cameras apart from its child list."""
    fake.set(
        catalog.GENERAL_CAMERAS.method,
        catalog.nest(*catalog.GENERAL_LIST_PATH, value=list(entries)),
    )


def _list_with_mac(hub: Hub, device_id: str, mac: str) -> None:
    """Make a hub list a camera apart from its child list with a MAC address."""
    _relist_apart(
        hub.fake,
        [
            entry | {"mac": mac} if entry["device_id"] == device_id else entry
            for entry in general_entries(hub.fake.responses)
        ],
    )


def _list_again(
    world: World, entry: JsonObject, hub: Hub | None = None, **changes: Any
) -> None:
    """Make a hub list a product again, apart when it is a camera listed apart."""
    _list_more((hub or world.hub).fake, entry | changes)


def _list_more(fake: FakeDevice, item: JsonObject | str) -> None:
    """Make a hub end the list of its cameras, apart when it has one, with an item.

    An item that is no entry has the hub give its list in part.
    """
    if catalog.GENERAL_CAMERAS.method in fake.responses:
        _relist_apart(fake, [*general_entries(fake.responses), item])
    else:
        fake._edit(
            CHILD_LIST[fake.dialect],
            catalog.CHILD_LIST_KEY,
            lambda entries: [*entries, item],
        )


def _refused(answer: JsonObject, key: str) -> dict[str, str]:
    """Check that a deletion was refused with a reason, returning its placeholders."""
    assert not answer["success"]
    assert answer["error"]["translation_domain"] == DOMAIN
    assert answer["error"]["translation_key"] == key
    placeholders: dict[str, str] = answer["error"]["translation_placeholders"]
    return placeholders


def _same(before: Picture, after: Picture) -> None:
    """Check that the device and the entity ids a product had are kept."""
    assert after.device == before.device
    assert {
        unique_id: entity_id
        for unique_id, entity_id in after.entity_ids.items()
        if unique_id in before.entity_ids
    } == {
        unique_id: entity_id
        for unique_id, entity_id in before.entity_ids.items()
        if unique_id in after.entity_ids
    }
    assert not [
        entity_id for entity_id in after.entity_ids.values() if entity_id.endswith("_2")
    ]


def _direct(picture: Picture, own: TapoKasaOwnEntry) -> frozenset[str]:
    """Return what the own entry of a product provides on its device, checked as direct."""
    direct = picture.provided[own.entry.entry_id]
    assert direct
    assert not direct & HUB_ONLY
    return direct


@_scenario()
async def _own_entry_added(world: World) -> None:
    """A camera only its hub had is given an entry of its own by the config flow."""
    await world.start()
    before = world.picture(GARDEN_APART)
    assert (before.owner, before.via) == (ENTRY_ID, ENTRY_ID)
    assert before.provided == {ENTRY_ID: HUB_ONLY}
    _told(world)
    own = await world.add(GARDEN_APART)
    after = world.picture(GARDEN_APART)
    _same(before, after)
    assert (after.owner, after.via) == (own.entry.entry_id, ENTRY_ID)
    assert after.provided[ENTRY_ID] == HUB_ONLY
    _direct(after, own)
    assert world.removed() == []
    assert _told(world) == [
        HANDED_TO_OWN.format(product=GARDEN, hub=HUB_TITLES[GENERAL_HUB])
    ]


@_scenario()
async def _hub_added(world: World) -> None:
    """A hub that lists a camera set up on its own is added."""
    own = await world.own(GARDEN_APART)
    before = world.picture(GARDEN_APART)
    assert (before.owner, before.via) == (own.entry.entry_id, None)
    direct = _direct(before, own)
    await world.add_hub()
    after = world.picture(GARDEN_APART)
    _same(before, after)
    assert (after.owner, after.via) == (own.entry.entry_id, ENTRY_ID)
    assert after.provided == {own.entry.entry_id: direct, ENTRY_ID: HUB_ONLY}


@_scenario()
async def _own_entry_removed(world: World) -> None:
    """The entry of its own of a camera its hub lists is removed."""
    own = await world.own(GARDEN_APART, setup=False)
    await world.start()
    before = world.picture(GARDEN_APART)
    assert before.owner == own.entry.entry_id
    _told(world)
    await world.hass.config_entries.async_remove(own.entry.entry_id)
    await world.settle()
    after = world.picture(GARDEN_APART)
    _same(before, after)
    assert (after.owner, after.via) == (ENTRY_ID, ENTRY_ID)
    assert after.provided == {ENTRY_ID: HUB_ONLY}
    assert _told(world) == [
        HANDED_BACK.format(product=GARDEN, hub=HUB_TITLES[GENERAL_HUB]),
        TAKEN_BACK.format(product=GARDEN, hub=HUB_TITLES[GENERAL_HUB]),
    ]


async def _steady(world: World) -> tuple[TapoKasaOwnEntry, Picture]:
    """Set up a camera on its own next to its hub that lists it, both loaded."""
    own = await world.own(GARDEN_APART, setup=False)
    await world.start()
    return own, world.picture(GARDEN_APART)


async def _restarted(orders: tuple[Order, ...], world: World) -> None:
    """Start Home Assistant again in each order, with nothing moving."""
    own, before = await _steady(world)
    assert (before.owner, before.via) == (own.entry.entry_id, ENTRY_ID)
    assert before.provided.keys() == {own.entry.entry_id, ENTRY_ID}
    for order in orders:
        mark = len(world.events)
        await world.restart(order)
        assert world.picture(GARDEN_APART) == before
        assert world.events[mark:] == []


SCENARIOS |= {
    f"restarted_{order}": Scenario(GENERAL_HUB, partial(_restarted, (order,)))
    for order in Order
}


@_scenario()
async def _left_with_hub(world: World) -> None:
    """A camera its hub keeps while its own entry is enabled, at every start."""
    await world.start()
    before = world.picture(GARDEN_APART)
    assert await world.hass.config_entries.async_unload(ENTRY_ID)
    own = await world.own(GARDEN_APART, setup=False)
    for order in Order:
        await world.restart(order)
        after = world.picture(GARDEN_APART)
        _same(before, after)
        assert (after.owner, after.via) == (own.entry.entry_id, ENTRY_ID)
        assert after.provided[ENTRY_ID] == HUB_ONLY
        _direct(after, own)


@_scenario()
async def _unlisted_own_entry_removed(world: World) -> None:
    """The entry of its own of a camera no hub lists is removed, then a hub lists it."""
    own = await world.own(GARDEN_APART)
    before = world.picture(GARDEN_APART)
    await world.remove(own.entry.entry_id)
    del world.owns[GARDEN_APART]
    assert world.devices(GARDEN_APART) == []
    await world.add_hub()
    after = world.picture(GARDEN_APART)
    assert (after.device, after.owner, after.via) == (before.device, ENTRY_ID, ENTRY_ID)
    assert after.provided == {ENTRY_ID: HUB_ONLY}


async def _own_disabled(world: World) -> tuple[TapoKasaOwnEntry, Picture]:
    """Disable the entry of its own of a camera its loaded hub lists.

    What only the camera reports directly stays registered with its entry,
    which keeps it disabled.
    """
    own, before = await _steady(world)
    direct = _direct(before, own)
    _told(world)
    await world.disable(own.entry.entry_id)
    disabled = world.picture(GARDEN_APART)
    _same(before, disabled)
    assert (disabled.owner, disabled.via) == (ENTRY_ID, ENTRY_ID)
    assert disabled.provided == {ENTRY_ID: HUB_ONLY, own.entry.entry_id: direct}
    assert world.disablers(GARDEN_APART) == {
        ENTRY_ID: {None},
        own.entry.entry_id: {er.RegistryEntryDisabler.CONFIG_ENTRY},
    }
    assert world.removed() == []
    assert _told(world) == [
        TAKEN_BACK.format(product=GARDEN, hub=HUB_TITLES[GENERAL_HUB])
    ]
    return own, before


@_scenario()
async def _own_entry_disabled(world: World) -> None:
    """The entry of its own of a camera its loaded hub lists is disabled."""
    await _own_disabled(world)


@_scenario()
async def _own_entry_enabled(world: World) -> None:
    """The disabled entry of its own of a camera its hub took back is enabled."""
    own, before = await _own_disabled(world)
    await world.disable(own.entry.entry_id, disabled=False)
    assert world.picture(GARDEN_APART) == before
    assert world.removed() == []
    assert _told(world) == [
        HANDED_TO_OWN.format(product=GARDEN, hub=HUB_TITLES[GENERAL_HUB])
    ]


async def _taken_then_stopped(device_id: str, world: World) -> None:
    """Home Assistant stops once it stored the device a hub took, not its entities.

    The entry of its own of the camera is disabled, and the entities are read
    back as they were before it was. The hub keeps the device and provides
    what it provided before the stop, and the entry has the device and every
    entity back once it is enabled.
    """
    own = await world.own(device_id, setup=False)
    await world.start()
    before, registered = world.picture(device_id), _registered(world, device_id)
    assert (before.owner, before.via) == (own.entry.entry_id, ENTRY_ID)
    stored = world.stored()
    await world.disable(own.entry.entry_id)
    taken, disablers = world.picture(device_id), world.disablers(device_id)
    assert (taken.owner, taken.via) == (ENTRY_ID, ENTRY_ID)
    assert taken.provided[ENTRY_ID]
    _told(world)
    await world.restart(Order.TOGETHER, stored)
    assert world.picture(device_id) == taken
    assert world.disablers(device_id) == disablers
    assert _told(world) == []
    await world.disable(own.entry.entry_id, disabled=False)
    assert world.picture(device_id) == before
    assert _registered(world, device_id) == registered


SCENARIOS |= {
    f"taken_then_stopped_{name}": Scenario(
        fixture, partial(_taken_then_stopped, device_id)
    )
    for name, fixture, device_id in (
        ("listed_apart", GENERAL_HUB, GARDEN_APART),
        ("relayed", HUB_FIXTURE, HUB_CAMERA_ID),
    )
}


@_scenario()
async def _own_entry_disabled_hub_retrying(world: World) -> None:
    """The entry of its own of a camera is disabled while its hub sets up again."""
    own, before = await _steady(world)
    world.down()
    await world.reload(ENTRY_ID)
    assert world.hub.entry.state is ConfigEntryState.SETUP_RETRY
    await world.disable(own.entry.entry_id)
    devices = dr.async_get(world.hass)
    entities = er.async_get(world.hass)
    held = world.picture(GARDEN_APART)
    assert (held.device, held.owner, held.via) == (
        before.device,
        own.entry.entry_id,
        ENTRY_ID,
    )
    assert devices.async_get(held.device).disabled_by is (
        dr.DeviceEntryDisabler.CONFIG_ENTRY
    )
    assert {
        entity.disabled_by
        for entity in er.async_entries_for_config_entry(entities, ENTRY_ID)
        if entity.device_id == held.device
    } <= {er.RegistryEntryDisabler.DEVICE}
    world.warned = world.warnings()
    _told(world)
    world.up()
    await world.refresh(2, OUTAGE_STEP)
    after = world.picture(GARDEN_APART)
    _same(before, after)
    assert (after.owner, after.via) == (ENTRY_ID, ENTRY_ID)
    assert after.provided == before.provided
    assert devices.async_get(after.device).disabled_by is None
    assert world.disablers(GARDEN_APART) == {
        ENTRY_ID: {None},
        own.entry.entry_id: {er.RegistryEntryDisabler.CONFIG_ENTRY},
    }
    assert world.removed() == []
    assert not [message for message in world.infos() if message.startswith("Reloading")]


@_scenario()
async def _hub_removed(world: World) -> None:
    """The hub of a camera set up on its own is removed."""
    own, before = await _steady(world)
    direct = _direct(before, own)
    await world.remove(ENTRY_ID)
    after = world.picture(GARDEN_APART)
    _same(before, after)
    assert (after.owner, after.via) == (own.entry.entry_id, None)
    assert after.provided == {own.entry.entry_id: direct}


async def _hub_removed_before_a_power_cut(devices: bool, world: World) -> None:
    """The hub of a camera set up on its own is removed, then the power is cut.

    Home Assistant had not stored the entity registry yet, nor the device
    registry when told: the entities of the hub come back without their entry,
    those on the device of the camera as well as those whose device left, and
    go with it at the next start.
    """
    own, before = await _steady(world)
    direct = _direct(before, own)
    stored = world.stored(devices=devices)
    await world.remove(ENTRY_ID)
    await world.restart(Order.TOGETHER, stored)
    after = world.picture(GARDEN_APART)
    _same(before, after)
    assert (after.owner, after.via) == (own.entry.entry_id, None)
    assert after.provided == {own.entry.entry_id: direct}
    assert {
        entity.config_entry_id
        for entity in er.async_get(world.hass).entities.values()
        if entity.platform == DOMAIN
    } == {own.entry.entry_id}


SCENARIOS |= {
    f"hub_removed_before_a_power_cut{cut}": Scenario(
        GENERAL_HUB, partial(_hub_removed_before_a_power_cut, devices)
    )
    for cut, devices in CUTS.items()
}


async def _hub_that_relays_removed_before_a_power_cut(
    met: bool, devices: bool, world: World
) -> None:
    """The hub of a camera its own entry cannot reach is removed before a power cut.

    That entry, which reached the camera earlier when told, and otherwise knows
    it by the identifier the hub listed it under alone, still cannot reach it
    at the next start. It has the device all the same, before Home Assistant
    cleans its registries, and its entities once it connects.
    """
    if met:
        own, before = await _taken_over(world)
    else:
        await world.start()
        own = await world.add(HUB_CAMERA_ID, reachable=False, by_id=True)
        before = world.picture(HUB_CAMERA_ID)
    assert (before.owner, before.via) == (ENTRY_ID, ENTRY_ID)
    stored = world.stored(devices=devices)
    await world.remove(ENTRY_ID)
    given = world.picture(HUB_CAMERA_ID)
    assert (given.device, given.owner, given.via) == (
        before.device,
        own.entry.entry_id,
        None,
    )
    await world.restart(Order.TOGETHER, stored)
    assert own.entry.state is ConfigEntryState.SETUP_RETRY
    assert world.picture(HUB_CAMERA_ID) == given
    own.reach(True)
    await world.refresh(3, OUTAGE_STEP)
    assert own.entry.state is ConfigEntryState.LOADED
    after = world.picture(HUB_CAMERA_ID)
    _same(before, after)
    assert after.provided.keys() == {own.entry.entry_id}
    world.warned = world.warnings()


SCENARIOS |= {
    f"hub_that_relays_{name}_removed_before_a_power_cut{cut}": Scenario(
        HUB_FIXTURE, partial(_hub_that_relays_removed_before_a_power_cut, met, devices)
    )
    for name, met in (("a_lost_camera", True), ("a_camera_never_reached", False))
    for cut, devices in CUTS.items()
}


@_scenario()
async def _hub_removed_before_a_power_cut_second_shows(world: World) -> None:
    """The hub of a camera another hub lists too is removed, then the power is cut.

    Home Assistant had stored neither registry since, and the other hub, whose
    list alone tells that it has the camera, answers after Home Assistant
    cleaned its registries.
    """
    await world.start()
    before = world.picture(GARDEN_APART)
    second = world.second(GENERAL_HUB)
    await world.add_hub(second)
    stored = world.stored(devices=True)
    await world.remove(ENTRY_ID)
    after = world.picture(GARDEN_APART)
    assert (after.device, after.owner) == (before.device, SECOND_ENTRY_ID)
    world.down(second)
    await world.restart(Order.TOGETHER, stored)
    assert second.entry.state is ConfigEntryState.SETUP_RETRY
    world.up(second)
    await world.refresh(2, OUTAGE_STEP)
    assert world.picture(GARDEN_APART) == after
    world.warned = world.warnings()


@_scenario(HUB_FIXTURE)
async def _hub_added_again_after_a_power_cut(world: World) -> None:
    """The hub of a sub-GHz sensor is removed before a power cut, then added again.

    Home Assistant had stored neither registry since. The own entry of the
    camera of that hub has the integration set up at the next start.
    """
    await world.own(HUB_CAMERA_ID, setup=False)
    await world.start()
    before, root = world.picture(HUB_SENSOR_ID), world.root()
    stored = world.stored(devices=True)
    await world.remove(ENTRY_ID)
    await world.restart(Order.TOGETHER, stored)
    assert world.devices(HUB_SENSOR_ID) == []
    again = world.again()
    await world.add_hub(again)
    after = world.picture(HUB_SENSOR_ID)
    _same(before, after)
    assert after.entity_ids == before.entity_ids
    assert world.root(again) == root


async def _hub_added_again_before_a_power_cut(
    owned: bool | None, listed: bool, world: World
) -> None:
    """The hub of two cameras is removed and added again, then the power is cut.

    Home Assistant had stored neither registry since, and the hub never answers
    a complete child list. One camera has an entry of its own when told, enabled
    or not, and the hub stopped listing it just before unless told. The next
    start gives what the removal and the new entry gave.
    """

    def pictures() -> list[Picture | None]:
        """Return what the registries hold of both cameras, None for no device."""
        return [
            world.picture(device_id) if world.devices(device_id) else None
            for device_id in (GARDEN_APART, PORCH_APART)
        ]

    if owned is not None:
        own = await world.own(GARDEN_APART, setup=False)
    await world.start()
    if owned is False:
        await world.disable(own.entry.entry_id)
    before, root, stored = pictures(), world.root(), world.stored(devices=True)
    if not listed:
        _unlist(world, GARDEN_APART)
    await world.remove(ENTRY_ID)
    again = world.again()
    await world.add_hub(again)
    after = pictures()
    garden, porch = after
    assert (porch.device, porch.via) == (before[1].device, AGAIN_ENTRY_ID)
    assert (garden is None) is (owned is None and not listed)
    assert garden is None or (garden.device, garden.via) == (
        before[0].device,
        AGAIN_ENTRY_ID if listed else None,
    )
    await world.restart(Order.TOGETHER, stored)
    await world.refresh(LETTING_GO)
    assert pictures() == after
    assert world.root(again) == root


SCENARIOS |= {
    f"hub_added_again_before_a_power_cut{own}{camera}": Scenario(
        GENERAL_HUB, partial(_hub_added_again_before_a_power_cut, owned, listed)
    )
    for own, owned in (
        ("", None),
        ("_with_own_entry", True),
        ("_with_own_entry_disabled", False),
    )
    for camera, listed in (("", True), ("_without_its_camera", False))
}


async def _removed_with_its_hub_added_again(
    fixture: str, entities: bool, world: World
) -> None:
    """The own entry of a camera is removed after its hub was, which is added again.

    The entry knows the camera by another address than the hub, and the user
    renamed one of its entities. The power is cut before Home Assistant stored
    the devices, and the entities when told, so that it knows no device of the
    new entry of the hub. The next start gives what the three changes gave,
    both addresses of the camera included.
    """
    device_id = GARDEN_APART if fixture == GENERAL_HUB else HUB_CAMERA_ID
    own = await world.own(device_id, by_id=True, setup=False)
    await world.start()
    before = world.picture(device_id)
    (renamed,) = (
        entity_id
        for unique_id, entity_id in before.entity_ids.items()
        if unique_id.endswith("_hub_recording" if fixture == GENERAL_HUB else "_led")
    )
    er.async_get(world.hass).async_update_entity(
        renamed, new_entity_id=f"{renamed}_mine"
    )
    stored = world.stored(devices=True, entities=entities)
    await world.remove(ENTRY_ID)
    await world.add_hub(world.again())
    await world.remove(own.entry.entry_id)
    await world.give_up()
    after, identifiers = world.picture(device_id), world.device(device_id).identifiers
    assert (after.device, after.owner) == (before.device, AGAIN_ENTRY_ID)
    assert f"{renamed}_mine" in after.entity_ids.values()
    assert (DOMAIN, entry_key(own.entry)) in identifiers
    await world.restart(Order.TOGETHER, stored)
    await world.give_up()
    assert world.picture(device_id) == after
    assert world.device(device_id).identifiers == identifiers


SCENARIOS |= {
    f"removed_with_its_hub_added_again_{listed}_before_a_power_cut{cut}": Scenario(
        fixture, partial(_removed_with_its_hub_added_again, fixture, entities)
    )
    for listed, fixture in (("apart", GENERAL_HUB), ("as_a_child", HUB_FIXTURE))
    for cut, entities in (("", True), ("_of_the_device_registry", False))
}


async def _removed_unstored(
    world: World, own: TapoKasaOwnEntry, **registries: bool
) -> tuple[Picture, Picture, Stored]:
    """Remove the own entry of a relayed camera, before Home Assistant stores it.

    The pictures are those before the removal and once the hub is done with
    what the entry left, with the registries told as stored before the
    removal.
    """
    before, stored = world.picture(HUB_CAMERA_ID), world.stored(**registries)
    await world.remove(own.entry.entry_id)
    del world.owns[HUB_CAMERA_ID]
    await world.give_up()
    after = world.picture(HUB_CAMERA_ID)
    assert (after.owner, after.via) == (ENTRY_ID, ENTRY_ID)
    assert after.provided.keys() == {ENTRY_ID}
    assert before.entity_ids.keys() & after.entity_ids.keys()
    world.removed()
    return before, after, stored


async def _own_entry_lost(
    world: World, *, relayed: bool = False, **registries: bool
) -> tuple[Picture, Picture, Stored]:
    """Remove the own entry of a camera its hub relays, before Home Assistant stores it.

    The hub relayed for the camera already when told, since that entry could
    not reach it.
    """
    if relayed:
        own, _ = await _taken_over(world)
    else:
        own = await world.own(HUB_CAMERA_ID, setup=False)
        await world.start()
    return await _removed_unstored(world, own, **registries)


def _adopted(world: World, before: Picture, after: Picture) -> None:
    """Check that the hub has a camera as after an ordinary removal of its own entry.

    Of the entities there were before it, only those the hub does not provide
    left the registry since the start.
    """
    assert world.picture(HUB_CAMERA_ID) == after
    _same(before, after)
    gone = {
        entity_id
        for unique_id, entity_id in before.entity_ids.items()
        if unique_id not in after.entity_ids
    }
    assert gone
    assert sorted(world.removed()) == sorted(gone)


async def _own_entry_removed_before_a_power_cut(
    relayed: bool, devices: bool, silent: bool, world: World
) -> None:
    """The own entry of a camera its hub relays is removed, then the power is cut.

    Home Assistant had not stored the entity registry yet: the entities of the
    entry come back without it, all of them, or those the hub did not take over
    while the entry could not reach the camera. They are on the device of the
    hub, or on that of the entry that is gone when the device registry was not
    stored either. The hub takes over those it provides, which never leave the
    registry, and the others go once it read the camera, which may refuse its
    first reads after the start.
    """
    before, kept, stored = await _own_entry_lost(
        world, relayed=relayed, devices=devices
    )
    if silent:
        world.hub.fake.refusals[HUB_CAMERA_ID] = REFUSED
    await world.restart(Order.TOGETHER, stored)
    if silent:
        assert world.removed() == []
        assert world.picture(HUB_CAMERA_ID).provided == {
            ENTRY_ID: frozenset().union(*before.provided.values())
        }
        world.hub.fake.refusals.clear()
        await world.refresh(2, OUTAGE_STEP)
    await world.give_up()
    _adopted(world, before, kept)
    world.warned = world.warnings()


SCENARIOS |= {
    f"{name}_removed_before_a_power_cut{cut}{start}": Scenario(
        HUB_FIXTURE,
        partial(_own_entry_removed_before_a_power_cut, relayed, devices, silent),
    )
    for name, relayed in (("own_entry", False), ("own_entry_out_of_reach", True))
    for cut, devices in CUTS.items()
    for start, silent in (("", False), ("_with_a_silent_camera", True))
}


@_scenario(HUB_FIXTURE)
async def _own_entry_removed_before_a_power_cut_of_the_device_registry(
    world: World,
) -> None:
    """The own entry of a relayed camera is removed, then the power is cut.

    Home Assistant had stored the entity registry since, not that of the
    devices: that of the camera comes back with the entry that is gone, and
    with the entities the hub took over on it. The hub answers after Home
    Assistant cleaned its registries.
    """
    _, kept, stored = await _own_entry_lost(world, devices=True, entities=False)
    world.down()
    await world.restart(Order.TOGETHER, stored)
    assert world.picture(HUB_CAMERA_ID) == kept
    world.up()
    await world.refresh(2, OUTAGE_STEP)
    assert world.picture(HUB_CAMERA_ID) == kept
    assert world.removed() == []
    world.warned = world.warnings()


async def _own_entry_removed_before_a_power_cut_with_its_hub_away(
    devices: bool, starts: int, world: World
) -> None:
    """The own entry of a relayed camera is removed, then the power is cut.

    The hub is out of reach at the next starts, while another hub, which lists
    nothing, is set up. What the entry that is gone left waits for the first
    hub, which sorts it out once it answers, however many starts later.
    """
    second = world.second(HUB_FIXTURE)
    for device_id in (HUB_CAMERA_ID, HUB_SENSOR_ID):
        _unlist(world, device_id, second)
    second.entry.add_to_hass(world.hass)
    before, kept, stored = await _own_entry_lost(world, devices=devices)
    world.down()
    for registries in (stored, *([()] * (starts - 1))):
        await world.restart(Order.TOGETHER, registries)
        assert world.hub.entry.state is ConfigEntryState.SETUP_RETRY
        assert second.entry.state is ConfigEntryState.LOADED
    assert world.removed() == []
    waiting = world.picture(HUB_CAMERA_ID)
    assert (waiting.device, waiting.owner, waiting.via) == (
        before.device,
        ENTRY_ID,
        ENTRY_ID,
    )
    world.up()
    await world.refresh(2, OUTAGE_STEP)
    await world.give_up()
    _adopted(world, before, kept)
    world.warned = world.warnings()


SCENARIOS |= {
    f"own_entry_removed_before_a_power_cut{cut}_with_its_hub_away{name}": Scenario(
        HUB_FIXTURE,
        partial(
            _own_entry_removed_before_a_power_cut_with_its_hub_away, devices, starts
        ),
    )
    for cut, devices in CUTS.items()
    for name, starts in (("", 1), ("_twice", 2))
}


async def _own_entry_removed_with_a_power_cut_after_the_sweep(
    devices: bool, world: World
) -> None:
    """The power is cut as a hub is done with what a removed own entry left.

    Home Assistant had stored the record of the hub since, not the entity
    registry, nor the device registry when told: what the hub just removed
    comes back at the next start, and goes again.
    """
    own = await world.own(HUB_CAMERA_ID, setup=False)
    await world.start()
    await world.remove(own.entry.entry_id)
    del world.owns[HUB_CAMERA_ID]
    while _unprovided(world):
        left, stored = _unprovided(world), world.stored(devices=devices)
        await world.refresh(1, OUTAGE_STEP)
    after = world.picture(HUB_CAMERA_ID)
    await world.restart(Order.TOGETHER, stored)
    assert {*left} & {*_unprovided(world)}
    await world.give_up()
    assert world.picture(HUB_CAMERA_ID) == after


SCENARIOS |= {
    f"own_entry_removed_with_a_power_cut_after_the_sweep{cut}": Scenario(
        HUB_FIXTURE,
        partial(_own_entry_removed_with_a_power_cut_after_the_sweep, devices),
    )
    for cut, devices in CUTS.items()
}


@_scenario(HUB_FIXTURE)
async def _own_entry_known_by_id_removed_then_record_lost(world: World) -> None:
    """The record of a hub is lost before the hub sorted out what an own entry left.

    That entry knew the camera by its identifier alone, and named its entities
    after another name than the hub does: the names the device carries tell
    the hub what is left to sort out.
    """
    own = await world.own(HUB_CAMERA_ID, by_id=True, setup=False)
    await world.start()
    await world.remove(own.entry.entry_id)
    del world.owns[HUB_CAMERA_ID]
    before = world.device(HUB_CAMERA_ID)
    assert _unprovided(world)
    assert await world.hass.config_entries.async_unload(ENTRY_ID)
    await async_remove_record(world.hass, ENTRY_ID)
    await world.restart(Order.TOGETHER)
    await world.give_up()
    assert world.device(HUB_CAMERA_ID).id == before.id
    assert _unprovided(world) == []


async def _own_entry_of_a_moved_camera_removed_before_a_power_cut(
    devices: bool, world: World
) -> None:
    """The own entry of a camera moved from one hub to another is removed.

    The power is cut then, and the hub that has the camera is out of reach at
    the next start, while the earlier one, whose record still holds the camera
    as its device carries every name it had, is set up at once: it takes
    nothing of what the entry that is gone left.
    """
    second = world.second(HUB_FIXTURE)
    listed = _unlist(world, HUB_CAMERA_ID)
    _unlist(world, HUB_SENSOR_ID, second)
    await world.add_hub(second)
    await world.start()
    assert world.picture(HUB_CAMERA_ID).owner == SECOND_ENTRY_ID
    _unlist(world, HUB_CAMERA_ID, second)
    _list_again(world, listed)
    await world.refresh(LETTING_GO + 2)
    own = await world.add(HUB_CAMERA_ID)
    assert (moved := world.picture(HUB_CAMERA_ID)).owner == own.entry.entry_id
    assert moved.via == ENTRY_ID
    assert HUB_CAMERA_ID in _root_coordinator(second).record.products
    before, kept, stored = await _removed_unstored(world, own, devices=devices)
    world.down()
    await world.restart(Order.TOGETHER, stored)
    assert world.hub.entry.state is ConfigEntryState.SETUP_RETRY
    assert second.entry.state is ConfigEntryState.LOADED
    await world.refresh(LETTING_GO)
    assert world.removed() == []
    world.up()
    await world.refresh(2, OUTAGE_STEP)
    await world.give_up()
    _adopted(world, before, kept)
    world.warned = world.warnings()


SCENARIOS |= {
    f"own_entry_of_a_moved_camera_removed_before_a_power_cut{cut}": Scenario(
        HUB_FIXTURE,
        partial(_own_entry_of_a_moved_camera_removed_before_a_power_cut, devices),
    )
    for cut, devices in CUTS.items()
}


async def _own_entry_removed_before_a_power_cut_with_its_hub_disabled(
    devices: bool, world: World
) -> None:
    """The own entry of a camera of a disabled hub is removed, then the power is cut.

    The hub provides nothing, so the entities of the entry go at the next
    start as they did with the entry, and the hub has the device. Another hub,
    which lists nothing, has the integration set up at that start.
    """
    second = world.second(HUB_FIXTURE)
    for device_id in (HUB_CAMERA_ID, HUB_SENSOR_ID):
        _unlist(world, device_id, second)
    second.entry.add_to_hass(world.hass)
    own = await world.own(HUB_CAMERA_ID, setup=False)
    await world.start()
    await world.disable(ENTRY_ID)
    before, stored = world.picture(HUB_CAMERA_ID), world.stored(devices=devices)
    assert (before.owner, before.via) == (own.entry.entry_id, ENTRY_ID)
    await world.remove(own.entry.entry_id)
    del world.owns[HUB_CAMERA_ID]
    kept = world.picture(HUB_CAMERA_ID)
    assert (kept.device, kept.owner, kept.via) == (before.device, ENTRY_ID, ENTRY_ID)
    assert own.entry.entry_id not in kept.provided
    world.removed()
    await world.restart(Order.TOGETHER, stored)
    assert world.picture(HUB_CAMERA_ID) == kept
    assert sorted(world.removed()) == sorted(
        before.entity_ids[unique_id]
        for unique_id in before.entity_ids.keys() - kept.entity_ids.keys()
    )
    await world.disable(ENTRY_ID, disabled=False)
    await world.give_up()
    after = world.picture(HUB_CAMERA_ID)
    _same(before, after)
    assert after.provided.keys() == {ENTRY_ID}


SCENARIOS |= {
    f"own_entry_removed_before_a_power_cut{cut}_with_its_hub_disabled": Scenario(
        HUB_FIXTURE,
        partial(_own_entry_removed_before_a_power_cut_with_its_hub_disabled, devices),
    )
    for cut, devices in CUTS.items()
}


@_scenario(HUB_FIXTURE)
async def _own_entry_removed_before_a_power_cut_with_the_record_lost(
    world: World,
) -> None:
    """The own entry of a relayed camera is removed, then the power is cut.

    The hub has no record any more at the next start, which tells how it lists
    the camera: it gets what the entry that is gone left all the same.
    """
    before, kept, stored = await _own_entry_lost(world)
    assert await world.hass.config_entries.async_unload(ENTRY_ID)
    await async_remove_record(world.hass, ENTRY_ID)
    await world.restart(Order.TOGETHER, stored)
    await world.give_up()
    _adopted(world, before, kept)


@_scenario(HUB_FIXTURE)
async def _own_entry_removed_before_a_power_cut_with_the_record_unreadable(
    world: World,
) -> None:
    """The own entry of a relayed camera is removed, then the power is cut.

    Home Assistant cannot read the record of the hub at the next start, which
    the setup of the hub waits for: the record stays as it is, and what the
    entry that is gone left stays with the hub.
    """
    before, kept, stored = await _own_entry_lost(world)
    recorded, load = await async_load_record(world.hass, ENTRY_ID), Store.async_load
    assert recorded is not None
    assert recorded["products"]

    async def refused(store: Store[Any]) -> Any:
        """Read a file, except the record of the hub."""
        if store.key == f"{DOMAIN}.{ENTRY_ID}":
            raise HomeAssistantError("Error while loading")
        return await load(store)

    with patch.object(Store, "async_load", refused):
        await world.restart(Order.TOGETHER, stored)
        assert world.hub.entry.state is ConfigEntryState.SETUP_RETRY
        assert world.hub.entry.error_reason_translation_key == "record_unreadable"
    assert await async_load_record(world.hass, ENTRY_ID) == recorded
    assert world.removed() == []
    await world.refresh(2, OUTAGE_STEP)
    await world.give_up()
    _adopted(world, before, kept)
    world.warned = world.warnings()


@_scenario()
async def _own_entry_listed_apart_removed_before_a_power_cut(world: World) -> None:
    """The own entry of a camera its hub lists apart is removed before a power cut.

    The hub provides nothing of what the entry did, so that goes at the next
    start without waiting for the hub, which refuses its list of these cameras.
    """
    own, before = await _steady(world)
    stored = world.stored()
    await world.remove(own.entry.entry_id)
    world.removed()
    world.hub.fake.set(catalog.GENERAL_CAMERAS.method, min(REQUEST_REFUSALS))
    await world.restart(Order.TOGETHER, stored)
    after = world.picture(GARDEN_APART)
    _same(before, after)
    assert (after.owner, after.via) == (ENTRY_ID, ENTRY_ID)
    assert after.provided == {ENTRY_ID: HUB_ONLY}
    assert sorted(world.removed()) == sorted(
        entity_id
        for unique_id, entity_id in before.entity_ids.items()
        if unique_id not in after.entity_ids
    )


@_scenario()
async def _entity_of_another_integration_without_its_entry(world: World) -> None:
    """Another integration keeps an entity whose entry Home Assistant no longer knows.

    The entity has no device, as those the integration removes when their
    entry is gone.
    """
    guest = MockConfigEntry(domain="guest")
    guest.add_to_hass(world.hass)
    entity = er.async_get(world.hass).async_get_or_create(
        SWITCH_DOMAIN, guest.domain, "relay", config_entry=guest
    )
    stored = world.stored()
    await world.remove(guest.entry_id)
    await world.start()
    await world.restart(Order.TOGETHER, stored)
    assert er.async_get(world.hass).async_get(entity.entity_id) == entity


async def _hub_disabled_state(world: World) -> Picture:
    """Disable the hub of a camera set up on its own."""
    _, before = await _steady(world)
    await world.disable(ENTRY_ID)
    assert world.picture(GARDEN_APART) == before
    assert {
        entity.disabled_by
        for entity in er.async_entries_for_config_entry(
            er.async_get(world.hass), ENTRY_ID
        )
        if entity.device_id == before.device
    } == {er.RegistryEntryDisabler.CONFIG_ENTRY}
    placeholders = _refused(
        await world.remove_by_hand(GARDEN_APART), "remove_listed_root_device"
    )
    assert placeholders == {"device": GARDEN, "hub": HUB_TITLES[GENERAL_HUB]}
    return before


@_scenario()
async def _hub_disabled(world: World) -> None:
    """The hub of a camera set up on its own is disabled."""
    await _hub_disabled_state(world)


@_scenario()
async def _hub_enabled(world: World) -> None:
    """The disabled hub of a camera set up on its own is enabled again."""
    before = await _hub_disabled_state(world)
    await world.disable(ENTRY_ID, disabled=False)
    assert world.picture(GARDEN_APART) == before
    assert world.states(before, HUB_ONLY) - {STATE_UNAVAILABLE}


@_scenario()
async def _hub_removed_without_own_entry(world: World) -> None:
    """The hub of a camera only it had is removed, then the camera gets an entry."""
    await world.start()
    before = world.picture(GARDEN_APART)
    await world.remove(ENTRY_ID)
    assert world.devices(GARDEN_APART) == []
    own = await world.add(GARDEN_APART)
    after = world.picture(GARDEN_APART)
    assert (after.device, after.owner, after.via) == (
        before.device,
        own.entry.entry_id,
        None,
    )
    assert after.provided.keys() == {own.entry.entry_id}


@_scenario()
async def _hub_disabled_without_own_entry(world: World) -> None:
    """The hub of a camera only it had is disabled, then enabled."""
    await world.start()
    before = world.picture(GARDEN_APART)
    entities = er.async_get(world.hass)

    def disablers() -> set[er.RegistryEntryDisabler | None]:
        """Return how the entities of the camera are disabled."""
        return {
            entity.disabled_by
            for entity in er.async_entries_for_device(
                entities, before.device, include_disabled_entities=True
            )
        }

    await world.disable(ENTRY_ID)
    assert world.picture(GARDEN_APART) == before
    assert disablers() == {er.RegistryEntryDisabler.CONFIG_ENTRY}
    await world.disable(ENTRY_ID, disabled=False)
    assert world.picture(GARDEN_APART) == before
    assert disablers() == {None}


@_scenario()
async def _unlisted_with_own_entry(world: World) -> None:
    """A camera set up on its own is removed from its hub in the Tapo app."""
    own = await world.own(GARDEN_APART, setup=False)
    await world.start()
    before = world.picture(GARDEN_APART)
    direct = _direct(before, own)
    _told(world)
    _unlist(world, GARDEN_APART)
    await world.refresh(LETTING_GO)
    after = world.picture(GARDEN_APART)
    _same(before, after)
    assert (after.owner, after.via) == (own.entry.entry_id, None)
    assert after.provided == {own.entry.entry_id: direct}
    assert _told(world) == [LET_GO.format(product=GARDEN, hub=HUB_TITLES[GENERAL_HUB])]


async def _detached(world: World) -> tuple[Picture, JsonObject]:
    """Let the hub let go of a camera only it had, removed from it in the Tapo app.

    The picture is the one before, with the entry the hub listed the camera
    with.
    """
    await world.start()
    before = world.picture(GARDEN_APART)
    _told(world)
    entry = _unlist(world, GARDEN_APART)
    await world.refresh(LETTING_GO)
    after = world.picture(GARDEN_APART)
    assert (after.device, after.owner, after.via, after.provided) == (
        before.device,
        ENTRY_ID,
        None,
        {},
    )
    assert _told(world) == [LET_GO.format(product=GARDEN, hub=HUB_TITLES[GENERAL_HUB])]
    return before, entry


@_scenario()
async def _unlisted_without_own_entry(world: World) -> None:
    """A camera only its hub had is removed from the hub in the Tapo app."""
    await _detached(world)


@_scenario()
async def _detached_deleted(world: World) -> None:
    """The user deletes the device of a camera its hub let go."""
    await _detached(world)
    answer = await world.remove_by_hand(GARDEN_APART)
    assert answer["success"]
    assert world.devices(GARDEN_APART) == []


@_scenario()
async def _deleted_before_a_power_cut(world: World) -> None:
    """The user deletes a camera its hub no longer lists, then the power is cut.

    Home Assistant had not stored its registries since, while the record of the
    hub holds the camera no more: the device comes back at the next start, and
    the hub, which never answers a complete child list, lets it go.
    """
    await world.start()
    before = world.picture(GARDEN_APART)
    _unlist(world, GARDEN_APART)
    await world.refresh()
    stored = world.stored(devices=True)
    assert (await world.remove_by_hand(GARDEN_APART))["success"]
    await world.refresh()
    assert GARDEN_APART not in _root_coordinator(world.hub).record.products
    await world.restart(Order.TOGETHER, stored)
    await world.refresh(LETTING_GO)
    after = world.picture(GARDEN_APART)
    assert (after.device, after.owner, after.via) == (before.device, ENTRY_ID, None)
    assert after.provided == {}


@_scenario()
async def _detached_given_own_entry(world: World) -> None:
    """A camera its hub let go is given an entry of its own."""
    before, _ = await _detached(world)
    own = await world.add(GARDEN_APART)
    after = world.picture(GARDEN_APART)
    _same(before, after)
    assert (after.owner, after.via) == (own.entry.entry_id, None)
    assert after.provided.keys() == {own.entry.entry_id}
    _direct(after, own)


@_scenario()
async def _detached_listed_again(world: World) -> None:
    """A camera its hub let go is listed by the hub again under the same identifier."""
    await world.start()
    before = world.picture(GARDEN_APART)
    entry = _unlist(world, GARDEN_APART)
    await world.refresh(LETTING_GO)
    _list_again(world, entry)
    await world.settle()
    after = world.picture(GARDEN_APART)
    _same(before, after)
    assert after == before


@_scenario()
async def _own_entry_listed_again(world: World) -> None:
    """A camera set up on its own, which its hub let go, is listed by the hub again."""
    own = await world.own(GARDEN_APART, setup=False)
    await world.start()
    before = world.picture(GARDEN_APART)
    entry = _unlist(world, GARDEN_APART)
    await world.refresh(LETTING_GO)
    _list_again(world, entry)
    await world.settle()
    after = world.picture(GARDEN_APART)
    _same(before, after)
    assert after == before
    assert after.owner == own.entry.entry_id


@_scenario()
async def _own_device_deleted_while_listed(world: World) -> None:
    """The user deletes the device of a camera set up on its own that its hub lists."""
    await world.own(GARDEN_APART, setup=False)
    await world.start()
    before = world.picture(GARDEN_APART)
    placeholders = _refused(
        await world.remove_by_hand(GARDEN_APART), "remove_listed_root_device"
    )
    assert placeholders == {"device": GARDEN, "hub": HUB_TITLES[GENERAL_HUB]}
    assert world.picture(GARDEN_APART) == before


@_scenario()
async def _own_device_deleted_unlisted(world: World) -> None:
    """The user deletes the device of a camera set up on its own that no hub lists."""
    await world.own(GARDEN_APART)
    before = world.picture(GARDEN_APART)
    placeholders = _refused(
        await world.remove_by_hand(GARDEN_APART), "remove_root_device"
    )
    assert placeholders == {"device": GARDEN}
    assert world.picture(GARDEN_APART) == before


@_scenario()
async def _let_go_listed_by_second_hub(world: World) -> None:
    """A camera set up on its own, which its hub let go, is listed by another hub."""
    own, before = await _steady(world)
    direct = _direct(before, own)
    _unlist(world, GARDEN_APART)
    await world.refresh(LETTING_GO)
    second = world.second(GENERAL_HUB)
    await world.add_hub(second)
    after = world.picture(GARDEN_APART)
    _same(before, after)
    assert (after.owner, after.via) == (own.entry.entry_id, SECOND_ENTRY_ID)
    assert after.provided == {own.entry.entry_id: direct, SECOND_ENTRY_ID: HUB_ONLY}
    assert after.entity_ids == before.entity_ids


async def _let_go_while_second_hub_away(disabled: bool, world: World) -> None:
    """A hub lets a camera go that another hub, out of reach or disabled, still lists.

    The user may not delete it while that hub is only out of reach, since it
    shows the camera again once it answers; a disabled one shows nothing.
    """
    await world.start()
    before = world.picture(GARDEN_APART)
    second = world.second(GENERAL_HUB)
    await world.add_hub(second)
    if disabled:
        await world.disable(SECOND_ENTRY_ID)
    else:
        world.down(second)
        await world.refresh(3)
        world.warned = world.warnings()
    _unlist(world, GARDEN_APART)
    await world.refresh(LETTING_GO)
    answer = await world.remove_by_hand(GARDEN_APART)
    if disabled:
        assert answer["success"]
        assert world.devices(GARDEN_APART) == []
        return
    assert _refused(answer, "remove_listed_camera") == {
        "device": GARDEN,
        "hub": SECOND_TITLE,
    }
    world.up(second)
    await world.refresh(3, OUTAGE_STEP)
    after = world.picture(GARDEN_APART)
    _same(before, after)
    assert (after.owner, after.via) == (SECOND_ENTRY_ID, SECOND_ENTRY_ID)
    assert after.provided == {SECOND_ENTRY_ID: HUB_ONLY}


SCENARIOS |= {
    f"let_go_while_second_hub_is_{'disabled' if disabled else 'offline'}": Scenario(
        GENERAL_HUB, partial(_let_go_while_second_hub_away, disabled)
    )
    for disabled in (False, True)
}


def _root_coordinator(hub: Hub) -> Any:
    """Return the coordinator of the device of a loaded hub."""
    runtime = hub.entry.runtime_data
    return runtime.coordinators[runtime.device.info.device_id]


@_scenario()
async def _let_go_by_two_hubs_before_a_relay(world: World) -> None:
    """The user deletes a camera as the hub that would take it answers without it.

    That hub showed the camera at its latest relay, but its latest list no
    longer holds it: it would not take the device over.
    """
    await world.start()
    second = world.second(GENERAL_HUB)
    await world.add_hub(second)
    world.down(second)
    await world.refresh(3)
    world.warned = world.warnings()
    for hub in (world.hub, second):
        _unlist(world, GARDEN_APART, hub)
    await world.refresh(LETTING_GO)
    _refused(await world.remove_by_hand(GARDEN_APART), "remove_listed_camera")
    world.up(second)
    await _root_coordinator(second).device.async_refresh()
    assert (await world.remove_by_hand(GARDEN_APART))["success"]
    await world.refresh(3, OUTAGE_STEP)
    assert world.devices(GARDEN_APART) == []


@_scenario()
async def _two_hubs_show(world: World) -> None:
    """A camera set up on its own is listed by two hubs, which both show it."""
    _, before = await _steady(world)
    second = world.second(GENERAL_HUB)
    _told(world)
    await world.add_hub(second)
    assert world.picture(GARDEN_APART) == before
    leaving = LEAVING.format(product=GARDEN)
    assert _told(world).count(leaving) == 1
    assert GARDEN_APART in _root_coordinator(second).listing.elsewhere
    for order in Order:
        await world.restart(order)
        assert world.picture(GARDEN_APART) == before
        assert _told(world).count(leaving) == 1
    for hub in (second, world.hub):
        await world.reload(hub.entry.entry_id)
        assert world.picture(GARDEN_APART) == before
    assert GARDEN_APART in _root_coordinator(second).listing.elsewhere


@_scenario()
async def _hub_removed_second_shows(world: World) -> None:
    """The hub of a camera only it had is removed while another hub lists it."""
    await world.start()
    before = world.picture(GARDEN_APART)
    second = world.second(GENERAL_HUB)
    await world.add_hub(second)
    assert world.picture(GARDEN_APART) == before
    _told(world)
    await world.remove(ENTRY_ID)
    after = world.picture(GARDEN_APART)
    _same(before, after)
    assert (after.owner, after.via) == (SECOND_ENTRY_ID, SECOND_ENTRY_ID)
    assert after.provided == {SECOND_ENTRY_ID: HUB_ONLY}
    assert after.entity_ids == before.entity_ids
    assert _told(world) == [
        HANDED_BACK.format(product=product, hub=SECOND_TITLE) for product in BOTH
    ]


async def _deleted_under_the_hub_that_takes_it(
    fixture: str, device_id: str, in_part: bool, world: World
) -> None:
    """The hub of a camera is removed while another one, where it was deleted, lists it.

    The user deleted the camera once that other hub let it go, so that Home
    Assistant would give that hub the deleted device back, with none of what
    the user set on the one the camera has since. The latest list of that hub
    was read in part when told.
    """
    second = world.second(fixture)
    await world.add_hub(second)
    deleted = world.picture(device_id)
    listed = _unlist(world, device_id, second)
    await world.refresh(LETTING_GO)
    assert (await world.remove_by_hand(device_id))["success"]
    await world.add_hub()
    dr.async_get(world.hass).async_update_device(
        world.device(device_id).id, name_by_user=NAMED
    )
    before = world.picture(device_id)
    assert (before.owner, before.via) == (ENTRY_ID, ENTRY_ID)
    assert before.device != deleted.device
    _list_again(world, listed, second)
    await world.settle()
    assert device_id in _root_coordinator(second).listing.elsewhere
    if in_part:
        _list_more(second.fake, "noise")
        await world.refresh()
        assert not _root_coordinator(second).listing.lists(before.device)
    assert world.picture(device_id) == before
    await world.remove(ENTRY_ID)
    after = world.picture(device_id)
    _same(before, after)
    assert after.entity_ids == before.entity_ids
    assert (after.owner, after.via) == (SECOND_ENTRY_ID, SECOND_ENTRY_ID)
    assert world.device(device_id).name_by_user == NAMED


SCENARIOS |= {
    f"deleted_under_the_hub_that_takes_it_{listed}{read}": Scenario(
        fixture,
        partial(_deleted_under_the_hub_that_takes_it, fixture, device_id, in_part),
    )
    for listed, (fixture, device_id) in LISTED.items()
    for read, in_part in (("", False), ("_in_part", True))
}


async def _hub_removed_once_the_other_one_misses_its_camera(
    fixture: str, device_id: str, world: World
) -> None:
    """The hub of a camera is removed as the hub that left it the camera lists it no more.

    That other hub read its list in full without the camera and has not relayed
    it yet: the device leaves with the hub removed.
    """
    await world.start()
    second = world.second(fixture)
    await world.add_hub(second)
    root = _root_coordinator(second)
    assert root.listing.elsewhere[device_id] == world.device(device_id).id
    _unlist(world, device_id, second)
    await root.device.async_refresh()
    await world.remove(ENTRY_ID)
    await world.refresh(LETTING_GO)
    assert world.devices(device_id) == []


SCENARIOS |= {
    f"hub_removed_once_the_other_one_misses_its_camera_{listed}": Scenario(
        fixture,
        partial(_hub_removed_once_the_other_one_misses_its_camera, fixture, device_id),
    )
    for listed, (fixture, device_id) in LISTED.items()
}


async def _own_entry_removed_once_let_go(device_id: str, world: World) -> None:
    """The own entry of a camera is removed once its hub let the camera go.

    The device leaves with the entry, although the record of the hub still
    holds the camera. It leaves at the next start as well, when the power was
    cut before Home Assistant stored its registries.
    """
    own = await world.own(device_id, setup=False)
    await world.start()
    _unlist(world, device_id)
    await world.refresh(LETTING_GO)
    before = world.picture(device_id)
    assert (before.owner, before.via) == (own.entry.entry_id, None)
    record = await async_load_record(world.hass, ENTRY_ID)
    assert record is not None
    assert device_id in record["products"]
    stored = world.stored(devices=True)
    await world.hass.config_entries.async_remove(own.entry.entry_id)
    assert world.devices(device_id) == []
    await world.restart(Order.TOGETHER, stored)
    assert world.devices(device_id) == []


SCENARIOS |= {
    f"own_entry_removed_once_let_go_{listed}": Scenario(
        fixture, partial(_own_entry_removed_once_let_go, device_id)
    )
    for listed, (fixture, device_id) in LISTED.items()
}


@_scenario()
async def _own_entry_removed_beside_a_camera_of_its_address(world: World) -> None:
    """The own entry of a camera is removed as its hub lists another one by its address.

    The hub listed both with that address, then let the camera go, whose device
    keeps it: the device leaves with its entry all the same.
    """
    entry = _unlist(world, PORCH_APART)
    own = await world.own(GARDEN_APART, setup=False)
    await world.start()
    _list_with_mac(world.hub, GARDEN_APART, SPARE_MAC)
    await world.refresh(2)
    _list_again(world, entry, mac=SPARE_MAC)
    world.hub.keys[PORCH_APART] = link_identifier(world.hub.key, PORCH_APART)
    await world.settle()
    _unlist(world, GARDEN_APART)
    await world.refresh(LETTING_GO)
    assert world.picture(GARDEN_APART).via is None
    assert (DOMAIN, mac_identifier(SPARE_MAC)) in world.device(GARDEN_APART).identifiers
    porch = world.picture(PORCH_APART)
    await world.remove(own.entry.entry_id)
    assert world.devices(GARDEN_APART) == []
    assert world.picture(PORCH_APART) == porch


@_scenario()
async def _hub_offline(world: World) -> None:
    """The hub of a camera set up on its own goes offline."""
    own, before = await _steady(world)
    dr.async_get(world.hass).async_update_device(world.root(), name_by_user=NAMED)
    direct = _direct(before, own)
    world.down()
    await world.refresh(3)
    assert world.picture(GARDEN_APART) == before
    assert world.states(before, HUB_ONLY) == {STATE_UNAVAILABLE}
    assert STATE_UNAVAILABLE not in world.states(before, direct)
    placeholders = _refused(
        await world.remove_by_hand(GARDEN_APART), "remove_listed_root_device"
    )
    assert placeholders == {"device": GARDEN, "hub": NAMED}
    world.warned = world.warnings()


def _unreachable(world: World, own: TapoKasaOwnEntry) -> ir.IssueEntry | None:
    """Return the repair issue of the device of an entry of its own out of reach."""
    return ir.async_get(world.hass).async_get_issue(
        DOMAIN, f"device_unreachable_{own.entry.entry_id}"
    )


@_scenario()
async def _camera_offline(world: World) -> None:
    """A camera set up on its own, which its hub lists, goes offline."""
    own, before = await _steady(world)
    direct = _direct(before, own)
    own.reach(False)
    await world.refresh(OUTAGE_STEPS, OUTAGE_STEP)
    assert world.picture(GARDEN_APART) == before
    assert world.states(before, direct) == {STATE_UNAVAILABLE}
    assert STATE_UNAVAILABLE not in world.states(before, HUB_ONLY)
    assert _unreachable(world, own) is not None
    world.warned = world.warnings()


@_scenario()
async def _own_entry_unreachable(world: World) -> None:
    """A camera only its hub had gets an entry of its own, out of reach for hours.

    The hub that shows the camera keeps its device until the entry connects,
    while the outage of the entry raises its repair issue as any other.
    """
    await world.start()
    before = world.picture(GARDEN_APART)
    _told(world)
    own = await world.add(GARDEN_APART, reachable=False)
    assert own.entry.state is ConfigEntryState.SETUP_RETRY
    assert own.entry.reason
    assert world.picture(GARDEN_APART) == before
    await world.refresh(OUTAGE_STEPS, OUTAGE_STEP)
    assert world.picture(GARDEN_APART) == before
    assert _told(world) == []
    assert _unreachable(world, own) is not None
    world.warned = world.warnings()
    own.reach(True)
    await world.refresh(1, OUTAGE_STEP)
    assert own.entry.state is ConfigEntryState.LOADED
    after = world.picture(GARDEN_APART)
    _same(before, after)
    _direct(after, own)
    assert after.provided[ENTRY_ID] == HUB_ONLY
    assert _unreachable(world, own) is None


@_scenario(HUB_FIXTURE)
async def _relayed_own_entry_unreachable(world: World) -> None:
    """A camera its hub relays gets an entry of its own, out of reach for hours.

    The hub, which relays the camera, keeps its device with everything it
    provides, and no outage counts. The entry takes the device once it
    connects, with everything but the battery, which the hub alone relays, and
    adds what only the camera tells.
    """
    await world.start()
    before = world.picture(HUB_CAMERA_ID)
    _told(world)
    own = await world.add(HUB_CAMERA_ID, reachable=False)
    assert world.picture(HUB_CAMERA_ID) == before
    await world.refresh(OUTAGE_STEPS, OUTAGE_STEP)
    assert own.entry.state is ConfigEntryState.SETUP_RETRY
    assert own.entry.reason == RELAYED.format(hub=HUB_TITLES[HUB_FIXTURE])
    assert world.picture(HUB_CAMERA_ID) == before
    assert _told(world) == []
    assert _unreachable(world, own) is None
    world.warned = world.warnings()
    own.reach(True)
    await world.refresh(1, OUTAGE_STEP)
    assert own.entry.state is ConfigEntryState.LOADED
    after = world.picture(HUB_CAMERA_ID)
    _same(before, after)
    assert (after.owner, after.via) == (own.entry.entry_id, ENTRY_ID)
    assert after.provided.keys() == {own.entry.entry_id}
    assert after.provided[own.entry.entry_id] > before.provided[ENTRY_ID] - {"battery"}
    assert world.removed() == [before.entity_ids[f"{world.key(HUB_CAMERA_ID)}_battery"]]


async def _own_entry_refused(device_id: str, world: World) -> None:
    """Home Assistant refuses the entry of its own of a camera, of a later version.

    The entry never connects, so the hub that lists the camera keeps its
    device, at every start.
    """
    await world.start()
    before = world.picture(device_id)
    _told(world)
    own = await world.own(device_id, setup=False)
    world.hass.config_entries.async_update_entry(
        own.entry, version=own.entry.version + 1
    )
    assert not await world.hass.config_entries.async_setup(own.entry.entry_id)
    await world.settle()
    assert own.entry.state is ConfigEntryState.MIGRATION_ERROR
    assert world.picture(device_id) == before
    assert await world.hass.config_entries.async_unload(ENTRY_ID)
    assert await world.hass.config_entries.async_setup(ENTRY_ID)
    await world.settle()
    assert world.picture(device_id) == before
    assert _told(world) == []
    world.warned = world.warnings()


SCENARIOS |= {
    f"own_entry_refused_{name}": Scenario(
        fixture, partial(_own_entry_refused, device_id)
    )
    for name, fixture, device_id in (
        ("listed_apart", GENERAL_HUB, GARDEN_APART),
        ("relayed", HUB_FIXTURE, HUB_CAMERA_ID),
    )
}


async def _own_account_refused(device_id: str, world: World) -> None:
    """A camera refuses the account of the entry of its own from the first attempt.

    The entry, which asks for the account again, never connected: the hub that
    lists the camera keeps its device at every start, until the camera accepts
    the account.
    """
    await world.start()
    before = world.picture(device_id)
    _told(world)
    own = await world.own(device_id, setup=False)
    data = own.entry.data
    world.hass.config_entries.async_update_entry(
        own.entry, data=data | {CONF_PASSWORD: "refused"}
    )
    await world.reload(own.entry.entry_id)
    for order in (None, *Order):
        if order is not None:
            await world.restart(order)
        assert own.entry.state is ConfigEntryState.SETUP_ERROR
        assert flow_sources(world.hass) == [SOURCE_REAUTH]
        assert world.picture(device_id) == before
    assert _told(world) == []
    world.warned = world.warnings()
    world.hass.config_entries.async_update_entry(own.entry, data=data)
    await world.reload(own.entry.entry_id)
    assert own.entry.state is ConfigEntryState.LOADED
    after = world.picture(device_id)
    _same(before, after)
    assert (after.owner, after.via) == (own.entry.entry_id, ENTRY_ID)


SCENARIOS |= {
    f"own_account_refused_{name}": Scenario(
        fixture, partial(_own_account_refused, device_id)
    )
    for name, fixture, device_id in (
        ("listed_apart", GENERAL_HUB, GARDEN_APART),
        ("relayed", HUB_FIXTURE, HUB_CAMERA_ID),
    )
}


@_scenario()
async def _second_hub_refused(world: World) -> None:
    """Home Assistant refuses the hub that shows a camera another one lists too.

    The refused hub shows nothing: the other one takes the camera, with its
    device.
    """
    second = world.second(GENERAL_HUB)
    await world.add_hub(second)
    await world.start()
    before = world.picture(GARDEN_APART)
    assert (before.owner, before.via) == (SECOND_ENTRY_ID, SECOND_ENTRY_ID)
    entries = world.hass.config_entries
    assert await entries.async_unload(SECOND_ENTRY_ID)
    entries.async_update_entry(second.entry, version=second.entry.version + 1)
    assert not await entries.async_setup(SECOND_ENTRY_ID)
    assert second.entry.state is ConfigEntryState.MIGRATION_ERROR
    await world.settle()
    after = world.picture(GARDEN_APART)
    _same(before, after)
    assert (after.owner, after.via) == (ENTRY_ID, ENTRY_ID)
    assert after.provided == {ENTRY_ID: HUB_ONLY}
    world.warned = world.warnings()


async def _reloaded(world: World, entry_id: str) -> None:
    """Reload an entry of a camera set up on its own next to its hub, nothing moving."""
    _, before = await _steady(world)
    await world.reload(entry_id)
    assert world.picture(GARDEN_APART) == before


@_scenario()
async def _own_entry_reloaded(world: World) -> None:
    """The entry of its own of a camera its hub lists is reloaded."""
    await _reloaded(world, OWN_ENTRY_ID)


@_scenario()
async def _hub_reloaded(world: World) -> None:
    """The hub of a camera set up on its own is reloaded."""
    await _reloaded(world, ENTRY_ID)


def _firmware(fake: FakeDevice, version: str) -> None:
    """Make a device reached directly report a firmware version."""
    answer = fake.responses["getDeviceInfo"]
    info = answer["device_info"]
    fake.set(
        "getDeviceInfo",
        answer
        | {
            "device_info": info
            | {"basic_info": info["basic_info"] | {"sw_version": version}}
        },
    )


async def _updated(world: World, own_entry: bool) -> None:
    """Give the camera set up on its own or its hub a new firmware, nothing moving."""
    own, before = await _steady(world)
    world.infos()
    fake, title = (
        (own.device, GARDEN) if own_entry else (world.hub.fake, HUB_TITLES[GENERAL_HUB])
    )
    _firmware(fake, NEW_FIRMWARE)
    await world.settle()
    assert world.picture(GARDEN_APART) == before
    assert [
        message.startswith(ANY_REASON.format(title=title))
        for message in world.infos()
        if message.startswith("Reloading")
    ] == [True]


@_scenario()
async def _own_entry_updated(world: World) -> None:
    """The camera set up on its own, which its hub lists, runs a new firmware."""
    await _updated(world, own_entry=True)


@_scenario()
async def _hub_updated(world: World) -> None:
    """The hub of a camera set up on its own runs a new firmware."""
    await _updated(world, own_entry=False)


@_scenario()
async def _all_reloaded(world: World) -> None:
    """Every entry of the integration is reloaded at once."""
    _, before = await _steady(world)
    entries = world.hass.config_entries
    await asyncio.gather(
        *(
            entries.async_reload(entry.entry_id)
            for entry in entries.async_entries(DOMAIN)
        )
    )
    await world.settle()
    assert world.picture(GARDEN_APART) == before


@_scenario()
async def _listed_camera_deleted(world: World) -> None:
    """The user deletes the device of a camera its hub lists apart and has alone."""
    await world.start()
    before = world.picture(GARDEN_APART)
    placeholders = _refused(
        await world.remove_by_hand(GARDEN_APART), "remove_listed_camera"
    )
    assert placeholders == {"device": GARDEN, "hub": HUB_TITLES[GENERAL_HUB]}
    assert world.picture(GARDEN_APART) == before


@_scenario(HUB_FIXTURE)
async def _paired_devices_deleted(world: World) -> None:
    """The user deletes the devices of a camera and a sensor paired with their hub."""
    await world.start()
    for device_id, key in (
        (HUB_CAMERA_ID, "remove_paired_camera"),
        (HUB_SENSOR_ID, "remove_paired_device"),
    ):
        before = world.picture(device_id)
        placeholders = _refused(await world.remove_by_hand(device_id), key)
        assert placeholders["hub"] == HUB_TITLES[HUB_FIXTURE]
        assert world.picture(device_id) == before


@_scenario()
async def _deleted_while_list_cut(world: World) -> None:
    """The user deletes the device of a camera whose list its hub did not read in full."""
    await world.start()
    before = world.picture(GARDEN_APART)
    entries = list(general_entries(world.hub.fake.responses))
    _relist_apart(world.hub.fake, [*entries, "noise"])
    await world.refresh()
    assert (await world.remove_by_hand(GARDEN_APART))["success"]
    assert world.devices(GARDEN_APART) == []
    _relist_apart(world.hub.fake, entries)
    await world.settle()
    assert world.picture(GARDEN_APART) == before


@_scenario(HUB_FIXTURE)
async def _relayed_camera_unpaired(world: World) -> None:
    """A camera its hub relays is unpaired, joins the network, then gets its own entry."""
    await world.start()
    before = world.picture(HUB_CAMERA_ID)
    _told(world)
    _unlist(world, HUB_CAMERA_ID)
    await world.refresh(LETTING_GO)
    detached = world.picture(HUB_CAMERA_ID)
    assert (detached.device, detached.owner, detached.via, detached.provided) == (
        before.device,
        ENTRY_ID,
        None,
        {},
    )
    assert _told(world) == [
        LET_GO.format(product=HUB_CAMERA, hub=HUB_TITLES[HUB_FIXTURE])
    ]
    own = await world.add(HUB_CAMERA_ID)
    after = world.picture(HUB_CAMERA_ID)
    _same(before, after)
    assert (after.owner, after.via) == (own.entry.entry_id, None)
    assert after.provided.keys() == {own.entry.entry_id}
    assert before.provided[ENTRY_ID] & after.provided[own.entry.entry_id]


@_scenario(HUB_FIXTURE)
async def _sub_ghz_hub_added_again(world: World) -> None:
    """The hub of a sub-GHz sensor is removed, then added again."""
    await world.start()
    before = world.picture(HUB_SENSOR_ID)
    root = world.root()
    await world.remove(ENTRY_ID)
    assert world.devices(HUB_SENSOR_ID) == []
    again = world.again()
    await world.add_hub(again)
    after = world.picture(HUB_SENSOR_ID)
    _same(before, after)
    assert (after.owner, after.via) == (AGAIN_ENTRY_ID, AGAIN_ENTRY_ID)
    assert after.provided == {AGAIN_ENTRY_ID: before.provided[ENTRY_ID]}
    assert after.entity_ids == before.entity_ids
    assert world.root(again) == root


@_scenario()
async def _own_entry_added_hub_not_loaded(world: World) -> None:
    """A camera its hub had gets an entry of its own while the hub is not loaded."""
    await world.start()
    before = world.picture(GARDEN_APART)
    assert await world.hass.config_entries.async_unload(ENTRY_ID)
    own = await world.add(GARDEN_APART)
    moved = world.picture(GARDEN_APART)
    _same(before, moved)
    assert (moved.owner, moved.via) == (own.entry.entry_id, ENTRY_ID)
    direct = _direct(moved, own)
    await world.hass.config_entries.async_setup(ENTRY_ID)
    await world.settle()
    after = world.picture(GARDEN_APART)
    _same(before, after)
    assert after.provided == {own.entry.entry_id: direct, ENTRY_ID: HUB_ONLY}


@_scenario()
async def _own_entry_enabled_after_hub_removed(world: World) -> None:
    """The hub of a camera whose own entry is disabled is removed, then that is enabled."""
    own, before = await _steady(world)
    direct = _direct(before, own)
    await world.disable(own.entry.entry_id)
    _told(world)
    world.removed()
    await world.remove(ENTRY_ID)
    given = world.picture(GARDEN_APART)
    _same(before, given)
    assert (given.owner, given.via) == (own.entry.entry_id, None)
    assert given.provided == {own.entry.entry_id: direct}
    assert _told(world) == [GIVEN_BACK.format(product=GARDEN, own=own.entry.title)]
    await world.disable(own.entry.entry_id, disabled=False)
    after = world.picture(GARDEN_APART)
    _same(before, after)
    assert (after.owner, after.via) == (own.entry.entry_id, None)
    assert after.provided == {own.entry.entry_id: direct}
    assert set(world.removed()).isdisjoint(after.entity_ids.values())


@_scenario(HUB_FIXTURE)
async def _hub_removed_while_own_entry_waits(world: World) -> None:
    """The hub that relays a camera its own entry cannot reach is removed.

    The entry never connected, and knows the camera by the identifier its hub
    lists it under alone, which only the registry device tells once the hub
    is gone. The hub is then added again, and relays the camera again.
    """
    await world.start()
    before = world.picture(HUB_CAMERA_ID)
    own = await world.add(HUB_CAMERA_ID, reachable=False, by_id=True)
    assert own.entry.state is ConfigEntryState.SETUP_RETRY
    assert world.picture(HUB_CAMERA_ID) == before
    await world.remove(ENTRY_ID)
    given = world.picture(HUB_CAMERA_ID)
    _same(before, given)
    assert (given.owner, given.via, given.provided) == (own.entry.entry_id, None, {})
    world.warned = world.warnings()
    await world.add_hub(world.again())
    after = world.picture(HUB_CAMERA_ID)
    _same(before, after)
    assert (after.owner, after.via) == (AGAIN_ENTRY_ID, AGAIN_ENTRY_ID)
    assert after.provided == {AGAIN_ENTRY_ID: before.provided[ENTRY_ID]}


@_scenario()
async def _hand_over_collides(world: World) -> None:
    """The hub of a camera is removed while its own entry has another device of it."""
    own = await world.own(GARDEN_APART, by_id=True, setup=False)
    await world.start()
    await world.disable(own.entry.entry_id)
    devices, device = dr.async_get(world.hass), world.device(GARDEN_APART)
    root = DOMAIN, entry_key(own.entry)
    devices.async_update_device(device.id, new_identifiers=device.identifiers - {root})
    other = devices.async_get_or_create(
        config_entry_id=own.entry.entry_id, identifiers={root}
    )
    _told(world)
    await world.remove(ENTRY_ID)
    assert _told(world) == []
    await world.disable(own.entry.entry_id, disabled=False)
    assert world.device(GARDEN_APART).id == other.id
    world.warned = [
        f"Could not hand {GARDEN} back to {own.entry.title}, so its device leaves "
        "with its entry"
    ]


@_scenario()
async def _hub_added_again(world: World) -> None:
    """The hub of a camera set up on its own is removed, then added again."""
    own, before = await _steady(world)
    direct = _direct(before, own)
    await world.remove(ENTRY_ID)
    again = world.again()
    await world.add_hub(again)
    after = world.picture(GARDEN_APART)
    _same(before, after)
    assert (after.owner, after.via) == (own.entry.entry_id, AGAIN_ENTRY_ID)
    assert after.provided == {own.entry.entry_id: direct, AGAIN_ENTRY_ID: HUB_ONLY}
    assert after.entity_ids == before.entity_ids


@_scenario()
async def _deleted_entity_back(world: World) -> None:
    """The user deletes an entity only the hub provides, then the owner changes."""
    await world.start()
    before = world.picture(GARDEN_APART)
    unique_id = f"{world.key(GARDEN_APART)}_hub_recording"
    er.async_get(world.hass).async_remove(before.entity_ids[unique_id])
    await world.settle()
    assert unique_id not in world.picture(GARDEN_APART).entity_ids
    await world.add(GARDEN_APART)
    after = world.picture(GARDEN_APART)
    assert after.entity_ids[unique_id] == before.entity_ids[unique_id]


@_scenario()
async def _removed_while_hub_retries(world: World) -> None:
    """The entry of its own of a camera is removed while its hub sets up again."""
    own, before = await _steady(world)
    world.down()
    await world.reload(ENTRY_ID)
    assert world.hub.entry.state is ConfigEntryState.SETUP_RETRY
    world.warned = world.warnings()
    _unlist(world, GARDEN_APART)
    _told(world)
    await world.remove(own.entry.entry_id)
    del world.owns[GARDEN_APART]
    world.up()
    await world.refresh(LETTING_GO, OUTAGE_STEP)
    after = world.picture(GARDEN_APART)
    assert (after.device, after.owner, after.via, after.provided) == (
        before.device,
        ENTRY_ID,
        None,
        {},
    )
    assert _told(world) == [
        HANDED_BACK.format(product=GARDEN, hub=HUB_TITLES[GENERAL_HUB]),
        LET_GO.format(product=GARDEN, hub=HUB_TITLES[GENERAL_HUB]),
    ]


@_scenario()
async def _own_entry_added_hub_disabled(world: World) -> None:
    """A camera of a disabled hub gets an entry of its own."""
    await world.start()
    before = world.picture(GARDEN_APART)
    devices = dr.async_get(world.hass)
    await world.disable(ENTRY_ID)
    assert devices.async_get(before.device).disabled_by is (
        dr.DeviceEntryDisabler.CONFIG_ENTRY
    )
    own = await world.add(GARDEN_APART)
    moved = world.picture(GARDEN_APART)
    _same(before, moved)
    assert (moved.owner, moved.via) == (own.entry.entry_id, ENTRY_ID)
    assert devices.async_get(before.device).disabled_by is None
    direct = _direct(moved, own)
    await world.disable(ENTRY_ID, disabled=False)
    after = world.picture(GARDEN_APART)
    assert after.provided == {own.entry.entry_id: direct, ENTRY_ID: HUB_ONLY}
    assert STATE_UNAVAILABLE not in world.states(after, HUB_ONLY)


async def _hub_disabled_own_entry_out_of_reach(device_id: str, world: World) -> None:
    """The hub that holds a camera its own entry cannot reach is disabled.

    Home Assistant disables the device with the entry of the hub, which owns
    it, and with the device the entities of the other entry, across the
    attempts of that entry and a restart in every order. That entry takes the
    device, enabled with these entities, as soon as it connects, while the hub
    is still disabled, and everything is as before once the hub is enabled.
    """
    own = await world.own(device_id, setup=False)
    entry_id = own.entry.entry_id
    await world.start()
    before, registered = world.picture(device_id), _registered(world, device_id)
    assert (before.owner, before.via) == (entry_id, ENTRY_ID)
    await world.disable(entry_id)
    own.reach(False)
    await world.disable(entry_id, disabled=False)
    held = world.picture(device_id)
    assert (held.owner, held.via) == (ENTRY_ID, ENTRY_ID)
    assert world.disablers(device_id) == {ENTRY_ID: {None}, entry_id: {None}}
    _told(world)
    await world.disable(ENTRY_ID)
    for order in (None, *Order):
        if order is not None:
            await world.restart(order)
        await world.refresh(1, OUTAGE_STEP)
        assert own.entry.state is ConfigEntryState.SETUP_RETRY
        assert world.picture(device_id) == held
        assert world.device(device_id).disabled_by is (
            dr.DeviceEntryDisabler.CONFIG_ENTRY
        )
        assert world.disablers(device_id) == {
            ENTRY_ID: {er.RegistryEntryDisabler.CONFIG_ENTRY},
            entry_id: {er.RegistryEntryDisabler.DEVICE},
        }
    world.warned = world.warnings()
    own.reach(True)
    await world.refresh(1, OUTAGE_STEP)
    assert own.entry.state is ConfigEntryState.LOADED
    back = world.picture(device_id)
    _same(before, back)
    assert (back.owner, back.via) == (entry_id, ENTRY_ID)
    assert back.provided[entry_id] == before.provided[entry_id]
    assert world.device(device_id).disabled_by is None
    assert world.disablers(device_id)[entry_id] == {None}
    assert STATE_UNAVAILABLE not in world.states(back, back.provided[entry_id])
    assert world.removed() == []
    assert _told(world) == []
    await world.disable(ENTRY_ID, disabled=False)
    assert world.picture(device_id) == before
    assert _registered(world, device_id) == registered


SCENARIOS |= {
    f"hub_disabled_own_entry_out_of_reach_{name}": Scenario(
        fixture, partial(_hub_disabled_own_entry_out_of_reach, device_id)
    )
    for name, fixture, device_id in (
        ("listed_apart", GENERAL_HUB, GARDEN_APART),
        ("relayed", HUB_FIXTURE, HUB_CAMERA_ID),
    )
}


@_scenario(HUB_FIXTURE)
async def _relayed_takeover(world: World) -> None:
    """A camera on the network, paired with its hub again, stops answering directly.

    The hub, which relays the camera, takes its device over while the
    entry of its own cannot reach it, across every retry of that entry,
    every start of Home Assistant and every reload of the hub, until the
    camera, unpaired, answers on the network again. What the hub does not
    relay stays registered with the entry of its own, unavailable, and only
    what the hub alone relayed goes, as the hub lets the camera go.
    """
    own = await world.own(HUB_CAMERA_ID, setup=False)
    await world.start()
    before = world.picture(HUB_CAMERA_ID)
    assert (before.owner, before.via) == (own.entry.entry_id, ENTRY_ID)
    hub = HUB_TITLES[HUB_FIXTURE]
    _told(world)
    own.reach(False)
    await world.refresh(3)
    assert own.entry.state is ConfigEntryState.SETUP_RETRY
    assert own.entry.reason == RELAYED.format(hub=hub)
    taken = world.picture(HUB_CAMERA_ID)
    _same(before, taken)
    assert (taken.owner, taken.via) == (ENTRY_ID, ENTRY_ID)
    direct, relayed = before.provided[own.entry.entry_id], taken.provided[ENTRY_ID]
    assert relayed - direct == {"battery"}
    assert taken.provided[own.entry.entry_id] == direct - relayed
    assert world.states(taken, direct - relayed) == {STATE_UNAVAILABLE}
    assert _moves(world.infos()) == [
        f"Reloading {HUB_CAMERA} because a hub relays it",
        TAKEN_BACK.format(product=HUB_CAMERA, hub=hub),
    ]
    world.warned = world.warnings()
    for _ in range(3):
        await world.refresh(1, RETRY_STEP)
        assert own.entry.state is ConfigEntryState.SETUP_RETRY
        assert world.picture(HUB_CAMERA_ID) == taken
    for order in Order:
        await world.restart(order)
        assert world.picture(HUB_CAMERA_ID) == taken
        await world.reload(ENTRY_ID)
        assert world.picture(HUB_CAMERA_ID) == taken
    assert _moves(world.infos()) == []
    assert _unreachable(world, own) is None
    world.warned = world.warnings()
    _unlist(world, HUB_CAMERA_ID)
    own.reach(True)
    await world.refresh(1, OUTAGE_STEP)
    assert own.entry.state is ConfigEntryState.LOADED
    back = world.picture(HUB_CAMERA_ID)
    _same(before, back)
    assert back.owner == own.entry.entry_id
    assert back.provided == {own.entry.entry_id: direct, ENTRY_ID: {"battery"}}
    assert world.removed() == []
    await world.refresh(LETTING_GO)
    assert world.picture(HUB_CAMERA_ID).provided == {own.entry.entry_id: direct}
    assert world.removed() == [taken.entity_ids[f"{world.key(HUB_CAMERA_ID)}_battery"]]
    assert _told(world)[0] == HANDED_TO_OWN.format(product=HUB_CAMERA, hub=hub)


async def _taken_over(world: World) -> tuple[TapoKasaOwnEntry, Picture]:
    """Let a hub take over the camera an entry of its own stopped reaching."""
    own = await world.own(HUB_CAMERA_ID, setup=False)
    await world.start()
    assert world.device(HUB_CAMERA_ID).config_entry_id == own.entry.entry_id
    own.reach(False)
    await world.refresh(3)
    assert own.entry.state is ConfigEntryState.SETUP_RETRY
    world.warned = world.warnings()
    taken = world.picture(HUB_CAMERA_ID)
    assert (taken.owner, taken.via) == (ENTRY_ID, ENTRY_ID)
    assert STATE_UNAVAILABLE not in world.states(taken, {"battery"})
    world.removed()
    _told(world)
    return own, taken


async def _pair_again(world: World) -> None:
    """Pair the relayed camera again under another identifier, the earlier one let go."""
    fake = world.hub.fake
    listed = _unlist(world, HUB_CAMERA_ID)
    fake.children[OTHER_ID] = fake.children[HUB_CAMERA_ID]
    _list_again(world, listed, device_id=OTHER_ID)
    world.hub.keys[OTHER_ID] = world.key(HUB_CAMERA_ID)
    await world.refresh(LETTING_GO + 2)
    assert OTHER_ID in world.hub.entry.runtime_data.coordinators


async def _relayed_with_another_address(paired_again: bool, world: World) -> None:
    """The hub of a camera lists it with another MAC address than its own entry has.

    The entry connected, then stops reaching the camera while the hub relays
    it, under the identifier the camera reports, or paired again under another
    one: only the device, which carries every name of the camera, tells then
    that the hub relays the camera of that entry.
    """
    (listed,) = (
        entry
        for entry in _child_list(world.hub.fake)
        if entry["device_id"] == HUB_CAMERA_ID
    )
    await world.start()
    own = await _reporting(world, listed, HUB_CAMERA_ID, SPARE_MAC)
    if paired_again:
        await _pair_again(world)
    shown = OTHER_ID if paired_again else HUB_CAMERA_ID
    before = world.picture(shown)
    assert (before.owner, before.via) == (own.entry.entry_id, ENTRY_ID)
    own.reach(False)
    await world.refresh(3)
    for count in (0, OUTAGE_STEPS):
        await world.refresh(count, OUTAGE_STEP)
        assert own.entry.state is ConfigEntryState.SETUP_RETRY
        assert own.entry.reason == RELAYED.format(hub=HUB_TITLES[HUB_FIXTURE])
        after = world.picture(shown)
        assert (after.device, after.owner, after.via) == (
            before.device,
            ENTRY_ID,
            ENTRY_ID,
        )
    assert _unreachable(world, own) is None
    world.warned = world.warnings()


SCENARIOS |= {
    f"relayed_with_another_address{name}": Scenario(
        HUB_FIXTURE, partial(_relayed_with_another_address, paired_again)
    )
    for name, paired_again in (("", False), ("_paired_again", True))
}


@_scenario(HUB_FIXTURE)
async def _own_entry_removed_once_paired_again(world: World) -> None:
    """The entry of its own of a relayed camera paired again is removed.

    The device carries both identifiers the hub listed the camera under, and
    the record of the hub holds the latest one alone. The hub takes over what
    it provides itself, which never leaves the registry.
    """
    own = await world.own(HUB_CAMERA_ID, setup=False)
    await world.start()
    await _pair_again(world)
    before = world.picture(OTHER_ID)
    assert (before.owner, before.via) == (own.entry.entry_id, ENTRY_ID)
    world.removed()
    await world.remove(own.entry.entry_id)
    del world.owns[HUB_CAMERA_ID]
    await world.give_up()
    after = world.picture(OTHER_ID)
    _same(before, after)
    assert (after.owner, after.via) == (ENTRY_ID, ENTRY_ID)
    assert after.provided.keys() == {ENTRY_ID}
    assert before.entity_ids.keys() & after.entity_ids.keys()
    assert sorted(world.removed()) == sorted(
        entity_id
        for unique_id, entity_id in before.entity_ids.items()
        if unique_id not in after.entity_ids
    )


async def _lost_after_its_hub(world: World) -> tuple[TapoKasaOwnEntry, Picture]:
    """Disable the hub of a camera, then have its own entry take it and lose it.

    That entry stays loaded, and keeps the camera. The picture is the one
    before.
    """
    await world.start()
    before = world.picture(HUB_CAMERA_ID)
    await world.disable(ENTRY_ID)
    own = await world.add(HUB_CAMERA_ID)
    own.reach(False)
    await world.refresh(3)
    assert own.entry.state is ConfigEntryState.LOADED
    assert world.device(HUB_CAMERA_ID).config_entry_id == own.entry.entry_id
    world.removed()
    return own, before


async def _hub_enabled_while_its_camera_is_out_of_reach(
    offline: bool, world: World
) -> None:
    """A disabled hub is enabled while the own entry of its camera cannot reach it.

    The hub takes the camera back as soon as it reaches it, with what it alone
    relays, which never leaves the registry.
    """
    own, before = await _lost_after_its_hub(world)
    if offline:
        world.hub.fake.offline(HUB_CAMERA_ID)
    await world.disable(ENTRY_ID, disabled=False)
    await world.refresh(3)
    if offline:
        assert own.entry.state is ConfigEntryState.LOADED
        assert world.device(HUB_CAMERA_ID).config_entry_id == own.entry.entry_id
        world.hub.fake.online(HUB_CAMERA_ID)
        await world.refresh(3)
    assert own.entry.state is ConfigEntryState.SETUP_RETRY
    after = world.picture(HUB_CAMERA_ID)
    _same(before, after)
    assert (after.owner, after.via) == (ENTRY_ID, ENTRY_ID)
    assert after.provided[ENTRY_ID] == before.provided[ENTRY_ID]
    assert world.removed() == []
    assert STATE_UNAVAILABLE not in world.states(after, {"battery"})
    world.warned = world.warnings()


SCENARIOS |= {
    f"hub_enabled_while_its_camera_is_out_of_reach{suffix}": Scenario(
        HUB_FIXTURE, partial(_hub_enabled_while_its_camera_is_out_of_reach, offline)
    )
    for suffix, offline in (("", False), ("_of_both", True))
}


@_scenario(HUB_FIXTURE)
async def _hub_enabled_without_its_camera_out_of_reach(world: World) -> None:
    """A disabled hub is enabled without the camera its own entry cannot reach.

    The hub lists the camera no more, and will not take it over: what it
    alone relayed goes without waiting for the camera.
    """
    own, before = await _lost_after_its_hub(world)
    _unlist(world, HUB_CAMERA_ID)
    await world.disable(ENTRY_ID, disabled=False)
    await world.refresh(LETTING_GO)
    assert own.entry.state is ConfigEntryState.LOADED
    after = world.picture(HUB_CAMERA_ID)
    _same(before, after)
    assert (after.owner, after.via) == (own.entry.entry_id, None)
    assert after.provided.keys() == {own.entry.entry_id}
    assert sorted(world.removed()) == sorted(
        entity_id
        for unique_id, entity_id in before.entity_ids.items()
        if unique_id not in after.entity_ids
    )
    world.warned = world.warnings()


async def _undone_at_once(removed: bool, world: World) -> None:
    """The entry of its own of a relayed camera is set up, then undone at once.

    The hub does not refresh in between: what it relays keeps its registry
    entities, which show their states again, and what only the entry provides
    goes once the hub read the camera in its place when the user removes it.
    """
    await world.start()
    before = world.picture(HUB_CAMERA_ID)
    own = await world.own(HUB_CAMERA_ID, setup=False)
    entries, entry_id = world.hass.config_entries, own.entry.entry_id
    assert await entries.async_setup(entry_id)
    moved = world.picture(HUB_CAMERA_ID)
    assert moved.owner == entry_id
    direct = moved.provided[entry_id]
    if removed:
        await entries.async_remove(entry_id)
        del world.owns[HUB_CAMERA_ID]
    else:
        await entries.async_set_disabled_by(entry_id, ConfigEntryDisabler.USER)
    assert world.device(HUB_CAMERA_ID).config_entry_id == ENTRY_ID
    await world.give_up()
    after = world.picture(HUB_CAMERA_ID)
    _same(before, after)
    relayed = before.provided[ENTRY_ID]
    assert after.provided == {ENTRY_ID: relayed} | (
        {} if removed else {entry_id: direct - relayed}
    )
    assert STATE_UNAVAILABLE not in world.states(after, {"battery"})
    assert world.states(after, relayed) == world.states(before, relayed)
    assert sorted(world.removed()) == (
        sorted(
            entity_id
            for unique_id, entity_id in moved.entity_ids.items()
            if unique_id not in before.entity_ids
        )
        if removed
        else []
    )


SCENARIOS |= {
    f"relayed_own_entry_{'removed' if removed else 'disabled'}_at_once": Scenario(
        HUB_FIXTURE, partial(_undone_at_once, removed)
    )
    for removed in (False, True)
}


@_scenario(HUB_FIXTURE)
async def _first_refresh_fails(world: World) -> None:
    """A camera its hub relays answers the login of its own entry, then nothing else.

    Home Assistant tries the setup again at its own pace, once each time, and
    the hub keeps what it relays through every attempt.
    """
    own, taken = await _taken_over(world)
    first = TapoKasaCoordinator.async_config_entry_first_refresh
    attempts: list[str] = []

    async def async_drop_at_first_refresh(coordinator: TapoKasaCoordinator) -> None:
        """Lose the camera as its own entry connected."""
        if coordinator.config_entry is own.entry:
            attempts.append(world.device(HUB_CAMERA_ID).config_entry_id)
            own.reach(False)
        try:
            await first(coordinator)
        finally:
            if coordinator.config_entry is own.entry:
                own.reach(True)

    own.reach(True)
    with patch.object(
        TapoKasaCoordinator,
        "async_config_entry_first_refresh",
        async_drop_at_first_refresh,
    ):
        for attempt in range(1, 4):
            await world.refresh(1, RETRY_STEP)
            assert own.entry.state is ConfigEntryState.SETUP_RETRY
            assert attempts == [own.entry.entry_id] * attempt
            await world.refresh()
            assert world.picture(HUB_CAMERA_ID) == taken
            assert STATE_UNAVAILABLE not in world.states(taken, {"battery"})
    assert world.removed() == []
    own.reach(False)
    world.warned = world.warnings()


@_scenario(HUB_FIXTURE)
async def _taken_over_then_out_of_reach(world: World) -> None:
    """A camera a hub relays in place of its own entry goes out of reach of the hub.

    The hub keeps the camera, unavailable, through the outage, a restart in
    every order and a list that misses it once, and shows it again once it is
    back.
    """
    own, taken = await _taken_over(world)
    relayed = taken.provided[ENTRY_ID]
    world.hub.fake.offline(HUB_CAMERA_ID)
    await world.refresh(2, OUTAGE_STEP)
    assert world.picture(HUB_CAMERA_ID) == taken
    assert world.states(taken, relayed) == {STATE_UNAVAILABLE}
    for order in Order:
        await world.restart(order)
        assert world.picture(HUB_CAMERA_ID) == taken
        assert own.entry.reason == RELAYED.format(hub=HUB_TITLES[HUB_FIXTURE])
    entry = _unlist(world, HUB_CAMERA_ID)
    await _root_coordinator(world.hub).async_refresh()
    assert world.picture(HUB_CAMERA_ID) == taken
    _list_again(world, entry)
    world.hub.fake.online(HUB_CAMERA_ID)
    await world.refresh(1, OUTAGE_STEP)
    assert world.picture(HUB_CAMERA_ID) == taken
    assert STATE_UNAVAILABLE not in world.states(taken, {"battery"})
    assert world.removed() == []
    world.warned = world.warnings()


@_scenario(HUB_FIXTURE)
async def _own_entry_removed_while_its_camera_refuses_reads(world: World) -> None:
    """The own entry of a camera is removed while the hub that relays it fails to read it.

    The hub read the camera before, and knows what it provides: the rest goes
    without waiting for the camera.
    """
    own, taken = await _taken_over(world)
    await world.give_up()
    world.hub.fake.refusals[HUB_CAMERA_ID] = REFUSED
    await world.refresh(2, OUTAGE_STEP)
    assert world.hub.entry.runtime_data.coordinators[HUB_CAMERA_ID].failures
    await world.remove(own.entry.entry_id)
    del world.owns[HUB_CAMERA_ID]
    after = world.picture(HUB_CAMERA_ID)
    _same(taken, after)
    assert after.provided == {ENTRY_ID: taken.provided[ENTRY_ID]}
    world.warned = world.warnings()


@_scenario(HUB_FIXTURE)
async def _child_out_of_reach_keeps_its_entry(world: World) -> None:
    """A camera its hub lists out of reach stops answering its own entry as well."""
    own = await world.own(HUB_CAMERA_ID, setup=False)
    world.hub.fake.offline(HUB_CAMERA_ID)
    await world.start()
    before = world.picture(HUB_CAMERA_ID)
    assert before.owner == own.entry.entry_id
    _told(world)
    own.reach(False)
    await world.refresh(3)
    assert own.entry.state is ConfigEntryState.LOADED
    assert world.picture(HUB_CAMERA_ID) == before
    assert _moves(world.infos()) == []
    world.warned = world.warnings()


@_scenario()
async def _camera_listed_apart_keeps_its_entry(world: World) -> None:
    """A camera its hub only lists apart stops answering its own entry."""
    own, before = await _steady(world)
    _told(world)
    own.reach(False)
    await world.refresh(3)
    assert own.entry.state is ConfigEntryState.LOADED
    assert world.picture(GARDEN_APART) == before
    assert _moves(world.infos()) == []
    world.warned = world.warnings()


@_scenario(HUB_FIXTURE)
async def _taken_over_after_a_failed_setup(world: World) -> None:
    """The setup of the own entry of a relayed camera, connected before, fails for good.

    The camera refuses the account of its entry, which asks for it again
    while the hub shows the camera.
    """
    own = await world.own(HUB_CAMERA_ID, setup=False)
    await world.start()
    assert world.device(HUB_CAMERA_ID).config_entry_id == own.entry.entry_id
    world.hass.config_entries.async_update_entry(
        own.entry, data=own.entry.data | {CONF_PASSWORD: "refused"}
    )
    await world.reload(own.entry.entry_id)
    assert own.entry.state is ConfigEntryState.SETUP_ERROR
    assert flow_sources(world.hass) == [SOURCE_REAUTH]
    taken = world.picture(HUB_CAMERA_ID)
    assert (taken.owner, taken.via) == (ENTRY_ID, ENTRY_ID)
    assert STATE_UNAVAILABLE not in world.states(taken, {"battery"})
    world.warned = world.warnings()


@_scenario(HUB_FIXTURE)
async def _outage_ends_once_relayed(world: World) -> None:
    """A camera out of reach for hours is paired with a hub, which relays it.

    The repair issue of its own entry goes at the attempt that follows, whose
    reason names the hub as the user named it.
    """
    own = await world.own(HUB_CAMERA_ID, setup=False, reachable=False)
    entry = _unlist(world, HUB_CAMERA_ID)
    await world.start()
    dr.async_get(world.hass).async_update_device(world.root(), name_by_user=NAMED)
    await world.refresh(OUTAGE_STEPS, OUTAGE_STEP)
    assert _unreachable(world, own) is not None
    _list_again(world, entry)
    await world.refresh(3, OUTAGE_STEP)
    assert own.entry.state is ConfigEntryState.SETUP_RETRY
    assert own.entry.reason == RELAYED.format(hub=NAMED)
    assert _unreachable(world, own) is None
    world.warned = world.warnings()


def _worn_cards(world: World) -> set[str]:
    """Return the repair issues of a worn memory card."""
    return {
        issue_id
        for domain, issue_id in ir.async_get(world.hass).issues
        if domain == DOMAIN and issue_id.startswith("sd_card_")
    }


@_scenario(HUB_FIXTURE)
async def _worn_card_follows_the_camera(world: World) -> None:
    """The memory card of a camera wears out while its own entry and its hub take turns.

    One repair issue tells it at a time, of the entry that owns the camera,
    and it goes with the worn card.
    """
    own = await world.own(HUB_CAMERA_ID, setup=False)
    entry_id = own.entry.entry_id
    card = world.hub.fake.children[HUB_CAMERA_ID]
    for device in (own.device, card):
        _card(device, "abnormal")
    await world.start()
    direct, relayed = (
        f"sd_card_{scope}"
        for scope in (entry_scope(entry_id), entry_scope(ENTRY_ID, HUB_CAMERA_ID))
    )
    assert _worn_cards(world) == {direct}
    await world.disable(entry_id)
    assert _worn_cards(world) == {relayed}
    await world.disable(entry_id, disabled=False)
    assert _worn_cards(world) == {direct}
    own.reach(False)
    await world.refresh(3)
    assert world.device(HUB_CAMERA_ID).config_entry_id == ENTRY_ID
    assert _worn_cards(world) == {relayed}
    _card(card, "normal")
    await world.refresh(1, OUTAGE_STEP)
    assert _worn_cards(world) == set()
    world.warned = world.warnings()


@_scenario(HUB_FIXTURE)
async def _worn_card_of_a_camera_another_hub_took(world: World) -> None:
    """Another hub takes a camera whose memory card wears out, its hub disabled.

    The repair issue goes with the camera once the first hub is enabled again.
    """
    _card(world.hub.fake.children[HUB_CAMERA_ID], "abnormal")
    await world.start()
    assert _worn_cards(world) == {f"sd_card_{entry_scope(ENTRY_ID, HUB_CAMERA_ID)}"}
    await world.disable(ENTRY_ID)
    second = world.second(HUB_FIXTURE)
    _unlist(world, HUB_SENSOR_ID, second)
    await world.add_hub(second)
    await world.disable(ENTRY_ID, disabled=False)
    assert world.picture(HUB_CAMERA_ID).via == SECOND_ENTRY_ID
    assert _worn_cards(world) == set()


@_scenario()
async def _own_entry_removed_hub_offline(world: World) -> None:
    """The entry of its own of a camera is removed while its hub is offline.

    The hub keeps what it alone provides, unavailable, and refuses the
    deletion of the camera its latest list showed.
    """
    own, before = await _steady(world)
    world.down()
    await world.refresh(3)
    world.warned = world.warnings()
    await world.remove(own.entry.entry_id)
    del world.owns[GARDEN_APART]
    after = world.picture(GARDEN_APART)
    _same(before, after)
    assert (after.owner, after.provided) == (ENTRY_ID, {ENTRY_ID: HUB_ONLY})
    assert world.states(after, HUB_ONLY) == {STATE_UNAVAILABLE}
    _refused(await world.remove_by_hand(GARDEN_APART), "remove_listed_camera")
    world.up()
    await world.refresh(2)
    assert world.picture(GARDEN_APART) == after
    assert STATE_UNAVAILABLE not in world.states(after, HUB_ONLY)


@_scenario()
async def _deleted_while_its_coordinator_is_replaced(world: World) -> None:
    """The user deletes a camera whose entry was removed, before its hub stands for it.

    The coordinator the hub held for the entry leaves the camera, which
    takes a while, and the one that follows waits for it.
    """
    own, _ = await _steady(world)
    leaving, left = asyncio.Event(), asyncio.Event()
    shut_down = TapoKasaCoordinator.async_shutdown

    async def async_leave_slowly(coordinator: TapoKasaCoordinator) -> None:
        """Shut a coordinator down, the one of a camera of the hub once told."""
        if coordinator.hub is not None:
            leaving.set()
            await left.wait()
        await shut_down(coordinator)

    with patch.object(TapoKasaCoordinator, "async_shutdown", async_leave_slowly):
        await world.hass.config_entries.async_remove(own.entry.entry_id)
        del world.owns[GARDEN_APART]
        async with asyncio.timeout(HOLD_LIMIT):
            await leaving.wait()
        assert GARDEN_APART not in world.hub.entry.runtime_data.coordinators
        _refused(await world.remove_by_hand(GARDEN_APART), "remove_listed_camera")
        left.set()
        await world.settle()
    assert world.picture(GARDEN_APART).provided == {ENTRY_ID: HUB_ONLY}


@_scenario(HUB_FIXTURE)
async def _taken_at_the_end_of_a_setup(world: World) -> None:
    """A hub ends its setup as the other hub of a battery camera stops.

    It takes the camera at the end of its setup, and reads it at once rather
    than at the next refresh of the camera, minutes later.
    """
    _unlist(world, HUB_SENSOR_ID)
    await world.start()
    second = world.second(HUB_FIXTURE)
    await world.add_hub(second)
    before = world.picture(HUB_CAMERA_ID)
    assert (before.owner, before.via) == (ENTRY_ID, ENTRY_ID)
    entries = world.hass.config_entries
    assert await entries.async_unload(SECOND_ENTRY_ID)
    held, release = asyncio.Event(), asyncio.Event()
    setup = TapoKasaCoordinator._async_setup

    async def async_setup_later(coordinator: TapoKasaCoordinator) -> None:
        """Set a coordinator up, the one of a device of the hub once released."""
        if coordinator.hub is not None:
            held.set()
            await release.wait()
        await setup(coordinator)

    with patch.object(TapoKasaCoordinator, "_async_setup", async_setup_later):
        starting = asyncio.ensure_future(entries.async_setup(SECOND_ENTRY_ID))
        async with asyncio.timeout(HOLD_LIMIT):
            await held.wait()
        assert await entries.async_unload(ENTRY_ID)
        release.set()
        assert await starting
    await _root_coordinator(second).async_refresh()
    await world.hass.async_block_till_done(wait_background_tasks=True)
    after = world.picture(HUB_CAMERA_ID)
    _same(before, after)
    assert (after.owner, after.via) == (SECOND_ENTRY_ID, SECOND_ENTRY_ID)
    assert STATE_UNAVAILABLE not in world.states(after, {"battery"})
    assert world.states(after, {"battery"})


async def _helper(world: World, source: str) -> MockConfigEntry:
    """Show a switch as a light, with the helper of Home Assistant the user adds."""
    assert await async_setup_component(world.hass, HOMEASSISTANT_DOMAIN, {})
    helper = MockConfigEntry(
        domain=SWITCH_AS_X_DOMAIN,
        title=source,
        version=1,
        minor_version=3,
        options={
            CONF_ENTITY_ID: source,
            CONF_INVERT: False,
            CONF_TARGET_DOMAIN: Platform.LIGHT,
        },
    )
    await setup_integration(world.hass, helper)
    return helper


def _helper_shows(world: World, helper: MockConfigEntry) -> bool:
    """Tell whether a helper is there, with a light that shows a state."""
    assert world.hass.config_entries.async_get_entry(helper.entry_id) is helper
    (light,) = er.async_entries_for_config_entry(
        er.async_get(world.hass), helper.entry_id
    )
    state = world.hass.states.get(light.entity_id)
    return state is not None and state.state != STATE_UNAVAILABLE


def _reloaded_alone(world: World, helper: MockConfigEntry) -> None:
    """Check that Home Assistant reloaded a helper alone as its device was enabled.

    The log is cleared, so that it holds no such record any more.
    """
    assert [
        record.getMessage()
        for record in logged(world.caplog)
        if record.getMessage().startswith(RELOADED_FOR_ENTITIES)
    ] == [f"{RELOADED_FOR_ENTITIES}: {helper.entry_id}"]
    world.caplog.clear()


def _switches(world: World, device_id: str) -> dict[str, str]:
    """Return the switches of a product that show a state, by unique id."""
    return {
        unique_id: entity_id
        for unique_id, entity_id in world.picture(device_id).entity_ids.items()
        if entity_id.startswith(f"{SWITCH_DOMAIN}.")
        and (state := world.hass.states.get(entity_id)) is not None
        and state.state != STATE_UNAVAILABLE
    }


@_scenario(HUB_FIXTURE)
async def _helper_outlives_a_disabled_hub(world: World) -> None:
    """The user disables, then enables the only entry of a device a helper follows.

    Home Assistant disables the light of the helper with the device it is
    on, and enables it again with that device, for which it reloads the
    helper alone.
    """
    await world.start()
    helper = await _helper(world, next(iter(_switches(world, HUB_CAMERA_ID).values())))
    assert _helper_shows(world, helper)
    await world.disable(ENTRY_ID)
    assert not _helper_shows(world, helper)
    await world.disable(ENTRY_ID, disabled=False)
    await world.settle()
    assert _helper_shows(world, helper)
    _reloaded_alone(world, helper)


@_scenario(HUB_FIXTURE)
async def _helpers_follow_a_relayed_camera(world: World) -> None:
    """The helpers that follow a camera outlive every change of its owner.

    One follows a switch both its own entry and the hub that relays it
    provide, the other one a switch its own entry alone provides, which goes
    once that entry is removed and the hub read the camera in its place.
    """
    own = await world.own(HUB_CAMERA_ID, setup=False)
    await world.start()
    before = world.picture(HUB_CAMERA_ID)
    entry_id = own.entry.entry_id
    await world.disable(entry_id)
    relayed = world.picture(HUB_CAMERA_ID).provided[ENTRY_ID]
    await world.disable(entry_id, disabled=False)
    assert world.picture(HUB_CAMERA_ID) == before
    prefix = f"{world.key(HUB_CAMERA_ID)}_"
    switches = {
        unique_id.removeprefix(prefix) in relayed: entity_id
        for unique_id, entity_id in _switches(world, HUB_CAMERA_ID).items()
    }
    shared, direct = [await _helper(world, switches[both]) for both in (True, False)]

    def shows() -> tuple[bool, bool]:
        """Tell whether each helper shows a state."""
        return _helper_shows(world, shared), _helper_shows(world, direct)

    assert shows() == (True, True)
    await world.disable(entry_id)
    assert world.device(HUB_CAMERA_ID).config_entry_id == ENTRY_ID
    assert shows() == (True, False)
    await world.disable(entry_id, disabled=False)
    assert world.device(HUB_CAMERA_ID).config_entry_id == entry_id
    assert shows() == (True, True)
    own.reach(False)
    await world.reload(entry_id)
    assert world.device(HUB_CAMERA_ID).config_entry_id == ENTRY_ID
    assert shows() == (True, False)
    world.warned = world.warnings()
    for order in Order:
        await world.restart(order)
        assert shows() == (True, False)
    world.warned = world.warnings()
    own.reach(True)
    await world.refresh(1, OUTAGE_STEP)
    await world.settle()
    assert world.device(HUB_CAMERA_ID).config_entry_id == entry_id
    assert shows() == (True, True)
    await world.remove(entry_id)
    assert world.device(HUB_CAMERA_ID).config_entry_id == ENTRY_ID
    assert _helper_shows(world, shared)
    await world.give_up()
    assert _helper_shows(world, shared)
    assert world.hass.config_entries.async_get_entry(direct.entry_id) is None


def _from_the_hub(picture: Picture) -> str:
    """Return the entity id of an entity any hub that lists a camera gives it."""
    return next(
        entity_id
        for unique_id, entity_id in picture.entity_ids.items()
        if unique_id.endswith(("_privacy_mode", "_hub_recording"))
    )


async def _hub_removed_with_a_helper(own: str | None, world: World) -> None:
    """The hub of a camera another hub lists is removed, a helper following its entity.

    Without an entry of its own, the camera goes to the other hub with its
    entities. One with such an entry, disabled or not, goes to that entry: the
    entities of the hub leave with it, at which the helper removes its own
    entry, before the other hub takes the camera.
    """
    await world.start()
    apart = own == "enabled"
    device_id = GARDEN_APART if apart else HUB_CAMERA_ID
    await world.add_hub(world.second(GENERAL_HUB if apart else HUB_FIXTURE))
    if own is not None:
        entry_id = (await world.own(device_id)).entry.entry_id
        if own == "disabled":
            await world.disable(entry_id)
    area = ar.async_get(world.hass).async_create("Garden")
    dr.async_get(world.hass).async_update_device(
        world.device(device_id).id, area_id=area.id, name_by_user=NAMED
    )
    before = world.picture(device_id)
    helper = await _helper(world, _from_the_hub(before))
    await world.remove(ENTRY_ID)
    await world.give_up()
    after = world.picture(device_id)
    _same(before, after)
    assert after.entity_ids == before.entity_ids
    assert after.via == SECOND_ENTRY_ID
    device = world.device(device_id)
    assert (device.area_id, device.name_by_user) == (area.id, NAMED)
    assert (world.hass.config_entries.async_get_entry(helper.entry_id) is not None) is (
        own is None
    )


SCENARIOS |= {
    f"hub_removed_with_a_helper_{name}": Scenario(
        fixture, partial(_hub_removed_with_a_helper, own)
    )
    for name, fixture, own in (
        ("alone", HUB_FIXTURE, None),
        ("own_entry_disabled", HUB_FIXTURE, "disabled"),
        ("own_entry_enabled", GENERAL_HUB, "enabled"),
    )
}


async def _back_to_its_first_hub_with_a_helper(
    fixture: str, device_id: str, world: World
) -> None:
    """The hub that took a camera is removed, a helper following its entity.

    It took the camera while the first hub was disabled, which left it the
    camera once enabled and lists it the same way: the camera goes back to the
    first hub with its entities.
    """
    await world.start()
    first = world.picture(device_id)
    await world.add_hub(world.second(fixture))
    await world.disable(ENTRY_ID)
    await world.disable(ENTRY_ID, disabled=False)
    before = world.picture(device_id)
    _same(first, before)
    assert (before.owner, before.via) == (SECOND_ENTRY_ID, SECOND_ENTRY_ID)
    helper = await _helper(world, _from_the_hub(before))
    world.removed()
    await world.remove(SECOND_ENTRY_ID)
    await world.give_up()
    assert world.picture(device_id) == first
    assert {*first.entity_ids.values()}.isdisjoint(world.removed())
    assert world.hass.config_entries.async_get_entry(helper.entry_id) is helper


SCENARIOS |= {
    f"back_to_its_first_hub_with_a_helper_{listed}": Scenario(
        fixture, partial(_back_to_its_first_hub_with_a_helper, fixture, device_id)
    )
    for listed, (fixture, device_id) in LISTED.items()
}


async def _mask_helper(world: World) -> MockConfigEntry:
    """Show the privacy mode of the relayed camera as a light.

    Its own entry and the hub that relays it both provide that switch.
    """
    (mask,) = (
        entity_id
        for unique_id, entity_id in world.picture(HUB_CAMERA_ID).entity_ids.items()
        if unique_id.endswith("_privacy_mode")
    )
    helper = await _helper(world, mask)
    assert _helper_shows(world, helper)
    return helper


def _refuse_once(device: FakeDevice, query: TapoKasaQuery = catalog.LENS_MASK) -> None:
    """Make a camera refuse a query, its privacy mode unless told, at its next read."""
    answer = device.responses[method := query.method]
    device.set(method, [REFUSED, answer[-1] if isinstance(answer, list) else answer])


async def _away(
    disabled: bool, world: World
) -> tuple[TapoKasaOwnEntry, Picture, MockConfigEntry]:
    """Let a hub relay for a camera whose own entry is disabled, or out of reach.

    The picture is the one before, with the helper that shows a switch both
    provide.
    """
    own = await world.own(HUB_CAMERA_ID, setup=False)
    await world.start()
    before = world.picture(HUB_CAMERA_ID)
    helper = await _mask_helper(world)
    if disabled:
        await world.disable(own.entry.entry_id)
    else:
        own.reach(False)
        await world.refresh(3)
        assert own.entry.state is ConfigEntryState.SETUP_RETRY
    assert world.device(HUB_CAMERA_ID).config_entry_id == ENTRY_ID
    assert _helper_shows(world, helper)
    return own, before, helper


async def _unpaired_while_relayed(disabled: bool, world: World) -> None:
    """A hub that relays a camera lets it go before its own entry has it back.

    The device stays with the hub, without a link to it, and what the hub
    provided in place of that entry waits there for it, unavailable. The
    device stands for the entry, so its deletion is refused.
    """
    own, before, helper = await _away(disabled, world)
    entry_id = own.entry.entry_id
    _unlist(world, HUB_CAMERA_ID)
    await world.refresh(LETTING_GO, HUB_UPDATE_INTERVAL)
    dropped = world.picture(HUB_CAMERA_ID)
    assert (dropped.owner, dropped.via) == (ENTRY_ID, None)
    assert not _helper_shows(world, helper)
    assert _refused(await world.remove_by_hand(HUB_CAMERA_ID), "remove_root_device")
    own.reach(True)
    if disabled:
        await world.disable(entry_id, disabled=False)
    await world.refresh(1, OUTAGE_STEP)
    after = world.picture(HUB_CAMERA_ID)
    _same(before, after)
    assert (after.owner, after.via) == (entry_id, None)
    assert after.provided == before.provided
    assert _helper_shows(world, helper)
    world.warned = world.warnings()


SCENARIOS["unpaired_while_relayed"] = Scenario(
    HUB_FIXTURE, partial(_unpaired_while_relayed, False)
)
SCENARIOS["unpaired_while_relayed_own_entry_disabled"] = Scenario(
    HUB_FIXTURE, partial(_unpaired_while_relayed, True)
)


@_scenario(HUB_FIXTURE)
async def _own_entry_removed_moves_to_second_hub(world: World) -> None:
    """The removal of the own entry of a camera has another hub take it.

    The first hub, which relayed for the camera, was disabled while the other
    one was out of reach: the other one takes the device from it as Home
    Assistant tells of the removal, whose entry it no longer knows.
    """
    _unlist(world, HUB_SENSOR_ID)
    own = await world.own(HUB_CAMERA_ID, setup=False)
    await world.start()
    before = world.picture(HUB_CAMERA_ID)
    second = world.second(HUB_FIXTURE)
    await world.add_hub(second)
    own.reach(False)
    await world.refresh(3)
    helper = await _mask_helper(world)
    world.down(second)
    await world.refresh(3)
    await world.disable(ENTRY_ID)
    assert world.device(HUB_CAMERA_ID).config_entry_id == ENTRY_ID
    await world.remove(own.entry.entry_id)
    del world.owns[HUB_CAMERA_ID]
    assert world.device(HUB_CAMERA_ID).config_entry_id == SECOND_ENTRY_ID
    world.up(second)
    await world.refresh(2, OUTAGE_STEP)
    after = world.picture(HUB_CAMERA_ID)
    _same(before, after)
    assert (after.owner, after.via) == (SECOND_ENTRY_ID, SECOND_ENTRY_ID)
    assert _helper_shows(world, helper)
    _reloaded_alone(world, helper)


@_scenario(HUB_FIXTURE)
async def _hub_removed_as_its_camera_moves(world: World) -> None:
    """A disabled hub is removed in the turn in which an own entry takes its camera.

    What the hub provided goes with its entry, as when it is removed earlier,
    and the own entry provides the camera.
    """
    await world.start()
    before = world.picture(HUB_CAMERA_ID)
    await world.disable(ENTRY_ID)
    removals: list[asyncio.Task[Any]] = []

    @callback
    def place(
        hass: HomeAssistant, device: dr.DeviceEntry, changes: Any
    ) -> dr.DeviceEntry:
        """Place a device, removing the hub at once when it moves."""
        placed = async_apply_placement(hass, device, changes)
        if "new_config_entry_id" in changes:
            removals.append(
                hass.async_create_task(hass.config_entries.async_remove(ENTRY_ID))
            )
        return placed

    with patch.object(placement, "async_apply_placement", place):
        own = await world.own(HUB_CAMERA_ID)
    assert len(removals) == 1
    after = world.picture(HUB_CAMERA_ID)
    assert (after.device, after.owner, after.via) == (
        before.device,
        own.entry.entry_id,
        None,
    )
    assert after.provided == {own.entry.entry_id: _direct(after, own)}


def _listed_with_mac(world: World, mac: str) -> None:
    """Make the hub list the camera it relays with an address that is not its own.

    It is an address that names no camera, so that the hub knows this one by
    another name than its own entry does.
    """
    for fake in (world.hub.fake, world.listing):
        fake._edit(
            CHILD_LIST[fake.dialect],
            catalog.CHILD_LIST_KEY,
            lambda entries: [
                entry | {"mac": mac} if entry["device_id"] == HUB_CAMERA_ID else entry
                for entry in entries
            ],
        )
    world.hub.keys = product_keys(world.hub.fake)
    assert world.key(HUB_CAMERA_ID) == world.link(HUB_CAMERA_ID)


async def _relayed_without_address(mac: str, hub_first: bool, world: World) -> None:
    """A hub relays for a camera it lists with an address that is not its own.

    Each of the hub and the own entry of the camera takes over what the
    other provided, although they know it by different names.
    """
    _listed_with_mac(world, mac)
    if hub_first:
        await world.start()
        helper = await _mask_helper(world)
        before = world.picture(HUB_CAMERA_ID)
        own = await world.add(HUB_CAMERA_ID, by_id=True)
    else:
        own = await world.own(HUB_CAMERA_ID, by_id=True)
        await world.start()
        helper = await _mask_helper(world)
        before = world.picture(HUB_CAMERA_ID)
        await world.disable(own.entry.entry_id)
        relayed = world.picture(HUB_CAMERA_ID)
        _same(before, relayed)
        assert relayed.owner == ENTRY_ID
        assert _helper_shows(world, helper)
        await world.disable(own.entry.entry_id, disabled=False)
    after = world.picture(HUB_CAMERA_ID)
    _same(before, after)
    assert after.owner == own.entry.entry_id
    assert after.provided == {own.entry.entry_id: _direct(after, own)}
    assert {*before.entity_ids.values()} - {*after.entity_ids.values()} <= {
        "sensor.garden_camera_battery"
    }
    assert _helper_shows(world, helper)


# MAC addresses a hub may list a camera with that name no camera.
NAMELESS_MACS: Final = {
    "mac_of_the_hub": identity(FakeDevice.load(HUB_FIXTURE))["mac"],
    "mac_of_no_device": "00-00-00-00-00-00",
}

SCENARIOS |= {
    f"relayed_with_{listed}_{'hub' if hub_first else 'own_entry'}_first": Scenario(
        HUB_FIXTURE, partial(_relayed_without_address, mac, hub_first)
    )
    for listed, mac in NAMELESS_MACS.items()
    for hub_first in (True, False)
}


def _customise(world: World) -> er.RegistryEntry:
    """Rename the privacy mode of the relayed camera as the user does."""
    (mask,) = (
        entity_id
        for unique_id, entity_id in world.picture(HUB_CAMERA_ID).entity_ids.items()
        if unique_id.endswith("_privacy_mode")
    )
    return er.async_get(world.hass).async_update_entity(
        mask, new_entity_id="switch.shutter", name="Shutter"
    )


def _customised(world: World, mask: er.RegistryEntry) -> None:
    """Check that the camera has the renamed privacy mode alone, which shows a state."""
    (entity,) = (
        entity
        for entity in er.async_entries_for_device(
            er.async_get(world.hass), world.device(HUB_CAMERA_ID).id
        )
        if entity.unique_id.endswith("_privacy_mode")
    )
    assert (entity.id, entity.entity_id, entity.name) == (
        mask.id,
        mask.entity_id,
        mask.name,
    )
    state = world.hass.states.get(entity.entity_id)
    assert state is not None
    assert state.state != STATE_UNAVAILABLE


async def _unpaired_then_given_own_entry(world: World, by_id: bool) -> None:
    """A renamed entity of a camera its hub let go comes back with its own entry."""
    await world.start()
    before, mask = world.device(HUB_CAMERA_ID), _customise(world)
    _unlist(world, HUB_CAMERA_ID)
    await world.refresh(LETTING_GO)
    assert not _registered(world, HUB_CAMERA_ID)
    await world.add(HUB_CAMERA_ID, by_id=by_id)
    assert world.device(HUB_CAMERA_ID).id == before.id
    _customised(world, mask)


async def _hub_removed_then_enabled(world: World, by_id: bool) -> None:
    """A renamed entity comes back with the own entry, enabled once the hub is gone."""
    own = await world.own(HUB_CAMERA_ID, by_id=by_id, setup=False)
    await world.start()
    before, mask = world.device(HUB_CAMERA_ID), _customise(world)
    await world.disable(own.entry.entry_id)
    _customised(world, mask)
    await world.remove(ENTRY_ID)
    await world.disable(own.entry.entry_id, disabled=False)
    assert world.device(HUB_CAMERA_ID).id == before.id
    _customised(world, mask)


async def _own_entry_removed_hub_unloaded(world: World, by_id: bool) -> None:
    """A renamed entity goes to the hub, unloaded as the own entry is removed."""
    own = await world.own(HUB_CAMERA_ID, by_id=by_id, setup=False)
    await world.start()
    before, mask = world.device(HUB_CAMERA_ID), _customise(world)
    entries = world.hass.config_entries
    assert await entries.async_unload(ENTRY_ID)
    await world.remove(own.entry.entry_id)
    assert await entries.async_setup(ENTRY_ID)
    await world.settle()
    assert world.device(HUB_CAMERA_ID).id == before.id
    _customised(world, mask)


async def _own_entry_added_again(world: World, by_id: bool) -> None:
    """An entity renamed since the own entry was removed goes to that entry added again.

    The entry is removed while its hub does not list the camera, which it
    relays then: Home Assistant keeps the entity the entry had as removed.
    """
    own = await world.own(HUB_CAMERA_ID, by_id=by_id, setup=False)
    await world.start()
    before = world.device(HUB_CAMERA_ID)
    listed = _unlist(world, HUB_CAMERA_ID)
    await world.refresh(LETTING_GO)
    await world.remove(own.entry.entry_id)
    _list_again(world, listed)
    await world.refresh(2)
    mask = _customise(world)
    await world.add(HUB_CAMERA_ID, by_id=by_id)
    assert world.device(HUB_CAMERA_ID).id == before.id
    _customised(world, mask)


async def _renamed_before_its_hub_is_back(world: World, by_id: bool) -> None:
    """An entity renamed since the hub was removed goes to that hub added again.

    Home Assistant keeps the entity the hub had as removed, while the own
    entry of the camera, disabled once the hub is back, provides it.
    """
    await world.start()
    await world.remove(ENTRY_ID)
    own = await world.own(HUB_CAMERA_ID, by_id=by_id)
    mask = _customise(world)
    await world.add_hub(world.again())
    await world.disable(own.entry.entry_id)
    _customised(world, mask)


async def _own_entry_removed_power_cut(world: World, by_id: bool) -> None:
    """A renamed entity goes to the hub, the own entry removed before a power cut.

    Home Assistant had stored neither registry since: the device comes back
    with the entry that is gone, as does the entity.
    """
    own = await world.own(HUB_CAMERA_ID, by_id=by_id, setup=False)
    await world.start()
    before, mask = world.device(HUB_CAMERA_ID), _customise(world)
    stored = world.stored(devices=True)
    await world.remove(own.entry.entry_id)
    world.removed()
    await world.restart(Order.TOGETHER, stored)
    assert world.device(HUB_CAMERA_ID).id == before.id
    _customised(world, mask)
    assert mask.entity_id not in world.removed()


async def _customised_across(
    play: Callable[[World, bool], Awaitable[None]],
    mac: str | None,
    by_id: bool,
    world: World,
) -> None:
    """Play a change of the owner of a camera with an entity the user renamed.

    The hub lists the camera with the address of its own entry, with another
    one, as a camera has one for each of its radios, or with an address that
    names no camera.
    """
    if mac is not None:
        _listed_with_mac(world, mac)
    await play(world, by_id)


SCENARIOS |= {
    f"customised_{play.__name__.removeprefix('_')}_{listed}": Scenario(
        HUB_FIXTURE, partial(_customised_across, play, mac, by_id)
    )
    for play in (
        _unpaired_then_given_own_entry,
        _hub_removed_then_enabled,
        _own_entry_removed_hub_unloaded,
        _own_entry_removed_power_cut,
        _own_entry_added_again,
        _renamed_before_its_hub_is_back,
    )
    for listed, mac, by_id in (
        ("mac_of_its_entry", None, False),
        ("mac_of_its_other_radio", None, True),
        *((listed, mac, True) for listed, mac in NAMELESS_MACS.items()),
    )
}


@_scenario(HUB_FIXTURE)
async def _identified_after_its_hub_showed_it(world: World) -> None:
    """The entry of a camera learns under which identifier its hub lists it.

    The hub lists it without an address, so that nothing told the device of
    the hub from another camera until then. That spare device is left
    without any entity, and the user may delete it, unlike the one of the
    entry, which the hub lists.
    """
    _listed_with_mac(world, NAMELESS_MACS["mac_of_no_device"])
    await world.start()
    spare = world.device(HUB_CAMERA_ID)
    own = await world.add(HUB_CAMERA_ID)
    assert len(world.devices(HUB_CAMERA_ID)) == 2
    world.hass.config_entries.async_update_entry(
        own.entry, data={**own.entry.data, CONF_DEVICE_ID: HUB_CAMERA_ID}
    )
    await world.reload(own.entry.entry_id)
    await world.refresh(3)
    devices = {
        device.config_entry_id: device for device in world.devices(HUB_CAMERA_ID)
    }
    assert devices.keys() == {ENTRY_ID, own.entry.entry_id}
    assert devices[ENTRY_ID].id == spare.id
    entities = er.async_get(world.hass)
    await world.give_up()
    assert not er.async_entries_for_device(
        entities, spare.id, include_disabled_entities=True
    )
    (warning,) = world.warned = world.warnings()
    assert "has 2 devices in Home Assistant" in warning
    assert await async_remove_config_entry_device(
        world.hass, world.hub.entry, devices[ENTRY_ID]
    )
    with pytest.raises(HomeAssistantError) as refusal:
        await async_remove_config_entry_device(
            world.hass, own.entry, devices[own.entry.entry_id]
        )
    assert refusal.value.translation_key == "remove_listed_root_device"
    dr.async_get(world.hass).async_remove_device(spare.id)
    await world.settle()
    after = world.picture(HUB_CAMERA_ID)
    assert after.owner == own.entry.entry_id
    assert after.provided == {own.entry.entry_id: _direct(after, own)}


@_scenario(HUB_FIXTURE)
async def _own_entry_retried_while_its_hub_unloads(world: World) -> None:
    """The own entry of a relayed camera is tried again while its hub reloads.

    The hub takes a while to close its connection, and relays nothing
    meanwhile: the attempt fails as that of any camera out of reach, and the
    device stays with the hub. The next attempt names the hub again.
    """
    closing, closed = asyncio.Event(), asyncio.Event()
    close = TapoKasaDevice.async_close

    async def async_close_slowly(device: TapoKasaDevice) -> None:
        """Close the connection of a device, the one of the hub once told."""
        if device.info.name == HUB_TITLES[HUB_FIXTURE]:
            closing.set()
            await closed.wait()
        await close(device)

    entries = world.hass.config_entries
    own = await world.own(HUB_CAMERA_ID, setup=False)
    with patch.object(TapoKasaDevice, "async_close", async_close_slowly):
        await world.start()
        own.reach(False)
        await world.refresh(3)
        assert own.entry.state is ConfigEntryState.SETUP_RETRY
        before = world.picture(HUB_CAMERA_ID)
        assert before.owner == ENTRY_ID
        world.warned = world.warnings()
        reloading = asyncio.ensure_future(entries.async_reload(ENTRY_ID))
        await _until(closing.is_set)
        assert world.hub.entry.state is ConfigEntryState.UNLOAD_IN_PROGRESS
        await entries.async_reload(own.entry.entry_id)
        assert own.entry.state is ConfigEntryState.SETUP_RETRY
        during, reason = world.picture(HUB_CAMERA_ID), own.entry.reason
        closed.set()
        assert await reloading
    relayed = RELAYED.format(hub=HUB_TITLES[HUB_FIXTURE])
    assert during == before
    assert reason
    assert reason != relayed
    await world.refresh(1, OUTAGE_STEP)
    assert own.entry.reason == relayed
    assert world.picture(HUB_CAMERA_ID) == before


async def _refused_then_answered(
    world: World, before: Picture, helper: MockConfigEntry, owner: str
) -> None:
    """Check that the value a new owner of a camera was refused waits for its read.

    It stays registered, with the helper that follows it, until the camera
    answers.
    """
    await world.hass.async_block_till_done(wait_background_tasks=True)
    assert world.device(HUB_CAMERA_ID).config_entry_id == owner
    assert not _helper_shows(world, helper)
    await world.refresh(2, OUTAGE_STEP)
    assert _helper_shows(world, helper)
    _same(before, world.picture(HUB_CAMERA_ID))


@_scenario(HUB_FIXTURE)
async def _own_entry_refused_a_read_once(world: World) -> None:
    """The own entry of a relayed camera is refused one read as it takes it.

    It takes the camera as it is added, then again after an outage.
    """
    await world.start()
    before = world.picture(HUB_CAMERA_ID)
    helper = await _mask_helper(world)
    own = await world.own(HUB_CAMERA_ID, setup=False)
    entry_id = own.entry.entry_id
    _refuse_once(own.device)
    assert await world.hass.config_entries.async_setup(entry_id)
    await _refused_then_answered(world, before, helper, entry_id)
    own.reach(False)
    await world.refresh(3)
    assert world.device(HUB_CAMERA_ID).config_entry_id == ENTRY_ID
    assert _helper_shows(world, helper)
    world.warned = world.warnings()
    own.reach(True)
    _refuse_once(own.device)
    assert await world.hass.config_entries.async_reload(entry_id)
    await _refused_then_answered(world, before, helper, entry_id)


@_scenario(HUB_FIXTURE)
async def _hub_refused_a_read_once(world: World) -> None:
    """The hub that relays a camera is refused one read once its own entry is removed."""
    own = await world.own(HUB_CAMERA_ID, setup=False)
    await world.start()
    before = world.picture(HUB_CAMERA_ID)
    helper = await _mask_helper(world)
    _refuse_once(world.hub.fake.children[HUB_CAMERA_ID])
    await world.hass.config_entries.async_remove(own.entry.entry_id)
    del world.owns[HUB_CAMERA_ID]
    await _refused_then_answered(world, before, helper, ENTRY_ID)


@_scenario(HUB_FIXTURE)
async def _own_entry_removed_before_its_hub_reads(world: World) -> None:
    """The disabled entry of a relayed camera is removed before its hub reads it.

    The hub owns the camera since the disable, and the camera sleeps through
    the first read: what the entry provided goes to the hub, not with it.
    """
    own = await world.own(HUB_CAMERA_ID, setup=False)
    await world.start()
    before = world.picture(HUB_CAMERA_ID)
    helper = await _mask_helper(world)
    world.hub.fake.refusals[HUB_CAMERA_ID] = REFUSED
    await world.disable(own.entry.entry_id)
    assert world.device(HUB_CAMERA_ID).config_entry_id == ENTRY_ID
    await world.remove(own.entry.entry_id)
    del world.owns[HUB_CAMERA_ID]
    assert world.removed() == []
    assert not _helper_shows(world, helper)
    world.hub.fake.refusals.clear()
    await world.refresh(2, OUTAGE_STEP)
    after = world.picture(HUB_CAMERA_ID)
    _same(before, after)
    assert after.provided.keys() == {ENTRY_ID}
    assert _helper_shows(world, helper)
    world.warned = world.warnings()


@_scenario(HUB_FIXTURE)
async def _own_entry_removed_hub_never_read(world: World) -> None:
    """The entry of a camera is removed while its hub, offline, never read it.

    Nothing leaves before the hub read the camera: what it does not provide
    goes then.
    """
    own = await world.own(HUB_CAMERA_ID, setup=False)
    await world.start()
    before = world.picture(HUB_CAMERA_ID)
    helper = await _mask_helper(world)
    world.down()
    await world.refresh(3)
    await world.remove(own.entry.entry_id)
    del world.owns[HUB_CAMERA_ID]
    kept = world.picture(HUB_CAMERA_ID)
    assert world.removed() == []
    assert kept.entity_ids == before.entity_ids
    assert not _helper_shows(world, helper)
    world.up()
    await world.refresh(2, OUTAGE_STEP)
    await world.give_up()
    after = world.picture(HUB_CAMERA_ID)
    _same(before, after)
    assert _helper_shows(world, helper)
    assert after.provided.keys() == {ENTRY_ID}
    assert before.entity_ids.keys() - after.entity_ids.keys()
    world.warned = world.warnings()


def _unprovided(world: World) -> list[str]:
    """Return the entities of the relayed camera no coordinator provides."""
    return sorted(
        entity_id
        for entity_id in _registered(world, HUB_CAMERA_ID).values()
        if (state := world.hass.states.get(entity_id)) is None
        or state.attributes.get(ATTR_RESTORED)
    )


async def _disabled_then_enabled(world: World) -> None:
    """Disable the entry of the hub, then enable it again."""
    await world.disable(ENTRY_ID)
    await world.disable(ENTRY_ID, disabled=False)


async def _own_entry_removed_then_set_up_again(
    again: Callable[[World], Awaitable[None]], world: World
) -> None:
    """The entry of a relayed camera is removed, then its hub is set up again.

    What only that entry provided waits for the reads the camera refuses
    through the hub, and goes once the client gives them up, whatever ran
    in between.
    """
    own = await world.own(HUB_CAMERA_ID, setup=False)
    await world.start()
    await world.remove(own.entry.entry_id)
    del world.owns[HUB_CAMERA_ID]
    waiting = _unprovided(world)
    assert waiting
    await again(world)
    assert _unprovided(world) == waiting
    await world.give_up()
    assert _unprovided(world) == []


SCENARIOS |= {
    f"own_entry_removed_then_hub_{done}": Scenario(
        HUB_FIXTURE, partial(_own_entry_removed_then_set_up_again, again)
    )
    for done, again in (
        ("reloaded", lambda world: world.reload(ENTRY_ID)),
        ("disabled_and_enabled", _disabled_then_enabled),
        ("restarted", lambda world: world.restart(Order.TOGETHER)),
    )
}


@_scenario(HUB_FIXTURE)
async def _left_to_a_hub_that_waits_for_its_reads(world: World) -> None:
    """A hub leaves a sleeping camera to another one that took it meanwhile.

    The other hub records at once what it still has to sweep of it, since
    Home Assistant may restart before it relays again.
    """
    _unlist(world, HUB_SENSOR_ID)
    await world.start()
    second = world.second(HUB_FIXTURE)
    await world.add_hub(second)
    second.fake.refusals[HUB_CAMERA_ID] = REFUSED
    world.hub.fake.missing.add(CHILD_LIST[world.hub.fake.dialect])
    for hub in (world.hub, second, world.hub):
        assert HUB_CAMERA_ID in world.hub.entry.runtime_data.coordinators
        await _root_coordinator(hub).async_refresh()
        await world.hass.async_block_till_done(wait_background_tasks=True)
    assert world.device(HUB_CAMERA_ID).config_entry_id == SECOND_ENTRY_ID
    assert HUB_CAMERA_ID not in world.hub.entry.runtime_data.coordinators
    record = await async_load_record(world.hass, SECOND_ENTRY_ID)
    assert record["inherited"] == [world.key(HUB_CAMERA_ID)]
    second.fake.refusals.clear()
    world.warned = world.warnings()


async def _former_hub_returns(unlisted: bool, world: World) -> None:
    """A hub returns once another one took its camera, which sleeps since.

    What the former hub provided waits for the other one to read the camera,
    whether the former one still lists it or not.
    """
    _unlist(world, HUB_SENSOR_ID)
    await world.start()
    second = world.second(HUB_FIXTURE)
    await world.add_hub(second)
    before = world.picture(HUB_CAMERA_ID)
    helper = await _mask_helper(world)
    second.fake.refusals[HUB_CAMERA_ID] = REFUSED
    world.down()
    await world.reload(ENTRY_ID)
    assert world.hub.entry.state is ConfigEntryState.SETUP_RETRY
    assert world.device(HUB_CAMERA_ID).config_entry_id == SECOND_ENTRY_ID
    if unlisted:
        _unlist(world, HUB_CAMERA_ID)
    world.up()
    await world.refresh(LETTING_GO, OUTAGE_STEP)
    assert world.hub.entry.state is ConfigEntryState.LOADED
    assert world.removed() == []
    assert not _helper_shows(world, helper)
    second.fake.refusals.clear()
    await world.refresh(2, OUTAGE_STEP)
    after = world.picture(HUB_CAMERA_ID)
    _same(before, after)
    assert (after.owner, after.via) == (SECOND_ENTRY_ID, SECOND_ENTRY_ID)
    assert after.provided == {SECOND_ENTRY_ID: before.provided[ENTRY_ID]}
    assert _helper_shows(world, helper)
    world.warned = world.warnings()


SCENARIOS["former_hub_returns"] = Scenario(
    HUB_FIXTURE, partial(_former_hub_returns, False)
)
SCENARIOS["former_hub_returns_without_the_camera"] = Scenario(
    HUB_FIXTURE, partial(_former_hub_returns, True)
)


async def _relaying_hub_returns_without_the_camera(
    disabled: bool, lost: bool, world: World
) -> None:
    """A hub returns once another took the camera it relayed, and lists it no more.

    The other hub lists the camera apart, so that it takes over none of the
    entities the first one provided: the first one removes them itself, even
    when the user disabled every one of them. So it does with its record lost,
    while it refuses its own list of the cameras apart: what the list of the
    other hub feeds does not tell that the first one listed the camera apart.
    """
    _announce_apart(world.hub.fake)
    await world.start()
    if disabled:
        entities = er.async_get(world.hass)
        for entity_id in world.picture(HUB_CAMERA_ID).entity_ids.values():
            entities.async_update_entity(
                entity_id, disabled_by=er.RegistryEntryDisabler.USER
            )
    await world.add_hub(_listing_apart(world, HUB_CAMERA_ID))
    world.down()
    await world.reload(ENTRY_ID)
    assert world.hub.entry.state is ConfigEntryState.SETUP_RETRY
    await world.spread()
    assert world.device(HUB_CAMERA_ID).config_entry_id == SECOND_ENTRY_ID
    assert world.picture(HUB_CAMERA_ID).provided[ENTRY_ID]
    _unlist(world, HUB_CAMERA_ID)
    if lost:
        world.hub.fake.set(catalog.GENERAL_CAMERAS.method, REFUSED)
        assert await world.hass.config_entries.async_unload(ENTRY_ID)
        await async_remove_record(world.hass, ENTRY_ID)
        await world.restart(Order.TOGETHER)
    world.up()
    await world.refresh(LETTING_GO, OUTAGE_STEP)
    assert world.hub.entry.state is ConfigEntryState.LOADED
    assert world.picture(HUB_CAMERA_ID).provided == {SECOND_ENTRY_ID: HUB_ONLY}
    world.warned = world.warnings()


SCENARIOS |= {
    f"relaying_hub_returns_without_the_camera{suffix}": Scenario(
        HUB_FIXTURE, partial(_relaying_hub_returns_without_the_camera, disabled, lost)
    )
    for suffix, disabled, lost in (
        ("", False, False),
        ("_entities_disabled", True, False),
        ("_nor_its_record", False, True),
    )
}


@_scenario(HUB_FIXTURE)
async def _given_to_the_other_hub_before_a_power_cut(world: World) -> None:
    """The power is cut as a hub gives what it relayed for a camera to another hub.

    Home Assistant had stored the record of the hub since, not the entity
    registry: what the hub just gave comes back with it at the next start,
    and goes as soon as it is set up, before its lists tell anything.
    """
    await world.start()
    await world.add_hub(_listing_apart(world, HUB_CAMERA_ID))
    world.down()
    await world.reload(ENTRY_ID)
    await world.spread()
    _unlist(world, HUB_CAMERA_ID)
    world.up()
    while ENTRY_ID in world.picture(HUB_CAMERA_ID).provided:
        stored = world.stored()
        await world.refresh(1, OUTAGE_STEP)
    after = world.picture(HUB_CAMERA_ID)
    assert after.provided == {SECOND_ENTRY_ID: HUB_ONLY}
    fake = world.hub.fake
    fake.set(CHILD_LIST[fake.dialect], REFUSED)
    await world.restart(Order.TOGETHER, stored)
    assert world.picture(HUB_CAMERA_ID) == after
    world.warned = world.warnings()


@_scenario(HUB_FIXTURE)
async def _unlisted_beside_the_child_list(world: World) -> None:
    """A camera listed apart is unpaired from a hub that also has a child list.

    Its own entry is disabled: what the hub alone provided goes, and nothing
    else.
    """
    _announce_apart(world.hub.fake)
    _move_apart(world, HUB_CAMERA_ID)
    own = await world.own(HUB_CAMERA_ID, setup=False)
    await world.start()
    direct = _direct(world.picture(HUB_CAMERA_ID), own)
    await world.disable(own.entry.entry_id)
    assert world.picture(HUB_CAMERA_ID).provided[ENTRY_ID] == HUB_ONLY
    _relist_apart(world.hub.fake, [])
    await world.refresh(LETTING_GO)
    assert world.picture(HUB_CAMERA_ID).provided == {own.entry.entry_id: direct}


@_scenario(HUB_FIXTURE)
async def _two_hubs_relay_in_one_turn(world: World) -> None:
    """Two hubs relay as the own entry of a camera is disabled.

    The first one read its list cut short, so that the second one takes the
    camera, and the first gives it up while its entities are moved: they go
    to the second hub, which has not read the camera, and none stays behind
    once the own entry has it back.
    """
    _unlist(world, HUB_SENSOR_ID)
    own = await world.own(HUB_CAMERA_ID, setup=False)
    await world.start()
    before = world.picture(HUB_CAMERA_ID)
    second = world.second(HUB_FIXTURE)
    await world.add_hub(second)
    own.reach(False)
    await world.reload(own.entry.entry_id)
    await world.reload(ENTRY_ID)
    assert world.device(HUB_CAMERA_ID).config_entry_id == ENTRY_ID
    _unlist(world, HUB_CAMERA_ID)
    second.fake.refusals[HUB_CAMERA_ID] = REFUSED
    await _root_coordinator(world.hub).async_refresh()
    await world.disable(own.entry.entry_id)
    moved = world.picture(HUB_CAMERA_ID)
    assert (moved.owner, moved.via) == (SECOND_ENTRY_ID, SECOND_ENTRY_ID)
    assert moved.provided.keys() == {SECOND_ENTRY_ID, own.entry.entry_id}
    own.reach(True)
    await world.disable(own.entry.entry_id, disabled=False)
    await world.refresh(2, OUTAGE_STEP)
    after = world.picture(HUB_CAMERA_ID)
    _same(before, after)
    assert after.provided == before.provided
    world.warned = world.warnings()


@_scenario()
async def _deleted_as_its_own_entry_takes_it(world: World) -> None:
    """A camera gets its own entry while its deletion waits for its media session.

    The hub no longer lists the camera, so the user could delete it. The
    deletion is weighed again for the entry that owns the device since.
    """
    await world.start()
    before = world.picture(GARDEN_APART)
    _unlist(world, GARDEN_APART)
    await world.refresh()
    leaving, left = asyncio.Event(), asyncio.Event()
    forget = TapoKasaMedia.async_forget

    async def async_leave_slowly(media: TapoKasaMedia, device_id: str) -> None:
        """Leave the media session of a camera, the first one once told."""
        if not leaving.is_set():
            leaving.set()
            await left.wait()
        await forget(media, device_id)

    with patch.object(TapoKasaMedia, "async_forget", async_leave_slowly):
        deletion = asyncio.ensure_future(world.remove_by_hand(GARDEN_APART))
        await leaving.wait()
        own = await async_add_own_entry(
            world.hass,
            world.aioclient_mock,
            world.listing,
            GARDEN_APART,
            reachable=True,
            by_id=False,
            add=False,
        )
        world.owns[GARDEN_APART] = own
        await world.hass.config_entries.async_add(own.entry)
        left.set()
        placeholders = _refused(await deletion, "remove_listed_root_device")
    assert placeholders == {"device": GARDEN, "hub": HUB_TITLES[GENERAL_HUB]}
    await world.refresh(LETTING_GO)
    after = world.picture(GARDEN_APART)
    assert (after.device, after.owner) == (before.device, own.entry.entry_id)
    assert STATE_UNAVAILABLE not in world.states(after, _direct(after, own))


@_scenario(HUB_FIXTURE)
async def _device_left_the_registry(world: World) -> None:
    """The registry device of a relayed camera is removed by something else."""
    await world.start()
    before = world.picture(HUB_CAMERA_ID)
    _told(world)
    dr.async_get(world.hass).async_remove_device(before.device)
    await world.settle()
    assert world.picture(HUB_CAMERA_ID) == before
    assert STATE_UNAVAILABLE not in world.states(before, {"battery"})
    assert _told(world) == [
        LEFT_MEANWHILE.format(product=HUB_CAMERA, hub=HUB_TITLES[HUB_FIXTURE])
    ]


@_scenario()
async def _unpaired_beside_another_hub(world: World) -> None:
    """A camera is unpaired from its hub, beside a hub that lists another camera only.

    Its own entry is disabled. What the hub alone provided goes at once,
    rather than to the other hub, which never listed the camera.
    """
    own, before = await _steady(world)
    direct = _direct(before, own)
    await world.disable(own.entry.entry_id)
    second = world.second(GENERAL_HUB)
    _unlist(world, GARDEN_APART, second)
    await world.add_hub(second)
    _unlist(world, GARDEN_APART)
    await world.refresh(LETTING_GO + 1)
    after = world.picture(GARDEN_APART)
    assert (after.device, after.via) == (before.device, None)
    assert after.provided == {own.entry.entry_id: direct}


@_scenario(HUB_FIXTURE)
async def _move_to_the_own_entry_refused(world: World) -> None:
    """The own entry of a relayed camera has another device with its MAC address.

    Home Assistant refuses to move the device of the hub, whose entities stay
    with the hub.
    """
    await world.start()
    before = world.picture(HUB_CAMERA_ID)
    own = await world.own(HUB_CAMERA_ID, setup=False)
    devices = dr.async_get(world.hass)
    other = devices.async_get_or_create(
        config_entry_id=own.entry.entry_id,
        identifiers={(DOMAIN, "edited_by_hand")},
        connections={(dr.CONNECTION_NETWORK_MAC, entry_key(own.entry))},
    )
    assert await world.hass.config_entries.async_setup(own.entry.entry_id)
    await world.settle()
    assert {
        entity.config_entry_id
        for entity in er.async_get(world.hass).entities.values()
        if entity.platform == DOMAIN
    } == {ENTRY_ID, own.entry.entry_id}
    assert {device.id for device in world.devices(HUB_CAMERA_ID)} == {
        before.device,
        other.id,
    }
    world.warned = world.warnings()
    assert (
        f"Could not move {HUB_CAMERA} to {own.entry.title}, which already has a "
        "device known the same way: delete the one no longer used"
    ) in world.warned
    devices.async_remove_device(other.id)
    await world.reload(own.entry.entry_id)
    assert world.device(HUB_CAMERA_ID).id == before.device


def _ignore(world: World, device_id: str) -> MockConfigEntry:
    """Add the entry Home Assistant keeps of a camera offered that the user ignored."""
    ignored = MockConfigEntry(
        domain=DOMAIN,
        source=SOURCE_IGNORE,
        unique_id=world.key(device_id),
        title=GARDEN,
        data={},
    )
    ignored.add_to_hass(world.hass)
    return ignored


@_scenario()
async def _unlisted_with_an_ignored_offer(world: World) -> None:
    """The user deletes a camera no hub lists any more, whose offer they ignored."""
    _ignore(world, GARDEN_APART)
    await world.start()
    _unlist(world, GARDEN_APART)
    await world.refresh(LETTING_GO)
    assert world.picture(GARDEN_APART).via is None
    assert (await world.remove_by_hand(GARDEN_APART))["success"]
    assert world.devices(GARDEN_APART) == []


@_scenario()
async def _removed_beside_an_ignored_offer(world: World) -> None:
    """The entries of a hub and of its camera are removed, another offer ignored.

    The device goes from the one to the other, then with it, and the record
    of the hub goes with the hub.
    """
    _ignore(world, PORCH_APART)
    own, before = await _steady(world)
    assert await async_load_record(world.hass, ENTRY_ID) is not None
    await world.remove(ENTRY_ID)
    assert await async_load_record(world.hass, ENTRY_ID) is None
    after = world.picture(GARDEN_APART)
    _same(before, after)
    assert (after.owner, after.via) == (own.entry.entry_id, None)
    await world.remove(own.entry.entry_id)
    assert world.devices(GARDEN_APART) == []
    assert not er.async_entries_for_config_entry(
        er.async_get(world.hass), own.entry.entry_id
    )


async def _listed_with_another_mac(owner: str | None, world: World) -> None:
    """A hub lists a camera with another MAC address than the one that names it.

    The device carries that address as well, by which it is found under
    another identifier, unless it may be of another product: the hub, a
    camera listed with it too, one whose offer the user ignored, or a device
    that carries it already.
    """
    await world.start()
    before = world.picture(GARDEN_APART)
    mac = SPARE_MAC
    if owner == "hub":
        mac = world.hub.key
    elif owner == "listed":
        _list_with_mac(world.hub, PORCH_APART, mac)
    elif owner == "ignored":
        MockConfigEntry(
            domain=DOMAIN, source=SOURCE_IGNORE, unique_id=mac_identifier(mac), data={}
        ).add_to_hass(world.hass)
    elif owner == "registered":
        dr.async_get(world.hass).async_get_or_create(
            config_entry_id=ENTRY_ID, identifiers={(DOMAIN, mac_identifier(mac))}
        )
    _list_with_mac(world.hub, GARDEN_APART, mac)
    await world.refresh(2)
    device = world.device(GARDEN_APART)
    assert ((DOMAIN, mac_identifier(mac)) in device.identifiers) is (owner is None)
    assert world.picture(GARDEN_APART) == before
    mark = len(world.events)
    await world.refresh(2)
    assert world.events[mark:] == []


SCENARIOS |= {
    f"listed_with_the_mac_of_{name}": Scenario(
        GENERAL_HUB, partial(_listed_with_another_mac, owner)
    )
    for name, owner in (
        ("nothing_known", None),
        ("the_hub", "hub"),
        ("a_listed_camera", "listed"),
        ("an_ignored_offer", "ignored"),
        ("a_registered_device", "registered"),
    )
}


async def _listed_with_the_mac_of_another(
    owned: bool, stopped: bool, world: World
) -> None:
    """A hub lists a second camera with the MAC address it lists another one with.

    The device of the first one carries that address beside the one that names
    it, and keeps it. The second one is shown apart, under its link identifier,
    whether the hub is loaded or stopped when it is paired, and stays so.
    """
    entry = _unlist(world, PORCH_APART)
    if owned:
        await world.own(GARDEN_APART, setup=False)
    await world.start()
    _list_with_mac(world.hub, GARDEN_APART, SPARE_MAC)
    await world.refresh(2)
    garden = world.picture(GARDEN_APART)
    listed = (DOMAIN, mac_identifier(SPARE_MAC))
    assert listed in world.device(GARDEN_APART).identifiers
    _told(world)
    if stopped:
        assert await world.hass.config_entries.async_unload(ENTRY_ID)
    _list_again(world, entry, mac=SPARE_MAC)
    world.hub.keys[PORCH_APART] = link = link_identifier(world.hub.key, PORCH_APART)
    if stopped:
        assert await world.hass.config_entries.async_setup(ENTRY_ID)
    await world.settle()
    porch = world.picture(PORCH_APART)
    assert (porch.owner, porch.via, porch.provided) == (
        ENTRY_ID,
        ENTRY_ID,
        {ENTRY_ID: HUB_ONLY},
    )
    assert world.device(PORCH_APART).identifiers == {(DOMAIN, link)}
    assert listed in world.device(GARDEN_APART).identifiers
    assert _told(world) == []
    await world.reload(ENTRY_ID)
    assert world.picture(GARDEN_APART) == garden
    assert world.picture(PORCH_APART) == porch


SCENARIOS |= {
    f"listed_with_the_mac_of_another{own}{state}": Scenario(
        GENERAL_HUB, partial(_listed_with_the_mac_of_another, bool(own), bool(state))
    )
    for own in ("", "_with_own_entry")
    for state in ("", "_while_stopped")
}


@_scenario()
async def _listed_with_the_mac_of_another_by_a_hub_added_again(world: World) -> None:
    """A hub added again lists another camera first with the MAC address of one.

    The one has an entry of its own, whose device kept the address the hub
    listed it with: it stays the one known by it, and the other camera is
    shown apart.
    """
    entry = _unlist(world, GARDEN_APART)
    own = await world.own(PORCH_APART, setup=False)
    await world.start()
    _list_with_mac(world.hub, PORCH_APART, SPARE_MAC)
    await world.refresh(2)
    before = world.picture(PORCH_APART)
    await world.remove(ENTRY_ID)
    fake = world.hub.fake
    _relist_apart(fake, [entry | {"mac": SPARE_MAC}, *general_entries(fake.responses)])
    hub = world.again()
    link = link_identifier(hub.key, GARDEN_APART)
    hub.keys |= {GARDEN_APART: link, PORCH_APART: mac_identifier(SPARE_MAC)}
    world.hub.keys[GARDEN_APART] = link
    await world.add_hub(hub)
    porch = world.picture(PORCH_APART)
    assert (porch.device, porch.owner, porch.via) == (
        before.device,
        own.entry.entry_id,
        AGAIN_ENTRY_ID,
    )
    assert porch.provided == {
        own.entry.entry_id: before.provided[own.entry.entry_id],
        AGAIN_ENTRY_ID: HUB_ONLY,
    }
    garden = world.picture(GARDEN_APART)
    assert (garden.owner, garden.via) == (AGAIN_ENTRY_ID, AGAIN_ENTRY_ID)
    assert garden.provided == {AGAIN_ENTRY_ID: HUB_ONLY}
    assert world.device(GARDEN_APART).identifiers == {(DOMAIN, link)}


@_scenario()
async def _listed_with_a_mac_at_last(world: World) -> None:
    """A hub that listed a camera without an address lists it with one.

    The camera keeps the link of the hub as its only name, on which its
    unique ids are built.
    """
    _list_with_mac(world.hub, GARDEN_APART, NAMELESS_MACS["mac_of_no_device"])
    world.hub.keys = product_keys(world.hub.fake)
    await world.start()
    before = dr.async_get(world.hass).async_get(world.picture(GARDEN_APART).device)
    assert before is not None
    _list_with_mac(world.hub, GARDEN_APART, SPARE_MAC)
    await world.refresh(2)
    assert world.device(GARDEN_APART).identifiers == before.identifiers


async def _detached_while_unloaded(paired_again: bool, world: World) -> None:
    """Home Assistant leaves the entities of a camera without a device, its hub stopped.

    They go once the hub no longer lists the camera, and stay, with the
    helpers that follow them, when it lists it under another identifier.
    """
    await world.start()
    before = world.picture(GARDEN_APART)
    assert await world.hass.config_entries.async_unload(ENTRY_ID)
    entities = er.async_get(world.hass)
    kept = {
        entity.id: entity.entity_id
        for entity in er.async_entries_for_device(entities, before.device)
    }
    assert len(kept) == len(HUB_ONLY)
    for entity_id in kept.values():
        entities.async_update_entity(entity_id, device_id=None)
    dr.async_get(world.hass).async_remove_device(before.device)
    entry = _unlist(world, GARDEN_APART)
    if paired_again:
        _list_again(world, entry, device_id=OTHER_ID)
        world.hub.keys = {OTHER_ID: world.hub.keys.pop(GARDEN_APART)} | world.hub.keys
    world.removed()
    assert await world.hass.config_entries.async_setup(ENTRY_ID)
    await world.refresh(LETTING_GO)
    assert {
        entity_id: entity.entity_id
        for entity_id in kept
        if (entity := entities.entities.get_entry(entity_id)) is not None
    } == (kept if paired_again else {})
    assert sorted(world.removed()) == ([] if paired_again else sorted(kept.values()))
    if paired_again:
        after = world.picture(OTHER_ID)
        assert after.provided == before.provided
        assert STATE_UNAVAILABLE not in world.states(after, HUB_ONLY)


SCENARIOS["detached_while_unloaded"] = Scenario(
    GENERAL_HUB, partial(_detached_while_unloaded, False)
)
SCENARIOS["detached_while_unloaded_paired_again"] = Scenario(
    GENERAL_HUB, partial(_detached_while_unloaded, True)
)


@_scenario(HUB_FIXTURE)
async def _detached_and_waited_for(world: World) -> None:
    """A hub waits for a value of a camera left without a device while it stopped.

    It lists the camera without an address, and so knows it by an identifier
    that starts as the one of the hub: the entity joins the new device of
    the camera, not that of the hub.
    """
    _listed_with_mac(world, NAMELESS_MACS["mac_of_no_device"])
    await world.start()
    before = world.picture(HUB_CAMERA_ID)
    assert await world.hass.config_entries.async_unload(ENTRY_ID)
    entities = er.async_get(world.hass)
    for entity_id in before.entity_ids.values():
        entities.async_update_entity(entity_id, device_id=None)
    dr.async_get(world.hass).async_remove_device(before.device)
    world.hub.fake.children[HUB_CAMERA_ID].set(catalog.LENS_MASK.method, REFUSED)
    assert await world.hass.config_entries.async_setup(ENTRY_ID)
    await world.settle()
    assert "privacy_mode" not in {
        unique_id.removeprefix(f"{world.key(HUB_CAMERA_ID)}_")
        for unique_id in _root_coordinator(world.hub)
        .coordinators[HUB_CAMERA_ID]
        .provided
    }
    assert world.picture(HUB_CAMERA_ID).entity_ids == before.entity_ids
    assert len(
        er.async_entries_for_device(
            entities, world.device(HUB_CAMERA_ID).id, include_disabled_entities=True
        )
    ) == len(before.entity_ids)


def _with_hub_mac(world: World, listed: str, /, **changes: Any) -> None:
    """Make the hub list a camera apart with the MAC address of the hub itself."""
    mac = identity(world.hub.fake)["mac"].lower()
    for fake in (world.hub.fake, world.listing):
        _relist_apart(
            fake,
            [
                entry | {"mac": mac} | changes
                if entry["device_id"] == listed
                else entry
                for entry in general_entries(fake.responses)
            ],
        )
    world.hub.keys = product_keys(world.hub.fake)


@_scenario()
async def _listed_with_hub_mac(world: World) -> None:
    """A camera the hub lists with its own MAC address is set up on its own."""
    _with_hub_mac(world, GARDEN_APART)
    own = await world.own(GARDEN_APART, by_id=True, setup=False)
    await world.start()
    key = world.key(GARDEN_APART)
    assert key == world.link(GARDEN_APART)
    picture = world.picture(GARDEN_APART)
    assert (picture.owner, picture.via) == (own.entry.entry_id, ENTRY_ID)
    assert {(DOMAIN, entry_key(own.entry)), (DOMAIN, key)} <= dr.async_get(
        world.hass
    ).async_get(picture.device).identifiers
    _direct(picture, own)
    assert picture.provided[ENTRY_ID] == HUB_ONLY
    assert {
        unique_id
        for unique_id in picture.entity_ids
        if unique_id.removeprefix(f"{key}_") in HUB_ONLY
    } == {f"{key}_{description}" for description in HUB_ONLY}


@_scenario()
async def _listed_with_hub_mac_under_another_id(world: World) -> None:
    """A camera the hub lists with its own MAC address under another identifier."""
    _with_hub_mac(world, GARDEN_APART)
    own = await world.own(GARDEN_APART, by_id=True, setup=False)
    _with_hub_mac(world, GARDEN_APART, device_id=OTHER_ID)
    await world.start()
    devices = dr.async_get(world.hass)
    (camera,) = devices.async_get_devices(identifiers={(DOMAIN, entry_key(own.entry))})
    assert (camera.config_entry_id, camera.via_device_id) == (own.entry.entry_id, None)
    assert {
        entity.config_entry_id
        for entity in er.async_entries_for_device(er.async_get(world.hass), camera.id)
    } == {own.entry.entry_id}
    listed = world.picture(OTHER_ID)
    assert listed.device != camera.id
    assert (listed.owner, listed.via) == (ENTRY_ID, ENTRY_ID)
    assert listed.provided == {ENTRY_ID: HUB_ONLY}


@_scenario()
async def _reset_with_hub_mac(world: World) -> None:
    """A camera listed with the MAC address of its hub reports a new identifier.

    Its own entry follows it, so that both identifiers name one product: what
    the hub lists of it moves to the new one once the hub drops the earlier
    one, under the entity ids it had.
    """
    _with_hub_mac(world, GARDEN_APART)
    own = await world.own(GARDEN_APART, by_id=True, setup=False)
    await world.start()
    before = world.picture(GARDEN_APART)
    assert before.provided[ENTRY_ID] == HUB_ONLY
    _with_hub_mac(world, GARDEN_APART, device_id=OTHER_ID)
    world.hass.config_entries.async_update_entry(
        own.entry, data=own.entry.data | {CONF_DEVICE_ID: OTHER_ID}
    )
    await world.settle()
    await world.refresh(LETTING_GO)
    after = world.picture(OTHER_ID)
    assert (after.device, after.owner, after.via) == (
        before.device,
        own.entry.entry_id,
        ENTRY_ID,
    )
    assert after.provided == before.provided
    assert sorted(after.entity_ids.values()) == sorted(before.entity_ids.values())
    assert STATE_UNAVAILABLE not in world.states(after, HUB_ONLY)


def _announce_apart(fake: FakeDevice) -> None:
    """Make a hub announce the list of the cameras apart from its child list, empty."""
    components = fake.responses["getAppComponentList"]["app_component"]
    components["app_component_list"].append(
        {"name": catalog.GENERAL_CAMERAS.component, "version": 1}
    )
    _relist_apart(fake, [])


def _move_apart(world: World, device_id: str) -> JsonObject:
    """Make a hub list a camera of its child list apart from it, and no more in it.

    The entry the child list held is returned.
    """
    listed = _unlist(world, device_id)
    template = next(general_entries(FakeDevice.load(GENERAL_HUB).responses))
    _relist_apart(
        world.hub.fake,
        [template | {key: listed[key] for key in ("device_id", "mac", "alias")}],
    )
    return listed


def _list_as_child(world: World, entry: JsonObject) -> None:
    """Make a hub list a camera in its child list again."""
    world.hub.fake._edit(
        CHILD_LIST[world.hub.fake.dialect],
        catalog.CHILD_LIST_KEY,
        lambda entries: [*entries, entry],
    )


async def _listed_another_way(with_own: bool, world: World) -> None:
    """A camera of the child list of its hub is listed apart from it, then in it again.

    The child list takes the camera back while the list apart still holds
    it, as the hub lists it in both for a while.
    """
    _announce_apart(world.hub.fake)
    own = await world.own(HUB_CAMERA_ID, setup=False) if with_own else None
    await world.start()
    before = world.picture(HUB_CAMERA_ID)
    _told(world)
    listed = _move_apart(world, HUB_CAMERA_ID)
    await world.refresh(LETTING_GO)
    apart = world.picture(HUB_CAMERA_ID)
    _same(before, apart)
    assert (apart.owner, apart.via) == (before.owner, ENTRY_ID)
    assert apart.provided.get(ENTRY_ID) == HUB_ONLY != before.provided.get(ENTRY_ID)
    if own is not None:
        assert apart.provided[own.entry.entry_id] == before.provided[own.entry.entry_id]
    assert _told(world) == [
        SET_UP_AGAIN.format(product=HUB_CAMERA, hub=HUB_TITLES[HUB_FIXTURE])
    ]
    _list_as_child(world, listed)
    await world.refresh(2)
    assert world.picture(HUB_CAMERA_ID) == before
    assert _told(world) == [
        SET_UP_AGAIN.format(product=HUB_CAMERA, hub=HUB_TITLES[HUB_FIXTURE])
    ]


SCENARIOS["listed_another_way"] = Scenario(
    HUB_FIXTURE, partial(_listed_another_way, False)
)
SCENARIOS["listed_another_way_with_own_entry"] = Scenario(
    HUB_FIXTURE, partial(_listed_another_way, True)
)


async def _listed_another_way_before_a_power_cut(
    apart: bool, devices: bool, world: World
) -> None:
    """A hub lists a camera in its other list, then the power is cut.

    Home Assistant had stored the record of the hub since, which tells the
    list the camera is in now, not the registries: what the hub told of the
    camera in its earlier list comes back at the next start, and goes again.
    """
    _announce_apart(world.hub.fake)
    listed = None if apart else _move_apart(world, HUB_CAMERA_ID)
    await world.start()
    await world.give_up()
    before, stored = world.picture(HUB_CAMERA_ID), world.stored(devices=devices)
    if listed is None:
        _move_apart(world, HUB_CAMERA_ID)
    else:
        _relist_apart(world.hub.fake, [])
        _list_as_child(world, listed)
    while before.entity_ids.keys() & (after := world.picture(HUB_CAMERA_ID)).entity_ids:
        await world.refresh()
    await world.restart(Order.TOGETHER, stored)
    await world.give_up()
    _same(before, after)
    assert world.picture(HUB_CAMERA_ID) == after


SCENARIOS |= {
    f"listed_{where}_before_a_power_cut{cut}": Scenario(
        HUB_FIXTURE,
        partial(_listed_another_way_before_a_power_cut, apart, devices),
    )
    for where, apart in (("apart", True), ("as_a_child", False))
    for cut, devices in CUTS.items()
}


def _registered(world: World, device_id: str) -> dict[str, str]:
    """Return the entity ids of a product, by the id of their registry entry."""
    return {
        entity.id: entity.entity_id
        for entity in er.async_entries_for_device(
            er.async_get(world.hass),
            world.device(device_id).id,
            include_disabled_entities=True,
        )
        if entity.platform == DOMAIN
    }


async def _listed_apart_while_relayed(
    disabled: bool, unlisted: bool, world: World
) -> None:
    """A hub lists apart a camera it relayed for, before its own entry has it back.

    What it relayed waits for that entry, unavailable, even once the hub
    reloaded or lists the camera no more, while what its list alone feeds
    goes with the camera. The battery, which that entry does not provide,
    goes once it has the camera back.
    """
    _announce_apart(world.hub.fake)
    own, before, helper = await _away(disabled, world)
    registered = {
        registry_id: entity_id
        for registry_id, entity_id in _registered(world, HUB_CAMERA_ID).items()
        if entity_id in before.entity_ids.values()
    }
    world.removed()
    _move_apart(world, HUB_CAMERA_ID)
    await world.refresh(LETTING_GO)
    for _ in range(2):
        apart = world.picture(HUB_CAMERA_ID)
        _same(before, apart)
        assert before.entity_ids.keys() < apart.entity_ids.keys()
        assert apart.provided[ENTRY_ID] >= HUB_ONLY
        assert STATE_UNAVAILABLE not in world.states(apart, HUB_ONLY)
        assert not _helper_shows(world, helper)
        assert world.removed() == []
        await world.reload(ENTRY_ID)
        world.warned = world.warnings()
    if unlisted:
        _relist_apart(world.hub.fake, [])
        await world.refresh(LETTING_GO)
        assert {*world.removed()} == {
            apart.entity_ids[f"{world.key(HUB_CAMERA_ID)}_{value}"]
            for value in HUB_ONLY
        }
    own.reach(True)
    if disabled:
        await world.disable(own.entry.entry_id, disabled=False)
    await world.refresh(2, OUTAGE_STEP)
    after = world.picture(HUB_CAMERA_ID)
    _same(before, after)
    assert (after.owner, after.via) == (
        own.entry.entry_id,
        None if unlisted else ENTRY_ID,
    )
    assert after.provided == before.provided | (
        {} if unlisted else {ENTRY_ID: HUB_ONLY}
    )
    assert registered.items() <= _registered(world, HUB_CAMERA_ID).items()
    assert world.removed() == ["sensor.garden_camera_battery"]
    assert _helper_shows(world, helper)
    world.warned = world.warnings()


SCENARIOS |= {
    f"{'unlisted' if unlisted else 'listed_apart'}_since_its_own_entry_is_{away}": Scenario(
        HUB_FIXTURE,
        partial(_listed_apart_while_relayed, away == "disabled", unlisted),
    )
    for away in ("disabled", "out_of_reach")
    for unlisted in (False, True)
}


@_scenario()
async def _own_entry_reset(world: World) -> None:
    """The camera of an entry of its own is reset and reports another identifier."""
    own = await world.own(GARDEN_APART, by_id=True, setup=False)
    await world.start()
    before = world.picture(GARDEN_APART)
    assert before.owner == own.entry.entry_id
    basic = own.device.responses["getDeviceInfo"]["device_info"]["basic_info"]
    basic["dev_id"] = OTHER_ID
    world.hass.config_entries.async_update_entry(
        own.entry, data={**own.entry.data, CONF_DEVICE_ID: OTHER_ID}
    )
    await world.reload(own.entry.entry_id)
    assert world.picture(GARDEN_APART) == before


@_scenario()
async def _list_apart_refused(world: World) -> None:
    """The hub of a camera set up on its own refuses its list apart, then restarts."""
    own, before = await _steady(world)
    direct = _direct(before, own)
    world.hub.fake.set(catalog.GENERAL_CAMERAS.method, min(REQUEST_REFUSALS))
    await world.restart(Order.TOGETHER)
    after = world.picture(GARDEN_APART)
    _same(before, after)
    assert (after.owner, after.via) == (own.entry.entry_id, ENTRY_ID)
    assert after.provided[own.entry.entry_id] == direct
    assert world.states(after, HUB_ONLY) <= {STATE_UNAVAILABLE}
    placeholders = _refused(
        await world.remove_by_hand(GARDEN_APART), "remove_listed_root_device"
    )
    assert placeholders == {"device": GARDEN, "hub": HUB_TITLES[GENERAL_HUB]}


@_scenario()
async def _hub_only_entity_disabled_by_user(world: World) -> None:
    """The user disables an entity only the hub provides, then a move happens."""
    own, before = await _steady(world)
    entities = er.async_get(world.hass)
    entity_id = before.entity_ids[f"{world.key(GARDEN_APART)}_hub_recording"]
    entities.async_update_entity(entity_id, disabled_by=er.RegistryEntryDisabler.USER)
    await world.settle()
    for disabled in (True, False):
        await world.disable(own.entry.entry_id, disabled=disabled)
        entity = entities.async_get(entity_id)
        assert entity is not None
        assert entity.disabled_by is er.RegistryEntryDisabler.USER
    assert world.picture(GARDEN_APART).device == before.device


@_scenario()
async def _paired_again_under_new_id(world: World) -> None:
    """A camera its hub let go is listed by the hub again under a new identifier."""
    before, entry = await _detached(world)
    _list_again(world, entry, device_id=OTHER_ID)
    world.hub.keys[OTHER_ID] = world.key(GARDEN_APART)
    await world.settle()
    after = world.picture(OTHER_ID)
    _same(before, after)
    assert after == before._replace(entity_ids=after.entity_ids)
    assert after.entity_ids == before.entity_ids
    assert (DOMAIN, world.link(OTHER_ID)) in dr.async_get(world.hass).async_get(
        after.device
    ).identifiers


@_scenario()
async def _paired_again_at_once(world: World) -> None:
    """A camera is unpaired and paired again with its hub under a new identifier."""
    await world.start()
    before = world.picture(GARDEN_APART)
    _told(world)
    mark = len(world.events)
    entry = _unlist(world, GARDEN_APART)
    _list_again(world, entry, device_id=OTHER_ID)
    world.hub.keys[OTHER_ID] = world.key(GARDEN_APART)
    await world.refresh(LETTING_GO + 1)
    after = world.picture(OTHER_ID)
    _same(before, after)
    assert (after.owner, after.via) == (ENTRY_ID, ENTRY_ID)
    assert after.provided == {ENTRY_ID: HUB_ONLY}
    hub = HUB_TITLES[GENERAL_HUB]
    assert _told(world) == [
        WAITING.format(product=GARDEN, hub=hub),
        LET_GO.format(product=GARDEN, hub=hub),
    ]
    assert not [
        event for event in world.events[mark:] if event.data["action"] == "create"
    ]


@_scenario()
async def _paired_again_under_its_first_id(world: World) -> None:
    """A camera paired again under a new identifier comes back under the first.

    Each identifier waits for the one before it to be let go, although the
    registry device carries the first one from the start.
    """
    await world.start()
    before = world.picture(GARDEN_APART)
    world.hub.keys[OTHER_ID] = world.key(GARDEN_APART)
    hub = HUB_TITLES[GENERAL_HUB]
    for earlier, later in (GARDEN_APART, OTHER_ID), (OTHER_ID, GARDEN_APART):
        _told(world)
        mark = len(world.events)
        entry = _unlist(world, earlier)
        _list_again(world, entry, device_id=later)
        await world.refresh(LETTING_GO + 1)
        after = world.picture(later)
        _same(before, after)
        assert after.entity_ids == before.entity_ids
        assert (after.owner, after.via) == (ENTRY_ID, ENTRY_ID)
        assert after.provided == {ENTRY_ID: HUB_ONLY}
        assert _told(world) == [
            WAITING.format(product=GARDEN, hub=hub),
            LET_GO.format(product=GARDEN, hub=hub),
        ]
        assert not [
            event for event in world.events[mark:] if event.data["action"] == "create"
        ]


async def _two_hubs(world: World) -> tuple[TapoKasaOwnEntry, Picture]:
    """Add a second hub that lists the cameras of the first, which shows them."""
    own, before = await _steady(world)
    second = world.second(GENERAL_HUB)
    await world.add_hub(second)
    assert world.picture(GARDEN_APART) == before
    _told(world)
    return own, before


@_scenario()
async def _hub_replaced(world: World) -> None:
    """A camera is paired with another hub, and its hub is unplugged before a start."""
    own, before = await _two_hubs(world)
    direct = _direct(before, own)
    world.down()
    await world.restart(Order.TOGETHER)
    assert world.hub.entry.state is ConfigEntryState.SETUP_RETRY
    await world.spread()
    world.warned = world.warnings()
    after = world.picture(GARDEN_APART)
    _same(before, after)
    assert (after.owner, after.via) == (own.entry.entry_id, SECOND_ENTRY_ID)
    assert after.provided == {own.entry.entry_id: direct, SECOND_ENTRY_ID: HUB_ONLY}
    assert SHOWING.format(product=GARDEN) in _told(world)
    placeholders = _refused(
        await world.remove_by_hand(GARDEN_APART), "remove_listed_root_device"
    )
    assert placeholders == {"device": GARDEN, "hub": SECOND_TITLE}


@_scenario()
async def _hub_disabled_second_shows(world: World) -> None:
    """The hub that shows a camera another hub lists too is disabled."""
    own, before = await _two_hubs(world)
    direct = _direct(before, own)
    await world.disable(ENTRY_ID)
    after = world.picture(GARDEN_APART)
    _same(before, after)
    assert (after.owner, after.via) == (own.entry.entry_id, SECOND_ENTRY_ID)
    assert after.provided == {own.entry.entry_id: direct, SECOND_ENTRY_ID: HUB_ONLY}
    assert after.entity_ids == before.entity_ids
    assert STATE_UNAVAILABLE not in world.states(after, HUB_ONLY)
    assert SHOWING.format(product=GARDEN) in _told(world)


@_scenario()
async def _detached_with_disabled_own_entry(world: World) -> None:
    """The user deletes the device of a camera with a disabled entry its hub let go."""
    own, _ = await _steady(world)
    await world.disable(own.entry.entry_id)
    _unlist(world, GARDEN_APART)
    await world.refresh(LETTING_GO)
    assert world.picture(GARDEN_APART).via is None
    placeholders = _refused(
        await world.remove_by_hand(GARDEN_APART), "remove_root_device"
    )
    assert placeholders == {"device": GARDEN}


@_scenario()
async def _deleted_while_hub_retries(world: World) -> None:
    """The user deletes the device of a camera only its hub had, the hub retrying."""
    await world.start()
    before = world.picture(GARDEN_APART)
    world.down()
    await world.restart(Order.TOGETHER)
    assert world.hub.entry.state is ConfigEntryState.SETUP_RETRY
    world.warned = world.warnings()
    placeholders = _refused(
        await world.remove_by_hand(GARDEN_APART), "remove_listed_camera"
    )
    assert placeholders == {"device": GARDEN, "hub": HUB_TITLES[GENERAL_HUB]}
    assert world.picture(GARDEN_APART) == before


async def _disabled_while_hub_retries(
    world: World,
) -> tuple[TapoKasaOwnEntry, Picture]:
    """Disable the entry of its own of a camera while its hub sets up again."""
    own, before = await _steady(world)
    world.down()
    await world.reload(ENTRY_ID)
    await world.disable(own.entry.entry_id)
    world.warned = world.warnings()
    assert dr.async_get(world.hass).async_get(before.device).disabled_by is (
        dr.DeviceEntryDisabler.CONFIG_ENTRY
    )
    _told(world)
    return own, before


@_scenario()
async def _disabled_while_list_held_back(world: World) -> None:
    """A camera set up on its own is disabled while its hub holds its list apart back."""
    own, before = await _steady(world)
    method = catalog.GENERAL_CAMERAS.method
    listing = world.hub.fake.responses[method]
    world.hub.fake.set(method, min(REQUEST_REFUSALS))
    await world.restart(Order.TOGETHER)
    await world.disable(own.entry.entry_id)
    held = world.picture(GARDEN_APART)
    assert (held.device, held.owner, held.via) == (
        before.device,
        own.entry.entry_id,
        ENTRY_ID,
    )
    assert dr.async_get(world.hass).async_get(held.device).disabled_by is (
        dr.DeviceEntryDisabler.CONFIG_ENTRY
    )
    world.hub.fake.set(method, listing)
    world.infos()
    await world.reload(ENTRY_ID)
    after = world.picture(GARDEN_APART)
    _same(before, after)
    assert (after.owner, after.via) == (ENTRY_ID, ENTRY_ID)
    assert after.provided == before.provided
    assert world.removed() == []
    assert not [m for m in world.infos() if m.startswith("Reloading")]


@_scenario()
async def _enabled_while_hub_retries(world: World) -> None:
    """A disabled entry of its own is enabled before its retrying hub relays."""
    own, before = await _disabled_while_hub_retries(world)
    direct = _direct(before, own)
    await world.disable(own.entry.entry_id, disabled=False)
    enabled = world.picture(GARDEN_APART)
    _same(before, enabled)
    assert (enabled.owner, enabled.via) == (own.entry.entry_id, ENTRY_ID)
    assert dr.async_get(world.hass).async_get(enabled.device).disabled_by is None
    assert enabled.provided[own.entry.entry_id] == direct
    world.up()
    await world.refresh(2, OUTAGE_STEP)
    after = world.picture(GARDEN_APART)
    assert after == before
    assert STATE_UNAVAILABLE not in world.states(after, HUB_ONLY)
    assert not [m for m in world.infos() if m.startswith("Reloading")]


@_scenario()
async def _removed_before_hub_relays(world: World) -> None:
    """A disabled entry of its own is removed before its retrying hub relays."""
    own, before = await _disabled_while_hub_retries(world)
    await world.remove(own.entry.entry_id)
    del world.owns[GARDEN_APART]
    handed = world.picture(GARDEN_APART)
    _same(before, handed)
    assert (handed.owner, handed.via) == (ENTRY_ID, ENTRY_ID)
    assert dr.async_get(world.hass).async_get(handed.device).disabled_by is None
    world.up()
    await world.refresh(2, OUTAGE_STEP)
    after = world.picture(GARDEN_APART)
    _same(before, after)
    assert after.provided == {ENTRY_ID: HUB_ONLY}
    infos = world.infos()
    assert HANDED_BACK.format(product=GARDEN, hub=HUB_TITLES[GENERAL_HUB]) in infos
    assert not [m for m in infos if m.startswith("Reloading")]


@_scenario()
async def _hub_disabled_while_retrying(world: World) -> None:
    """The hub of a camera set up on its own is disabled while it sets up again."""
    own, before = await _steady(world)
    direct = _direct(before, own)
    world.down()
    await world.reload(ENTRY_ID)
    world.warned = world.warnings()
    await world.disable(ENTRY_ID)
    after = world.picture(GARDEN_APART)
    _same(before, after)
    assert (after.owner, after.via) == (own.entry.entry_id, ENTRY_ID)
    assert after.provided[own.entry.entry_id] == direct
    placeholders = _refused(
        await world.remove_by_hand(GARDEN_APART), "remove_listed_root_device"
    )
    assert placeholders == {"device": GARDEN, "hub": HUB_TITLES[GENERAL_HUB]}


async def _unpaired_then(world: World, removed: bool) -> TapoKasaOwnEntry:
    """Unpair a camera set up on its own, then disable or remove its entry.

    What the camera reports directly stays with its disabled entry, and
    goes with an entry removed.
    """
    own, before = await _steady(world)
    _unlist(world, GARDEN_APART)
    await world.refresh()
    _told(world)
    if removed:
        await world.remove(own.entry.entry_id)
        del world.owns[GARDEN_APART]
    else:
        await world.disable(own.entry.entry_id)
    await world.refresh(LETTING_GO)
    after = world.picture(GARDEN_APART)
    assert (after.device, after.owner, after.via, after.provided) == (
        before.device,
        ENTRY_ID,
        None,
        {} if removed else {own.entry.entry_id: _direct(before, own)},
    )
    assert LET_GO.format(product=GARDEN, hub=HUB_TITLES[GENERAL_HUB]) in _told(world)
    return own


@_scenario()
async def _unpaired_then_disabled(world: World) -> None:
    """A camera is unpaired from its hub, then its own entry is disabled and enabled."""
    own = await _unpaired_then(world, removed=False)
    await world.disable(own.entry.entry_id, disabled=False)
    after = world.picture(GARDEN_APART)
    assert (after.owner, after.via) == (own.entry.entry_id, None)
    placeholders = _refused(
        await world.remove_by_hand(GARDEN_APART), "remove_root_device"
    )
    assert placeholders == {"device": GARDEN}


@_scenario()
async def _unpaired_then_removed(world: World) -> None:
    """A camera is unpaired from its hub, then its own entry is removed."""
    await _unpaired_then(world, removed=True)
    assert (await world.remove_by_hand(GARDEN_APART))["success"]
    assert world.devices(GARDEN_APART) == []


@_scenario()
async def _hub_unplugged(world: World) -> None:
    """The hub that shows a camera another hub lists too is unplugged."""
    own, before = await _two_hubs(world)
    direct = _direct(before, own)
    world.down()
    await world.refresh(3)
    after = world.picture(GARDEN_APART)
    assert after == before
    assert world.states(after, HUB_ONLY) == {STATE_UNAVAILABLE}
    assert STATE_UNAVAILABLE not in world.states(after, direct)
    placeholders = _refused(
        await world.remove_by_hand(GARDEN_APART), "remove_listed_root_device"
    )
    assert placeholders == {"device": GARDEN, "hub": HUB_TITLES[GENERAL_HUB]}
    await world.refresh(OUTAGE_STEPS, OUTAGE_STEP)
    world.warned = world.warnings()
    assert world.picture(GARDEN_APART) == before
    assert (
        ir.async_get(world.hass).async_get_issue(
            DOMAIN, f"device_unreachable_{ENTRY_ID}"
        )
        is not None
    )
    _told(world)
    await world.reload(ENTRY_ID)
    await world.spread()
    world.warned = world.warnings()
    shown = world.picture(GARDEN_APART)
    assert (shown.owner, shown.via) == (own.entry.entry_id, SECOND_ENTRY_ID)
    assert SHOWING.format(product=GARDEN) in _told(world)


@_scenario()
async def _twins(world: World) -> None:
    """A hub lists two cameras with one MAC address, then the second one alone."""
    garden = next(
        entry
        for entry in general_entries(world.hub.fake.responses)
        if entry["device_id"] == GARDEN_APART
    )
    _relist_apart(
        world.hub.fake,
        [
            entry | {"mac": garden["mac"]}
            for entry in general_entries(world.hub.fake.responses)
        ],
    )
    world.hub.keys = product_keys(world.hub.fake)
    await world.start()
    first, second = world.picture(GARDEN_APART), world.picture(PORCH_APART)
    assert first.device != second.device
    assert world.key(PORCH_APART) == world.link(PORCH_APART)
    devices = dr.async_get(world.hass)
    assert (dr.CONNECTION_NETWORK_MAC, world.key(GARDEN_APART)) in devices.async_get(
        first.device
    ).connections
    assert not devices.async_get(second.device).connections
    assert first.provided == second.provided == {ENTRY_ID: HUB_ONLY}
    _unlist(world, GARDEN_APART)
    await world.refresh(LETTING_GO)
    assert world.picture(GARDEN_APART).provided == {}
    assert world.picture(PORCH_APART) == second


@_scenario(HUB_FIXTURE)
async def _relayed_twins(world: World) -> None:
    """A hub relays for two cameras with one MAC address, then for the second alone.

    The entities of the first one leave: the hub reads its twin already, which
    is therefore not the camera with another identifier.
    """
    fake = world.hub.fake
    fake.children[OTHER_ID] = deepcopy(fake.children[HUB_CAMERA_ID])
    [entry] = (
        entry for entry in _child_list(fake) if entry["device_id"] == HUB_CAMERA_ID
    )
    _list_again(world, entry, device_id=OTHER_ID)
    world.hub.keys = product_keys(fake)
    await world.start()
    first, second = world.picture(HUB_CAMERA_ID), world.picture(OTHER_ID)
    assert first.device != second.device
    assert first.provided.keys() == second.provided.keys() == {ENTRY_ID}
    _unlist(world, HUB_CAMERA_ID)
    await world.refresh(LETTING_GO)
    assert world.picture(HUB_CAMERA_ID).provided == {}
    assert world.picture(OTHER_ID) == second


@_scenario()
async def _hand_back_collides(world: World) -> None:
    """The entry of its own of a camera is removed while its hub keeps an empty device.

    The empty device carries the MAC address of the camera and no
    identifier the integration writes, as in a registry edited by hand.
    """
    own, before = await _steady(world)
    devices = dr.async_get(world.hass)
    empty = devices.async_get_or_create(
        config_entry_id=ENTRY_ID,
        identifiers={(DOMAIN, "edited_by_hand")},
        connections={(dr.CONNECTION_NETWORK_MAC, world.key(GARDEN_APART))},
    )
    devices.async_update_device(world.root(), name_by_user=NAMED)
    _told(world)
    await world.remove(own.entry.entry_id)
    del world.owns[GARDEN_APART]
    assert not [message for message in _told(world) if " back to " in message]
    assert devices.async_get(before.device) is None
    (warning,) = world.warnings()
    assert warning == (
        f"Could not hand {GARDEN} back to {NAMED}, so its device leaves with its entry"
    )
    world.warned = [warning]
    after = world.picture(GARDEN_APART)
    assert (after.device, after.owner, after.via) == (empty.id, ENTRY_ID, ENTRY_ID)
    assert after.provided == {ENTRY_ID: HUB_ONLY}
    assert {
        unique_id: entity_id
        for unique_id, entity_id in after.entity_ids.items()
        if unique_id.removeprefix(f"{world.key(GARDEN_APART)}_") in HUB_ONLY
    } == {
        unique_id: entity_id
        for unique_id, entity_id in before.entity_ids.items()
        if unique_id.removeprefix(f"{world.key(GARDEN_APART)}_") in HUB_ONLY
    }


@_scenario(HUB_FIXTURE)
async def _hand_back_collides_before_a_read(world: World) -> None:
    """The hub that gets a camera back on another device still waits for a read.

    The camera refuses its privacy mode to its own entry, then to the hub
    that relayed it before. The entity the hub provided for it is on the
    device the hub keeps, the only one left, before the camera answers.
    """
    own = await world.own(HUB_CAMERA_ID, setup=False, reachable=False)
    await world.start()
    before = world.picture(HUB_CAMERA_ID)
    assert before.owner == ENTRY_ID
    mask = f"{world.key(HUB_CAMERA_ID)}_privacy_mode"
    own.device.set(catalog.LENS_MASK.method, REFUSED)
    own.reach(True)
    await world.refresh(1, OUTAGE_STEP)
    taken = world.picture(HUB_CAMERA_ID)
    assert taken.owner == own.entry.entry_id
    assert "privacy_mode" in taken.provided[ENTRY_ID]
    empty = dr.async_get(world.hass).async_get_or_create(
        config_entry_id=ENTRY_ID,
        identifiers={(DOMAIN, "edited_by_hand")},
        connections={(dr.CONNECTION_NETWORK_MAC, world.key(HUB_CAMERA_ID))},
    )
    paired = world.hub.fake.children[HUB_CAMERA_ID]
    answer = paired.responses[catalog.LENS_MASK.method]
    paired.set(catalog.LENS_MASK.method, REFUSED)
    await world.remove(own.entry.entry_id)
    del world.owns[HUB_CAMERA_ID]
    held = world.picture(HUB_CAMERA_ID)
    assert (held.device, held.owner, held.via) == (empty.id, ENTRY_ID, ENTRY_ID)
    assert "privacy_mode" in held.provided[ENTRY_ID]
    entity_id = held.entity_ids[mask]
    assert entity_id == before.entity_ids[mask]
    assert world.hass.states.get(entity_id).state == STATE_UNAVAILABLE
    paired.set(catalog.LENS_MASK.method, answer)
    await world.give_up()
    assert world.hass.states.get(entity_id).state != STATE_UNAVAILABLE
    after = world.picture(HUB_CAMERA_ID)
    assert after.provided == before.provided
    assert after.entity_ids == before.entity_ids
    world.warned = world.warnings()
    assert (
        f"Could not hand {HUB_CAMERA} back to {HUB_TITLES[HUB_FIXTURE]}, so its "
        "device leaves with its entry"
    ) in world.warned


def _listing_apart(world: World, device_id: str) -> Hub:
    """Return a second hub, a camera hub that lists apart a camera the first relays."""
    second = world.second(GENERAL_HUB)
    (relayed,) = (
        entry
        for entry in _child_list(world.hub.fake)
        if entry["device_id"] == device_id
    )
    _relist_apart(
        second.fake,
        [
            next(general_entries(second.fake.responses))
            | {key: relayed[key] for key in ("device_id", "mac", "alias")}
        ],
    )
    second.keys = product_keys(second.fake)
    return second


@_scenario(HUB_FIXTURE)
async def _relaying_hub_replaced(world: World) -> None:
    """The hub that relays a camera gives way to one that lists it apart, at a start."""
    own = await world.own(HUB_CAMERA_ID, setup=False)
    await world.start()
    before = world.picture(HUB_CAMERA_ID)
    assert (before.owner, before.via) == (own.entry.entry_id, ENTRY_ID)
    direct = _direct(before, own)
    assert before.provided == {own.entry.entry_id: direct}
    await world.add_hub(_listing_apart(world, HUB_CAMERA_ID))
    assert world.picture(HUB_CAMERA_ID) == before
    world.down()
    await world.restart(Order.TOGETHER)
    assert world.hub.entry.state is ConfigEntryState.SETUP_RETRY
    await world.spread()
    world.warned = world.warnings()
    after = world.picture(HUB_CAMERA_ID)
    _same(before, after)
    assert (after.owner, after.via) == (own.entry.entry_id, SECOND_ENTRY_ID)
    assert after.provided == {own.entry.entry_id: direct, SECOND_ENTRY_ID: HUB_ONLY}
    assert SHOWING.format(product=HUB_CAMERA) in _told(world)
    placeholders = _refused(
        await world.remove_by_hand(HUB_CAMERA_ID), "remove_listed_root_device"
    )
    assert placeholders == {"device": HUB_CAMERA, "hub": SECOND_TITLE}


@_scenario(HUB_FIXTURE)
async def _last_child_unlisted(world: World) -> None:
    """The last child of a hub is listed by another hub, then the first stops listing."""
    _unlist(world, HUB_SENSOR_ID)
    own = await world.own(HUB_CAMERA_ID, setup=False)
    await world.start()
    before = world.picture(HUB_CAMERA_ID)
    direct = _direct(before, own)
    await world.add_hub(_listing_apart(world, HUB_CAMERA_ID))
    assert world.picture(HUB_CAMERA_ID).via == ENTRY_ID
    _told(world)
    mark = len(world.events)
    world.hub.fake.missing.add(CHILD_LIST[world.hub.fake.dialect])
    await world.refresh(LETTING_GO)
    await world.spread()
    after = world.picture(HUB_CAMERA_ID)
    _same(before, after)
    assert (after.owner, after.via) == (own.entry.entry_id, SECOND_ENTRY_ID)
    assert after.provided == {own.entry.entry_id: direct, SECOND_ENTRY_ID: HUB_ONLY}
    assert world.removed() == []
    told = _told(world)
    assert told.count(SHOWING.format(product=HUB_CAMERA)) == 1
    assert told.count(LEAVING.format(product=HUB_CAMERA)) == 1
    assert [
        event
        for event in world.events[mark:]
        if event.data["device_id"] == before.device
        and "via_device_id" in event.data.get("changes", {})
    ] == [ANY_EVENT]


@_scenario(HUB_FIXTURE)
async def _relayed_then_listed_apart(world: World) -> None:
    """A camera a hub relays goes to another hub, which lists it apart.

    The other hub inherits what the first one provided, of which it provides
    nothing: all of it leaves once that hub stands for the camera.
    """
    await world.start()
    before = world.picture(HUB_CAMERA_ID)
    await world.add_hub(_listing_apart(world, HUB_CAMERA_ID))
    assert world.picture(HUB_CAMERA_ID) == before
    _told(world)
    world.hub.fake.missing.add(CHILD_LIST[world.hub.fake.dialect])
    await world.refresh(LETTING_GO)
    await world.spread()
    after = world.picture(HUB_CAMERA_ID)
    _same(before, after)
    assert (after.owner, after.via) == (SECOND_ENTRY_ID, SECOND_ENTRY_ID)
    assert after.provided == {SECOND_ENTRY_ID: HUB_ONLY}
    assert len(world.removed()) == len(before.entity_ids)


async def _link_taken(
    world: World,
) -> tuple[TapoKasaOwnEntry, Picture, list[JsonObject]]:
    """Let the second of two hubs take the link of a camera the first read in part.

    The first hub reads its list apart in part, then the second relays,
    each refreshed alone, so that the first keeps its coordinator for the
    camera while the second took the link. The entries the first hub lists
    apart with are returned, which it reads in part until the scenario
    gives them back.
    """
    own, before = await _two_hubs(world)
    entries = list(general_entries(world.hub.fake.responses))
    _relist_apart(world.hub.fake, [*entries, "noise"])
    for hub in world.hubs:
        await _root_coordinator(hub).async_refresh()
        await world.hass.async_block_till_done()
    assert world.picture(GARDEN_APART).via == SECOND_ENTRY_ID
    assert GARDEN_APART in world.hub.entry.runtime_data.coordinators
    assert _told(world) == [SHOWING.format(product=product) for product in BOTH]
    return own, before, entries


@_scenario()
async def _list_read_in_part(world: World) -> None:
    """The hub that shows a camera another hub lists too reads its list in part once."""
    own, before, entries = await _link_taken(world)
    mark = len(world.events)
    _relist_apart(world.hub.fake, entries)
    await world.refresh(3)
    after = world.picture(GARDEN_APART)
    _same(before, after)
    assert (after.owner, after.via) == (own.entry.entry_id, SECOND_ENTRY_ID)
    assert after.provided[SECOND_ENTRY_ID] == HUB_ONLY
    assert _told(world) == [LEAVING.format(product=product) for product in BOTH]
    assert not [
        event
        for event in world.events[mark:]
        if event.data["device_id"] == before.device
        and "via_device_id" in event.data.get("changes", {})
    ]


@_scenario()
async def _disabled_while_connecting(world: World) -> None:
    """The entry of its own of a camera is disabled while its setup connects."""
    await world.start()
    before = world.picture(GARDEN_APART)
    world.held = asyncio.Event()
    own = await world.add(GARDEN_APART, wait=False)
    disabling = asyncio.ensure_future(
        world.hass.config_entries.async_set_disabled_by(
            own.entry.entry_id, ConfigEntryDisabler.USER
        )
    )
    await _until(lambda: own.entry.disabled_by is not None)
    world.held.set()
    await asyncio.gather(*world.pending, disabling)
    await world.settle()
    assert world.picture(GARDEN_APART) == before
    assert _told(world) == []
    world.warned = [
        UNLOAD_IGNORED.format(platform=platform, entry_id=own.entry.entry_id)
        for platform in PLATFORMS
    ]


@_scenario()
async def _added_while_the_hub_sets_up(world: World) -> None:
    """The entry of its own of a camera is added while the setup of its hub refreshes the cameras.

    The first refresh of every coordinator of a camera of the hub waits
    while the entry of its own is added and set up, then the setup of the
    hub ends with the relay that catches up with the entry.
    """
    held, release = asyncio.Event(), asyncio.Event()
    setup = TapoKasaCoordinator._async_setup

    async def async_setup_later(coordinator: TapoKasaCoordinator) -> None:
        """Set a coordinator up, the one of a camera of the hub once released."""
        if coordinator.hub is not None:
            held.set()
            await release.wait()
        await setup(coordinator)

    world.hub.entry.add_to_hass(world.hass)
    with patch.object(TapoKasaCoordinator, "_async_setup", async_setup_later):
        starting = asyncio.ensure_future(
            world.hass.config_entries.async_setup(ENTRY_ID)
        )
        async with asyncio.timeout(HOLD_LIMIT):
            await held.wait()
        own = await world.add(GARDEN_APART)
        assert not starting.done()
        release.set()
        assert await starting
    await world.hass.async_block_till_done(wait_background_tasks=True)
    after = world.picture(GARDEN_APART)
    assert (after.owner, after.via) == (own.entry.entry_id, ENTRY_ID)
    assert after.provided[ENTRY_ID] == HUB_ONLY
    _direct(after, own)
    assert _told(world) == [
        HANDED_TO_OWN.format(product=GARDEN, hub=HUB_TITLES[GENERAL_HUB])
    ]


@_scenario()
async def _let_go_at_the_pruning_list(world: World) -> None:
    """The coordinator of a camera is let go in a relay of each early list of a connection.

    One of those relays reads the list after which the hub prunes, which
    spares the camera it still lists.
    """
    await world.start()
    entries = world.hass.config_entries
    for count in range(CHILD_REMOVAL_LISTS):
        assert await entries.async_reload(ENTRY_ID)
        await world.hass.async_block_till_done()
        await world.refresh(count)
        if GARDEN_APART in world.owns:
            await world.remove(world.owns.pop(GARDEN_APART).entry.entry_id)
        else:
            await world.add(GARDEN_APART)
        assert not [
            message for message in _told(world) if message.startswith("Letting")
        ]
        assert world.picture(GARDEN_APART).via == ENTRY_ID


@_scenario()
async def _start_while_connecting(world: World) -> None:
    """Home Assistant starts while the entry of its own of a camera still connects."""
    world.held = asyncio.Event()
    world.held.set()
    _, before = await _steady(world)
    entries = world.hass.config_entries
    for entry_id in (OWN_ENTRY_ID, ENTRY_ID):
        assert await entries.async_unload(entry_id)
    world.held.clear()
    connecting = asyncio.ensure_future(entries.async_setup(OWN_ENTRY_ID))
    world.hass.async_create_task(entries.async_setup(ENTRY_ID))
    await world.hass.async_block_till_done()
    await world.refresh(3, HUB_UPDATE_INTERVAL)
    assert world.picture(GARDEN_APART) == before
    world.held.set()
    assert await connecting
    await world.settle()
    assert world.picture(GARDEN_APART) == before


@_scenario()
async def _removed_while_link_taken(world: World) -> None:
    """The entry of its own of a camera is removed once another hub took its link."""
    own, before, entries = await _link_taken(world)
    await world.remove(own.entry.entry_id)
    del world.owns[GARDEN_APART]
    _relist_apart(world.hub.fake, entries)
    await world.refresh(3)
    after = world.picture(GARDEN_APART)
    _same(before, after)
    assert (after.owner, after.via) == (SECOND_ENTRY_ID, SECOND_ENTRY_ID)
    assert after.provided == {SECOND_ENTRY_ID: HUB_ONLY}
    assert _told(world) == [
        HANDED_BACK.format(product=GARDEN, hub=SECOND_TITLE),
        *(LEAVING.format(product=product) for product in BOTH),
    ]


@_scenario()
async def _hub_removed_while_link_taken(world: World) -> None:
    """The hub of a camera set up on its own is removed once another hub took its link.

    The hub removed still provides its entities on the device, which the own
    entry keeps: they go to the other hub, with the helper that follows one.
    """
    await _link_taken(world)
    before = world.picture(GARDEN_APART)
    assert before.provided[ENTRY_ID] == HUB_ONLY
    helper = await _helper(world, _from_the_hub(before))
    await world.remove(ENTRY_ID)
    await world.settle()
    after = world.picture(GARDEN_APART)
    assert after == before._replace(
        provided={
            before.owner: before.provided[before.owner],
            SECOND_ENTRY_ID: HUB_ONLY,
        }
    )
    assert world.hass.config_entries.async_get_entry(helper.entry_id) is helper


@_scenario()
async def _handed_over_while_entities_are_added(world: World) -> None:
    """The entry of its own of a camera is added while its hub adds the entities of it.

    The hub lets the coordinator of the camera go between the registry entry
    of its first entity and the state of that entity: the entities still to
    come leave as they are added, and stay registered for the coordinator
    that replaces it, once the camera answered the entry.
    """
    hass = world.hass
    await world.start()
    before = world.picture(GARDEN_APART)
    entry = _unlist(world, GARDEN_APART)
    await world.refresh(LETTING_GO)
    assert world.picture(GARDEN_APART).via is None
    own = await async_add_own_entry(
        hass,
        world.aioclient_mock,
        world.listing,
        GARDEN_APART,
        reachable=True,
        held=(answering := asyncio.Event()),
        add=False,
    )
    world.owns[GARDEN_APART] = own
    created: list[str] = []

    @callback
    def add_own_entry(event: Event[er.EventEntityRegistryUpdatedData]) -> None:
        """Add the entry of its own as the first entity of the hub is registered."""
        if event.data["action"] == "create":
            created.append(event.data["entity_id"])
            if len(created) == 1:
                hass.async_create_task(
                    hass.config_entries.async_add(own.entry), eager_start=True
                )
                # A camera answers over the network, never while Home Assistant
                # still tells of the entity.
                hass.loop.call_soon(answering.set)

    _told(world)
    stop = hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, add_own_entry)
    _list_again(world, entry)
    await world.refresh()
    await world.settle()
    stop()
    after = world.picture(GARDEN_APART)
    _same(before, after)
    assert (after.owner, after.via) == (own.entry.entry_id, ENTRY_ID)
    assert after.provided[ENTRY_ID] == HUB_ONLY
    _direct(after, own)
    assert _told(world) == [
        HANDED_TO_OWN.format(product=GARDEN, hub=HUB_TITLES[GENERAL_HUB])
    ]
    assert sorted(created) == sorted(after.entity_ids.values())
    assert {
        state.entity_id
        for state in hass.states.async_all()
        if state.entity_id.partition(".")[2].startswith("garden_camera_")
    } == {*after.entity_ids.values()}


async def _back_without_the_camera(world: World, helper: MockConfigEntry) -> None:
    """Take the first hub out of reach, and bring it back without the camera."""
    world.down()
    await world.reload(ENTRY_ID)
    assert world.hub.entry.state is ConfigEntryState.SETUP_RETRY
    _unlist(world, HUB_CAMERA_ID)
    world.up()


async def _reloaded_without_the_camera(world: World, helper: MockConfigEntry) -> None:
    """Reload the first hub as it stops listing the camera."""
    _unlist(world, HUB_CAMERA_ID)
    await world.reload(ENTRY_ID)


async def _started_without_the_camera(world: World, helper: MockConfigEntry) -> None:
    """Start every entry again as the first hub stops listing the camera."""
    _unlist(world, HUB_CAMERA_ID)
    await world.restart(Order.TOGETHER)


async def _enabled_without_the_camera(world: World, helper: MockConfigEntry) -> None:
    """Disable the first hub, and enable it once it stopped listing the camera."""
    await world.disable(ENTRY_ID)
    _reloaded_alone(world, helper)
    _unlist(world, HUB_CAMERA_ID)
    await world.disable(ENTRY_ID, disabled=False)


async def _moved_once_its_own_entry_was_removed(
    back: Callable[[World, MockConfigEntry], Awaitable[None]], world: World
) -> None:
    """A camera whose own entry was removed moves to another hub, asleep since.

    Its hub is set up again without it: what it provided goes to the other
    hub, which has not read the camera yet, with the helper of the user.
    """
    _unlist(world, HUB_SENSOR_ID)
    own = await world.own(HUB_CAMERA_ID, setup=False)
    await world.start()
    await world.remove(own.entry.entry_id)
    del world.owns[HUB_CAMERA_ID]
    second = world.second(HUB_FIXTURE)
    await world.add_hub(second)
    helper = await _mask_helper(world)
    second.fake.refusals[HUB_CAMERA_ID] = REFUSED
    before = world.picture(HUB_CAMERA_ID)
    world.removed()
    await back(world, helper)
    await world.refresh(LETTING_GO, OUTAGE_STEP)
    assert world.hub.entry.state is ConfigEntryState.LOADED
    assert world.removed() == []
    second.fake.refusals.clear()
    await world.refresh(2, OUTAGE_STEP)
    await world.give_up()
    after = world.picture(HUB_CAMERA_ID)
    _same(before, after)
    assert (after.owner, after.via) == (SECOND_ENTRY_ID, SECOND_ENTRY_ID)
    assert after.provided.keys() == {SECOND_ENTRY_ID}
    assert _unprovided(world) == []
    assert _helper_shows(world, helper)
    world.warned = world.warnings()


SCENARIOS |= {
    f"own_entry_removed_then_camera_moved_and_hub_{done}": Scenario(
        HUB_FIXTURE, partial(_moved_once_its_own_entry_was_removed, back)
    )
    for done, back in (
        ("back", _back_without_the_camera),
        ("reloaded", _reloaded_without_the_camera),
        ("restarted", _started_without_the_camera),
        ("disabled_and_enabled", _enabled_without_the_camera),
    )
}


async def _moved_between_hubs_that_name_it_apart(mac: str | None, world: World) -> None:
    """A camera with an entry of its own moves to another hub that listed it too.

    Neither hub is told the address of the camera, but none or its own, so
    each one names it by its link: the second one waits until the first one is
    done with it.
    """
    second = world.second(GENERAL_HUB)
    for hub in world.hubs:
        listed = mac or identity(hub.fake)["mac"]
        _list_with_mac(hub, GARDEN_APART, listed)
        hub.keys = product_keys(hub.fake)
    assert world.key(GARDEN_APART) != world.key(GARDEN_APART, second)
    own = await world.own(GARDEN_APART, by_id=True, setup=False)
    await world.start()
    await world.add_hub(second)
    before = world.picture(GARDEN_APART)
    assert before.via == ENTRY_ID
    _unlist(world, GARDEN_APART)
    await world.refresh(LETTING_GO + 1)
    after = world.picture(GARDEN_APART)
    _same(before, after)
    assert (after.owner, after.via) == (own.entry.entry_id, SECOND_ENTRY_ID)
    assert after.provided == {
        own.entry.entry_id: before.provided[own.entry.entry_id],
        SECOND_ENTRY_ID: HUB_ONLY,
    }
    assert world.states(after, HUB_ONLY) <= {STATE_ON, STATE_OFF}


SCENARIOS |= {
    f"moved_between_hubs_with_{listed}": Scenario(
        GENERAL_HUB, partial(_moved_between_hubs_that_name_it_apart, mac)
    )
    for listed, mac in (
        ("mac_of_the_hub", None),
        ("mac_of_no_device", NAMELESS_MACS["mac_of_no_device"]),
    )
}


@_scenario()
async def _let_go_while_the_hub_that_takes_it_is_away(world: World) -> None:
    """A hub lets a camera go that another hub, out of reach, lists too.

    The first hub names the camera by its link, since it lists it without an
    address, and the second one by the address its own entry has: the entities
    go to the second hub at once, so that nothing tells what follows them that
    they are gone.
    """
    own = await world.own(GARDEN_APART, by_id=True, setup=False)
    second = world.second(GENERAL_HUB)
    for hub, mac in (
        (world.hub, NAMELESS_MACS["mac_of_no_device"]),
        (second, entry_key(own.entry)),
    ):
        _list_with_mac(hub, GARDEN_APART, mac)
        hub.keys = product_keys(hub.fake)
    await world.start()
    await world.add_hub(second)
    before = world.picture(GARDEN_APART)
    assert before.via == ENTRY_ID
    world.down(second)
    await world.refresh(3)
    world.removed()
    _unlist(world, GARDEN_APART)
    await world.refresh(LETTING_GO + 1)
    world.up(second)
    await world.refresh(3, OUTAGE_STEP)
    after = world.picture(GARDEN_APART)
    _same(before, after)
    assert world.removed() == []
    assert (after.owner, after.via) == (own.entry.entry_id, SECOND_ENTRY_ID)
    assert after.provided[SECOND_ENTRY_ID] == HUB_ONLY
    assert set(after.entity_ids.values()) == set(before.entity_ids.values())
    world.warned = world.warnings()


@contextmanager
def _held_connection(hub: Hub) -> Iterator[tuple[asyncio.Event, asyncio.Event]]:
    """Hold each connection of a hub within the context until told to go on.

    The first event tells that the hub connects, and the second one lets it.
    """
    connecting, connected = asyncio.Event(), asyncio.Event()
    connect = integration._async_connect

    async def async_connect_slowly(
        hass: HomeAssistant, entry: TapoKasaConfigEntry
    ) -> TapoKasaDevice:
        """Connect an entry, the one of the hub once told."""
        if entry.entry_id == hub.entry.entry_id:
            connecting.set()
            await connected.wait()
        return await connect(hass, entry)

    with patch.object(integration, "_async_connect", async_connect_slowly):
        yield connecting, connected


async def _given_to_a_hub_that_connects(
    relayed: bool, in_vain: bool, world: World
) -> None:
    """A hub finds, once back, the camera with another hub, which still connects.

    One of them relays the camera, the other one lists it apart: the second
    one provides none of what the first one gives it, all of which leaves once
    it stands for the camera. When told, it fails to connect as the first one
    is lost again, and answers first after a restart, which forgot what it was
    given.
    """
    apart = _listing_apart(world, HUB_CAMERA_ID)
    old, new = (world.hub, apart) if relayed else (apart, world.hub)
    entries = world.hass.config_entries
    for hub in (old, new):
        await world.add_hub(hub)
    world.down(old)
    await world.reload(old.entry.entry_id)
    await world.refresh(3)
    assert world.device(HUB_CAMERA_ID).config_entry_id == new.entry.entry_id
    for hub in (old, new):
        assert await entries.async_unload(hub.entry.entry_id)
    world.up(old)
    with _held_connection(new) as (connecting, connected):
        starting = asyncio.ensure_future(entries.async_setup(new.entry.entry_id))
        async with asyncio.timeout(HOLD_LIMIT):
            await connecting.wait()
        assert await entries.async_setup(old.entry.entry_id)
        if in_vain:
            world.down(old)
            world.down(new)
        connected.set()
        assert await starting is not in_vain
    if in_vain:
        await world.restart(Order.TOGETHER)
        world.up(new)
        await world.refresh(3, OUTAGE_STEP)
        assert world.device(HUB_CAMERA_ID).config_entry_id == new.entry.entry_id
        world.up(old)
        await world.refresh(3, OUTAGE_STEP)
    await world.settle()
    await world.give_up()
    after = world.picture(HUB_CAMERA_ID)
    assert after.owner == new.entry.entry_id
    assert after.provided.keys() == {new.entry.entry_id}
    assert _unprovided(world) == []
    world.warned = world.warnings()


SCENARIOS |= {
    f"given_to_a_connecting_hub_that_{lists}{end}": Scenario(
        HUB_FIXTURE, partial(_given_to_a_hub_that_connects, relayed, in_vain)
    )
    for lists, relayed in (("lists_it_apart", True), ("relays_it", False))
    for end, in_vain in (("", False), ("_in_vain", True))
}


async def _hub_fails_after_the_other_one(own: bool, world: World) -> None:
    """The hub of a camera fails to connect once the other hub that lists it is set up.

    The other hub takes the camera as Home Assistant tells of the failure,
    without waiting for its next refresh. The camera has a disabled entry of
    its own or none.
    """
    _unlist(world, HUB_SENSOR_ID)
    await world.start()
    if own:
        entry_id = (await world.own(HUB_CAMERA_ID)).entry.entry_id
        await world.disable(entry_id)
    before = world.picture(HUB_CAMERA_ID)
    await world.add_hub(world.second(HUB_FIXTURE))
    assert world.picture(HUB_CAMERA_ID) == before
    entries = world.hass.config_entries
    for hub in world.hubs:
        assert await entries.async_unload(hub.entry.entry_id)
    world.down()
    with _held_connection(world.hub) as (connecting, connected):
        starting = asyncio.ensure_future(entries.async_setup(ENTRY_ID))
        async with asyncio.timeout(HOLD_LIMIT):
            await connecting.wait()
        assert await entries.async_setup(SECOND_ENTRY_ID)
        await world.hass.async_block_till_done()
        assert world.device(HUB_CAMERA_ID).config_entry_id == ENTRY_ID
        connected.set()
        assert not await starting
    await world.hass.async_block_till_done()
    assert world.hub.entry.state is ConfigEntryState.SETUP_RETRY
    after = world.picture(HUB_CAMERA_ID)
    _same(before, after)
    assert (after.owner, after.via) == (SECOND_ENTRY_ID, SECOND_ENTRY_ID)
    world.warned = world.warnings()


SCENARIOS |= {
    "hub_fails_after_the_other_one": Scenario(
        HUB_FIXTURE, partial(_hub_fails_after_the_other_one, False)
    ),
    "hub_fails_after_the_other_one_own_entry_disabled": Scenario(
        HUB_FIXTURE, partial(_hub_fails_after_the_other_one, True)
    ),
}


async def _own_entry_removed_during_a_setup_that_fails(
    unread: bool, restarted: bool, world: World
) -> None:
    """The entry of a relayed camera is removed while its hub is set up, in vain.

    The hub had not read its record yet when told, or reads its state. What
    only that entry provided goes once a later setup of the hub reads the
    camera, after a restart when told.
    """
    own = await world.own(HUB_CAMERA_ID, setup=False)
    await world.start()
    reading, read = asyncio.Event(), asyncio.Event()
    load, refresh = TapoKasaRecord.async_load, TapoKasaDevice.async_refresh

    async def async_wait() -> None:
        """Tell that the hub is being set up, then wait until told to go on."""
        reading.set()
        await read.wait()

    async def async_load_slowly(record: TapoKasaRecord) -> None:
        """Read the record of the hub, once told when it is the first step held."""
        if unread:
            await async_wait()
        await load(record)

    async def async_refresh_in_vain(
        device: TapoKasaDevice, *args: Any, **kwargs: Any
    ) -> TapoKasaSnapshot:
        """Refresh a device, or lose the hub once told."""
        if device.info.name == HUB_TITLES[HUB_FIXTURE]:
            await async_wait()
            raise TapoKasaConnectionError
        return await refresh(device, *args, **kwargs)

    entries = world.hass.config_entries
    with (
        patch.object(TapoKasaRecord, "async_load", async_load_slowly),
        patch.object(TapoKasaDevice, "async_refresh", async_refresh_in_vain),
    ):
        reloading = asyncio.ensure_future(entries.async_reload(ENTRY_ID))
        async with asyncio.timeout(HOLD_LIMIT):
            await reading.wait()
        assert world.hub.entry.state is ConfigEntryState.SETUP_IN_PROGRESS
        await entries.async_remove(own.entry.entry_id)
        del world.owns[HUB_CAMERA_ID]
        read.set()
        await reloading
    assert world.hub.entry.state is ConfigEntryState.SETUP_RETRY
    if restarted:
        await world.restart(Order.TOGETHER)
    await world.refresh(3, OUTAGE_STEP)
    assert world.hub.entry.state is ConfigEntryState.LOADED
    await world.give_up()
    assert world.picture(HUB_CAMERA_ID).provided.keys() == {ENTRY_ID}
    assert _unprovided(world) == []
    world.warned = world.warnings()


SCENARIOS |= {
    f"own_entry_removed_during_a_setup_that_fails{step}{after}": Scenario(
        HUB_FIXTURE,
        partial(_own_entry_removed_during_a_setup_that_fails, unread, restarted),
    )
    for step, unread in (("", False), ("_before_its_record_is_read", True))
    for after, restarted in (("", False), ("_then_a_restart", True))
}


async def _own_entry_gone_while_its_hub_unloads(removed: bool, world: World) -> None:
    """The entry of a relayed camera goes while its hub unloads to load again.

    The platforms of the hub are gone already: the setup that follows adds
    the entities of the camera, and nothing does before it.
    """
    own = await world.own(HUB_CAMERA_ID, setup=False)
    await world.start()
    before = world.picture(HUB_CAMERA_ID)
    entries = world.hass.config_entries
    unload = entries.async_unload_platforms_or_raise
    unloading, unloaded = asyncio.Event(), asyncio.Event()

    async def async_unload_slowly(
        entry: ConfigEntry, platforms: Iterable[Platform]
    ) -> None:
        """Unload the platforms of an entry, and end the unload of the hub once told."""
        await unload(entry, platforms)
        if entry.entry_id == ENTRY_ID:
            unloading.set()
            await unloaded.wait()

    with patch.object(entries, "async_unload_platforms_or_raise", async_unload_slowly):
        reloading = asyncio.ensure_future(entries.async_reload(ENTRY_ID))
        async with asyncio.timeout(HOLD_LIMIT):
            await unloading.wait()
        if removed:
            await entries.async_remove(own.entry.entry_id)
            del world.owns[HUB_CAMERA_ID]
        else:
            await entries.async_set_disabled_by(
                own.entry.entry_id, ConfigEntryDisabler.USER
            )
        for _ in range(100):
            await asyncio.sleep(0)
        unloaded.set()
        assert await reloading
    await world.settle()
    await world.give_up()
    after = world.picture(HUB_CAMERA_ID)
    _same(before, after)
    assert after.owner == ENTRY_ID
    (relayed,) = (
        coordinator
        for coordinator in world.hub.entry.runtime_data.coordinators.values()
        if coordinator.device.info.device_id == HUB_CAMERA_ID
    )
    assert relayed.provided
    assert len(_unprovided(world)) == len(after.provided.get(own.entry.entry_id, ()))
    world.warned = world.warnings()


SCENARIOS |= {
    f"own_entry_{change}_while_its_hub_unloads": Scenario(
        HUB_FIXTURE, partial(_own_entry_gone_while_its_hub_unloads, removed)
    )
    for change, removed in (("removed", True), ("disabled", False))
}


@_scenario(HUB_FIXTURE)
async def _hub_removed_with_two_own_entries(world: World) -> None:
    """The hub of a camera that has two entries of its own is removed.

    The camera was added by its identifier first, that entry disabled since,
    then by its address. Its device, which the hub holds while the camera is
    out of reach, goes to the entry that is enabled.
    """
    former = await world.own(HUB_CAMERA_ID, by_id=True, setup=False)
    await world.disable(former.entry.entry_id)
    own = await world.own(HUB_CAMERA_ID, reachable=False, setup=False)
    await world.start()
    await world.refresh(3)
    before = world.picture(HUB_CAMERA_ID)
    assert before.owner == ENTRY_ID
    await world.remove(ENTRY_ID)
    after = world.picture(HUB_CAMERA_ID)
    assert (after.device, after.owner) == (before.device, own.entry.entry_id)
    world.warned = world.warnings()


async def _reporting(
    world: World, listed: JsonObject, device_id: str, mac: str
) -> TapoKasaOwnEntry:
    """Add the entry of a camera that reports an identifier and an address of its own."""
    return await world.add(
        listed["device_id"],
        device=own_camera(
            listed,
            device_id=device_id,
            mac=mac_identifier(mac).replace(":", "-").upper(),
        ),
    )


@_scenario()
async def _listed_apart_twice(world: World) -> None:
    """The entry of a camera claims two cameras its hub lists apart as one.

    It has the address of one and the identifier of the other. The hub keeps
    adding what it lists of the first one, on the device of the entry, and
    drops what it added for the second one, on the device left over.
    """
    listed = next(
        entry
        for entry in general_entries(world.hub.fake.responses)
        if entry["device_id"] == GARDEN_APART
    )
    _relist_apart(world.hub.fake, [listed, listed | {"device_id": PORCH_APART}])
    world.hub.keys = product_keys(world.hub.fake)
    await world.start()
    spare = world.device(PORCH_APART)
    entities = er.async_get(world.hass)
    assert len(er.async_entries_for_device(entities, spare.id)) == len(HUB_ONLY)
    device = world.device(GARDEN_APART)
    own = await _reporting(world, listed, PORCH_APART, listed["mac"])
    await world.refresh(2)
    await world.give_up()
    assert not er.async_entries_for_device(
        entities, spare.id, include_disabled_entities=True
    )
    kept = dr.async_get(world.hass).async_get(device.id)
    assert kept is not None
    assert kept.config_entry_id == own.entry.entry_id
    assert {
        entity.unique_id
        for entity in er.async_entries_for_device(entities, device.id)
        if entity.config_entry_id == ENTRY_ID
    } == {f"{world.key(GARDEN_APART)}_{value}" for value in HUB_ONLY}
    (warning,) = world.warned = world.warnings()
    assert "has 2 devices in Home Assistant" in warning
    dr.async_get(world.hass).async_remove_device(spare.id)


async def _known_by_two_devices(two_hubs: bool, world: World) -> None:
    """The entry of a camera finds two devices of it, the older one without its address.

    The hub lists the camera without an address first, then under another
    identifier with its address, as after it was paired again, or another
    hub lists it with its address. The entry takes the device that carries its
    key, on which its entities are built.
    """
    fake = world.hub.fake
    listed = next(
        entry for entry in _child_list(fake) if entry["device_id"] == HUB_CAMERA_ID
    )
    _listed_with_mac(world, NAMELESS_MACS["mac_of_no_device"])
    _unlist(world, HUB_SENSOR_ID)
    await world.start()
    spare, key = world.device(HUB_CAMERA_ID), mac_identifier(listed["mac"])
    if two_hubs:
        await world.add_hub(world.second(HUB_FIXTURE))
    else:
        _unlist(world, HUB_CAMERA_ID)
        fake.children[OTHER_ID] = fake.children[HUB_CAMERA_ID]
        _list_again(world, listed, device_id=OTHER_ID)
        world.hub.keys |= product_keys(fake)
        await world.refresh(LETTING_GO)
    devices = dr.async_get(world.hass)
    (device,) = devices.async_get_devices(identifiers={(DOMAIN, key)})
    assert device.id != spare.id
    own = await _reporting(world, listed, HUB_CAMERA_ID, listed["mac"])
    await world.give_up()
    (taken,) = (
        found
        for found in devices.async_get_devices(identifiers={(DOMAIN, key)})
        if found.config_entry_id == own.entry.entry_id
    )
    assert taken.id == device.id
    entities = er.async_entries_for_config_entry(
        er.async_get(world.hass), own.entry.entry_id
    )
    assert {entity.device_id for entity in entities} == {device.id}
    assert STATE_UNAVAILABLE not in {
        state.state
        for entity in entities
        if (state := world.hass.states.get(entity.entity_id)) is not None
    }
    assert not er.async_entries_for_device(
        er.async_get(world.hass), spare.id, include_disabled_entities=True
    )
    world.warned = world.warnings()
    devices.async_remove_device(spare.id)


SCENARIOS |= {
    f"known_by_two_devices_{found}": Scenario(
        HUB_FIXTURE, partial(_known_by_two_devices, two_hubs)
    )
    for found, two_hubs in (("paired_again", False), ("of_two_hubs", True))
}


@_scenario(HUB_FIXTURE)
async def _worn_card_listed_apart(world: World) -> None:
    """A camera whose memory card wears out is listed apart once its hub is back.

    The hub reads no card of a camera it lists apart: the repair issue goes.
    """
    _announce_apart(world.hub.fake)
    _card(world.hub.fake.children[HUB_CAMERA_ID], "abnormal")
    await world.start()
    assert _worn_cards(world) == {f"sd_card_{entry_scope(ENTRY_ID, HUB_CAMERA_ID)}"}
    entries = world.hass.config_entries
    assert await entries.async_unload(ENTRY_ID)
    _move_apart(world, HUB_CAMERA_ID)
    assert await entries.async_setup(ENTRY_ID)
    await world.settle()
    assert world.picture(HUB_CAMERA_ID).owner == ENTRY_ID
    assert _worn_cards(world) == set()


@_scenario()
async def _taken_up_from_no_list(world: World) -> None:
    """A hub drops a camera while the hub it goes to keeps refusing its list.

    That one left the camera to the first hub, and takes it up once it gives
    its list again, whatever the client forgot of it meanwhile. The first hub
    gives it the entities of the camera as it drops the camera, although no
    list tells then that the other one still lists it.
    """
    await world.start()
    second = world.second(GENERAL_HUB)
    await world.add_hub(second)
    before = world.picture(GARDEN_APART)
    method = catalog.GENERAL_CAMERAS.method
    listed = second.fake.responses[method]
    second.fake.set(method, REFUSED)
    await world.give_up()
    await world.refresh(2)
    world.removed()
    _unlist(world, GARDEN_APART)
    first, taker = _root_coordinator(world.hub), _root_coordinator(second)
    for _ in range(LETTING_GO):
        await first.async_refresh()
        await world.hass.async_block_till_done(wait_background_tasks=True)
    assert GARDEN_APART not in first.coordinators
    assert GARDEN_APART not in taker.coordinators
    assert catalog.child_ids(taker.device.snapshot, general=True) is None
    assert world.picture(GARDEN_APART).provided == {SECOND_ENTRY_ID: HUB_ONLY}
    second.fake.set(method, listed)
    await world.refresh(2)
    assert world.removed() == []
    after = world.picture(GARDEN_APART)
    _same(before, after)
    assert (after.owner, after.via) == (SECOND_ENTRY_ID, SECOND_ENTRY_ID)
    assert after.provided == {SECOND_ENTRY_ID: HUB_ONLY}
    world.warned = world.warnings()


@_scenario(HUB_FIXTURE)
async def _back_in_the_child_list(world: World) -> None:
    """A camera listed apart is listed in the child list again, its entry disabled.

    The hub relays the camera from then on, and drops what only the list
    apart told, without waiting for the entry.
    """
    _announce_apart(world.hub.fake)
    own = await world.own(HUB_CAMERA_ID, setup=False)
    listed = _move_apart(world, HUB_CAMERA_ID)
    await world.start()
    await world.disable(own.entry.entry_id)
    assert world.picture(HUB_CAMERA_ID).provided[ENTRY_ID] == HUB_ONLY
    _relist_apart(world.hub.fake, [])
    _list_as_child(world, listed)
    await world.refresh(LETTING_GO)
    await world.give_up()
    after = world.picture(HUB_CAMERA_ID)
    assert after.owner == ENTRY_ID
    assert after.provided[ENTRY_ID].isdisjoint(HUB_ONLY)


async def _listed_another_way_without_record(apart: bool, world: World) -> None:
    """A hub starts without its record as it lists a camera in its other list.

    Nothing tells how it listed the camera before: what it told of it there
    leaves, and nothing stays unavailable.
    """
    _announce_apart(world.hub.fake)
    listed = None if apart else _move_apart(world, HUB_CAMERA_ID)
    await world.start()
    await world.give_up()
    before = world.picture(HUB_CAMERA_ID)
    entries = world.hass.config_entries
    assert await entries.async_unload(ENTRY_ID)
    await Store(world.hass, 1, f"{DOMAIN}.{ENTRY_ID}").async_remove()
    if listed is None:
        _move_apart(world, HUB_CAMERA_ID)
    else:
        _relist_apart(world.hub.fake, [])
        _list_as_child(world, listed)
    assert await entries.async_setup(ENTRY_ID)
    await world.settle()
    await world.give_up()
    after = world.picture(HUB_CAMERA_ID)
    _same(before, after)
    assert (after.provided[ENTRY_ID] == HUB_ONLY) is apart
    assert _unprovided(world) == []


SCENARIOS |= {
    f"listed_{where}_without_record": Scenario(
        HUB_FIXTURE, partial(_listed_another_way_without_record, apart)
    )
    for where, apart in (("apart", True), ("as_a_child", False))
}


async def _unlisted_without_record(
    with_own: bool, disabled: bool, mac: str | None, world: World
) -> None:
    """A camera is removed from its hub, which starts again without its record.

    The hub never answers a complete child list: what the list of the cameras
    it lists apart alone feeds, disabled by the user or not, tells that the
    camera was one of them. Its device stays, whether an address tells that it
    is a camera or not.
    """
    if mac is not None:
        _list_with_mac(world.hub, GARDEN_APART, mac)
        world.hub.keys = product_keys(world.hub.fake)
    own = await world.own(GARDEN_APART, setup=False) if with_own else None
    await world.start()
    before = world.picture(GARDEN_APART)
    assert before.via == ENTRY_ID
    if disabled:
        for value in HUB_ONLY:
            er.async_get(world.hass).async_update_entity(
                before.entity_ids[f"{world.key(GARDEN_APART)}_{value}"],
                disabled_by=er.RegistryEntryDisabler.USER,
            )
    assert await world.hass.config_entries.async_unload(ENTRY_ID)
    await async_remove_record(world.hass, ENTRY_ID)
    _unlist(world, GARDEN_APART)
    await world.restart(Order.TOGETHER)
    await world.refresh(LETTING_GO)
    after = world.picture(GARDEN_APART)
    _same(before, after)
    assert (after.owner, after.via) == (before.owner, None)
    if own is None:
        assert after.provided == {}
        assert (await world.remove_by_hand(GARDEN_APART))["success"]
    else:
        assert after.provided == {own.entry.entry_id: _direct(before, own)}
        _refused(await world.remove_by_hand(GARDEN_APART), "remove_root_device")


SCENARIOS |= {
    f"unlisted_without_record{name}": Scenario(
        GENERAL_HUB, partial(_unlisted_without_record, with_own, disabled, mac)
    )
    for name, with_own, disabled, mac in (
        ("", False, False, None),
        ("_entities_disabled", False, True, None),
        ("_with_own_entry", True, False, None),
        ("_with_mac_of_no_device", False, False, NAMELESS_MACS["mac_of_no_device"]),
    )
}


async def _child_unlisted_without_record(
    with_own: bool, mac: str, world: World
) -> None:
    """A camera leaves the child list of its hub, which starts without its record.

    The hub lists the camera with an address that names no camera. Its device
    stays: empty and free to delete, or for its own entry, which was not within
    reach meanwhile and takes it over with the entities of the hub.
    """
    _listed_with_mac(world, mac)
    own = (
        await world.own(HUB_CAMERA_ID, by_id=True, reachable=False, setup=False)
        if with_own
        else None
    )
    await world.start()
    before = world.picture(HUB_CAMERA_ID)
    assert (before.owner, before.via) == (ENTRY_ID, ENTRY_ID)
    assert await world.hass.config_entries.async_unload(ENTRY_ID)
    await async_remove_record(world.hass, ENTRY_ID)
    _unlist(world, HUB_CAMERA_ID)
    await world.restart(Order.TOGETHER)
    await world.refresh(LETTING_GO)
    after = world.picture(HUB_CAMERA_ID)
    assert (after.device, after.via) == (before.device, None)
    if own is None:
        assert after.provided == {}
        assert (await world.remove_by_hand(HUB_CAMERA_ID))["success"]
        return
    own.reach(True)
    await world.refresh(2, OUTAGE_STEP)
    back = world.picture(HUB_CAMERA_ID)
    assert (back.device, back.owner) == (before.device, own.entry.entry_id)
    assert back.provided == {own.entry.entry_id: _direct(back, own)}
    assert {*before.entity_ids.values()} - {*back.entity_ids.values()} <= {
        "sensor.garden_camera_battery"
    }


SCENARIOS |= {
    f"child_unlisted_without_record_with_{listed}{name}": Scenario(
        HUB_FIXTURE, partial(_child_unlisted_without_record, with_own, mac)
    )
    for listed, mac in NAMELESS_MACS.items()
    for name, with_own in (("", False), ("_and_own_entry", True))
}


@_scenario(HUB_FIXTURE)
async def _listed_apart_by_a_hub_without_that_list_since(world: World) -> None:
    """A hub that listed a camera apart no longer has that list, nor the camera.

    Its child list alone tells what it lists then, those of its earlier list
    included.
    """
    fake = world.hub.fake
    _announce_apart(fake)
    _move_apart(world, HUB_CAMERA_ID)
    await world.start()
    before = world.picture(HUB_CAMERA_ID)
    assert before.provided == {ENTRY_ID: HUB_ONLY}
    components = fake.responses["getAppComponentList"]["app_component"]
    components["app_component_list"] = [
        component
        for component in components["app_component_list"]
        if component["name"] != catalog.GENERAL_CAMERAS.component
    ]
    await world.restart(Order.TOGETHER)
    await world.refresh(LETTING_GO)
    after = world.picture(HUB_CAMERA_ID)
    assert (after.device, after.via, after.provided) == (before.device, None, {})


@_scenario(HUB_FIXTURE)
async def _listed_apart_before_a_restart(world: World) -> None:
    """Home Assistant starts again once a hub lists apart a camera it relayed for.

    The own entry of the camera is within reach again, and starts first: what
    the hub relayed can go, while what its list tells stays until the
    platforms of the hub, which wait for its devices, add it.
    """
    _announce_apart(world.hub.fake)
    own, before, _ = await _away(False, world)
    _move_apart(world, HUB_CAMERA_ID)
    await world.refresh(LETTING_GO)
    apart = world.picture(HUB_CAMERA_ID)
    listed = {
        apart.entity_ids[f"{world.key(HUB_CAMERA_ID)}_{value}"] for value in HUB_ONLY
    }
    own.reach(True)
    world.removed()
    entries = world.hass.config_entries
    forward = entries.async_forward_entry_setups

    async def async_forward_later(
        entry: ConfigEntry, platforms: Iterable[Platform]
    ) -> None:
        """Set the platforms of an entry up once the event loop ran."""
        for _ in range(2):
            await asyncio.sleep(0)
        await forward(entry, platforms)

    with patch.object(entries, "async_forward_entry_setups", async_forward_later):
        await world.restart(Order.OWN_FIRST)
    await world.refresh(2, OUTAGE_STEP)
    assert listed.isdisjoint(world.removed())
    after = world.picture(HUB_CAMERA_ID)
    _same(before, after)
    assert after.provided == before.provided | {ENTRY_ID: HUB_ONLY}
    world.warned = world.warnings()


@_scenario(HUB_FIXTURE)
async def _own_entry_removed_as_its_camera_is_listed_again(world: World) -> None:
    """The disabled entry of a camera is removed as the hub lists the camera again.

    The hub, which let the camera go and lists it without an address, has
    read its list and not relayed it yet: only the identifier it lists the
    camera under tells that what is left of it is still of use.
    """
    _listed_with_mac(world, NAMELESS_MACS["mac_of_no_device"])
    own = await world.own(HUB_CAMERA_ID, by_id=True)
    await world.start()
    await world.disable(own.entry.entry_id)
    helper = await _mask_helper(world)
    before = world.picture(HUB_CAMERA_ID)
    relayed = {
        before.entity_ids[f"{world.key(HUB_CAMERA_ID)}_{value}"]
        for value in before.provided[ENTRY_ID]
    }
    listed = _unlist(world, HUB_CAMERA_ID)
    await world.refresh(LETTING_GO, HUB_UPDATE_INTERVAL)
    assert world.picture(HUB_CAMERA_ID).via is None
    world.removed()
    _list_as_child(world, listed)
    hub = world.hub.entry.runtime_data.device
    listing, read = asyncio.Event(), asyncio.Event()
    list_children = TapoKasaDevice.async_read_children

    async def async_list_held(device: TapoKasaDevice) -> Any:
        """Read the lists of a hub, whose refresh goes on once told."""
        changes = await list_children(device)
        if device is hub:
            listing.set()
            await read.wait()
        return changes

    with patch.object(TapoKasaDevice, "async_read_children", async_list_held):
        refreshing = asyncio.ensure_future(_root_coordinator(world.hub).async_refresh())
        async with asyncio.timeout(HOLD_LIMIT):
            await listing.wait()
        await world.hass.config_entries.async_remove(own.entry.entry_id)
        del world.owns[HUB_CAMERA_ID]
        for _ in range(3):
            await asyncio.sleep(0)
        assert HUB_CAMERA_ID not in world.hub.entry.runtime_data.coordinators
        read.set()
        await refreshing
    await world.settle()
    await world.give_up()
    assert relayed.isdisjoint(world.removed())
    after = world.picture(HUB_CAMERA_ID)
    assert (after.device, after.owner, after.via) == (before.device, ENTRY_ID, ENTRY_ID)
    assert relayed <= {*after.entity_ids.values()}
    assert _unprovided(world) == []
    assert _helper_shows(world, helper)


@pytest.fixture(name="platforms")
def platforms_fixture() -> list[Platform]:
    """Set up the platforms of the entities of the scenarios."""
    return PLATFORMS


@pytest.fixture(name="world")
def world_fixture(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
    fixture_name: str,
    fake_device: FakeDevice,
    wire: Wire,
    registry_events: list[Event[dr.EventDeviceRegistryUpdatedData]],
) -> World:
    """Return Home Assistant with the hub of a fixture, before anything is set up."""
    hub = Hub(fake=fake_device, wire=wire, entry=mock_config_entry)
    return World(
        hass=hass,
        aioclient_mock=aioclient_mock,
        freezer=freezer,
        caplog=caplog,
        hass_ws_client=hass_ws_client,
        hub=hub,
        listing=FakeDevice.load(fixture_name),
        hubs=[hub],
        events=registry_events,
        entity_events=async_capture_events(hass, er.EVENT_ENTITY_REGISTRY_UPDATED),
    )


async def _entity_id_taken_meanwhile(registered: bool, world: World) -> None:
    """The entity id of an entity that left is used by another one since.

    The own entry of the camera, which the hub knows by another name, leaves
    while the hub is unloaded, and its renamed entity with it. The hub adds
    the value under an entity id that tells the camera and the value: Home
    Assistant would give the entity it kept the taken one with a suffix, for
    good.
    """
    _listed_with_mac(world, NAMELESS_MACS["mac_of_the_hub"])
    own = await world.own(HUB_CAMERA_ID, by_id=True, setup=False)
    await world.start()
    before, mask = world.device(HUB_CAMERA_ID), _customise(world)
    entries = world.hass.config_entries
    assert await entries.async_unload(ENTRY_ID)
    await world.remove(own.entry.entry_id)
    registry = er.async_get(world.hass)
    assert registry.async_get(mask.entity_id) is None
    if registered:
        taken = registry.async_get_or_create(
            "switch", "template", "helper", suggested_object_id="shutter"
        )
        assert taken.entity_id == mask.entity_id
    else:
        world.hass.states.async_set(mask.entity_id, STATE_ON)
    assert await entries.async_setup(ENTRY_ID)
    await world.settle()
    assert world.device(HUB_CAMERA_ID).id == before.id
    (entity,) = (
        entity
        for entity in er.async_entries_for_device(registry, before.id)
        if entity.unique_id.endswith("_privacy_mode")
    )
    assert entity.entity_id == "switch.garden_camera_privacy_mode"
    assert entity.id != mask.id


SCENARIOS |= {
    f"entity_id_taken_by_{name}": Scenario(
        HUB_FIXTURE, partial(_entity_id_taken_meanwhile, registered)
    )
    for name, registered in (("an_entity", True), ("a_state", False))
}


@_scenario(HUB_FIXTURE)
async def _listed_again_after_its_device_was_deleted(world: World) -> None:
    """A hub keeps the entities of a camera whose device left with its own entry.

    The hub let the camera go before it was disabled, so nothing tells it
    lists the camera as the own entry leaves. The camera refuses the read of
    its privacy mode throughout. That entity joins the new device as the hub
    lists the camera again, before the camera answers.
    """
    own = await world.own(HUB_CAMERA_ID, setup=False)
    own.reach(False)
    await world.start()
    assert own.entry.state is ConfigEntryState.SETUP_RETRY
    before = world.picture(HUB_CAMERA_ID)
    assert before.owner == ENTRY_ID
    paired = world.hub.fake.children[HUB_CAMERA_ID]
    answer = paired.responses[catalog.LENS_MASK.method]
    listed = _unlist(world, HUB_CAMERA_ID)
    await world.refresh(LETTING_GO, HUB_UPDATE_INTERVAL)
    await world.disable(ENTRY_ID)
    own.device.set(catalog.LENS_MASK.method, REFUSED)
    own.reach(True)
    await world.refresh(1, OUTAGE_STEP)
    assert world.picture(HUB_CAMERA_ID).owner == own.entry.entry_id
    await world.remove(own.entry.entry_id)
    assert world.devices(HUB_CAMERA_ID) == []
    mask = f"{world.key(HUB_CAMERA_ID)}_privacy_mode"
    registry = er.async_get(world.hass)
    entity_id = registry.async_get_entity_id("switch", DOMAIN, mask)
    assert entity_id is not None
    assert registry.async_get(entity_id).device_id is None
    paired.set(catalog.LENS_MASK.method, REFUSED)
    _list_again(world, listed)
    await world.disable(ENTRY_ID, disabled=False)
    assert registry.async_get(entity_id).device_id == world.device(HUB_CAMERA_ID).id
    paired.set(catalog.LENS_MASK.method, answer)
    await world.refresh(3, OUTAGE_STEP)
    after = world.picture(HUB_CAMERA_ID)
    _same(before, after)
    assert (after.owner, after.via) == (ENTRY_ID, ENTRY_ID)
    assert world.hass.states.get(entity_id).state != STATE_UNAVAILABLE


@pytest.mark.parametrize(
    ("fixture_name", "name"),
    [
        pytest.param(scenario.fixture, name, id=name)
        for name, scenario in sorted(SCENARIOS.items())
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "secret_hunt")
async def test_scenario(world: World, name: str) -> None:
    """Test a scenario, then the invariants every scenario keeps."""
    await SCENARIOS[name].play(world)
    await world.end()


@pytest.mark.parametrize(
    ("fixture_name", "platforms"),
    [(GENERAL_HUB, [Platform.BINARY_SENSOR, Platform.EVENT])],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "secret_hunt")
async def test_doorbell_rings_once(world: World, ring_port: RingWire) -> None:
    """Test that a doorbell its hub lists apart rings once with an entry of its own.

    The hub keeps a coordinator of the doorbell, held for the entry of its
    own, which adds what the hub lists of it and no event entity: the ring
    the doorbell announces fires the event entity of its own entry alone,
    and the one the hub announces fires none.
    """
    hass = world.hass
    for fake in (world.hub.fake, world.listing):
        _relist_apart(
            fake,
            [
                entry | (DOORBELL_MODEL if entry["device_id"] == GARDEN_APART else {})
                for entry in general_entries(fake.responses)
            ],
        )
    await world.start()
    before = world.picture(GARDEN_APART)
    own = await world.add(GARDEN_APART)
    after = world.picture(GARDEN_APART)
    _same(before, after)
    assert (after.owner, after.via) == (own.entry.entry_id, ENTRY_ID)
    assert after.provided[ENTRY_ID] == before.provided[ENTRY_ID]
    assert world.hub.entry.runtime_data.coordinators[GARDEN_APART].held
    (bell,) = (
        entity_id
        for entity_id in after.entity_ids.values()
        if entity_id.startswith(f"{Platform.EVENT}.")
    )
    fired = async_capture_events(hass, EVENT_STATE_CHANGED)
    for source, rung in ((HOST, []), (str(OWN_HOST), [bell])):
        fired.clear()
        ring_port.ring(source)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert [
            event.data["entity_id"]
            for event in fired
            if event.data["entity_id"].startswith(f"{Platform.EVENT}.")
        ] == rung
    assert world.picture(GARDEN_APART) == after
    await world.end()


@pytest.mark.parametrize(
    ("fixture_name", "platforms"), [(HUB_FIXTURE, [Platform.EVENT, Platform.SWITCH])]
)
@pytest.mark.parametrize("change", ["out_of_reach", "disabled", "removed"])
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "secret_hunt")
async def test_takeover_shows_nothing_outdated(world: World, change: str) -> None:
    """Test what a hub shows of a doorbell it relays for before it read it anew.

    The hub read the doorbell before its own entry had it, and its first
    read since takes a while: the last ring of that time does not ring
    again, and no state of that time is shown.
    """
    for fake in (world.hub.fake, world.listing):
        for item in (
            next(
                entry
                for entry in _child_list(fake)
                if entry["device_id"] == HUB_CAMERA_ID
            ),
            fake.children[HUB_CAMERA_ID].responses["getDeviceInfo"]["device_info"][
                "basic_info"
            ],
        ):
            item.update(DOORBELL_MODEL)
        _report_alarm(fake.children[HUB_CAMERA_ID], 1000)
    relayed = world.hub.fake.children[HUB_CAMERA_ID]
    await world.start()
    states = world.hass.states
    entity_ids = world.picture(HUB_CAMERA_ID).entity_ids
    mask, bell = (
        entity_ids[f"{world.key(HUB_CAMERA_ID)}_{value}"]
        for value in ("privacy_mode", "doorbell")
    )
    assert (states.get(mask).state, states.get(bell).state) == (
        STATE_OFF,
        STATE_UNKNOWN,
    )
    own = await world.add(HUB_CAMERA_ID)
    for device in (relayed, own.device):
        _report_alarm(device, 2000)
        device.set(
            catalog.LENS_MASK.method,
            {"lens_mask": {"lens_mask_info": {"enabled": "on"}}},
        )
    await world.refresh(2, OUTAGE_STEP)
    latest = {mask: STATE_ON, bell: states.get(bell).state}
    assert states.get(mask).state == STATE_ON
    assert latest[bell] not in {STATE_UNAVAILABLE, STATE_UNKNOWN}
    changes = async_capture_events(world.hass, EVENT_STATE_CHANGED)
    refresh = TapoKasaDevice.async_refresh

    async def async_refresh_slowly(device: TapoKasaDevice, *args: Any, **kwargs: Any):
        """Refresh a device, one a hub relays for after many turns of the loop."""
        if device.info.parent_id:
            for _ in range(100):
                await asyncio.sleep(0)
        return await refresh(device, *args, **kwargs)

    with patch.object(TapoKasaDevice, "async_refresh", async_refresh_slowly):
        if change == "out_of_reach":
            own.reach(False)
            await world.refresh(3)
        elif change == "disabled":
            await world.disable(own.entry.entry_id)
        else:
            await world.remove(own.entry.entry_id)
            del world.owns[HUB_CAMERA_ID]
    assert world.device(HUB_CAMERA_ID).config_entry_id == ENTRY_ID
    assert {entity_id: states.get(entity_id).state for entity_id in latest} == latest
    assert {
        (state.entity_id, state.state)
        for event in changes
        if (state := event.data["new_state"]) is not None
        and state.entity_id in latest
        and state.state != STATE_UNAVAILABLE
    } == latest.items()
    world.warned = world.warnings()
    await world.end()


@pytest.mark.parametrize(
    ("fixture_name", "platforms"), [(HUB_FIXTURE, [*PLATFORMS, Platform.SELECT])]
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "secret_hunt")
async def test_capability_refused_once_to_the_own_entry(world: World) -> None:
    """Test the entity whose existence the own entry of a camera is refused once.

    The camera refuses the read that tells which night vision modes it has
    as its own entry takes it from its hub: the select the hub provided stays
    registered until that read is answered.
    """
    await world.start()
    before = world.picture(HUB_CAMERA_ID)
    modes = before.entity_ids[f"{world.key(HUB_CAMERA_ID)}_night_vision_mode"]
    registry_id = er.async_get(world.hass).async_get(modes).id
    own = await world.own(HUB_CAMERA_ID, setup=False)
    _refuse_once(own.device, catalog.NIGHT_VISION_CAPABILITY)
    assert await world.hass.config_entries.async_setup(own.entry.entry_id)
    await world.hass.async_block_till_done(wait_background_tasks=True)
    assert world.hass.states.get(modes).state == STATE_UNAVAILABLE
    await world.refresh(2, OUTAGE_STEP)
    assert modes not in world.removed()
    assert er.async_get(world.hass).async_get(modes).id == registry_id
    assert world.hass.states.get(modes).state != STATE_UNAVAILABLE
    _same(before, world.picture(HUB_CAMERA_ID))
    await world.end()


@pytest.mark.parametrize(
    ("fixture_name", "platforms"),
    [(HUB_FIXTURE, [*PLATFORMS, Platform.MEDIA_PLAYER])],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "secret_hunt")
async def test_unpaired_while_playing(world: World, media_wire: MediaWire) -> None:
    """Test that a camera unpaired while its hub plays on its speaker keeps it.

    The camera joined the network of the user and its hub dropped it from
    its list since less than the lists after which it lets it go. The end of
    the playback the hub runs is held until the entry of its own is set up:
    its speaker takes the entity id of the speaker of the hub at once.
    """
    hass = world.hass
    process = FakeFfmpeg(endless=True)
    await world.start()
    before = world.picture(HUB_CAMERA_ID)
    assert (before.owner, before.via) == (ENTRY_ID, ENTRY_ID)
    speaker = before.entity_ids[f"{world.key(HUB_CAMERA_ID)}_speaker"]
    with patch.object(
        media_player.asyncio,
        "create_subprocess_exec",
        AsyncMock(return_value=process),
    ):
        await _play(hass, entity_id=speaker)
        await media_wire.settle()
    process.reaped.clear()
    _unlist(world, HUB_CAMERA_ID)
    # The playback is a background task that never ends by itself, which
    # waiting for the refreshes of a period would wait for.
    await _root_coordinator(world.hub).async_refresh()
    assert world.picture(HUB_CAMERA_ID) == before
    world.held = asyncio.Event()
    own = await world.add(HUB_CAMERA_ID, wait=False)
    world.held.set()
    await _until(lambda: own.entry.state is ConfigEntryState.LOADED)
    # What the hub alone relays is back with the hub at the next turn.
    await asyncio.sleep(0)
    after = world.picture(HUB_CAMERA_ID)
    _same(before, after)
    assert (after.owner, after.via) == (own.entry.entry_id, ENTRY_ID)
    assert "speaker" in _direct(after, own)
    await media_wire.settle()
    assert (process.killed, process.returncode) == (True, None)
    process.reaped.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert process.returncode is not None
    assert world.picture(HUB_CAMERA_ID) == after
    await world.refresh(LETTING_GO)
    alone = world.picture(HUB_CAMERA_ID)
    _same(after, alone)
    assert (alone.owner, alone.via) == (own.entry.entry_id, None)
    assert alone.provided == {own.entry.entry_id: _direct(after, own)}
    assert hass.states.get(speaker).state == MediaPlayerState.IDLE
    await world.end()
