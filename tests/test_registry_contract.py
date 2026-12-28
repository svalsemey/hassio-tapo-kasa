"""Contract tests of the Home Assistant behaviours the device model rests on.

The integration places one device per product in the registries, moves it
between the entries that stand for the product, keeps the entities of other
entries on it, and searches the network for the cameras a hub lists. Each of
these relies on how Home Assistant treats devices, entities, config entries,
flows, stores, coordinators and network adapters. The tests here hold those
behaviours against the pinned Home Assistant version, so that a version that
changes one fails here before any test of the integration does.

No code of Tapo / Kasa runs: the tests mock an integration of a domain of
their own, set up as a custom integration with a config flow, whose hooks
each test fills in. Every identifier is made up, and every MAC address and
IPv4 address comes from the blocks reserved for documentation. Time moves
with the frozen clock, never with real waits.

A deprecation is read from the report Home Assistant makes of it: a call
from code outside any integration raises, and the version in which it
breaks is read from the report, so that a later deadline or a removal
shows here. The DHCP watcher is not imported, its requirements being absent
from the test environment: its tests run the registry lookup it makes.
"""

import asyncio
from collections.abc import Awaitable, Callable, Generator
import dataclasses
from datetime import timedelta
from functools import partial
from ipaddress import IPv4Address
import logging
from pathlib import Path
from types import ModuleType
from typing import Any, Final, override
from unittest.mock import AsyncMock, Mock, patch

from freezegun.api import FrozenDateTimeFactory
import ifaddr
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockEntity,
    MockEntityPlatform,
    MockModule,
    async_capture_events,
    mock_integration,
    mock_platform,
)
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components import network
from homeassistant.config_entries import (
    HANDLERS,
    SIGNAL_CONFIG_ENTRY_CHANGED,
    SOURCE_IGNORE,
    SOURCE_INTEGRATION_DISCOVERY,
    ConfigEntry,
    ConfigEntryChange,
    ConfigEntryDisabler,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
)
from homeassistant.const import CONF_HOST, EVENT_HOMEASSISTANT_STARTED, Platform
from homeassistant.core import CoreState, HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import (
    ConfigEntryNotReady,
    HomeAssistantError,
    UnsupportedStorageVersionError,
)
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    discovery_flow,
    entity_registry as er,
    issue_registry as ir,
    label_registry as lr,
    storage,
)
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.setup import async_setup_component
from homeassistant.util.file import WriteError

from .conftest import TURNS, advance

# Domain of the integration the tests mock, and of another integration whose
# entries and devices the lookups of the domain meet.
CONTRACT: Final = "contract"
OTHER: Final = "other"

# MAC addresses of a product and of its hub, the key of the product, the
# link by which the hub knows it, the key of the hub and their MAC
# connections.
MAC: Final = "00:00:5e:00:53:01"
HUB_MAC: Final = "00:00:5e:00:53:02"
KEY: Final = (CONTRACT, MAC)
LINK: Final = (CONTRACT, f"{HUB_MAC}_device")
HUB_KEY: Final = (CONTRACT, HUB_MAC)
CONNECTION: Final = (dr.CONNECTION_NETWORK_MAC, MAC)
HUB_CONNECTION: Final = (dr.CONNECTION_NETWORK_MAC, HUB_MAC)

# Unique id of an entity a hub adds on the device of a product.
HUB_ONLY: Final = f"{MAC}_recording"

# Delay after which Home Assistant reloads the entry of an entity that a
# registry change enabled.
RELOAD_DELAY: Final = timedelta(seconds=30)

# Key of the record the store tests read and write.
RECORD_KEY: Final = f"{CONTRACT}.record"

# Address of the network adapter every Home Assistant test sees, as the
# network fixture of the test plugin gives it.
DEFAULT_ADDRESS: Final = "10.10.10.10"

# Hosts a discovery offers a product at, before and after it moved.
HOST: Final = "192.0.2.21"
NEW_HOST: Final = "192.0.2.22"

# Hook of the mocked integration for an entry and for a device, and the hub,
# own entry, device and hub entity a disabled own entry leaves behind.
type EntryHook = Callable[[HomeAssistant, ConfigEntry], Awaitable[Any]]
type DeviceHook = Callable[
    [HomeAssistant, ConfigEntry, dr.DeviceEntry], Awaitable[bool]
]
type Held = tuple[MockConfigEntry, MockConfigEntry, dr.DeviceEntry, er.RegistryEntry]


class ContractFlow(ConfigFlow):
    """Flow of the mocked integration.

    A discovery takes the MAC address it carries as unique id, updates the
    host of the entry that already has it, and otherwise waits for the user
    on a form.
    """

    async def async_step_integration_discovery(
        self, discovery_info: dict[str, str]
    ) -> ConfigFlowResult:
        """Offer a product the integration found on the network."""
        await self.async_set_unique_id(discovery_info["mac"])
        self._abort_if_unique_id_configured(
            updates={CONF_HOST: discovery_info[CONF_HOST]}
        )
        return self.async_show_form(step_id="integration_discovery")


@pytest.fixture(autouse=True)
def contract_flow() -> Generator[None]:
    """Register the flow of the mocked integration for the test."""
    with patch.dict(HANDLERS, {CONTRACT: ContractFlow}):
        yield


