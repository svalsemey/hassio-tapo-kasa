"""Tests of the base entity of the Tapo / Kasa integration.

The switch platform stands in for every platform: what is tested here is
what its entities inherit, on a camera reached directly, on a camera paired
with a hub, on the doorbells paired with a chime and on the lenses of a
dual-lens camera. Descriptions made up for a test exercise the parts of the
base that no switch of the integration uses.
"""

import asyncio
from collections.abc import Generator, Mapping
from dataclasses import replace
from datetime import timedelta
import importlib
import logging
from typing import Any, Final
from unittest.mock import Mock, patch

from aiohttp import ClientConnectionError
from custom_components.tapo_kasa import _PLATFORMS, switch
from custom_components.tapo_kasa.client import (
    LENSED_KINDS,
    JsonObject,
    TapoKasaDeviceInfo,
    TapoKasaDeviceKind,
    TapoKasaDialect,
    TapoKasaQuery,
    TapoKasaSnapshot,
    TapoKasaTriggerLog,
    TapoKasaTrvState,
    catalog,
)
from custom_components.tapo_kasa.const import DOMAIN, MANUFACTURER, SIGNAL_NEW_DEVICE
from custom_components.tapo_kasa.coordinator import (
    TapoKasaConfigEntry,
    TapoKasaCoordinator,
)
from custom_components.tapo_kasa.entity import (
    _HUB_LISTS,
    MEMBER,
    TapoKasaEntity,
    TapoKasaEntityDescription,
    TapoKasaEventEntityDescription,
    async_execute,
    async_track_entities,
    chime_doorbells,
    entity_unique_id,
    has_temperature_unit,
    integer,
    main_lens,
    measurement,
    presets,
    secondary_lenses,
    temperature_unit,
    unix_seconds,
    valve_states,
    whole_number,
)
from custom_components.tapo_kasa.number import NUMBERS
from custom_components.tapo_kasa.placement import build_device_info
from custom_components.tapo_kasa.products import NO_ENTRIES
from custom_components.tapo_kasa.sensor import SENSORS
from custom_components.tapo_kasa.switch import TapoKasaSwitchEntityDescription
from freezegun.api import FrozenDateTimeFactory
from hypothesis import given, strategies as st
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_FRIENDLY_NAME,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    Platform,
    UnitOfTemperature,
)
from homeassistant.core import Event, HomeAssistant, callback, is_callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.entity_component import DATA_INSTANCES

from .conftest import (
    ATTEMPTS,
    ENTITY_LOGGER,
    ENTRY_ID,
    GARDEN_APART,
    GENERAL_HUB,
    GIVEN_UP_RETRY,
    HUB_CAMERA_ID,
    HUB_FIXTURE,
    HUB_SENSOR_ID,
    NO_SUCH_METHOD,
    REFUSED,
    advance,
    async_add_own_entry,
    flow_sources,
    give_up,
    identifier_of,
    setup_integration,
    until_held,
)
from .fake_device import FakeCall, FakeDevice
from .strategies import DECODED_VALUES
from .wire_passthrough import PassthroughWire, WireStep

# Entities of the camera reached directly and of the camera paired with a hub.
PRIVACY_MODE: Final = "switch.living_room_camera_privacy_mode"
LED: Final = "switch.living_room_camera_led"
HUB_LED: Final = "switch.hallway_hub_led"
CHILD_LED: Final = "switch.garden_camera_led"

# Fixtures of a chime with two paired doorbells and of a dual-lens camera.
CHIME_FIXTURE: Final = "chime_d100c"
DUAL_LENS_FIXTURE: Final = "camera_c246d"

# Doorbells paired with the chime of the fixture, and one paired later, as
# the chime writes their MAC addresses.
FRONT_DOORBELL: Final = "02-00-00-00-D2-25"
BACK_DOORBELL: Final = "02-00-00-00-D2-30"
SIDE_DOORBELL: Final = "02-00-00-00-D2-40"

# The same addresses in the form Home Assistant identifies devices by, which
# the unique ids of the entities of each doorbell take.
FRONT_DOORBELL_ID: Final = "02:00:00:00:d2:25"
BACK_DOORBELL_ID: Final = "02:00:00:00:d2:30"
SIDE_DOORBELL_ID: Final = "02:00:00:00:d2:40"

# Switches of the chime for each of its doorbells, in pairing order.
FRONT_RING: Final = "switch.hallway_chime_doorbell_1_ring"
BACK_RING: Final = "switch.hallway_chime_doorbell_2_ring"
SIDE_RING: Final = "switch.hallway_chime_doorbell_3_ring"

# Delay after which a device that applies a setting late is read again.
LATE: Final = timedelta(seconds=5)

# Switch made up for a device that applies its setting late, written through a
# native verb.
LATE_SWITCH: Final = TapoKasaSwitchEntityDescription(
    key="native",
    query=catalog.LED,
    path=("led", "config", "enabled"),
    method="set",
    native=True,
    refresh_delay=LATE,
)

# Name of the task that reads the camera of the default fixture again after a
# write it applies late.
READ_AFTER_WRITE: Final = f"{DOMAIN} read after a write to Living room camera"

# Switch made up for each lens of a camera beyond the first, written under the
# number of its lens.
LENS_SWITCH: Final = TapoKasaSwitchEntityDescription(
    key="lens",
    query=catalog.LENSES,
    path=("system",),
    members_fn=secondary_lenses,
    method="setLensConfig",
    write_path=("system", MEMBER, "enabled"),
)

# Switch made up for a camera a hub lists apart, which shows a setting the
# hub lists the camera with.
HUB_STORAGE: Final = TapoKasaSwitchEntityDescription(
    key="hub_storage",
    query=catalog.GENERAL_ENTRY,
    path=("hub_storage_enabled",),
    on_value=True,
    method="setHubStorage",
)

# Identity of a camera made up for the tests of the member functions.
INFO: Final = TapoKasaDeviceInfo(
    device_id="0000000000000000000000000000000000000001",
    mac="",
    model="C246D",
    name="Test camera",
    device_type="SMART.IPCAMERA",
    kind=TapoKasaDeviceKind.CAMERA,
    dialect=TapoKasaDialect.CAMERA,
    hw_version=None,
    sw_version=None,
)

# Identity of a radiator valve paired with a hub, made up for the tests of
# the values of paired devices.
VALVE_INFO: Final = replace(
    INFO,
    device_id="0000000000000000000000000000000000000002",
    model="KE100",
    device_type="SMART.KASAENERGY",
    kind=TapoKasaDeviceKind.THERMOSTAT,
    dialect=TapoKasaDialect.SMART,
    parent_id=INFO.device_id,
    category="subg.trv",
    components={"temperature_correction": 1},
)


@pytest.fixture(name="platforms")
def platforms_fixture() -> list[Platform]:
    """Limit the integration to the platform that stands in for all of them."""
    return [Platform.SWITCH]