async def _nothing(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Do nothing for an entry, as a setup or an unload that cannot fail."""


def _integration(
    hass: HomeAssistant,
    *,
    setup: EntryHook = _nothing,
    unload: EntryHook = _nothing,
    remove: EntryHook | None = None,
    remove_device: DeviceHook | None = None,
) -> None:
    """Mock the integration of the domain as a custom integration with a flow.

    Each hook stands for the function of the integration it is named after.
    The integration has no entry removal or device removal function unless
    the test gives one.
    """
    mock_integration(
        hass,
        MockModule(
            CONTRACT,
            async_setup_entry=setup,
            async_unload_entry=unload,
            async_remove_entry=remove,
            async_remove_config_entry_device=remove_device,
        ),
        built_in=False,
    )
    mock_platform(hass, f"{CONTRACT}.config_flow", None)


def _entry(hass: HomeAssistant, entry_id: str, **values: Any) -> MockConfigEntry:
    """Add an entry of the domain titled after its id, unless told otherwise."""
    entry = MockConfigEntry(
        **{"domain": CONTRACT, "title": entry_id} | values, entry_id=entry_id
    )
    entry.add_to_hass(hass)
    return entry


def _platform(
    hass: HomeAssistant, entry: ConfigEntry, domain: Platform = Platform.SENSOR
) -> MockEntityPlatform:
    """Return an entity platform of the domain that adds entities for an entry."""
    platform = MockEntityPlatform(hass, domain=domain, platform_name=CONTRACT)
    platform.config_entry = entry
    return platform


def _entity(device: dr.DeviceEntry, unique_id: str = HUB_ONLY) -> MockEntity:
    """Return an entity placed on a device without device information of its own."""
    entity = MockEntity(unique_id=unique_id, name="Recording")
    entity.device_entry = device
    return entity


def _breaks_in(module: ModuleType, call: Callable[[], object]) -> str:
    """Return the version in which a deprecated call breaks.

    The call raises when made from code outside any integration; it is made
    a second time with the report of the module intercepted, which reads
    the version and lets the call go on.
    """
    with pytest.raises(RuntimeError, match="Detected code that"):
        call()
    with patch.object(module, "report_usage") as report:
        call()
    version: str = report.call_args.kwargs["breaks_in_ha_version"]
    return version


async def _until(condition: Callable[[], bool]) -> None:
    """Let the event loop run until a condition holds."""
    for _ in range(TURNS):
        if condition():
            return
        await asyncio.sleep(0)
    pytest.fail("the condition never held")


async def _reloads(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, reload: Mock
) -> list[str]:
    """Return the entries Home Assistant reloads once its delay passed.

    None is reloaded a second before the delay ends.
    """
    await advance(hass, freezer, RELOAD_DELAY - timedelta(seconds=1))
    assert not reload.called
    await advance(hass, freezer, timedelta(seconds=2))
    return [call.args[0] for call in reload.call_args_list]


@callback
def _remove_device_disabled(hass: HomeAssistant, device_id: str) -> None:
    """Remove every entity a device disable left disabled on a device."""
    entities = er.async_get(hass)
    for entity in er.async_entries_for_device(
        entities, device_id, include_disabled_entities=True
    ):
        if entity.disabled_by is er.RegistryEntryDisabler.DEVICE:
            entities.async_remove(entity.entity_id)


async def test_move_keeps_the_device_and_drops_the_old_owner_entities(
    hass: HomeAssistant,
) -> None:
    """Test that a move keeps the device and removes only the old owner's entities.

    The device keeps its id, area, user name, labels, user disable, creation
    time and via device; the entities of the old owner on it are removed at
    once, those of a third entry stay.
    """
    hub, own, other = (_entry(hass, name) for name in ("hub", "own", "other"))
    registry, entities = dr.async_get(hass), er.async_get(hass)
    area = ar.async_get(hass).async_create("Garden")
    label = lr.async_get(hass).async_create("Outdoor")
    root = registry.async_get_or_create(
        config_entry_id=hub.entry_id, identifiers={HUB_KEY}
    )
    device = registry.async_update_device(
        registry.async_get_or_create(
            config_entry_id=hub.entry_id, identifiers={LINK}, via_device_id=root.id
        ).id,
        area_id=area.id,
        disabled_by=dr.DeviceEntryDisabler.USER,
        labels={label.label_id},
        name_by_user="Garden camera",
    )
    assert device is not None
    hub_entity, other_entity = (
        entities.async_get_or_create(
            Platform.SENSOR,
            CONTRACT,
            f"{entry.entry_id}_signal",
            config_entry=entry,
            device_id=device.id,
        )
        for entry in (hub, other)
    )

    moved = registry.async_update_device(device.id, new_config_entry_id=own.entry_id)

    assert entities.async_get(hub_entity.entity_id) is None
    assert (kept := entities.async_get(other_entity.entity_id)) is not None
    assert kept.device_id == device.id
    assert moved is not None
    assert (
        moved.id,
        moved.config_entry_id,
        moved.area_id,
        moved.name_by_user,
        moved.labels,
        moved.disabled_by,
        moved.created_at,
        moved.via_device_id,
    ) == (
        device.id,
        own.entry_id,
        area.id,
        "Garden camera",
        {label.label_id},
        dr.DeviceEntryDisabler.USER,
        device.created_at,
        root.id,
    )


async def test_recreated_entity_is_restored_whatever_its_entry(
    hass: HomeAssistant,
) -> None:
    """Test that a removed unique id comes back with its id, entity_id and settings."""
    first, second = _entry(hass, "first"), _entry(hass, "second")
    entities = er.async_get(hass)
    entity = entities.async_get_or_create(
        Platform.SENSOR,
        CONTRACT,
        HUB_ONLY,
        config_entry=first,
        suggested_object_id="garden_recording",
    )
    entities.async_update_entity(entity.entity_id, icon="mdi:cctv", name="Mine")
    entities.async_remove(entity.entity_id)

    back = entities.async_get_or_create(
        Platform.SENSOR, CONTRACT, HUB_ONLY, config_entry=second
    )

    assert (back.id, back.entity_id, back.name, back.icon, back.config_entry_id) == (
        entity.id,
        entity.entity_id,
        "Mine",
        "mdi:cctv",
        second.entry_id,
    )


async def test_equal_identifiers_are_written_and_an_equal_via_is_not(
    hass: HomeAssistant,
) -> None:
    """Test that equal identifiers fire an event and save, unlike an equal via."""
    entry = _entry(hass, "hub")
    registry = dr.async_get(hass)
    root = registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={HUB_KEY}
    )
    device = registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={LINK}, via_device_id=root.id
    )
    events = async_capture_events(hass, dr.EVENT_DEVICE_REGISTRY_UPDATED)

    with patch.object(registry, "async_schedule_save") as save:
        registry.async_update_device(device.id, via_device_id=root.id)
        await hass.async_block_till_done()
        assert not save.called
        assert events == []
        registry.async_update_device(device.id, new_identifiers={LINK})
        await hass.async_block_till_done()

    save.assert_called_once_with()
    assert [(event.data["action"], event.data["device_id"]) for event in events] == [
        ("update", device.id)
    ]


async def test_lookups_search_every_entry_or_one(hass: HomeAssistant) -> None:
    """Test the device lookups across entries, within an entry, and the deprecated one."""
    first, second = _entry(hass, "first"), _entry(hass, "second")
    registry = dr.async_get(hass)
    devices = [
        registry.async_get_or_create(
            config_entry_id=entry.entry_id, identifiers={KEY}, connections={CONNECTION}
        ).id
        for entry in (first, second)
    ]

    assert sorted(
        device.id for device in registry.async_get_devices(identifiers={KEY})
    ) == sorted(devices)
    assert sorted(
        device.id for device in registry.async_get_devices(connections={CONNECTION})
    ) == sorted(devices)
    assert [
        device.id
        for device in registry.async_get_devices(
            identifiers={KEY}, config_entry_id=second.entry_id
        )
    ] == devices[1:]
    assert (found := registry.async_get_device_by_identifier(KEY, second.entry_id))
    assert found.id == devices[1]
    assert (
        found := registry.async_get_device_by_connection(CONNECTION, first.entry_id)
    )
    assert found.id == devices[0]
    assert registry.async_get_device_by_identifier(LINK, first.entry_id) is None
    assert (
        _breaks_in(dr, partial(registry.async_get_device, identifiers={KEY}))
        == "2027.8.0"
    )


async def test_device_info_matches_restores_adopts_or_creates(
    hass: HomeAssistant,
) -> None:
    """Test how a device information finds the device of an entry.

    It matches a device of the entry by identifier or connection and unites
    their keys, leaving the via device it does not name; it otherwise
    restores a deleted device of the entry, then an orphan of the domain,
    and creates a device named after the entry last.
    """
    _integration(hass)
    first, second, gone = (_entry(hass, name) for name in ("first", "second", "gone"))
    registry = dr.async_get(hass)
    root = registry.async_get_or_create(
        config_entry_id=first.entry_id, identifiers={HUB_KEY}
    )
    known = registry.async_get_or_create(
        config_entry_id=first.entry_id,
        identifiers={LINK},
        connections={CONNECTION},
        via_device_id=root.id,
    )
    orphan = registry.async_get_or_create(
        config_entry_id=gone.entry_id, identifiers={HUB_KEY}
    )
    await hass.config_entries.async_remove(gone.entry_id)

    def from_info(entry: ConfigEntry, **info: Any) -> dr.DeviceEntry:
        """Return the device a device information finds for an entry."""
        return registry.async_get_or_create_from_info(
            config_entry_id=entry.entry_id, device_info=dr.DeviceInfo(**info)
        )

    matched = from_info(first, identifiers={KEY}, connections={CONNECTION})
    created = from_info(second, identifiers={KEY})
    registry.async_remove_device(created.id)

    assert (matched.id, matched.identifiers, matched.via_device_id) == (
        known.id,
        {KEY, LINK},
        root.id,
    )
    assert created.id != known.id
    assert created.name == second.title
    assert from_info(second, identifiers={KEY}).id == created.id
    assert from_info(second, identifiers={HUB_KEY}).id == orphan.id


async def test_entity_attaches_to_a_preset_device_of_another_entry(
    hass: HomeAssistant,
) -> None:
    """Test that an entity without device information joins its preset device."""
    hub, own = _entry(hass, "hub"), _entry(hass, "own")
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=own.entry_id, identifiers={KEY}
    )
    entity = _entity(device)

    await _platform(hass, hub).async_add_entities([entity])

    assert (item := er.async_get(hass).async_get(entity.entity_id)) is not None
    assert (item.config_entry_id, item.device_id) == (hub.entry_id, device.id)


@pytest.mark.parametrize(
    ("keys", "error"),
    [
        pytest.param(
            {"identifiers": {KEY}},
            dr.DeviceIdentifierCollisionError,
            id="identifier",
        ),
        pytest.param(
            {"connections": {CONNECTION}},
            dr.DeviceConnectionCollisionError,
            id="connection",
        ),
    ],
)
async def test_move_onto_a_shared_key_raises(
    hass: HomeAssistant,
    keys: dict[str, set[tuple[str, str]]],
    error: type[dr.DeviceCollisionError],
) -> None:
    """Test that a move into an entry holding a key of the device raises.

    The error names the key, and the device stays where it was.
    """
    hub, own = _entry(hass, "hub"), _entry(hass, "own")
    registry = dr.async_get(hass)
    registry.async_get_or_create(config_entry_id=own.entry_id, **keys)
    device = registry.async_get_or_create(
        config_entry_id=hub.entry_id,
        identifiers={LINK} | keys.get("identifiers", set()),
        connections=keys.get("connections", set()),
    )

    with pytest.raises(error, match=MAC) as raised:
        registry.async_update_device(device.id, new_config_entry_id=own.entry_id)

    assert isinstance(raised.value, dr.DeviceCollisionError)
    assert (kept := registry.async_get(device.id)) is not None
    assert kept.config_entry_id == hub.entry_id


async def test_entry_changes_are_dispatched_around_setups_unloads_and_removals(
    hass: HomeAssistant,
) -> None:
    """Test the order of the entry changes, the hooks and the device disables.

    ADDED comes before the setup. A disable is dispatched before the unload
    and before the device is disabled; an enable is dispatched while the
    device is still disabled, and the device is enabled before the setup.
    The removal hook runs once the entry left the entries, before the
    device is removed, and REMOVED comes after the clean-up.
    """
    timeline: list[tuple[str, str, str]] = []
    registry = dr.async_get(hass)
    entry = MockConfigEntry(
        domain=CONTRACT,
        entry_id="own",
        title="own",
    )

    def note(step: str) -> None:
        """Record a step with the state of the entry and of its device."""
        device = registry.async_get_device_by_identifier(KEY, entry.entry_id)
        timeline.append(
            (
                step,
                entry.state.value,
                "absent" if device is None else str(device.disabled_by),
            )
        )

    async def hook(step: str, hass: HomeAssistant, changed: ConfigEntry) -> None:
        """Record the call of a hook of the integration."""
        note(
            step
            if hass.config_entries.async_get_entry(changed.entry_id)
            else f"{step} without entry"
        )

    @callback
    def follow(change: ConfigEntryChange, changed: ConfigEntry) -> None:
        """Record a change of the entry."""
        if changed is entry:
            note(change.value)

    _integration(
        hass,
        setup=partial(hook, "setup"),
        unload=partial(hook, "unload"),
        remove=partial(hook, "remove"),
    )
    async_dispatcher_connect(hass, SIGNAL_CONFIG_ENTRY_CHANGED, follow)
    await hass.config_entries.async_add(entry)
    registry.async_get_or_create(config_entry_id=entry.entry_id, identifiers={KEY})
    note("device")
    await hass.config_entries.async_set_disabled_by(
        entry.entry_id, ConfigEntryDisabler.USER
    )
    note("disabled")
    await hass.config_entries.async_set_disabled_by(entry.entry_id, None)
    note("enabled")
    await hass.config_entries.async_remove(entry.entry_id)

    assert timeline == [
        ("added", "not_loaded", "absent"),
        ("updated", "setup_in_progress", "absent"),
        ("setup", "setup_in_progress", "absent"),
        ("updated", "loaded", "absent"),
        ("device", "loaded", "None"),
        ("updated", "loaded", "None"),
        ("updated", "unload_in_progress", "None"),
        ("unload", "unload_in_progress", "None"),
        ("updated", "not_loaded", "None"),
        ("disabled", "not_loaded", "config_entry"),
        ("updated", "not_loaded", "config_entry"),
        ("updated", "setup_in_progress", "None"),
        ("setup", "setup_in_progress", "None"),
        ("updated", "loaded", "None"),
        ("enabled", "loaded", "None"),
        ("updated", "unload_in_progress", "None"),
        ("unload", "unload_in_progress", "None"),
        ("updated", "not_loaded", "None"),
        ("remove without entry", "not_loaded", "None"),
        ("removed", "not_loaded", "absent"),
    ]


async def test_entry_in_setup_retry_dispatches_each_attempt(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test that each attempt of an entry in setup retry dispatches two changes.

    The attempts come 5, 10, 20 seconds apart and so on, every 600 seconds
    at most.
    """

    async def fail(hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Fail the setup until the device answers."""
        raise ConfigEntryNotReady

    states: list[ConfigEntryState] = []
    _integration(hass, setup=fail)
    entry = _entry(hass, "hub")

    @callback
    def follow(change: ConfigEntryChange, changed: ConfigEntry) -> None:
        """Record the state of the entry at each change."""
        states.append(changed.state)

    async_dispatcher_connect(hass, SIGNAL_CONFIG_ENTRY_CHANGED, follow)
    await hass.config_entries.async_setup(entry.entry_id)
    attempt = [ConfigEntryState.SETUP_IN_PROGRESS, ConfigEntryState.SETUP_RETRY]
    assert states == attempt
    for wait in (5, 10, 20, 40, 80, 160, 320, 600, 600):
        await advance(hass, freezer, timedelta(seconds=wait - 1))
        assert len(states) == len(attempt)
        await advance(hass, freezer, timedelta(seconds=1))
        attempt += [ConfigEntryState.SETUP_IN_PROGRESS, ConfigEntryState.SETUP_RETRY]
        assert states == attempt


async def test_removal_cleans_the_registries_after_its_hook(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test the clean-up that follows the removal of an entry.

    A failure of the removal hook is logged and the removal goes on. The
    devices of the entry are removed, the via of the devices that pointed
    to them cleared, and its entities on other entries' devices removed.
    """

    async def fail(hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Fail the removal hook."""
        raise RuntimeError("hand-back failed")

    _integration(hass, remove=fail)
    own, other = _entry(hass, "own"), _entry(hass, "other")
    await hass.config_entries.async_setup(own.entry_id)
    registry, entities = dr.async_get(hass), er.async_get(hass)
    device = registry.async_get_or_create(
        config_entry_id=own.entry_id, identifiers={KEY}
    )
    pointing = registry.async_get_or_create(
        config_entry_id=other.entry_id, identifiers={LINK}, via_device_id=device.id
    )
    foreign = entities.async_get_or_create(
        Platform.SENSOR,
        CONTRACT,
        "own_on_other",
        config_entry=own,
        device_id=pointing.id,
    )

    await hass.config_entries.async_remove(own.entry_id)

    assert "Error calling entry remove callback own for contract" in caplog.text
    assert registry.async_get(device.id) is None
    assert (kept := registry.async_get(pointing.id)) is not None
    assert kept.via_device_id is None
    assert entities.async_get(foreign.entity_id) is None


async def test_devices_of_a_removed_entry_are_restorable_for_thirty_days(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test that the devices of a removed entry come back by their keys for 30 days."""
    _integration(hass)
    gone, kept = _entry(hass, "gone"), _entry(hass, "kept")
    registry = dr.async_get(hass)
    early, late = (
        registry.async_get_or_create(config_entry_id=gone.entry_id, identifiers={key})
        for key in (KEY, LINK)
    )
    await hass.config_entries.async_remove(gone.entry_id)

    freezer.tick(timedelta(days=29))
    registry.async_purge_expired_orphaned_devices()
    restored = registry.async_get_or_create(
        config_entry_id=kept.entry_id, identifiers={KEY}
    )
    freezer.tick(timedelta(days=2))
    registry.async_purge_expired_orphaned_devices()

    assert restored.id == early.id
    assert (
        registry.async_get_or_create(
            config_entry_id=kept.entry_id, identifiers={LINK}
        ).id
        != late.id
    )


@pytest.mark.parametrize("cleared", [True, False])
async def test_start_deletes_the_devices_of_an_unknown_entry_for_good(
    hass: HomeAssistant, cleared: bool
) -> None:
    """Test the devices of an entry Home Assistant lost, cleaned soon after a start.

    No other entry gets such a device back, unless the registries were cleared
    of the entry as at its removal.
    """
    gone, kept = _entry(hass, "gone"), _entry(hass, "kept")
    registry, entities = dr.async_get(hass), er.async_get(hass)
    device = registry.async_get_or_create(
        config_entry_id=gone.entry_id, identifiers={KEY}
    )
    item = entities.async_get_or_create(
        Platform.SENSOR, CONTRACT, HUB_ONLY, config_entry=gone, device_id=device.id
    )
    del hass.config_entries._entries[gone.entry_id]

    if cleared:
        registry.async_clear_config_entry(gone.entry_id, CONTRACT)
        entities.async_clear_config_entry(gone.entry_id)
    dr.async_cleanup(hass, registry, entities)
    await hass.async_block_till_done()

    assert registry.async_get(device.id) is None
    assert entities.async_get(item.entity_id) is None
    back = registry.async_get_or_create(
        config_entry_id=kept.entry_id, identifiers={KEY}
    )
    assert (back.id == device.id) is cleared


async def test_background_task_of_an_entry_starts_inside_the_dispatch(
    hass: HomeAssistant,
) -> None:
    """Test that a task an entry change starts runs its first part at once."""
    _integration(hass)
    entry = _entry(hass, "hub")
    await hass.config_entries.async_setup(entry.entry_id)
    order: list[str] = []

    async def relay() -> None:
        """Record the parts of a relay around its first suspension."""
        order.append("relay")
        await asyncio.sleep(0)
        order.append("relay resumed")

    @callback
    def follow(change: ConfigEntryChange, changed: ConfigEntry) -> None:
        """Start a relay on a change of the entry."""
        if changed is entry:
            entry.async_create_background_task(hass, relay(), "relay")
            order.append("dispatch returns")

    async_dispatcher_connect(hass, SIGNAL_CONFIG_ENTRY_CHANGED, follow)
    hass.config_entries.async_update_entry(entry, title="Garden hub")
    assert order == ["relay", "dispatch returns"]
    await hass.async_block_till_done(wait_background_tasks=True)

    assert order == ["relay", "dispatch returns", "relay resumed"]


async def test_move_into_a_disabled_entry_disables_and_a_move_back_enables(
    hass: HomeAssistant,
) -> None:
    """Test the disables a move into a disabled entry derives and a move back clears.

    An explicit enable passed with a move into a disabled entry is reported
    and ignored.
    """
    hub, other = _entry(hass, "hub"), _entry(hass, "other")
    own = _entry(hass, "own", disabled_by=ConfigEntryDisabler.USER)
    registry, entities = dr.async_get(hass), er.async_get(hass)
    device = registry.async_get_or_create(
        config_entry_id=hub.entry_id, identifiers={KEY}
    )
    entity = entities.async_get_or_create(
        Platform.SENSOR, CONTRACT, HUB_ONLY, config_entry=other, device_id=device.id
    )

    def disables() -> tuple[object, object]:
        """Return the disables of the device and of the entity of another entry."""
        moved, item = (
            registry.async_get(device.id),
            entities.async_get(entity.entity_id),
        )
        assert moved is not None
        assert item is not None
        return moved.disabled_by, item.disabled_by

    registry.async_update_device(device.id, new_config_entry_id=own.entry_id)
    assert disables() == (
        dr.DeviceEntryDisabler.CONFIG_ENTRY,
        er.RegistryEntryDisabler.DEVICE,
    )
    registry.async_update_device(device.id, new_config_entry_id=hub.entry_id)
    assert disables() == (None, None)
    with patch.object(dr, "report_usage") as report:
        registry.async_update_device(
            device.id, new_config_entry_id=own.entry_id, disabled_by=None
        )

    assert report.call_args.kwargs["breaks_in_ha_version"] == "2027.8"
    assert disables() == (
        dr.DeviceEntryDisabler.CONFIG_ENTRY,
        er.RegistryEntryDisabler.DEVICE,
    )


async def test_dhcp_lookup_finds_the_devices_of_a_mac_in_every_entry(
    hass: HomeAssistant,
) -> None:
    """Test the lookup by which the DHCP watcher matches registered devices.

    It formats the MAC address it sees and finds the devices of every entry
    of every domain registered with it, whatever form they were registered
    with; the watcher then keeps those of the domains that ask for it.
    """
    _entry(hass, "first")
    second = _entry(hass, "second")
    foreign = _entry(hass, "foreign", domain=OTHER)
    registry = dr.async_get(hass)
    devices = {
        registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            connections={(dr.CONNECTION_NETWORK_MAC, "00-00-5E-00-53-01")},
        ).id: entry.domain
        for entry in (second, foreign)
    }

    found = registry.async_get_devices(
        connections={(dr.CONNECTION_NETWORK_MAC, dr.format_mac("00005E005301"))}
    )

    assert {
        device.id: entry.domain
        for device in found
        if (entry := hass.config_entries.async_get_entry(device.config_entry_id))
    } == devices


async def test_deleted_device_comes_back_in_its_entry_or_as_an_orphan(
    hass: HomeAssistant,
) -> None:
    """Test which entries restore a deleted device, whose reading is deprecated."""
    _integration(hass)
    first, second, gone = (_entry(hass, name) for name in ("first", "second", "gone"))
    registry = dr.async_get(hass)
    deleted = registry.async_get_or_create(
        config_entry_id=first.entry_id, identifiers={KEY}
    )
    registry.async_remove_device(deleted.id)
    orphan = registry.async_get_or_create(
        config_entry_id=gone.entry_id, identifiers={LINK}
    )
    await hass.config_entries.async_remove(gone.entry_id)

    assert _breaks_in(dr, lambda: registry.deleted_devices) == "2027.9.0"
    assert (
        registry.async_get_or_create(
            config_entry_id=second.entry_id, identifiers={KEY}
        ).id
        != deleted.id
    )
    assert (
        registry.async_get_or_create(
            config_entry_id=first.entry_id, identifiers={KEY}
        ).id
        == deleted.id
    )
    assert (
        registry.async_get_or_create(
            config_entry_id=second.entry_id, identifiers={LINK}
        ).id
        == orphan.id
    )


def test_device_info_is_a_dataclass_whose_omitted_fields_are_unset() -> None:
    """Test that an omitted field of a device information is outside its mapping."""
    info = dr.DeviceInfo(identifiers={KEY}, name="Garden camera")

    assert dataclasses.is_dataclass(info)
    assert "name" in info
    assert "manufacturer" not in info
    assert info["name"] == "Garden camera"
    with pytest.raises(KeyError):
        info["manufacturer"]


async def test_merges_are_deprecated_and_full_sets_move_in_one_event(
    hass: HomeAssistant,
) -> None:
    """Test the deprecated merges and a move passing the full sets of keys.

    The move keeps the id, the user name and the via device, and fires a
    single event.
    """
    hub, own = _entry(hass, "hub"), _entry(hass, "own")
    registry = dr.async_get(hass)
    root = registry.async_get_or_create(
        config_entry_id=hub.entry_id, identifiers={HUB_KEY}
    )
    spare = registry.async_get_or_create(
        config_entry_id=hub.entry_id, identifiers={(CONTRACT, "spare")}
    )
    device = registry.async_get_or_create(
        config_entry_id=hub.entry_id,
        identifiers={LINK},
        name="Listed",
        via_device_id=root.id,
    )
    registry.async_update_device(device.id, name_by_user="Garden camera")
    for merge in ("merge_identifiers", "merge_connections"):
        assert (
            _breaks_in(
                dr,
                partial(
                    registry.async_update_device,
                    spare.id,
                    **{merge: {(CONTRACT, merge)}},
                ),
            )
            == "2027.9.0"
        )
    events = async_capture_events(hass, dr.EVENT_DEVICE_REGISTRY_UPDATED)

    moved = registry.async_update_device(
        device.id,
        new_config_entry_id=own.entry_id,
        new_identifiers={LINK, KEY},
        new_connections={CONNECTION},
    )
    await hass.async_block_till_done()

    assert moved is not None
    assert (
        moved.id,
        moved.config_entry_id,
        moved.identifiers,
        moved.connections,
        moved.via_device_id,
        moved.name_by_user,
    ) == (
        device.id,
        own.entry_id,
        {LINK, KEY},
        {CONNECTION},
        root.id,
        "Garden camera",
    )
    assert len(events) == 1


class _SelfRemoving(MockEntity):
    """Entity that removes its own registry entry once added."""

    def __init__(self, device: dr.DeviceEntry, *, deferred: bool) -> None:
        """Place the entity on a device and tell how it removes itself."""
        super().__init__(unique_id=HUB_ONLY, name="Recording")
        self.device_entry = device
        self._deferred = deferred

    @override
    async def async_added_to_hass(self) -> None:
        """Remove the registry entry, at once or once the add returned."""
        remove = partial(er.async_get(self.hass).async_remove, self.entity_id)
        if self._deferred:
            self.hass.loop.call_soon(remove)
        else:
            remove()


@pytest.mark.parametrize("deferred", [False, True], ids=["at_once", "deferred"])
async def test_entity_removing_itself_once_added(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture, deferred: bool
) -> None:
    """Test an entity that removes its registry entry while it is added.

    Removed at once, it keeps the state Home Assistant writes once it is
    added; deferred, it leaves with its state, and a replacement then takes
    the same entity_id without a unique id error.
    """
    entry = _entry(hass, "hub")
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={KEY}
    )
    entities = er.async_get(hass)
    platform = _platform(hass, entry)
    stale = _SelfRemoving(device, deferred=deferred)

    await platform.async_add_entities([stale])
    await hass.async_block_till_done()

    assert entities.async_get_entity_id(Platform.SENSOR, CONTRACT, HUB_ONLY) is None
    assert (hass.states.get(stale.entity_id) is None) is deferred
    if deferred:
        await platform.async_add_entities([_entity(device)])
        await hass.async_block_till_done()
        assert (
            entities.async_get_entity_id(Platform.SENSOR, CONTRACT, HUB_ONLY)
            == stale.entity_id
        )
        assert hass.states.get(stale.entity_id) is not None
        assert "does not generate unique IDs" not in caplog.text


async def test_refused_move_falls_back_to_the_device_of_the_target(
    hass: HomeAssistant,
) -> None:
    """Test the device information of a product after its move was refused.

    The refused device stays in its entry with its keys, and the device
    information finds the device the target entry already has.
    """
    hub, own = _entry(hass, "hub"), _entry(hass, "own")
    registry = dr.async_get(hass)
    earlier = registry.async_get_or_create(
        config_entry_id=own.entry_id,
        identifiers={(CONTRACT, "own")},
        connections={CONNECTION},
    )
    device = registry.async_get_or_create(
        config_entry_id=hub.entry_id, identifiers={KEY, LINK}, connections={CONNECTION}
    )
    with pytest.raises(dr.DeviceCollisionError):
        registry.async_update_device(device.id, new_config_entry_id=own.entry_id)

    found = registry.async_get_or_create_from_info(
        config_entry_id=own.entry_id,
        device_info=dr.DeviceInfo(identifiers={KEY}, connections={CONNECTION}),
    )

    assert found.id == earlier.id
    assert found.identifiers == {(CONTRACT, "own"), KEY}
    assert (kept := registry.async_get(device.id)) is not None
    assert (kept.config_entry_id, kept.identifiers, kept.connections) == (
        hub.entry_id,
        {KEY, LINK},
        {CONNECTION},
    )


async def test_creation_strips_or_removes_stale_devices_sharing_its_keys(
    hass: HomeAssistant,
) -> None:
    """Test the reconciliation of the devices of an entry an earlier setup made.

    A device sharing some keys with the device created loses them; one left
    without any is removed.
    """
    _integration(hass)
    entry = _entry(hass, "own")
    await hass.config_entries.async_setup(entry.entry_id)
    registry = dr.async_get(hass)
    stale = registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(CONTRACT, "old")},
        connections={CONNECTION},
    )
    emptied = registry.async_get_or_create(
        config_entry_id=entry.entry_id, connections={HUB_CONNECTION}
    )
    target = registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={KEY}
    )
    await hass.config_entries.async_reload(entry.entry_id)

    device = registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={KEY},
        connections={CONNECTION, HUB_CONNECTION},
    )

    assert device.id == target.id
    assert (device.identifiers, device.connections) == (
        {KEY},
        {CONNECTION, HUB_CONNECTION},
    )
    assert (stripped := registry.async_get(stale.id)) is not None
    assert (stripped.identifiers, stripped.connections) == ({(CONTRACT, "old")}, set())
    assert registry.async_get(emptied.id) is None