def _online(device: FakeDevice, online: bool) -> None:
    """Make a hub report the camera paired with it as reachable or not."""
    listing = device.responses["getChildDeviceList"]
    device.set(
        "getChildDeviceList",
        listing
        | {
            "child_device_list": [
                entry | {"online": online}
                if entry["device_id"] == HUB_CAMERA_ID
                else entry
                for entry in listing["child_device_list"]
            ]
        },
    )


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_device_info(
    device_registry: dr.DeviceRegistry, init_integration: TapoKasaConfigEntry
) -> None:
    """Test the registry devices of a hub and of the devices paired with it.

    The hub is known by its unique id and its MAC address, the camera it
    lists by the address the hub lists it with and its link under the hub,
    and the sensor by its link alone: what a sub-GHz device reports as its
    MAC address is no network address.
    """
    coordinators = init_integration.runtime_data.coordinators
    root, child, sensor = (
        coordinators[device_id].async_device_entry()
        for device_id in (
            init_integration.runtime_data.device.info.device_id,
            HUB_CAMERA_ID,
            HUB_SENSOR_ID,
        )
    )
    hub_key, _ = identifier_of(HUB_FIXTURE)
    camera_key, camera_link = identifier_of(HUB_FIXTURE, HUB_CAMERA_ID)
    _, sensor_link = identifier_of(HUB_FIXTURE, HUB_SENSOR_ID)

    assert root is not None
    assert root.identifiers == {(DOMAIN, hub_key)}
    assert root.connections == {(CONNECTION_NETWORK_MAC, hub_key)}
    assert (root.manufacturer, root.model, root.name, root.via_device_id) == (
        MANUFACTURER,
        "H200",
        "Hallway hub",
        None,
    )
    assert (root.hw_version, root.sw_version) == (
        "1.0",
        "1.3.6 Build 240829 Rel.71119n",
    )
    assert child is not None
    assert camera_key == "02:00:00:00:c4:20"
    assert child.identifiers == {(DOMAIN, camera_key), (DOMAIN, camera_link)}
    assert child.connections == {(CONNECTION_NETWORK_MAC, camera_key)}
    assert (child.model, child.name, child.via_device_id) == (
        "C420",
        "Garden camera",
        root.id,
    )
    assert sensor is not None
    assert sensor.identifiers == {(DOMAIN, sensor_link)}
    assert sensor.connections == set()
    assert (sensor.model, sensor.name, sensor.via_device_id) == (
        "T315",
        "Cellar sensor",
        root.id,
    )
    assert all(device.config_entry_id == ENTRY_ID for device in (root, child, sensor))


def test_build_device_info() -> None:
    """Test that the identity and the link of a device come only when given."""
    identifiers = {(DOMAIN, "02:00:00:00:c2:60")}
    connections = {(CONNECTION_NETWORK_MAC, "02:00:00:00:c2:60")}

    assert build_device_info(identifiers, connections, name="Porch") == DeviceInfo(
        identifiers=identifiers,
        connections=connections,
        manufacturer=MANUFACTURER,
        name="Porch",
    )
    assert build_device_info(
        identifiers, set(), name="Porch", info=INFO, via_device_id=None
    ) == DeviceInfo(
        identifiers=identifiers,
        connections=set(),
        manufacturer=MANUFACTURER,
        name="Porch",
        model="C246D",
        hw_version=None,
        sw_version=None,
        via_device_id=None,
    )


def test_member_id() -> None:
    """Test what the members of an entity give its unique id.

    Only a member known by the MAC address of a device is normalised, even
    when another member looks like an address.
    """
    doorbell = TapoKasaEntityDescription(
        key="doorbell", query=catalog.CHIME_ALARMS, members_fn=chime_doorbells
    )
    preset = TapoKasaEntityDescription(
        key="preset", query=catalog.PRESETS, members_fn=presets
    )

    assert doorbell.member_id(FRONT_DOORBELL) == FRONT_DOORBELL_ID
    assert doorbell.member_id(FRONT_DOORBELL_ID) == FRONT_DOORBELL_ID
    assert preset.member_id("02000000D225") == "02000000D225"


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_identity_of_the_coordinator(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    init_integration: TapoKasaConfigEntry,
) -> None:
    """Test that the entities of a device take the identifier of its coordinator.

    The coordinator finds the registry device and the repair issues of its
    device by the identifier it holds, so an entity that derived its own
    could end up on a device its coordinator does not manage.
    """
    coordinators = init_integration.runtime_data.coordinators.values()
    owners = {
        device.id: coordinator.identifier
        for coordinator in coordinators
        if (device := coordinator.async_device_entry()) is not None
    }
    assert len(owners) == len(coordinators)
    assert (entries := er.async_entries_for_config_entry(entity_registry, ENTRY_ID))
    assert all(
        entry.device_id in owners
        and entry.unique_id.startswith(f"{owners[entry.device_id]}_")
        for entry in entries
    )

    entities = hass.data[DATA_INSTANCES][SWITCH_DOMAIN].entities
    assert all(
        entity.device_info is None
        and entity.device_entry is not None
        and entity.device_entry.id == entity.registry_entry.device_id
        for entity in entities
    )

    child = _entity(hass, CHILD_LED)
    with patch.object(child.coordinator, "identifier", "elsewhere"):
        entity = switch.TapoKasaSwitch(child.coordinator, child.entity_description)
    assert entity.unique_id == f"elsewhere_{child.entity_description.key}"
    assert entity.device_info is None
    assert entity.device_entry == child.coordinator.async_device_entry()


async def test_entity_added_when_its_value_appears(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test that an entity is created, once, when the device starts reporting it."""
    reported = fake_device.responses["getLensMaskConfig"]
    fake_device.set("getLensMaskConfig", NO_SUCH_METHOD)
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(PRIVACY_MODE) is None
    assert hass.states.get(LED).state == STATE_ON

    fake_device.set("getLensMaskConfig", reported)
    await advance(hass, freezer)
    assert hass.states.get(PRIVACY_MODE).state == STATE_OFF

    entities = er.async_entries_for_config_entry(entity_registry, ENTRY_ID)
    await advance(hass, freezer)
    assert er.async_entries_for_config_entry(entity_registry, ENTRY_ID) == entities


@pytest.mark.usefixtures("init_integration")
async def test_unavailable_while_device_does_not_answer(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, camera_wire: PassthroughWire
) -> None:
    """Test that the entities follow a device that stops answering, then answers."""
    # A single failed refresh keeps the readings: the next one in a row makes
    # the entities unavailable.
    camera_wire.fail(*[ClientConnectionError()] * (2 * ATTEMPTS))
    await advance(hass, freezer)
    await advance(hass, freezer)
    assert hass.states.get(PRIVACY_MODE).state == STATE_UNAVAILABLE
    assert hass.states.get(LED).state == STATE_UNAVAILABLE

    await advance(hass, freezer)
    assert hass.states.get(PRIVACY_MODE).state == STATE_OFF
    assert hass.states.get(LED).state == STATE_ON


async def test_unavailable_while_value_is_not_reported(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: TapoKasaConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test that an entity whose read stops answering is the only one affected.

    The entity keeps the last value read while the device refuses the read,
    goes unavailable once the read is given up, and comes back with the
    retry that the device answers.
    """
    reported = fake_device.responses["getLedStatus"]
    fake_device.set("getLedStatus", NO_SUCH_METHOD)
    await advance(hass, freezer)
    assert hass.states.get(LED).state == STATE_ON

    await give_up(hass, freezer, init_integration.runtime_data.device, catalog.LED)
    assert hass.states.get(LED).state == STATE_UNAVAILABLE
    assert hass.states.get(PRIVACY_MODE).state == STATE_OFF
    assert er.async_get(hass).async_get(LED) is not None

    fake_device.set("getLedStatus", reported)
    await advance(hass, freezer)
    assert hass.states.get(LED).state == STATE_UNAVAILABLE
    await advance(hass, freezer, GIVEN_UP_RETRY)
    assert hass.states.get(LED).state == STATE_ON


@pytest.mark.usefixtures("init_integration")
async def test_write_refused(hass: HomeAssistant, fake_device: FakeDevice) -> None:
    """Test the translated error of a write the device refuses."""
    fake_device.set("setLensMaskConfig", REFUSED)

    with pytest.raises(HomeAssistantError) as raised:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: PRIVACY_MODE},
            blocking=True,
        )

    assert raised.value.translation_domain == DOMAIN
    assert raised.value.translation_key == "invalid_params"
    assert raised.value.translation_placeholders == {"method": "setLensMaskConfig"}
    assert hass.states.get(PRIVACY_MODE).state == STATE_OFF
    assert not flow_sources(hass)


async def test_write_with_refused_credentials(
    hass: HomeAssistant,
    init_integration: TapoKasaConfigEntry,
    camera_wire: PassthroughWire,
) -> None:
    """Test that a write the device no longer lets in asks for the credentials."""
    camera_wire.username = "other"
    camera_wire.expire()
    # A refresh that failed leaves no session, so the write opens one.
    init_integration.runtime_data.device.protocol.reset()

    with pytest.raises(HomeAssistantError) as raised:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: PRIVACY_MODE},
            blocking=True,
        )
    await hass.async_block_till_done()

    assert raised.value.translation_key == "invalid_auth"
    assert flow_sources(hass) == [SOURCE_REAUTH]


async def test_write_on_dropped_session_sent_again_once(
    hass: HomeAssistant,
    init_integration: TapoKasaConfigEntry,
    camera_wire: PassthroughWire,
    fake_device: FakeDevice,
) -> None:
    """Test a write the device refuses for a session it dropped.

    The device ran nothing, so the write is sent again once, on a new session,
    and goes through without any reauthentication.
    """
    (coordinator,) = init_integration.runtime_data.coordinators.values()
    camera_wire.expire()
    granted = camera_wire.granted

    await _switch(hass, SERVICE_TURN_ON, PRIVACY_MODE)

    assert camera_wire.granted == granted + 1
    assert [call.method for call in fake_device.writes()] == ["setLensMaskConfig"]
    assert not flow_sources(hass)
    assert coordinator.last_update_success
    assert coordinator.failures == 0


async def test_write_on_session_dropped_twice_not_sent_again(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: TapoKasaConfigEntry,
    camera_wire: PassthroughWire,
    fake_device: FakeDevice,
) -> None:
    """Test a write the device refuses for a lost session on both sessions.

    The write gets a single attempt of its own on a new session: once the
    device refuses that one as well, it fails with the refusal and is never
    sent a third time. The next refresh opens a new session and the write
    after it goes through.
    """
    (coordinator,) = init_integration.runtime_data.coordinators.values()
    dropped = (200, {"error_code": -40401})
    camera_wire.fail(dropped, dropped)
    granted, sent = camera_wire.granted, len(camera_wire.requests)

    with pytest.raises(HomeAssistantError) as raised:
        await _switch(hass, SERVICE_TURN_ON, PRIVACY_MODE)

    assert raised.value.translation_key == "method_refused"
    assert raised.value.translation_placeholders == {
        "method": "multipleRequest",
        "code": "-40401",
    }
    assert camera_wire.granted == granted + 1
    assert len(camera_wire.requests) == sent + 2
    assert not fake_device.writes()
    assert not flow_sources(hass)

    await advance(hass, freezer)
    assert coordinator.last_update_success
    assert coordinator.failures == 0
    assert hass.states.get(PRIVACY_MODE).state == STATE_OFF

    await _switch(hass, SERVICE_TURN_ON, PRIVACY_MODE)
    assert [call.method for call in fake_device.writes()] == ["setLensMaskConfig"]