async def test_creation_refuses_a_collision_within_the_setup(
    hass: HomeAssistant,
) -> None:
    """Test that a key of a device the current setup made cannot be taken again."""
    _integration(hass)
    entry = _entry(hass, "own")
    await hass.config_entries.async_setup(entry.entry_id)
    registry = dr.async_get(hass)
    registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={LINK}, connections={CONNECTION}
    )
    registry.async_get_or_create(config_entry_id=entry.entry_id, identifiers={KEY})

    with pytest.raises(dr.DeviceInfoError, match="already registered") as raised:
        registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={KEY},
            connections={CONNECTION},
        )

    assert isinstance(raised.value, HomeAssistantError)
    assert MAC in str(raised.value)


async def _held_device(hass: HomeAssistant) -> Held:
    """Set the entries up and disable the own entry, whose device holds a hub entity.

    The integration is mocked by the test. The entity of the hub, which the
    user enabled and the hub keeps in the registry only, is left disabled by
    the disable of the device. Return the hub, the own entry, the device and
    the entity.
    """
    hub, own = _entry(hass, "hub"), _entry(hass, "own", unique_id=MAC)
    assert await async_setup_component(hass, CONTRACT, {})
    await hass.async_block_till_done()
    registry, entities = dr.async_get(hass), er.async_get(hass)
    device = registry.async_get_or_create(
        config_entry_id=own.entry_id, identifiers={KEY}, connections={CONNECTION}
    )
    hub_only = entities.async_get_or_create(
        Platform.BINARY_SENSOR,
        CONTRACT,
        HUB_ONLY,
        config_entry=hub,
        device_id=device.id,
    )
    await hass.config_entries.async_set_disabled_by(
        own.entry_id, ConfigEntryDisabler.USER
    )
    await hass.async_block_till_done()
    assert (disabled := registry.async_get(device.id)) is not None
    assert disabled.disabled_by is dr.DeviceEntryDisabler.CONFIG_ENTRY
    assert (item := entities.async_get(hub_only.entity_id)) is not None
    assert item.disabled_by is er.RegistryEntryDisabler.DEVICE
    return hub, own, disabled, hub_only