@pytest.mark.parametrize("step", WireStep)
async def test_write_whose_login_is_crossed(
    hass: HomeAssistant,
    init_integration: TapoKasaConfigEntry,
    camera_wire: PassthroughWire,
    fake_device: FakeDevice,
    step: WireStep,
) -> None:
    """Test a write that loses its session to another client, whose login it then meets.

    The write uses its attempt on a new session up and fails without having
    been run, with the cause and without any reauthentication. The write
    after it logs in and goes through.
    """
    (coordinator,) = init_integration.runtime_data.coordinators.values()
    camera_wire.expire()
    camera_wire.cross(step)

    with pytest.raises(HomeAssistantError) as raised:
        await _switch(hass, SERVICE_TURN_ON, PRIVACY_MODE)
    await hass.async_block_till_done()

    assert raised.value.translation_domain == DOMAIN
    assert raised.value.translation_key == "login_crossed"
    assert raised.value.translation_placeholders == {}
    assert not fake_device.writes()
    assert not flow_sources(hass)

    await _switch(hass, SERVICE_TURN_ON, PRIVACY_MODE)
    assert [call.method for call in fake_device.writes()] == ["setLensMaskConfig"]
    assert coordinator.last_update_success
    assert coordinator.failures == 0


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_child_follows_reachability_reported_by_hub(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: TapoKasaConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a paired camera the hub loses, then finds again, between its reads."""
    child = init_integration.runtime_data.coordinators[HUB_CAMERA_ID]
    assert hass.states.get(CHILD_LED).state == STATE_ON

    _online(fake_device, False)
    await advance(hass, freezer)
    assert hass.states.get(CHILD_LED).state == STATE_UNAVAILABLE
    assert hass.states.get(HUB_LED).state == STATE_ON
    with pytest.raises(HomeAssistantError) as raised:
        await async_execute(child, child.device.async_call("setLedStatus"))
    assert raised.value.translation_key == "child_offline"
    assert not fake_device.children[HUB_CAMERA_ID].requests("setLedStatus")

    _online(fake_device, True)
    await advance(hass, freezer)
    assert hass.states.get(CHILD_LED).state == STATE_ON
    assert len(fake_device.children[HUB_CAMERA_ID].requests("getDeviceInfo")) == 1


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.usefixtures("init_integration")
async def test_child_follows_hub_that_does_not_answer(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    camera_wire: PassthroughWire,
    fake_device: FakeDevice,
) -> None:
    """Test a paired camera whose hub stops answering, then answers again.

    The camera follows its hub at once, without a read of its own.
    """
    child = fake_device.children[HUB_CAMERA_ID]
    camera_wire.fail(*[ClientConnectionError()] * 4)
    await advance(hass, freezer)
    assert hass.states.get(HUB_LED).state == STATE_UNAVAILABLE
    assert hass.states.get(CHILD_LED).state == STATE_UNAVAILABLE
    reads = len(child.requests("getDeviceInfo"))

    await advance(hass, freezer)
    assert hass.states.get(HUB_LED).state == STATE_ON
    assert hass.states.get(CHILD_LED).state == STATE_ON
    assert len(child.requests("getDeviceInfo")) == reads


@pytest.fixture(name="descriptions")
def descriptions_fixture() -> tuple[TapoKasaSwitchEntityDescription, ...]:
    """Return the switch descriptions of the test, those of the platform."""
    return switch.SWITCHES


@pytest.fixture(name="patched_descriptions", autouse=True)
def patched_descriptions_fixture(
    descriptions: tuple[TapoKasaSwitchEntityDescription, ...],
) -> Generator[None]:
    """Give the switch platform the descriptions of the test."""
    with patch.object(switch, "SWITCHES", descriptions):
        yield


def _entity(hass: HomeAssistant, entity_id: str) -> TapoKasaEntity:
    """Return the object of an entity of the switch platform."""
    entity = hass.data[DATA_INSTANCES][SWITCH_DOMAIN].get_entity(entity_id)
    assert isinstance(entity, TapoKasaEntity)
    return entity


def _entity_id(entity_registry: er.EntityRegistry, unique_id: str) -> str | None:
    """Return the entity id of a switch of the integration by its unique id."""
    return entity_registry.async_get_entity_id(SWITCH_DOMAIN, DOMAIN, unique_id)


def _snapshot(**values: Any) -> TapoKasaSnapshot:
    """Return a snapshot of the made-up camera holding some results."""
    return TapoKasaSnapshot(info=INFO, values=values)


def _ring_settings(_params: Any) -> JsonObject:
    """Return the ringtone settings a chime answers for any of its doorbells."""
    return {"type": "Doorbell Ring 1", "volume": "5", "duration": 10, "on_off": 1}


def _reads(device: FakeDevice) -> int:
    """Return how many times a camera was read so far."""
    return len(device.requests("getDeviceInfo"))


async def _switch(hass: HomeAssistant, service: str, entity_id: str) -> None:
    """Switch an entity on or off and wait for the outcome."""
    await hass.services.async_call(
        SWITCH_DOMAIN, service, {ATTR_ENTITY_ID: entity_id}, blocking=True
    )


@pytest.mark.parametrize(
    ("value", "number", "count"),
    [
        (12, 12, 12),
        ("12", 12, 12),
        ("-57", -57, None),
        ("+5", 5, 5),
        (-1, -1, None),
        ("9" * 18, int("9" * 18), int("9" * 18)),
        ("9" * 19, None, None),
        ("9" * 5000, None, None),
        ("1.5", None, None),
        (" 12", None, None),
        ("1_2", None, None),
        ("\u0663", None, None),
        ("", None, None),
        (True, None, None),
        (1.0, None, None),
        (None, None, None),
    ],
)
def test_whole_numbers(value: Any, number: int | None, count: int | None) -> None:
    """Test how a whole number the wire spells as a number or as digits is read."""
    assert integer(value) == number
    assert whole_number(value) == count


@pytest.mark.parametrize(
    ("value", "seconds"),
    [
        (1766239255, 1766239255),
        ("1766239255", 1766239255),
        (1, 1),
        (catalog.LATEST_TIMESTAMP, catalog.LATEST_TIMESTAMP),
        (str(catalog.LATEST_TIMESTAMP), catalog.LATEST_TIMESTAMP),
        (catalog.LATEST_TIMESTAMP + 1, None),
        ("9" * 18, None),
        (10**400, None),
        (0, None),
        ("0", None),
        ("", None),
        (-5, None),
        ("-5", None),
        (True, None),
        (1.5e9, None),
        (None, None),
    ],
)
def test_unix_seconds(value: Any, seconds: int | None) -> None:
    """Test which value a device reports is a time in Unix seconds."""
    assert unix_seconds(value) == seconds


@pytest.mark.parametrize(
    ("value", "measured"),
    [
        (21, 21),
        (-0.5, -0.5),
        (0, 0),
        (2**64 - 1, 2**64 - 1),
        (float("nan"), None),
        (float("inf"), None),
        (float("-inf"), None),
        (True, None),
        ("21", None),
        (None, None),
        ([21], None),
    ],
)
def test_measurement(value: Any, measured: float | None) -> None:
    """Test which JSON values are measurements."""
    assert measurement(value) == measured


@pytest.mark.parametrize(
    ("lenses", "lens"),
    [((), None), ((1,), None), ((1, 2), 1), ((2, 1), 1), ((2, 3), 2)],
)
def test_main_lens(lenses: tuple[int, ...], lens: int | None) -> None:
    """Test which lens the settings of a camera are written for."""
    assert main_lens(lenses) == lens


def test_member_functions() -> None:
    """Test the members listed by a chime, a multi-lens camera and a pan and tilt camera."""
    assert chime_doorbells(
        _snapshot(chime_alarms={FRONT_DOORBELL: {}, BACK_DOORBELL: {}})
    ) == {FRONT_DOORBELL: "1", BACK_DOORBELL: "2"}
    assert chime_doorbells(
        _snapshot(
            chime_pairs={"mac_list": [{}, FRONT_DOORBELL, BACK_DOORBELL]},
            chime_alarms={BACK_DOORBELL: {}},
        )
    ) == {BACK_DOORBELL: "3"}
    assert secondary_lenses(
        _snapshot(
            lenses={
                "system": {
                    "chn_info": [
                        {"chn_info_1": {"chn_id": 1, "chn_alias": "Fixed lens"}},
                        "unexpected",
                        {"chn_id": "2"},
                        {
                            "chn_info_2": {
                                "chn_id": 2,
                                "chn_alias": "",
                                "chn_name": "Tele",
                            }
                        },
                        {"chn_id": 3},
                    ]
                }
            }
        )
    ) == {"2": "Tele", "3": "3"}
    assert secondary_lenses(
        _snapshot(lenses={"system": {"chn_info": [{"chn_id": 2}, {"chn_id": 1}]}})
    ) == {"2": "2"}
    assert secondary_lenses(
        _snapshot(lenses={"system": {"chn_info": [{"chn_id": 3}, {"chn_id": 2}]}})
    ) == {"2": "2"}
    assert presets(
        _snapshot(
            presets={
                "preset": {
                    "preset": {"id": ["1", "2", 3], "name": ["Door", "Window", "Gate"]}
                }
            }
        )
    ) == {"1": "Door", "2": "Window"}
    empty = _snapshot()
    assert chime_doorbells(empty) == {}
    assert secondary_lenses(empty) == {}
    assert presets(empty) == {}


@pytest.mark.usefixtures("init_integration")
async def test_write_refused_for_a_reason(
    hass: HomeAssistant, fake_device: FakeDevice
) -> None:
    """Test that a refusal whose code tells the reason is translated by it."""
    fake_device.set("setLensMaskConfig", -64324)

    with pytest.raises(HomeAssistantError) as raised:
        await _switch(hass, SERVICE_TURN_ON, PRIVACY_MODE)

    assert raised.value.translation_key == "privacy_mode_on"
    assert raised.value.translation_placeholders == {}


async def test_write_reloads_entry_when_login_scheme_changed(
    hass: HomeAssistant,
    init_integration: TapoKasaConfigEntry,
    camera_wire: PassthroughWire,
) -> None:
    """Test a write to a device whose firmware replaced the login scheme."""
    camera_wire.spake_only = True
    camera_wire.expire()
    init_integration.runtime_data.device.protocol.reset()

    with (
        patch.object(hass.config_entries, "async_schedule_reload") as reload,
        pytest.raises(HomeAssistantError) as raised,
    ):
        await _switch(hass, SERVICE_TURN_ON, PRIVACY_MODE)

    assert raised.value.translation_key == "unsupported_device"
    reload.assert_called_once_with(ENTRY_ID)
    assert not flow_sources(hass)


@pytest.mark.parametrize("fixture_name", [CHIME_FIXTURE])
async def test_entities_per_doorbell(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    init_integration: TapoKasaConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test the entities of each doorbell paired with a chime, as pairs change.

    Their unique ids take the MAC address of the doorbell in the form Home
    Assistant identifies devices by, and their writes the form the chime
    writes it in.
    """
    assert _entity_id(
        entity_registry,
        f"{init_integration.unique_id}_doorbell_ring_{FRONT_DOORBELL_ID}",
    ) == (FRONT_RING)
    assert _entity_id(
        entity_registry,
        f"{init_integration.unique_id}_doorbell_ring_{BACK_DOORBELL_ID}",
    ) == (BACK_RING)
    assert _entity(hass, BACK_RING).translation_placeholders == {"member": "2"}
    assert hass.states.get(BACK_RING).attributes[ATTR_FRIENDLY_NAME] == (
        "Hallway chime Doorbell 2 ring"
    )

    # The settings of a doorbell are read once the chime lists it, so a
    # change of the pairs shows after two reads.
    fake_device.set("get_pair_list", {"mac_list": [FRONT_DOORBELL]})
    await advance(hass, freezer)
    await advance(hass, freezer)
    assert hass.states.get(FRONT_RING).state == STATE_ON
    assert hass.states.get(BACK_RING).state == STATE_UNAVAILABLE

    fake_device.set(
        "get_pair_list", {"mac_list": [FRONT_DOORBELL, BACK_DOORBELL, SIDE_DOORBELL]}
    )
    fake_device.set("get_chime_alarm_configure", _ring_settings)
    await advance(hass, freezer)
    await advance(hass, freezer)
    assert hass.states.get(BACK_RING).state == STATE_ON
    assert hass.states.get(SIDE_RING).state == STATE_ON
    assert _entity(hass, SIDE_RING).unique_id == (
        f"{init_integration.unique_id}_doorbell_ring_{SIDE_DOORBELL_ID}"
    )

    entities = er.async_entries_for_config_entry(entity_registry, ENTRY_ID)
    await advance(hass, freezer)
    assert er.async_entries_for_config_entry(entity_registry, ENTRY_ID) == entities
    # The LED, the automatic updates and the ring of each doorbell.
    assert len(entities) == 5

    await _switch(hass, SERVICE_TURN_OFF, SIDE_RING)
    assert fake_device.requests("set_chime_alarm_configure") == [
        FakeCall("set_chime_alarm_configure", {"mac": SIDE_DOORBELL, "on_off": 0})
    ]


@pytest.mark.parametrize("fixture_name", [CHIME_FIXTURE])
async def test_doorbell_registered_as_written_stays(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a registered unique id holding the address as the chime writes it stays.

    The entity of the doorbell takes its unique id in the form Home
    Assistant identifies devices by, beside the registered one, which
    nothing renames.
    """
    mock_config_entry.add_to_hass(hass)
    written = entity_registry.async_get_or_create(
        Platform.SWITCH,
        DOMAIN,
        f"{mock_config_entry.unique_id}_doorbell_ring_{FRONT_DOORBELL}",
        config_entry=mock_config_entry,
        suggested_object_id="front_ring_as_written",
    )

    await hass.config_entries.async_setup(ENTRY_ID)
    await hass.async_block_till_done()

    assert entity_registry.async_get(written.entity_id).unique_id == written.unique_id
    assert (
        _entity_id(
            entity_registry,
            f"{mock_config_entry.unique_id}_doorbell_ring_{FRONT_DOORBELL_ID}",
        )
        == FRONT_RING
    )
    assert hass.states.get(FRONT_RING).state == STATE_ON


@pytest.mark.parametrize("fixture_name", [DUAL_LENS_FIXTURE])
@pytest.mark.parametrize("descriptions", [(LENS_SWITCH,)])
async def test_entities_per_lens(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    init_integration: TapoKasaConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test the entities of each lens of a dual-lens camera beyond the first."""
    assert _entity_id(entity_registry, f"{init_integration.unique_id}_lens_1") is None
    assert (
        moving := _entity_id(entity_registry, f"{init_integration.unique_id}_lens_2")
    ) is not None
    assert _entity(hass, moving).translation_placeholders == {"member": "Moving lens"}
    assert hass.states.get(moving).state == STATE_OFF

    fake_device.set("setLensConfig", {})
    await _switch(hass, SERVICE_TURN_ON, moving)
    assert fake_device.requests("setLensConfig") == [
        FakeCall("setLensConfig", {"system": {"2": {"enabled": "on"}}})
    ]

    fixed, _ = (lenses := fake_device.responses["getAllChnInfo"])["system"]["chn_info"]
    fake_device.set(
        "getAllChnInfo", lenses | {"system": {"chn_info": [fixed, {"chn_id": 3}]}}
    )
    await advance(hass, freezer)
    assert hass.states.get(moving).state == STATE_UNAVAILABLE
    assert (
        third := _entity_id(entity_registry, f"{init_integration.unique_id}_lens_3")
    ) is not None
    assert _entity(hass, third).translation_placeholders == {"member": "3"}
    assert hass.states.get(third).state == STATE_OFF


@pytest.mark.parametrize(
    "descriptions",
    [
        (
            replace(
                LENS_SWITCH,
                key="gated",
                query=catalog.LED,
                path=("led",),
                members_fn=None,
                component="ptz",
            ),
            replace(
                LENS_SWITCH,
                key="gated_out",
                query=catalog.LED,
                path=("led",),
                members_fn=None,
                component="absent",
            ),
            TapoKasaSwitchEntityDescription(
                key="derived",
                query=catalog.LED,
                path=("led", "config", "enabled"),
                value_fn=str.upper,
                on_value="ON",
                method="setLedStatus",
            ),
        )
    ],
)
async def test_component_and_derived_value(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    init_integration: TapoKasaConfigEntry,
) -> None:
    """Test an entity gated on a component and one showing a derived value."""
    assert (
        _entity_id(entity_registry, f"{init_integration.unique_id}_gated") is not None
    )
    assert (
        _entity_id(entity_registry, f"{init_integration.unique_id}_gated_out") is None
    )
    derived = _entity_id(entity_registry, f"{init_integration.unique_id}_derived")
    assert hass.states.get(derived).state == STATE_ON
    assert _entity(hass, derived).translation_placeholders == {}


@pytest.mark.parametrize("descriptions", [(LATE_SWITCH,)])
async def test_native_write_read_again_later(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    init_integration: TapoKasaConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a write through a native verb to a device that applies it late."""
    entity_id = _entity_id(entity_registry, f"{init_integration.unique_id}_native")
    reads = _reads(fake_device)

    await _switch(hass, SERVICE_TURN_OFF, entity_id)
    await _switch(hass, SERVICE_TURN_ON, entity_id)
    assert fake_device.requests("set") == [
        FakeCall("set", {"led": {"config": {"enabled": "off"}}}),
        FakeCall("set", {"led": {"config": {"enabled": "on"}}}),
    ]
    assert _reads(fake_device) == reads + 2

    # The latest write decides when the device is read again, once.
    await advance(hass, freezer, LATE)
    assert _reads(fake_device) == reads + 3
    await advance(hass, freezer, LATE)
    assert _reads(fake_device) == reads + 3

    await _switch(hass, SERVICE_TURN_OFF, entity_id)
    assert await hass.config_entries.async_unload(ENTRY_ID)
    await advance(hass, freezer, LATE)
    assert _reads(fake_device) == reads + 4


@pytest.mark.parametrize("descriptions", [(LATE_SWITCH,)])
async def test_unload_while_read_after_write_waits(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    init_integration: TapoKasaConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test an unload while the device has not answered the read planned after a write.

    The read runs as a named task of the entry, which the unload cancels:
    the device never answers it, even once it would.
    """
    await _switch(
        hass,
        SERVICE_TURN_OFF,
        _entity_id(entity_registry, f"{init_integration.unique_id}_native"),
    )
    reads = _reads(fake_device)
    gate = fake_device.gate("getDeviceInfo")

    freezer.tick(LATE)
    async_fire_time_changed(hass)
    await until_held(fake_device)
    assert [task for task in asyncio.all_tasks() if task.get_name() == READ_AFTER_WRITE]

    assert await hass.config_entries.async_unload(ENTRY_ID)
    gate.set()
    await hass.async_block_till_done()

    assert not [
        task for task in asyncio.all_tasks() if task.get_name() == READ_AFTER_WRITE
    ]
    assert _reads(fake_device) == reads


@pytest.mark.parametrize(
    "descriptions",
    [
        (
            TapoKasaSwitchEntityDescription(
                key="unread",
                query=catalog.LED,
                path=("led", "config", "enabled"),
                method="setLedStatus",
                refresh=False,
            ),
        )
    ],
)
async def test_write_without_read(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    init_integration: TapoKasaConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test a write that changes nothing the device reports."""
    reads = _reads(fake_device)

    await _switch(
        hass,
        SERVICE_TURN_OFF,
        _entity_id(entity_registry, f"{init_integration.unique_id}_unread"),
    )

    assert fake_device.requests("setLedStatus") == [
        FakeCall("setLedStatus", {"led": {"config": {"enabled": "off"}}})
    ]
    assert _reads(fake_device) == reads


@pytest.mark.parametrize(
    ("value", "unit"),
    [
        ("celsius", UnitOfTemperature.CELSIUS),
        ("fahrenheit", UnitOfTemperature.FAHRENHEIT),
        ("kelvin", None),
        ("Celsius", None),
        (["celsius"], None),
        ({"celsius": 1}, None),
        (None, None),
    ],
)
def test_temperature_unit(value: Any, unit: str | None) -> None:
    """Test the unit of the temperatures of a paired device, None when unknown.

    The entities that need the unit tell whether it is known through the
    same reading.
    """
    snapshot = TapoKasaSnapshot(
        info=VALVE_INFO, values={catalog.CHILD_ENTRY.key: {"temp_unit": value}}
    )
    empty = TapoKasaSnapshot(info=VALVE_INFO, values={})

    assert temperature_unit(snapshot) == unit
    assert has_temperature_unit(snapshot) is (unit is not None)
    assert temperature_unit(empty) is None
    assert has_temperature_unit(empty) is False


def test_entities_in_the_unit_of_a_device_share_its_rule() -> None:
    """Test that the entities shown in the unit of a paired device need it alike.

    The set points and offsets of a valve and the temperatures of a sensor
    are available by one rule, so that none shows without the unit while
    another waits for it.
    """
    described = {
        description.key: description.available_fn
        for description in (*NUMBERS, *SENSORS)
        if description.unit_fn is temperature_unit
    }

    assert set(described) == {
        "maximum_temperature",
        "minimum_temperature",
        "temperature",
        "temperature_comfort_deviation",
        "temperature_offset",
    }
    assert set(described.values()) == {has_temperature_unit}


@given(DECODED_VALUES)
def test_temperature_unit_of_any_answer(value: Any) -> None:
    """Test that any value in place of the unit gives a unit or None, never an error."""
    snapshot = TapoKasaSnapshot(
        info=VALVE_INFO, values={catalog.CHILD_ENTRY.key: {"temp_unit": value}}
    )

    assert temperature_unit(snapshot) in {None, *UnitOfTemperature}


@pytest.mark.parametrize(
    ("value", "states", "logged"),
    [
        ([], frozenset(), []),
        (
            ["heating", "low_battery", "heating"],
            frozenset({TapoKasaTrvState.HEATING, TapoKasaTrvState.LOW_BATTERY}),
            [],
        ),
        (
            ["window_open", 3, None, {"heating": True}, "shutdown", "window_open"],
            frozenset({TapoKasaTrvState.SUMMER_MODE}),
            ["'window_open'", "3", "None", "{'heating': True}"],
        ),
        ("heating", None, []),
        ({"heating": True}, None, []),
        (None, None, []),
    ],
)
def test_valve_states(
    caplog: pytest.LogCaptureFixture,
    value: Any,
    states: frozenset[TapoKasaTrvState] | None,
    logged: list[str],
) -> None:
    """Test the states a radiator valve lists, each unknown one logged once.

    An unknown item is logged in a form that tells its type, and is not
    logged again when the same list is read again, as every entity of the
    valve reads it.
    """
    caplog.set_level(logging.DEBUG, logger=ENTITY_LOGGER)

    assert valve_states(value) == states
    assert valve_states(value) == states
    assert [
        record.getMessage() for record in caplog.records if record.name == ENTITY_LOGGER
    ] == [f"Unknown valve state reported, ignored: {shown}" for shown in logged]


@given(st.lists(st.sampled_from(TapoKasaTrvState) | DECODED_VALUES) | DECODED_VALUES)
def test_valve_states_of_any_answer(value: Any) -> None:
    """Test that any value in place of the states gives the known ones, or None."""
    states = valve_states(value)

    assert (states is None) is not isinstance(value, list)
    assert states is None or states == {
        state for state in value if state in TapoKasaTrvState
    }
    assert all(type(state) is TapoKasaTrvState for state in states or ())


def test_unit_of_a_description() -> None:
    """Test that a description tells a unit only through its function."""
    snapshot = TapoKasaSnapshot(
        info=VALVE_INFO,
        values={catalog.CHILD_ENTRY.key: {"temp_unit": "fahrenheit"}},
    )
    plain = TapoKasaEntityDescription(key="plain", query=catalog.CHILD_ENTRY)

    assert plain.unit(snapshot) is None
    assert (
        replace(plain, unit_fn=temperature_unit).unit(snapshot)
        == UnitOfTemperature.FAHRENHEIT
    )


@pytest.mark.parametrize(
    ("kinds", "component", "exists", "applies", "tested"),
    [
        (None, None, None, True, False),
        (frozenset({TapoKasaDeviceKind.THERMOSTAT}), None, True, True, True),
        (frozenset({TapoKasaDeviceKind.THERMOSTAT}), None, False, False, True),
        (frozenset({TapoKasaDeviceKind.BUTTON}), None, True, False, False),
        (
            frozenset({TapoKasaDeviceKind.BUTTON}),
            "temperature_correction",
            True,
            False,
            False,
        ),
        (None, "temperature_correction", True, True, True),
        (None, "boost_mode", True, False, False),
    ],
)
def test_applies(
    kinds: frozenset[TapoKasaDeviceKind] | None,
    component: str | None,
    exists: bool | None,
    applies: bool,
    tested: bool,
) -> None:
    """Test the capability tests of a description, in their order.

    The kinds come first, then the component, and the test of the
    description only runs for a device that passed both.
    """
    exists_fn = None if exists is None else Mock(return_value=exists)
    description = TapoKasaEntityDescription(
        key="gated",
        query=catalog.CHILD_ENTRY,
        kinds=kinds,
        component=component,
        exists_fn=exists_fn,
    )
    snapshot = TapoKasaSnapshot(info=VALVE_INFO, values={})

    assert description.applies(snapshot) is applies
    assert exists_fn is None or exists_fn.called is tested


def _rotation(log: TapoKasaTriggerLog) -> str | None:
    """Return the event type of a rotation of a knob by its direction."""
    if (
        log.event != "rotation"
        or type(degrees := log.params.get("rotate_deg")) is not int
    ):
        return None
    return "rotate_clockwise" if degrees > 0 else "rotate_counterclockwise"


def _degrees(log: TapoKasaTriggerLog) -> Mapping[str, Any]:
    """Return the attributes of the event of an entry: the angle of a rotation."""
    return {"degrees": abs(log.params.get("rotate_deg", 0))}


# Event entity of a made-up button whose rotations depend on their direction.
BUTTON_EVENTS: Final = TapoKasaEventEntityDescription(
    key="button",
    query=catalog.CHILD_ENTRY,
    event_types=[
        "single_press",
        "double_press",
        "rotate_clockwise",
        "rotate_counterclockwise",
    ],
    event_map={"singleClick": "single_press", "doubleClick": "double_press"},
    event_fn=_rotation,
    attributes_fn=_degrees,
)


@pytest.mark.parametrize(
    ("event", "params", "event_type", "attributes"),
    [
        ("singleClick", {}, "single_press", {"degrees": 0}),
        ("doubleClick", {}, "double_press", {"degrees": 0}),
        ("rotation", {"rotate_deg": 30}, "rotate_clockwise", {"degrees": 30}),
        ("rotation", {"rotate_deg": -15}, "rotate_counterclockwise", {"degrees": 15}),
        ("rotation", {}, None, {"degrees": 0}),
        ("longPress", {}, None, {"degrees": 0}),
    ],
)
def test_event_description(
    event: str,
    params: JsonObject,
    event_type: str | None,
    attributes: Mapping[str, Any],
) -> None:
    """Test the event type and the attributes an entry of a trigger log fires."""
    log = TapoKasaTriggerLog(
        log_id=1, event=event, timestamp=1_798_000_000, params=params
    )

    assert BUTTON_EVENTS.event_type(log) == event_type
    assert BUTTON_EVENTS.attributes(log) == attributes
    assert event_type is None or event_type in (BUTTON_EVENTS.event_types or ())


def test_event_description_defaults() -> None:
    """Test an event description without a map nor functions, which fires nothing."""
    description = TapoKasaEventEntityDescription(
        key="silent", query=catalog.CHILD_ENTRY
    )
    log = TapoKasaTriggerLog(log_id=1, event="motion", timestamp=0)

    assert description.event_type(log) is None
    assert description.attributes(log) == {}
    assert description.component is None


@pytest.mark.parametrize(
    "descriptions",
    [
        (
            TapoKasaSwitchEntityDescription(
                key="for_hubs",
                query=catalog.LED,
                path=("led", "config", "enabled"),
                kinds=frozenset({TapoKasaDeviceKind.HUB}),
                method="setLedStatus",
            ),
            TapoKasaSwitchEntityDescription(
                key="for_cameras",
                query=catalog.LED,
                path=("led", "config", "enabled"),
                kinds=frozenset(
                    {TapoKasaDeviceKind.CAMERA, TapoKasaDeviceKind.DOORBELL}
                ),
                method="setLedStatus",
            ),
        )
    ],
)
async def test_kinds(
    entity_registry: er.EntityRegistry, init_integration: TapoKasaConfigEntry
) -> None:
    """Test that an entity is created only for the kinds of device it is meant for."""
    assert _entity_id(entity_registry, f"{init_integration.unique_id}_for_hubs") is None
    assert (
        _entity_id(entity_registry, f"{init_integration.unique_id}_for_cameras")
        is not None
    )


async def test_context_is_the_read_of_the_value(
    hass: HomeAssistant, init_integration: TapoKasaConfigEntry
) -> None:
    """Test that each entity tells its coordinator which read it needs."""
    coordinator = _entity(hass, LED).coordinator

    assert _entity(hass, LED).coordinator_context is catalog.LED
    assert _entity(hass, PRIVACY_MODE).coordinator_context is catalog.LENS_MASK
    assert {catalog.LED, catalog.LENS_MASK} <= set(coordinator.async_contexts())

    entity_registry = er.async_get(hass)
    entity_registry.async_update_entity(LED, disabled_by=er.RegistryEntryDisabler.USER)
    await hass.async_block_till_done()
    assert catalog.LED not in set(coordinator.async_contexts())


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_devices_paired_at_run_time(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    init_integration: TapoKasaConfigEntry,
) -> None:
    """Test that the entities follow the coordinators a hub announces.

    A coordinator the entry no longer holds is let go when the hub announces
    a change, and a new one gets the entities its device calls for once it
    placed its device, even those of a device that was paired before under
    the same identifier.
    """
    coordinators = init_integration.runtime_data.coordinators
    assert isinstance(coordinators, dict)
    root = coordinators[init_integration.runtime_data.device.info.device_id]
    signal = SIGNAL_NEW_DEVICE.format(ENTRY_ID)
    unpaired = coordinators.pop(HUB_CAMERA_ID)
    listeners = len(unpaired._listeners)

    async_dispatcher_send(hass, signal)
    assert len(unpaired._listeners) == listeners - 1

    assert (device := unpaired.async_device_entry()) is not None
    for entry in er.async_entries_for_device(entity_registry, device.id):
        entity_registry.async_remove(entry.entity_id)
    await hass.async_block_till_done()
    assert hass.states.get(CHILD_LED) is None
    assert not unpaired._listeners

    paired = TapoKasaCoordinator(
        hass, init_integration, unpaired.device, key=unpaired.identifier, hub=root
    )
    await paired.async_refresh()
    coordinators[HUB_CAMERA_ID] = paired
    # A coordinator adds its entities once it placed the device they are
    # attached to.
    async_dispatcher_send(hass, signal)
    await hass.async_block_till_done()
    assert hass.states.get(CHILD_LED) is None

    root._async_place(paired, NO_ENTRIES)
    paired.async_update_listeners()
    await hass.async_block_till_done()
    assert hass.states.get(CHILD_LED).state == STATE_ON
    assert hass.states.get(HUB_LED).state == STATE_ON

    # An announcement that changes nothing creates nothing twice.
    entities = er.async_entries_for_config_entry(entity_registry, ENTRY_ID)
    async_dispatcher_send(hass, signal)
    await advance(hass, freezer)
    assert er.async_entries_for_config_entry(entity_registry, ENTRY_ID) == entities

    assert await hass.config_entries.async_unload(ENTRY_ID)
    assert not paired._listeners
    assert not root._listeners
    async_dispatcher_send(hass, signal)


def test_tracking_runs_in_the_event_loop() -> None:
    """Test that the tracking of entities is marked safe for the event loop.

    The platforms call it from the event loop while they set up, and Home
    Assistant runs a function so marked there rather than in the executor.
    """
    assert is_callback(async_track_entities)


@pytest.mark.parametrize(
    ("identifier", "member", "unique_id"),
    [
        # The device reached directly, keyed by the unique id of its entry.
        ("02:00:00:00:a2:00", None, "02:00:00:00:a2:00_doorbell"),
        # A camera a hub lists, keyed by the address the hub lists it with.
        ("02:00:00:00:c4:20", None, "02:00:00:00:c4:20_doorbell"),
        # A device a hub lists by no address of its own, keyed by its link.
        (
            f"02:00:00:00:a2:00_{HUB_SENSOR_ID}",
            None,
            f"02:00:00:00:a2:00_{HUB_SENSOR_ID}_doorbell",
        ),
        # An entity of a member, which gives its address as Home Assistant
        # writes it.
        (
            "02:00:00:00:a2:00",
            FRONT_DOORBELL,
            f"02:00:00:00:a2:00_doorbell_{FRONT_DOORBELL_ID}",
        ),
    ],
)
def test_entity_unique_id(identifier: str, member: str | None, unique_id: str) -> None:
    """Test that the unique id of an entity starts with the key of its product."""
    description = TapoKasaEntityDescription(
        key="doorbell", query=catalog.CHIME_ALARMS, members_fn=chime_doorbells
    )

    assert (
        entity_unique_id(Mock(identifier=identifier), description, member) == unique_id
    )


def _platform_descriptions() -> Generator[tuple[str, list[TapoKasaEntityDescription]]]:
    """Yield the descriptions every platform module of the integration holds."""
    for platform in _PLATFORMS:
        module = importlib.import_module(f"custom_components.tapo_kasa.{platform}")
        yield (
            platform,
            [
                description
                for value in vars(module).values()
                for description in (value if isinstance(value, tuple) else (value,))
                if isinstance(description, TapoKasaEntityDescription)
            ],
        )


def test_hub_lists_share_no_unique_id() -> None:
    """Test that what a hub lists of a device shares no unique id with what the device reads.

    The keys of the descriptions a hub feeds from the list of the cameras it
    lists apart are not those of any other description of their platform,
    and the entry a hub lists a device with in its child list exists only
    for the sub-GHz devices, never for a camera or a doorbell: the entities
    a hub provides for a product another entry owns never take the unique
    id of an entity of that entry.
    """
    assert {query.key for query in _HUB_LISTS} == {
        catalog.CHILD_ENTRY.key,
        catalog.GENERAL_ENTRY.key,
    }
    assert catalog.CHILD_ENTRY.kinds is not None
    assert not catalog.CHILD_ENTRY.kinds & LENSED_KINDS
    for platform, descriptions in _platform_descriptions():
        assert descriptions, platform
        listed = {d.key for d in descriptions if d.query is catalog.GENERAL_ENTRY}
        read = {d.key for d in descriptions if d.query is not catalog.GENERAL_ENTRY}
        assert not listed & read, platform


def _held_snapshot(
    snapshot: TapoKasaSnapshot, query: TapoKasaQuery
) -> TapoKasaSnapshot:
    """Return a snapshot that also reports the status LED, as the device reports it."""
    return replace(
        snapshot,
        values={**snapshot.values, query.key: {"led": {"config": {"enabled": "on"}}}},
    )


@pytest.mark.parametrize("fixture_name", [GENERAL_HUB])
@pytest.mark.parametrize("descriptions", [(HUB_STORAGE, LATE_SWITCH)])
async def test_held_coordinator_adds_what_the_hub_lists(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test that a hub adds only what it lists of a camera that has an entry of its own.

    The entities are attached to the device of the camera, which its own
    entry owns, and come from the list of the hub alone, even when the
    snapshot of the coordinator of the hub reports another value.
    """
    own = await async_add_own_entry(
        hass, aioclient_mock, fake_device, GARDEN_APART, reachable=True
    )
    await setup_integration(hass, mock_config_entry)

    held = mock_config_entry.runtime_data.coordinators[GARDEN_APART]
    assert held.held
    assert held.owner == own.entry.entry_id
    assert (device := held.async_device_entry()) is not None
    assert device.config_entry_id == own.entry.entry_id

    def attached() -> dict[str, str]:
        """Return the unique ids of the switches of the camera, with their entry."""
        return {
            entity.unique_id: entity.config_entry_id
            for entity in er.async_entries_for_device(entity_registry, device.id)
        }

    assert attached() == {
        f"{held.identifier}_hub_storage": mock_config_entry.entry_id,
        f"{own.entry.unique_id}_native": own.entry.entry_id,
    }

    held.async_set_updated_data(_held_snapshot(held.data, catalog.LED))
    await hass.async_block_till_done()
    assert attached() == {
        f"{held.identifier}_hub_storage": mock_config_entry.entry_id,
        f"{own.entry.unique_id}_native": own.entry.entry_id,
    }


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_entities_wait_for_the_device_of_their_entry(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    init_integration: TapoKasaConfigEntry,
) -> None:
    """Test that a coordinator adds nothing on a device gone or of another entry.

    The entities it skips come once its device is back in the entry it
    provides them for.
    """
    coordinators = init_integration.runtime_data.coordinators
    assert isinstance(coordinators, dict)
    root = coordinators[init_integration.runtime_data.device.info.device_id]
    signal = SIGNAL_NEW_DEVICE.format(ENTRY_ID)
    unpaired = coordinators.pop(HUB_CAMERA_ID)
    async_dispatcher_send(hass, signal)
    assert (device := unpaired.async_device_entry()) is not None
    for entry in er.async_entries_for_device(entity_registry, device.id):
        entity_registry.async_remove(entry.entity_id)
    await hass.async_block_till_done()

    other = MockConfigEntry(domain="other")
    other.add_to_hass(hass)
    device_registry.async_update_device(device.id, new_config_entry_id=other.entry_id)
    paired = TapoKasaCoordinator(
        hass, init_integration, unpaired.device, key=unpaired.identifier, hub=root
    )
    paired.device_id = device.id
    await paired.async_refresh()
    coordinators[HUB_CAMERA_ID] = paired
    async_dispatcher_send(hass, signal)
    await hass.async_block_till_done()
    assert hass.states.get(CHILD_LED) is None

    device_registry.async_remove_device(device.id)
    paired.async_update_listeners()
    await hass.async_block_till_done()
    assert hass.states.get(CHILD_LED) is None

    root._async_place(paired, NO_ENTRIES)
    paired.async_update_listeners()
    await hass.async_block_till_done()
    assert hass.states.get(CHILD_LED).state == STATE_ON
    assert paired.async_device_entry() is not None
    assert entity_registry.async_get(CHILD_LED).device_id == paired.device_id


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.parametrize("deleted", [False, True], ids=["kept", "deleted"])
async def test_entity_of_a_coordinator_let_go_leaves(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    init_integration: TapoKasaConfigEntry,
    deleted: bool,
) -> None:
    """Test that an entity whose coordinator is let go while it is added leaves.

    Home Assistant announces the entity in the registry before it adds it,
    and the hub lets the camera go then. The registry entry stays for the
    coordinator that replaces it, whose entity keeps the entity id. When the
    device was deleted as well, the entity leaves no state behind, or that
    state would keep the entity id for good.
    """
    coordinators = init_integration.runtime_data.coordinators
    assert isinstance(coordinators, dict)
    camera = coordinators[HUB_CAMERA_ID]
    registered = entity_registry.async_get(CHILD_LED)
    assert registered is not None
    camera.async_drop()
    await hass.async_block_till_done()
    entity_registry.async_remove(CHILD_LED)
    root = coordinators[init_integration.runtime_data.device.info.device_id]
    replaced = coordinators[HUB_CAMERA_ID] = TapoKasaCoordinator(
        hass, init_integration, camera.device, key=camera.identifier, hub=root
    )
    root._async_place(replaced, NO_ENTRIES)
    await replaced.async_refresh()

    @callback
    def _async_let_go(event: Event[er.EventEntityRegistryUpdatedData]) -> None:
        """Let the coordinator go once its entity is registered."""
        if event.data["action"] == "create" and not replaced.dropped:
            hass.async_create_task(replaced.async_forget())
            if deleted:
                device_registry.async_remove_device(registered.device_id)

    unsubscribe = hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, _async_let_go)
    async_dispatcher_send(hass, SIGNAL_NEW_DEVICE.format(ENTRY_ID))
    await hass.async_block_till_done()
    unsubscribe()
    assert replaced.dropped
    assert (hass.states.get(CHILD_LED) is None) is deleted
    assert (entity_registry.async_get(CHILD_LED) is None) is deleted