def _restores(hass: HomeAssistant, hub: ConfigEntry, held: Held) -> None:
    """Assert that the next add of the hub entity restores it, enabled."""
    device, entity = held[2], held[3]
    back = er.async_get(hass).async_get_or_create(
        Platform.BINARY_SENSOR,
        CONTRACT,
        HUB_ONLY,
        config_entry=hub,
        device_id=device.id,
    )
    assert (back.id, back.entity_id, back.disabled_by) == (
        entity.id,
        entity.entity_id,
        None,
    )


@pytest.mark.parametrize("removed_first", [False, True], ids=["kept", "removed"])
async def test_move_out_of_a_disabled_entry_reloads_unless_removed_first(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, removed_first: bool
) -> None:
    """Test the reload a move out of a disabled entry brings to the other entries.

    The move enables the device and the entities of the hub on it, whose
    entry is reloaded 30 seconds later; the entities removed before the
    move come back with the next add, enabled, and no reload follows.
    """
    _integration(hass)
    held = hub, _, device, hub_only = await _held_device(hass)
    registry, entities = dr.async_get(hass), er.async_get(hass)

    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        if removed_first:
            _remove_device_disabled(hass, device.id)
        registry.async_update_device(device.id, new_config_entry_id=hub.entry_id)
        if removed_first:
            entity = MockEntity(unique_id=HUB_ONLY, name="Recording")
            entity.device_entry = registry.async_get(device.id)
            await _platform(hass, hub, Platform.BINARY_SENSOR).async_add_entities(
                [entity]
            )
        await hass.async_block_till_done()
        assert (moved := registry.async_get(device.id)) is not None
        assert moved.disabled_by is None
        assert (item := entities.async_get(hub_only.entity_id)) is not None
        assert (item.id, item.disabled_by) == (hub_only.id, None)
        reloads = await _reloads(hass, freezer, reload)

    assert reloads == ([] if removed_first else [hub.entry_id])
    if removed_first:
        assert hass.states.get(hub_only.entity_id) is not None
    else:
        _restores(hass, hub, held)


@pytest.mark.parametrize("hub_fails", [False, True], ids=["loaded", "setup_retry"])
@pytest.mark.parametrize("removed_first", [False, True], ids=["kept", "removed"])
async def test_enable_of_an_own_entry_reloads_unless_removed_at_its_change(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    hub_fails: bool,
    removed_first: bool,
) -> None:
    """Test the reload the enable of an own entry brings to the hub, loaded or not.

    The change of the enable is dispatched while the device is still
    disabled: the entities removed then come back with the next add,
    enabled, and no reload follows.
    """

    async def setup(hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Fail the setup of the hub when it cannot be reached."""
        if hub_fails and entry.entry_id == "hub":
            raise ConfigEntryNotReady

    @callback
    def follow(change: ConfigEntryChange, entry: ConfigEntry) -> None:
        """Remove the disabled entities on the devices of an entry being enabled."""
        if change is ConfigEntryChange.UPDATED and entry.disabled_by is None:
            registry = dr.async_get(hass)
            for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
                if device.disabled_by is dr.DeviceEntryDisabler.CONFIG_ENTRY:
                    _remove_device_disabled(hass, device.id)

    _integration(hass, setup=setup)
    held = hub, own, _, _ = await _held_device(hass)
    assert hub.state is (
        ConfigEntryState.SETUP_RETRY if hub_fails else ConfigEntryState.LOADED
    )
    if removed_first:
        async_dispatcher_connect(hass, SIGNAL_CONFIG_ENTRY_CHANGED, follow)

    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        await hass.config_entries.async_set_disabled_by(own.entry_id, None)
        await hass.async_block_till_done()
        reloads = await _reloads(hass, freezer, reload)

    assert (hub.entry_id in reloads) is not removed_first
    _restores(hass, hub, held)


@pytest.mark.parametrize("removed_first", [False, True], ids=["kept", "removed"])
async def test_hand_back_out_of_a_disabled_entry_reloads_unless_removed_first(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, removed_first: bool
) -> None:
    """Test the reload a hand-back of the device of a removed disabled entry brings."""

    async def hand_back(hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Move the device of the removed entry to the hub."""
        registry = dr.async_get(hass)
        assert (device := registry.async_get_device_by_identifier(KEY, entry.entry_id))
        if removed_first:
            _remove_device_disabled(hass, device.id)
        registry.async_update_device(device.id, new_config_entry_id="hub")

    _integration(hass, remove=hand_back)
    held = hub, own, device, _ = await _held_device(hass)

    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        await hass.config_entries.async_remove(own.entry_id)
        await hass.async_block_till_done()
        reloads = await _reloads(hass, freezer, reload)

    assert (moved := dr.async_get(hass).async_get(device.id)) is not None
    assert (moved.config_entry_id, moved.disabled_by) == (hub.entry_id, None)
    assert reloads == ([] if removed_first else [hub.entry_id])
    _restores(hass, hub, held)


@pytest.mark.parametrize("moved", [False, True], ids=["enabled", "moved"])
async def test_entity_of_no_entry_stays_as_its_device_changes(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, moved: bool
) -> None:
    """Test the entities of a device that stand for no entry during its change.

    The device of a disabled entry moves to the hub, or is enabled as the
    change of the enable of its entry is dispatched: neither the entity of
    that entry nor the one of the hub leaves the registry, and no entry is
    reloaded once each is back with its entry. The hub then takes the entity
    of the other entry over with its registry id by adding its unique id.
    """
    _integration(hass)
    hub, own, device, hub_only = await _held_device(hass)
    entities = er.async_get(hass)
    direct = entities.async_get_or_create(
        Platform.SENSOR, CONTRACT, MAC, config_entry=own, device_id=device.id
    )
    assert direct.disabled_by is er.RegistryEntryDisabler.CONFIG_ENTRY
    parked = {hub_only.entity_id: hub.entry_id, direct.entity_id: own.entry_id}
    changes = async_capture_events(hass, er.EVENT_ENTITY_REGISTRY_UPDATED)

    @callback
    def give_back() -> None:
        """Give each entity back to its entry."""
        for entity_id, entry_id in parked.items():
            entities.async_update_entity(entity_id, config_entry_id=entry_id)

    @callback
    def change(**written: Any) -> None:
        """Change the device while its entities stand for no entry."""
        for entity_id in parked:
            entities.async_update_entity(entity_id, config_entry_id=None)
        hass.loop.call_soon(give_back)
        dr.async_get(hass).async_update_device(device.id, **written)

    @callback
    def follow(_change: ConfigEntryChange, _entry: ConfigEntry) -> None:
        """Enable the device at the first change, the enable of its entry."""
        disconnect()
        change(disabled_by=None)

    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        if moved:
            change(new_config_entry_id=hub.entry_id)
        else:
            disconnect = async_dispatcher_connect(
                hass, SIGNAL_CONFIG_ENTRY_CHANGED, follow
            )
            await hass.config_entries.async_set_disabled_by(own.entry_id, None)
        await hass.async_block_till_done()
        reloads = await _reloads(hass, freezer, reload)

    assert not reloads
    assert {change.data["action"] for change in changes} == {"update"}
    for item, disabler in (
        (hub_only, None),
        (direct, er.RegistryEntryDisabler.CONFIG_ENTRY if moved else None),
    ):
        assert (kept := entities.async_get(item.entity_id)) is not None
        assert (kept.id, kept.device_id, kept.disabled_by) == (
            item.id,
            device.id,
            disabler,
        )
    taken = entities.async_get_or_create(
        Platform.SENSOR, CONTRACT, MAC, config_entry=hub, device_id=device.id
    )
    assert (taken.id, taken.entity_id, taken.config_entry_id, taken.disabled_by) == (
        direct.id,
        direct.entity_id,
        hub.entry_id,
        None,
    )


@pytest.mark.parametrize("device_removed", [False, True], ids=["moved", "removed"])
async def test_device_disabled_entity_enabled_again_reloads_its_entry(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, device_removed: bool
) -> None:
    """Test an entity a device disable left disabled, once off that device.

    Attached to an enabled device, or left without device by the removal of
    its own, the entity is enabled at once and its entry reloaded 30 seconds
    later.
    """
    _integration(hass)
    hub, own = _entry(hass, "hub"), _entry(hass, "own")
    assert await async_setup_component(hass, CONTRACT, {})
    registry, entities = dr.async_get(hass), er.async_get(hass)
    left, kept = (
        registry.async_get_or_create(config_entry_id=own.entry_id, identifiers={key})
        for key in (LINK, KEY)
    )
    item = entities.async_get_or_create(
        Platform.SENSOR, CONTRACT, HUB_ONLY, config_entry=hub, device_id=left.id
    )
    registry.async_update_device(left.id, disabled_by=dr.DeviceEntryDisabler.USER)
    assert (stale := entities.async_get(item.entity_id)) is not None
    assert stale.disabled_by is er.RegistryEntryDisabler.DEVICE

    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        if device_removed:
            registry.async_remove_device(left.id)
        else:
            entities.async_update_entity(item.entity_id, device_id=kept.id)
        assert (enabled := entities.async_get(item.entity_id)) is not None
        assert (enabled.device_id, enabled.disabled_by) == (
            None if device_removed else kept.id,
            None,
        )
        reloads = await _reloads(hass, freezer, reload)

    assert reloads == [hub.entry_id]


async def test_entity_of_a_live_hub_blocks_another_hub_until_it_unloads(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test the takeover of a unique id from the entity of another entry.

    The add is refused while the entity lives, and takes the registry entry
    over, enabled and with the same entity_id, once only its restored state
    is left.
    """
    hub, second, own = (_entry(hass, name) for name in ("hub", "second", "own"))
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=own.entry_id, identifiers={KEY}, name="Garden camera"
    )
    entities = er.async_get(hass)
    first = _platform(hass, hub, Platform.BINARY_SENSOR)
    await first.async_add_entities([_entity(device)])
    entity_id = entities.async_get_entity_id(Platform.BINARY_SENSOR, CONTRACT, HUB_ONLY)
    assert entity_id is not None
    taking = _platform(hass, second, Platform.BINARY_SENSOR)

    await taking.async_add_entities([_entity(device)])
    assert "does not generate unique IDs" in caplog.text
    assert not taking.entities
    caplog.clear()
    await first.async_reset()
    await hass.async_block_till_done()
    assert (restored := hass.states.get(entity_id)) is not None
    assert restored.state == "unavailable"
    await taking.async_add_entities([_entity(device)])
    await hass.async_block_till_done()

    assert "does not generate unique IDs" not in caplog.text
    assert entity_id in taking.entities
    assert (item := entities.async_get(entity_id)) is not None
    assert (item.config_entry_id, item.disabled_by) == (second.entry_id, None)


async def test_removed_entity_leaves_at_once_for_a_takeover_in_the_same_tick(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test that another entry adds a removed unique id with its entity_id at once."""
    hub, second, own = (_entry(hass, name) for name in ("hub", "second", "own"))
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=own.entry_id, identifiers={KEY}
    )
    old = _entity(device)
    await _platform(hass, hub).async_add_entities([old])
    entities = er.async_get(hass)

    entities.async_remove(old.entity_id)
    assert hass.states.get(old.entity_id) is None
    new = _entity(device)
    await _platform(hass, second).async_add_entities([new])
    await hass.async_block_till_done()

    assert new.entity_id == old.entity_id
    assert (item := entities.async_get(new.entity_id)) is not None
    assert item.config_entry_id == second.entry_id
    assert "does not generate unique IDs" not in caplog.text


class _Player(MockEntity):
    """Entity whose removal waits for its playback, unless its registry removal ends it."""

    def __init__(
        self, device: dr.DeviceEntry, release: asyncio.Event, *, cancels: bool
    ) -> None:
        """Place the player on a device and tell how its registry removal acts."""
        super().__init__(unique_id=f"{MAC}_speaker", name="Speaker")
        self.device_entry = device
        self._release = release
        self._cancels = cancels
        self.playing = True

    @override
    async def async_removed_from_registry(self) -> None:
        """End the playback without waiting for it, when the player cancels."""
        if self._cancels:
            self.playing = False

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Wait for the playback that still runs."""
        if self.playing:
            await self._release.wait()


@pytest.mark.parametrize("cancels", [False, True], ids=["waits", "cancels"])
async def test_waiting_removal_keeps_the_state_and_a_cancel_does_not(
    hass: HomeAssistant, cancels: bool
) -> None:
    """Test a removal that waits against one cancelled at the registry removal.

    The entity that waits keeps its state meanwhile, and its replacement
    gets another entity_id; the one that cancels leaves at once, and its
    replacement keeps the entity_id.
    """
    hub, own = _entry(hass, "hub"), _entry(hass, "own")
    registry = dr.async_get(hass)
    device = registry.async_get_or_create(
        config_entry_id=hub.entry_id, identifiers={KEY}
    )
    release = asyncio.Event()
    old = _Player(device, release, cancels=cancels)
    await _platform(hass, hub, Platform.MEDIA_PLAYER).async_add_entities([old])

    er.async_get(hass).async_remove(old.entity_id)
    registry.async_update_device(device.id, new_config_entry_id=own.entry_id)
    state_left = hass.states.get(old.entity_id) is not None
    new = MockEntity(unique_id=f"{MAC}_speaker", name="Speaker")
    new.device_entry = registry.async_get(device.id)
    await _platform(hass, own, Platform.MEDIA_PLAYER).async_add_entities([new])
    release.set()
    await hass.async_block_till_done()

    assert state_left is not cancels
    assert (new.entity_id == old.entity_id) is cancels


async def test_device_removal_leaves_other_entries_entities_without_device(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test the entities of another entry on a device removed with its entry.

    They stay in the registry with their state and no device, which no
    lookup by the old device finds, so that a replacement with the same
    unique id is refused while they live.
    """
    _integration(hass)
    hub, own = _entry(hass, "hub"), _entry(hass, "own")
    registry, entities = dr.async_get(hass), er.async_get(hass)
    device = registry.async_get_or_create(
        config_entry_id=own.entry_id, identifiers={KEY}, connections={CONNECTION}
    )
    platform = _platform(hass, hub)
    held = _entity(device)
    await platform.async_add_entities([held])

    await hass.config_entries.async_remove(own.entry_id)

    assert (item := entities.async_get(held.entity_id)) is not None
    assert item.device_id is None
    assert hass.states.get(held.entity_id) is not None
    assert not er.async_entries_for_device(
        entities, device.id, include_disabled_entities=True
    )
    replacement = _entity(
        registry.async_get_or_create(
            config_entry_id=hub.entry_id, identifiers={KEY}, connections={CONNECTION}
        )
    )
    await platform.async_add_entities([replacement])
    assert "does not generate unique IDs" in caplog.text


async def test_runtime_data_exists_only_between_a_setup_and_its_unload(
    hass: HomeAssistant,
) -> None:
    """Test that an entry has no runtime data while it connects, nor while it reloads."""
    gate = asyncio.Event()

    async def setup(hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Connect once the gate opens, then keep the runtime data."""
        await gate.wait()
        entry.runtime_data = object()

    _integration(hass, setup=setup)
    entry = _entry(hass, "hub")
    connecting = hass.async_create_task(hass.config_entries.async_setup(entry.entry_id))
    await _until(lambda: entry.state is ConfigEntryState.SETUP_IN_PROGRESS)
    assert not hasattr(entry, "runtime_data")
    with pytest.raises(AttributeError):
        entry.runtime_data  # noqa: B018
    gate.set()
    await connecting
    assert hasattr(entry, "runtime_data")
    gate.clear()
    reloading = hass.async_create_task(hass.config_entries.async_reload(entry.entry_id))
    await _until(lambda: entry.state is ConfigEntryState.SETUP_IN_PROGRESS)

    assert not hasattr(entry, "runtime_data")
    gate.set()
    await reloading
    assert entry.state is ConfigEntryState.LOADED


async def test_failed_setup_keeps_its_runtime_data_and_runs_its_unload_callbacks(
    hass: HomeAssistant,
) -> None:
    """Test the stale runtime data and the unload callbacks of a failed setup.

    The setup lock of the entry is free while it waits in setup retry.
    """
    unloaded: list[str] = []

    async def setup(hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Keep runtime data and an unload callback, then fail."""
        entry.runtime_data = "stale"
        entry.async_on_unload(partial(unloaded.append, entry.entry_id))
        raise ConfigEntryNotReady

    _integration(hass, setup=setup)
    entry = _entry(hass, "hub")
    await hass.config_entries.async_setup(entry.entry_id)

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.runtime_data == "stale"
    assert unloaded == [entry.entry_id]
    assert not entry.setup_lock.locked()


async def test_setup_lock_is_held_through_setups_unloads_reloads_and_removals(
    hass: HomeAssistant,
) -> None:
    """Test that every step of a reload and of a removal holds the setup lock.

    The entry is not loaded between both halves of a reload, its lock held.
    """
    held: list[tuple[str, bool]] = []
    entry = _entry(hass, "hub")

    async def note(step: str, hass: HomeAssistant, changed: ConfigEntry) -> None:
        """Record whether a hook runs with the lock held."""
        held.append((step, changed.setup_lock.locked()))

    @callback
    def follow(change: ConfigEntryChange, changed: ConfigEntry) -> None:
        """Record whether a state change happens with the lock held."""
        if change is ConfigEntryChange.UPDATED:
            held.append((changed.state.value, changed.setup_lock.locked()))

    _integration(
        hass,
        setup=partial(note, "setup"),
        unload=partial(note, "unload"),
        remove=partial(note, "remove"),
    )
    await hass.config_entries.async_setup(entry.entry_id)
    async_dispatcher_connect(hass, SIGNAL_CONFIG_ENTRY_CHANGED, follow)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.config_entries.async_remove(entry.entry_id)

    assert held == [
        ("setup", True),
        ("unload_in_progress", True),
        ("unload", True),
        ("not_loaded", True),
        ("setup_in_progress", True),
        ("setup", True),
        ("loaded", True),
        ("unload_in_progress", True),
        ("unload", True),
        ("not_loaded", True),
        ("remove", True),
    ]


async def test_entries_of_a_domain_are_set_up_concurrently_at_start_up(
    hass: HomeAssistant,
) -> None:
    """Test what the setups of the entries of a domain see of each other.

    The entry listed first reaches its setup while the hub is not loaded
    and its lock free; the hub then meets that entry still connecting,
    without runtime data.
    """
    gate = asyncio.Event()
    seen: list[tuple[str, ConfigEntryState, bool]] = []

    async def setup(hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Record the other entry, wait for the hub when connecting, then keep data."""
        other = hass.config_entries.async_get_known_entry(
            "hub" if entry.entry_id == "own" else "own"
        )
        seen.append((entry.entry_id, other.state, other.setup_lock.locked()))
        if entry.entry_id == "own":
            await gate.wait()
        else:
            seen.append(("hub", other.state, hasattr(other, "runtime_data")))
            gate.set()
        entry.runtime_data = object()

    _integration(hass, setup=setup)
    _entry(hass, "own")
    _entry(hass, "hub")
    assert await async_setup_component(hass, CONTRACT, {})
    await hass.async_block_till_done()

    assert seen == [
        ("own", ConfigEntryState.NOT_LOADED, False),
        ("hub", ConfigEntryState.SETUP_IN_PROGRESS, True),
        ("hub", ConfigEntryState.SETUP_IN_PROGRESS, False),
    ]


async def test_taken_entity_id_gets_a_suffix_and_a_restored_entity_its_own(
    hass: HomeAssistant,
) -> None:
    """Test the entity_ids of a unique id meeting a registered one.

    The new unique id gets a suffix, which stays after the earlier entity
    is removed; the earlier one, restored, takes its entity_id back.
    """
    first, second = _entry(hass, "first"), _entry(hass, "second")
    entities = er.async_get(hass)
    earlier, later = (
        entities.async_get_or_create(
            Platform.SENSOR,
            CONTRACT,
            f"{entry.entry_id}_signal",
            config_entry=entry,
            suggested_object_id="garden_signal",
        )
        for entry in (first, second)
    )

    entities.async_remove(earlier.entity_id)
    back = entities.async_get_or_create(
        Platform.SENSOR, CONTRACT, "first_signal", config_entry=first
    )

    assert later.entity_id == "sensor.garden_signal_2"
    assert entities.async_get("sensor.garden_signal_2") is not None
    assert (back.id, back.entity_id) == (earlier.id, "sensor.garden_signal")


async def test_restored_entity_gets_another_entity_id_when_a_state_holds_it(
    hass: HomeAssistant,
) -> None:
    """Test that a state outside the registry keeps a restored entity off its entity_id."""
    entry = _entry(hass, "hub")
    entities = er.async_get(hass)
    item = entities.async_get_or_create(
        Platform.SWITCH,
        CONTRACT,
        "hub_privacy",
        config_entry=entry,
        suggested_object_id="garden_privacy",
    )
    entities.async_remove(item.entity_id)
    hass.states.async_set(item.entity_id, "on")

    restored = entities.async_get_or_create(
        Platform.SWITCH, CONTRACT, "hub_privacy", config_entry=entry
    )

    assert restored.id == item.id
    assert restored.entity_id not in (item.entity_id, None)


async def _websocket_removal(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, message: dict[str, str]
) -> dict[str, Any]:
    """Send a removal of a device by the websocket API and return the answer."""
    assert await async_setup_component(hass, "config", {})
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(message)
    answer: dict[str, Any] = await client.receive_json()
    return answer


@pytest.mark.parametrize(
    ("failure", "disabled_by", "state"),
    [
        pytest.param(None, None, ConfigEntryState.LOADED, id="loaded"),
        pytest.param(
            ConfigEntryNotReady, None, ConfigEntryState.SETUP_RETRY, id="setup_retry"
        ),
        pytest.param(
            None, ConfigEntryDisabler.USER, ConfigEntryState.NOT_LOADED, id="disabled"
        ),
    ],
)
async def test_device_removal_asks_entries_whose_setup_was_attempted(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    failure: type[ConfigEntryNotReady] | None,
    disabled_by: ConfigEntryDisabler | None,
    state: ConfigEntryState,
) -> None:
    """Test which entries the removal of a device by the user asks.

    Home Assistant learns that an entry removes devices at its first setup
    attempt: an entry whose setup never succeeded is asked, while an entry
    disabled since the start is refused by Home Assistant itself.
    """
    calls: list[str] = []

    async def remove_device(
        hass: HomeAssistant, entry: ConfigEntry, device: dr.DeviceEntry
    ) -> bool:
        """Accept the removal of every device."""
        calls.append(device.id)
        return True

    _integration(
        hass,
        setup=AsyncMock(return_value=None, side_effect=failure),
        remove_device=remove_device,
    )
    entry = _entry(hass, "own", disabled_by=disabled_by)
    assert await async_setup_component(hass, CONTRACT, {})
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={KEY}
    )

    answer = await _websocket_removal(
        hass,
        hass_ws_client,
        {"type": "config/device_registry/remove", "device_id": device.id},
    )

    assert entry.state is state
    assert answer["success"] is (asked := disabled_by is None)
    assert calls == ([device.id] if asked else [])
    assert (dr.async_get(hass).async_get(device.id) is None) is asked
    if not asked:
        assert answer["error"]["message"] == (
            "Config entry does not support device removal"
        )


async def test_deprecated_websocket_removal_warns(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that the former websocket removal of a device works and warns."""

    async def remove_device(
        hass: HomeAssistant, entry: ConfigEntry, device: dr.DeviceEntry
    ) -> bool:
        """Accept the removal of every device."""
        return True

    _integration(hass, remove_device=remove_device)
    entry = _entry(hass, "own")
    await hass.config_entries.async_setup(entry.entry_id)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={KEY}
    )

    answer = await _websocket_removal(
        hass,
        hass_ws_client,
        {
            "type": "config/device_registry/remove_config_entry",
            "config_entry_id": entry.entry_id,
            "device_id": device.id,
        },
    )

    assert answer["success"]
    assert dr.async_get(hass).async_get(device.id) is None
    assert (
        "The websocket command config/device_registry/remove_config_entry is "
        "deprecated and will be removed in Home Assistant 2027.9; use "
        "config/device_registry/remove instead"
    ) in caplog.text


async def test_entry_of_a_later_version_is_refused_before_its_setup(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test that Home Assistant refuses an entry of a later major version itself."""
    setup = AsyncMock(return_value=None)
    _integration(hass, setup=setup)
    entry = _entry(hass, "own", version=ContractFlow.VERSION + 1)

    await hass.config_entries.async_setup(entry.entry_id)

    assert entry.state is ConfigEntryState.MIGRATION_ERROR
    setup.assert_not_called()
    assert (
        "Config entry own for contract has version 2 which is higher than the "
        "current version 1"
    ) in caplog.text


def _stored_devices(hass_storage: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the devices the device registry wrote."""
    devices: list[dict[str, Any]] = (
        hass_storage.get("core.device_registry", {}).get("data", {}).get("devices", [])
    )
    return devices


def _stored_unique_ids(hass_storage: dict[str, Any]) -> list[str]:
    """Return the unique ids of the entities the entity registry wrote."""
    return [
        entity["unique_id"]
        for entity in hass_storage.get("core.entity_registry", {})
        .get("data", {})
        .get("entities", [])
    ]


@pytest.mark.parametrize(
    ("state", "delay"),
    [
        pytest.param(CoreState.running, 10, id="running"),
        pytest.param(CoreState.starting, 180, id="starting"),
    ],
)
async def test_registries_are_written_later_than_config_entries(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
    state: CoreState,
    delay: int,
) -> None:
    """Test the delays after which a change of an entry and of a device is written.

    Config entries are written a second after a change; the registries wait
    10 seconds, and 3 minutes while Home Assistant is not running yet.
    """
    entry = _entry(hass, "own")
    hass.set_state(state)
    hass.config_entries.async_update_entry(entry, title="Garden camera")
    dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={KEY}
    )

    await advance(hass, freezer, timedelta(seconds=1))
    assert [
        stored["title"]
        for stored in hass_storage["core.config_entries"]["data"]["entries"]
    ] == ["Garden camera"]
    await advance(hass, freezer, timedelta(seconds=delay - 2))
    assert _stored_devices(hass_storage) == []
    await advance(hass, freezer, timedelta(seconds=1))

    assert [device["identifiers"] for device in _stored_devices(hass_storage)] == [
        [list(KEY)]
    ]


async def test_registries_are_written_apart_each_pushed_back_by_its_changes(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that the device and entity registries are written by their own timers.

    A change of one registry moves its write to 10 seconds after it, and
    leaves the write of the other where it was.
    """
    entry = _entry(hass, "own")
    registry, entities = dr.async_get(hass), er.async_get(hass)
    device = registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={LINK}
    )
    item = entities.async_get_or_create(
        Platform.SENSOR,
        CONTRACT,
        "link_signal",
        config_entry=entry,
        device_id=device.id,
    )
    await advance(hass, freezer, timedelta(seconds=11))

    registry.async_update_device(device.id, new_identifiers={KEY})
    await advance(hass, freezer, timedelta(seconds=5))
    entities.async_update_entity(item.entity_id, new_unique_id="key_signal")
    await advance(hass, freezer, timedelta(seconds=6))
    assert [stored["identifiers"] for stored in _stored_devices(hass_storage)] == [
        [list(KEY)]
    ]
    assert _stored_unique_ids(hass_storage) == ["link_signal"]
    await advance(hass, freezer, timedelta(seconds=5))
    assert _stored_unique_ids(hass_storage) == ["key_signal"]
    registry.async_update_device(device.id, name_by_user="Garden camera")
    await advance(hass, freezer, timedelta(seconds=5))
    registry.async_update_device(device.id, new_identifiers={KEY, LINK})
    await advance(hass, freezer, timedelta(seconds=6))
    assert [stored["name_by_user"] for stored in _stored_devices(hass_storage)] == [
        None
    ]
    await advance(hass, freezer, timedelta(seconds=5))

    assert [
        (sorted(stored["identifiers"]), stored["name_by_user"])
        for stored in _stored_devices(hass_storage)
    ] == [(sorted([list(KEY), list(LINK)]), "Garden camera")]


async def test_deleted_entity_is_restored_then_renamed(hass: HomeAssistant) -> None:
    """Test a deleted entity brought to a new unique id.

    The deleted record keeps the entry, the entity_id, the registry id and
    the user settings, but no device. Restored, then renamed, the entity has
    them under its new unique id, and nothing is kept under the other one.
    """
    entry = _entry(hass, "own")
    entities = er.async_get(hass)
    item = entities.async_get_or_create(
        Platform.SWITCH,
        CONTRACT,
        "link_privacy",
        config_entry=entry,
        suggested_object_id="garden_privacy",
    )
    entities.async_update_entity(item.entity_id, name="Privacy")
    entities.async_remove(item.entity_id)
    record = entities.deleted_entities[(Platform.SWITCH, CONTRACT, "link_privacy")]
    assert (record.id, record.entity_id, record.config_entry_id, record.name) == (
        item.id,
        item.entity_id,
        entry.entry_id,
        "Privacy",
    )
    assert not hasattr(record, "device_id")

    restored = entities.async_get_or_create(
        Platform.SWITCH, CONTRACT, "link_privacy", config_entry=entry
    )
    renamed = entities.async_update_entity(
        restored.entity_id, new_unique_id="key_privacy"
    )

    assert (renamed.id, renamed.entity_id, renamed.unique_id, renamed.name) == (
        item.id,
        item.entity_id,
        "key_privacy",
        "Privacy",
    )
    assert not entities.deleted_entities


async def test_rename_checks_live_unique_ids_and_a_removal_replaces_a_record(
    hass: HomeAssistant,
) -> None:
    """Test the unique ids a rename may take and the record a removal replaces."""
    hub, own = _entry(hass, "hub"), _entry(hass, "own")
    entities = er.async_get(hass)
    deleted = entities.async_get_or_create(
        Platform.SWITCH, CONTRACT, "shared", config_entry=hub
    )
    entities.async_remove(deleted.entity_id)
    live, taken = (
        entities.async_get_or_create(
            Platform.SWITCH, CONTRACT, unique_id, config_entry=own
        )
        for unique_id in ("own_privacy", "taken")
    )

    with pytest.raises(ValueError, match="Unique id 'taken' is already in use by"):
        entities.async_update_entity(live.entity_id, new_unique_id=taken.unique_id)
    entities.async_update_entity(live.entity_id, new_unique_id="shared")
    assert entities.deleted_entities[(Platform.SWITCH, CONTRACT, "shared")].id == (
        deleted.id
    )
    entities.async_remove(live.entity_id)

    assert entities.deleted_entities[(Platform.SWITCH, CONTRACT, "shared")].id == (
        live.id
    )


async def test_deleted_entity_restored_by_another_entry_derives_its_disable_again(
    hass: HomeAssistant,
) -> None:
    """Test the entry and the disable of a deleted entity another entry restores.

    The user disable is kept, the one derived from a disabled entry is not.
    """
    source, target = _entry(hass, "source"), _entry(hass, "target")
    disabled = _entry(hass, "disabled", disabled_by=ConfigEntryDisabler.USER)
    entities = er.async_get(hass)
    by_user = entities.async_get_or_create(
        Platform.SENSOR,
        CONTRACT,
        "by_user",
        config_entry=source,
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    derived = entities.async_get_or_create(
        Platform.SENSOR, CONTRACT, "derived", config_entry=disabled
    )
    assert derived.disabled_by is er.RegistryEntryDisabler.CONFIG_ENTRY
    for item in (by_user, derived):
        entities.async_remove(item.entity_id)

    restored = {
        unique_id: entities.async_get_or_create(
            Platform.SENSOR, CONTRACT, unique_id, config_entry=target
        )
        for unique_id in ("by_user", "derived")
    }

    assert {
        unique_id: (item.id, item.config_entry_id, item.disabled_by)
        for unique_id, item in restored.items()
    } == {
        "by_user": (by_user.id, target.entry_id, er.RegistryEntryDisabler.USER),
        "derived": (derived.id, target.entry_id, None),
    }


async def test_device_removal_keeps_a_deleted_device_and_other_entries_entities(
    hass: HomeAssistant,
) -> None:
    """Test what the removal of a device removes, clears and keeps."""
    own, hub = _entry(hass, "own"), _entry(hass, "hub")
    registry, entities = dr.async_get(hass), er.async_get(hass)
    device = registry.async_get_or_create(
        config_entry_id=own.entry_id, identifiers={KEY}, connections={CONNECTION}
    )
    own_entity, hub_entity = (
        entities.async_get_or_create(
            Platform.SENSOR,
            CONTRACT,
            f"{entry.entry_id}_signal",
            config_entry=entry,
            device_id=device.id,
        )
        for entry in (own, hub)
    )

    registry.async_remove_device(device.id)

    assert entities.async_get(own_entity.entity_id) is None
    assert (kept := entities.async_get(hub_entity.entity_id)) is not None
    assert kept.device_id is None
    assert (
        registry.async_get_or_create(
            config_entry_id=own.entry_id, connections={CONNECTION}
        ).id
        == device.id
    )


async def test_deleted_device_of_the_entry_comes_back_before_an_orphan(
    hass: HomeAssistant,
) -> None:
    """Test the restoration of a deleted device of the target entry.

    It is preferred to an orphan of the domain holding the same key, keeps
    its id, area, labels and user name, and takes the keys passed in place
    of those it had. The orphan stays for another entry.
    """
    _integration(hass)
    own, hub, gone = (_entry(hass, name) for name in ("own", "hub", "gone"))
    registry = dr.async_get(hass)
    area = ar.async_get(hass).async_create("Garden")
    label = lr.async_get(hass).async_create("Outdoor")
    deleted = registry.async_get_or_create(
        config_entry_id=hub.entry_id, identifiers={KEY, LINK}, connections={CONNECTION}
    )
    registry.async_update_device(
        deleted.id,
        area_id=area.id,
        labels={label.label_id},
        name_by_user="Garden camera",
    )
    orphan = registry.async_get_or_create(
        config_entry_id=gone.entry_id, identifiers={KEY}, connections={CONNECTION}
    )
    registry.async_remove_device(deleted.id)
    await hass.config_entries.async_remove(gone.entry_id)

    restored = registry.async_get_or_create(
        config_entry_id=hub.entry_id, identifiers={KEY, HUB_KEY}
    )

    assert (
        restored.id,
        restored.identifiers,
        restored.connections,
        restored.area_id,
        restored.labels,
        restored.name_by_user,
    ) == (
        deleted.id,
        {KEY, HUB_KEY},
        set(),
        area.id,
        {label.label_id},
        "Garden camera",
    )
    assert (
        registry.async_get_or_create(config_entry_id=own.entry_id, identifiers={KEY}).id
        == orphan.id
    )


@pytest.mark.parametrize(
    ("write", "form"),
    [
        pytest.param("create", "identifiers", id="create"),
        pytest.param("move", "identifiers", id="move"),
        pytest.param("update", "identifiers", id="update_identifiers"),
        pytest.param("update", "connections", id="update_connections"),
    ],
)
async def test_write_purges_the_deleted_devices_of_its_entry_holding_its_keys(
    hass: HomeAssistant, write: str, form: str
) -> None:
    """Test the deleted devices a write of a device deletes for good.

    A creation, a move and an update bringing a key delete the deleted
    devices of the entry the device ends in that hold it, and leave those
    of other entries and the orphans of the domain.
    """
    _integration(hass)
    target, other, third, gone = (
        _entry(hass, name) for name in ("target", "other", "third", "gone")
    )
    registry = dr.async_get(hass)
    key = KEY if form == "identifiers" else CONNECTION
    brought = {form: {key}}
    base = {(CONTRACT, "live")}
    deleted = {
        entry.entry_id: registry.async_get_or_create(
            config_entry_id=entry.entry_id, **brought
        ).id
        for entry in (target, other)
    }
    for device_id in deleted.values():
        registry.async_remove_device(device_id)
    orphan = registry.async_get_or_create(config_entry_id=gone.entry_id, **brought)
    live = registry.async_get_or_create(
        config_entry_id=(third if write == "move" else target).entry_id,
        identifiers=base | ({key} if write == "move" else set()),
    )
    await hass.config_entries.async_remove(gone.entry_id)

    if write == "create":
        registry.async_get_or_create(
            config_entry_id=target.entry_id, identifiers=base | {key}
        )
    elif write == "move":
        registry.async_update_device(live.id, new_config_entry_id=target.entry_id)
    else:
        registry.async_update_device(
            live.id,
            **{f"new_{form}": (base if form == "identifiers" else set()) | {key}},
        )

    assert (
        registry.async_get_or_create(config_entry_id=other.entry_id, **brought).id
        == deleted[other.entry_id]
    )
    assert (
        registry.async_get_or_create(config_entry_id=third.entry_id, **brought).id
        == orphan.id
    )
    registry.async_update_device(live.id, new_identifiers=base, new_connections=set())
    assert registry.async_get_or_create(
        config_entry_id=target.entry_id, **brought
    ).id not in (deleted[target.entry_id], orphan.id, live.id)


async def test_device_without_identifier_and_connection_is_refused(
    hass: HomeAssistant,
) -> None:
    """Test that a device keeps at least one identifier or connection."""
    entry = _entry(hass, "own")
    registry = dr.async_get(hass)
    device = registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={KEY}
    )

    with pytest.raises(HomeAssistantError):
        registry.async_update_device(device.id, new_identifiers=set())

    assert (kept := registry.async_get(device.id)) is not None
    assert kept.identifiers == {KEY}


async def test_store_refuses_a_file_of_a_later_major_version(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test that a file of a later major version raises, and stays as it is."""
    stored = {"version": 2, "minor_version": 1, "key": RECORD_KEY, "data": {}}
    hass_storage[RECORD_KEY] = {**stored}

    with pytest.raises(HomeAssistantError) as raised:
        await Store(hass, 1, RECORD_KEY).async_load()

    assert isinstance(raised.value, UnsupportedStorageVersionError)
    assert hass_storage[RECORD_KEY] == stored


@pytest.fixture(name="disk")
def disk_fixture(hass: HomeAssistant, tmp_path: Path) -> Generator[Path]:
    """Keep the stores of the test in files, under a configuration of its own.

    The suite keeps stores in memory through a subclass of the file storage
    of Home Assistant, which this fixture puts back. Return the storage
    directory.
    """
    files = next(
        kind
        for kind in storage._FileStoreIO.__mro__
        if kind.__module__ == storage.__name__
    )
    hass.config.config_dir = str(tmp_path)
    with patch.object(storage, "_FileStoreIO", files):
        yield tmp_path / storage.STORAGE_DIR


def _files(directory: Path) -> list[str]:
    """Return the names of the files of a directory."""
    return sorted(path.name for path in directory.iterdir())


async def test_store_moves_a_file_that_is_not_json_aside(
    hass: HomeAssistant, disk: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Test that a file that is not JSON is moved aside, reported and read as absent."""
    await hass.async_add_executor_job(partial(disk.mkdir, parents=True))
    await hass.async_add_executor_job(
        partial((disk / RECORD_KEY).write_text, "{not json", encoding="utf-8")
    )

    assert await Store(hass, 2, RECORD_KEY).async_load() is None

    files = await hass.async_add_executor_job(_files, disk)
    assert [name.startswith(f"{RECORD_KEY}.corrupt.") for name in files] == [True]
    assert [
        issue.severity
        for issue in ir.async_get(hass).issues.values()
        if issue.translation_key == "storage_corruption"
    ] == [ir.IssueSeverity.CRITICAL]
    assert [
        record.levelno
        for record in caplog.records
        if record.getMessage().startswith(
            f"Unrecoverable error decoding storage {RECORD_KEY}"
        )
    ] == [logging.ERROR]


async def test_failed_store_write_keeps_the_file(
    hass: HomeAssistant, disk: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Test that a failed write is reported, and that the file keeps what it had.

    Home Assistant 2027.1 raises the error, which the earlier versions only log.
    """
    record: Store[dict[str, Any]] = Store(hass, 2, RECORD_KEY)
    await record.async_save({"hubs": {}})

    with patch.object(
        storage._FileStoreIO,
        "async_write",
        side_effect=WriteError("No space left on device"),
    ):
        try:
            await record.async_save({"hubs": {"hub": {}}})
        except WriteError as err:
            report = f"Error writing config for {RECORD_KEY}: {err}"
        else:
            report = caplog.text

    assert f"Error writing config for {RECORD_KEY}: No space left on device" in report
    assert await Store(hass, 2, RECORD_KEY).async_load() == {"hubs": {}}


def _adapter(name: str, address: str, prefix: int, index: int) -> ifaddr.Adapter:
    """Return a network adapter with a single IPv4 address."""
    return ifaddr.Adapter(name, name, [ifaddr.IP(address, prefix, name)], index=index)


async def test_broadcast_addresses_of_the_default_adapter_only(
    hass: HomeAssistant,
) -> None:
    """Test the broadcast addresses and adapters with only the default one enabled."""
    adapters = await network.async_get_adapters(hass)

    assert await network.async_get_ipv4_broadcast_addresses(hass) == {
        IPv4Address("255.255.255.255")
    }
    assert [
        (adapter["name"], adapter["enabled"], adapter["default"], adapter["ipv4"])
        for adapter in adapters
    ] == [("eth0", True, True, [{"address": DEFAULT_ADDRESS, "network_prefix": 24}])]


async def test_broadcast_addresses_of_every_enabled_adapter(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test that every enabled adapter adds the broadcast address of its network."""
    hass_storage["core.network"] = {
        "version": 1,
        "minor_version": 1,
        "key": "core.network",
        "data": {"configured_adapters": ["eth0", "eth1"]},
    }
    with patch(
        "homeassistant.components.network.util.ifaddr.get_adapters",
        return_value=[
            _adapter("eth0", DEFAULT_ADDRESS, 24, 0),
            _adapter("eth1", "192.0.2.10", 25, 1),
            _adapter("eth2", "192.0.2.200", 25, 2),
        ],
    ):
        addresses = await network.async_get_ipv4_broadcast_addresses(hass)
        adapters = await network.async_get_adapters(hass)

    assert addresses == {
        IPv4Address("255.255.255.255"),
        IPv4Address("10.10.10.255"),
        IPv4Address("192.0.2.127"),
    }
    assert [(adapter["name"], adapter["enabled"]) for adapter in adapters] == [
        ("eth0", True),
        ("eth1", True),
        ("eth2", False),
    ]


async def _discover(hass: HomeAssistant, mac: str, host: str) -> ConfigFlowResult:
    """Start the flow of a product the integration found on the network."""
    return await hass.config_entries.flow.async_init(
        CONTRACT,
        context={"source": SOURCE_INTEGRATION_DISCOVERY},
        data={"mac": mac, CONF_HOST: host},
    )


async def test_discovery_flows_wait_for_the_start_and_are_not_repeated(
    hass: HomeAssistant,
) -> None:
    """Test the queue of the discovery flows and the flows of one product.

    A flow created while Home Assistant starts begins once it has started; a
    flow with the same source and data as one in progress is not started,
    and one for the same product with other data is aborted.
    """
    _integration(hass)
    hass.set_state(CoreState.starting)
    context = {"source": SOURCE_INTEGRATION_DISCOVERY}
    data = {"mac": MAC, CONF_HOST: HOST}
    discovery_flow.async_create_flow(hass, CONTRACT, context, data)
    await hass.async_block_till_done()
    assert hass.config_entries.flow.async_progress_by_handler(CONTRACT) == []

    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()
    discovery_flow.async_create_flow(hass, CONTRACT, context, data)
    await hass.async_block_till_done()
    result = await _discover(hass, MAC, NEW_HOST)

    assert [
        flow["context"]["unique_id"]
        for flow in hass.config_entries.flow.async_progress_by_handler(CONTRACT)
    ] == [MAC]
    assert (result["type"], result.get("reason")) == (
        FlowResultType.ABORT,
        "already_in_progress",
    )


@pytest.mark.parametrize("ignored", [False, True], ids=["setup_retry", "ignored"])
async def test_discovery_of_a_configured_product_updates_its_entry(
    hass: HomeAssistant, ignored: bool
) -> None:
    """Test the discovery of a product an entry, ignored or not, already has.

    The flow aborts after updating the host of the entry, and reloads it
    when it waits in setup retry.
    """

    async def fail(hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Fail the setup while the product is out of reach."""
        raise ConfigEntryNotReady

    _integration(hass, setup=fail)
    entry = _entry(
        hass,
        "own",
        unique_id=MAC,
        data={CONF_HOST: HOST},
        **({"source": SOURCE_IGNORE} if ignored else {}),
    )
    if not ignored:
        await hass.config_entries.async_setup(entry.entry_id)
        assert entry.state is ConfigEntryState.SETUP_RETRY

    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        result = await _discover(hass, MAC, NEW_HOST)

    assert (result["type"], result.get("reason")) == (
        FlowResultType.ABORT,
        "already_configured",
    )
    assert entry.data == {CONF_HOST: NEW_HOST}
    assert [call.args for call in reload.call_args_list] == (
        [] if ignored else [(entry.entry_id,)]
    )


async def test_coordinator_without_always_update_skips_unchanged_refreshes(
    hass: HomeAssistant,
) -> None:
    """Test that the listeners hear only the refreshes that change the data."""
    answers = iter([{"hubs": 1}, {"hubs": 1}, {"hubs": 2}])

    async def update() -> dict[str, int]:
        """Return the next answer of the device."""
        return next(answers)

    coordinator: DataUpdateCoordinator[dict[str, int]] = DataUpdateCoordinator(
        hass,
        logging.getLogger(__name__),
        config_entry=None,
        name=CONTRACT,
        update_method=update,
        always_update=False,
    )
    heard: list[dict[str, int]] = []
    unsubscribe = coordinator.async_add_listener(lambda: heard.append(coordinator.data))

    for _ in range(3):
        await coordinator.async_refresh()
    unsubscribe()

    assert heard == [{"hubs": 1}, {"hubs": 2}]
