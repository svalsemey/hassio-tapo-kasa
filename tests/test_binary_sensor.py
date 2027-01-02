"""Tests of the binary sensor platform of the Tapo / Kasa integration.

The polled sensors follow the reads of the simulated devices. The detection
sensors follow the ONVIF events of the simulated camera, whose pulls are
held until the test releases them with the messages it chose, through the
helpers of the event manager tests.
"""

from collections.abc import Callable, Container
from datetime import timedelta
from functools import partial
from itertools import count
import logging
from typing import Any, Final
from unittest.mock import Mock, patch

from aiohttp import ClientConnectionError
from custom_components.tapo_kasa.binary_sensor import (
    BINARY_SENSORS,
    DETECTIONS,
    TapoKasaBinarySensor,
)
from custom_components.tapo_kasa.client import (
    JsonObject,
    TapoKasaDialect,
    TapoKasaLeakStatus,
    TapoKasaQuery,
    as_object,
    catalog,
)
from custom_components.tapo_kasa.const import (
    BATTERY_UPDATE_INTERVAL,
    HUB_UPDATE_INTERVAL,
)
from custom_components.tapo_kasa.switch import SWITCHES
from freezegun.api import FrozenDateTimeFactory
from hypothesis import given, strategies as st
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityCategory,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_call_later

from .conftest import (
    ATTEMPTS,
    DEFAULT_FIXTURE,
    ENTRY_ID,
    GENERAL_HUB,
    GIVE_UP_REFUSALS,
    HUB_FIXTURE,
    HUB_SENSOR_ID,
    NO_SUCH_METHOD,
    advance,
    fixtures_to_set_up,
    setup_integration,
    state_of,
)
from .fake_device import (
    GENERAL_FIXTURES,
    HUB_FIXTURES,
    LENSED_FIXTURES,
    SMART_FIXTURES,
    UNKNOWN_METHOD,
    FakeDevice,
    fixtures_with_child,
    general_entries,
)
from .platform_layers import assert_state_follows_device
from .strategies import DECODED_VALUES
from .test_events import MAIN_LENS, MOTION, MOTION_TOPIC, Pulls, motion, state_is, until
from .wire_onvif import OnvifWire, notification, zulu
from .wire_passthrough import PassthroughWire

pytestmark = pytest.mark.usefixtures("entity_registry_enabled_by_default")

# Prefix of the categories of the sub-GHz devices a hub pairs.
SUB_GHZ: Final = "subg"

# Cameras reached directly, which send their detections as ONVIF events: their
# setup waits for the first pull of the events.
ONVIF_FIXTURES: Final = frozenset(LENSED_FIXTURES).difference(HUB_FIXTURES)

# Fixtures of the devices without any binary sensor: those that send no
# detection, are neither a SMART hub, which reports states of its own, nor a
# SMART device that answers about its link to the vendor cloud, pair no
# sub-GHz device and list no camera apart from their child list.
WITHOUT_ENTITIES: Final = frozenset(fixtures_to_set_up()).difference(
    ONVIF_FIXTURES,
    (
        name
        for name in SMART_FIXTURES
        if name in HUB_FIXTURES
        or "get_connect_cloud_state" in FakeDevice.load(name).responses
    ),
    fixtures_with_child(SUB_GHZ),
    GENERAL_FIXTURES,
)

# Line crossing sensor of the simulated camera, whose end is never reported.
LINE_CROSSING: Final = "binary_sensor.living_room_camera_line_crossing"

# Person, vehicle and pet sensors of the simulated camera.
PERSON: Final = "binary_sensor.living_room_camera_person"
VEHICLE: Final = "binary_sensor.living_room_camera_vehicle"
PET: Final = "binary_sensor.living_room_camera_pet"

# Read of each detection with a switch -> the path of its position.
POSITIONS: Final = {
    description.query: description.position
    for description in DETECTIONS
    if description.position is not None
}

# Read of each detection with a switch -> its sensor on the simulated camera.
SWITCHED: Final = {
    catalog.MOTION_DETECTION: MOTION,
    catalog.PERSON_DETECTION: PERSON,
    catalog.VEHICLE_DETECTION: VEHICLE,
    catalog.PET_DETECTION: PET,
    catalog.TAMPER_DETECTION: "binary_sensor.living_room_camera_tamper",
    catalog.LINE_CROSSING_DETECTION: LINE_CROSSING,
}

# Camera with two lenses, and its tamper sensor.
DUAL_LENS: Final = "camera_c246d"
DUAL_LENS_TAMPER: Final = "binary_sensor.driveway_camera_tamper"

# Doorbell that detects packages, and its sensor of a package delivered.
DOORBELL: Final = "doorbell_d225"
PACKAGE_DELIVERY: Final = "binary_sensor.front_door_package_delivery"

# Instants of the camera clock: the synchronization of the subscription, the
# last instant a message marked Initialized only repeats a state at, and the
# instant of a later detection.
SYNCHRONIZED: Final = "2026-12-20T12:34:56Z"
RESENT_UNTIL: Final = "2026-12-20T12:35:01Z"
DETECTED_LATER: Final = "2026-12-20T12:35:02Z"

# Longest time the camera holds a pull before answering it empty, the time
# limit each pull asks for.
HELD: Final = 20

# Logger of the binary sensor platform.
BINARY_SENSOR_LOGGER: Final = "custom_components.tapo_kasa.binary_sensor"

# Refreshes within which a read the camera always refuses is given up.
MOST_REFRESHES: Final = 60

# Properties of one detection a sensor keeps while they detect.
PROPERTY_LIMIT: Final = 16

# Instant the tests of paired devices start at.
NOW: Final = "2025-12-20T14:00:00+00:00"

# Hub of the SMART vocabulary with one device of each kind it pairs, and its
# sensors.
SMART_HUB: Final = "hub_h100"
OVERHEATED: Final = "binary_sensor.hallway_hub_overheated"
HUB_CLOUD: Final = "binary_sensor.hallway_hub_cloud_connection"

# Devices paired with the SMART hub, and their sensors.
MOTION_ID: Final = "499F30543B78E71EFBB8DF3EF846EC961FA1034F"
MOTION_SENSOR: Final = "binary_sensor.hallway_motion"
MOTION_CLOUD: Final = "binary_sensor.hallway_motion_cloud_connection"
DOOR_ID: Final = "37E279D0509A9E70E675512520AF02A19BC59F89"
DOOR: Final = "binary_sensor.back_door"
LEAK_ID: Final = "BCFCF0EF317E5AB8A6F764F73A37338A5E1D01A1"
MOISTURE: Final = "binary_sensor.laundry_leak"
LEAK_ALARM: Final = "binary_sensor.laundry_leak_leak_alarm"
CLIMATE_ID: Final = "AA1A37E82DEA6B08E29A34136F519AD6AFEE3863"
TEMPERATURE_WARNING: Final = "binary_sensor.garage_climate_temperature_warning"
HUMIDITY_WARNING: Final = "binary_sensor.garage_climate_humidity_warning"
CLIMATE_BATTERY: Final = (
    "binary_sensor.garage_climate_battery_low",
    "sensor.garage_climate_battery",
)
BUTTON_ID: Final = "99AB37C7338780BBAC9AE2B39D1FE22D548CD2E6"
BUTTON_BATTERY_LOW: Final = "binary_sensor.bedside_button_battery_low"
DOUBLE_PRESS: Final = "binary_sensor.bedside_button_double_press_detection"
PORCH_ID: Final = "4D7A0CD210C36156AFC8A69287AEEC8EA76F1AE4"
PORCH_BATTERY_LOW: Final = "binary_sensor.porch_light_battery_low"
OFFICE_ID: Final = "CA3A378B34133FB9F54AEAA4179F955841EA9E57"
VALVE_ERROR: Final = "binary_sensor.office_radiator_valve_error"
SUMMER_MODE: Final = "binary_sensor.office_radiator_summer_mode"
EXTERNAL_SENSOR: Final = "binary_sensor.office_radiator_external_temperature_sensor"

# Sensors of the settings the hub that lists cameras apart from its child
# list keeps for the first camera it lists that way.
APART_SETTINGS: Final = {
    "hub_storage_enabled": "binary_sensor.garden_camera_recording_to_hub_storage",
    "plan_24h_record": "binary_sensor.garden_camera_continuous_recording",
    "wifi_backup_enabled": "binary_sensor.garden_camera_backup_wi_fi",
}

# Battery sensors of the temperature and humidity sensor paired with the hub
# of the camera vocabulary.
CELLAR_BATTERY: Final = (
    "binary_sensor.cellar_sensor_battery_low",
    "sensor.cellar_sensor_battery",
)

# Hub of radiator valves, whose valve with boost and hold modes reports them.
VALVE_HUB: Final = "hub_kh100"
BATHROOM_ID: Final = "89AB3720A22E6035199777DA819185107D58DDE0"
BOOST: Final = "binary_sensor.bathroom_radiator_boost"
HOLD: Final = "binary_sensor.bathroom_radiator_hold"

# Polled sensors only: the entry has no camera account, hence no events.
polled = pytest.mark.parametrize("stream_account", [False])

# Topics of the smart detections and of the tampering of Tapo cameras, and the
# second lens.
SMART_TOPIC: Final = "tns1:RuleEngine/TPSmartEventDetector/TPSmartEvent"
TAMPER_TOPIC: Final = "tns1:RuleEngine/CellMotionDetector/Tamper"
SECOND_LENS: Final = {"VideoSourceConfigurationToken": "vsconf_2"}


def smart_detection(
    item: str,
    value: str,
    *,
    operation: str = "Changed",
    time: str | None = "2026-12-20T12:35:00Z",
) -> str:
    """Return a smart detection message of the main lens, dated by the camera clock."""
    return notification(
        SMART_TOPIC, {item: value}, operation=operation, time=time, source=MAIN_LENS
    )


# Line crossing message of the main lens.
line_crossing: Final = partial(smart_detection, "IsLineCross")


def ruled(topic: str, item: str, value: str, rule: int) -> str:
    """Return a message of the main lens about one numbered rule."""
    return notification(topic, {item: value}, source={**MAIN_LENS, "Rule": f"R{rule}"})


@pytest.fixture(name="platforms")
def platforms_fixture() -> list[Platform]:
    """Limit the integration to the binary sensor platform."""
    return [Platform.BINARY_SENSOR]


@pytest.fixture(name="stream_account")
def stream_account_fixture() -> bool:
    """Give the entry the camera account, which ONVIF takes."""
    return True


def turn(device: FakeDevice, query: TapoKasaQuery, position: Any) -> None:
    """Make a camera answer that a detection is in a position."""
    module, section, setting = POSITIONS[query]
    sections = as_object(as_object(device.responses[query.method])[module])
    device.set(
        query.method,
        {module: sections | {section: sections[section] | {setting: position}}},
    )


def keep_position(device: FakeDevice, query: TapoKasaQuery) -> list[Any]:
    """Make a camera keep the positions of a detection it is written; return them."""
    module, section, setting = POSITIONS[query]
    written = []

    def store(params: Any) -> int:
        """Keep the position the camera is written."""
        written.append(position := params[module][section][setting])
        turn(device, query, position)
        return 0

    device.set(f"set{query.method.removeprefix('get')}", store)
    return written


async def _refresh(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Read the camera again, as its next refresh does."""
    coordinators = entry.runtime_data.coordinators
    await coordinators[next(iter(coordinators))].async_refresh()
    await hass.async_block_till_done()


async def _async_pulled(
    hass: HomeAssistant, onvif: OnvifWire, entry: MockConfigEntry
) -> Pulls:
    """Set an entry up, let a first pull succeed, then hold the next one."""
    pulls = Pulls(onvif)
    await setup_integration(hass, entry)
    await pulls.wait()
    await pulls.release()
    return pulls


@pytest.fixture(name="pulls")
async def pulls_fixture(
    hass: HomeAssistant,
    entity_registry_enabled_by_default: None,
    no_idle_pause: None,
    onvif: OnvifWire,
    fake_device: FakeDevice,
    mock_config_entry: MockConfigEntry,
) -> Pulls:
    """Set the entry up, let a first pull succeed, then hold the next one.

    The camera has every detection turned on.
    """
    for query in SWITCHED:
        turn(fake_device, query, "on")
    return await _async_pulled(hass, onvif, mock_config_entry)


@pytest.fixture(name="entities")
async def entities_fixture(
    hass: HomeAssistant,
    fixture_name: str,
    no_idle_pause: None,
    onvif: OnvifWire,
    mock_config_entry: MockConfigEntry,
) -> MockConfigEntry:
    """Set the entry up, past the first pull of a camera that sends detections."""
    if fixture_name in ONVIF_FIXTURES:
        await _async_pulled(hass, onvif, mock_config_entry)
    else:
        await setup_integration(hass, mock_config_entry)
    return mock_config_entry


def _value_fn(key: str) -> Callable[[Any], Any]:
    """Return the function that reads the state of a polled sensor."""
    description = next(item for item in BINARY_SENSORS if item.key == key)
    assert description.value_fn is not None
    return description.value_fn


async def _advance(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float
) -> None:
    """Move the time forward and run what was planned until then."""
    freezer.tick(seconds)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def _idle(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    onvif: OnvifWire,
    pulls: Pulls,
    seconds: int,
) -> None:
    """Let time pass while the camera has nothing to tell.

    The camera answers the pull it holds empty at the end of each step, a
    step lasting at most the time limit of the pull. Its clock moves on
    before, so that the token of the next request is dated by the same time.
    """
    while seconds > 0:
        step = min(seconds, HELD)
        onvif.now += timedelta(seconds=step)
        await _advance(hass, freezer, step)
        await pulls.release()
        seconds -= step


def _platform_logs(caplog: pytest.LogCaptureFixture) -> list[tuple[int, str]]:
    """Return the level and the message of each record the platform logged."""
    return [
        (record.levelno, record.getMessage())
        for record in caplog.records
        if record.name == BINARY_SENSOR_LOGGER
    ]


@pytest.mark.parametrize(
    "fixture_name", sorted(set(fixtures_to_set_up()) - WITHOUT_ENTITIES)
)
async def test_entities(
    hass: HomeAssistant,
    entities: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the sensors of the detections and of the states each device reports."""
    await snapshot_platform(hass, entity_registry, snapshot, entities.entry_id)


@pytest.mark.parametrize("fixture_name", sorted(WITHOUT_ENTITIES))
async def test_no_entities(
    hass: HomeAssistant, entities: MockConfigEntry, entity_registry: er.EntityRegistry
) -> None:
    """Test that a device without detections or reported states gets no sensor."""
    assert not er.async_entries_for_config_entry(entity_registry, entities.entry_id)
    assert not hass.states.async_entity_ids(Platform.BINARY_SENSOR)


@pytest.mark.usefixtures("freezer")
async def test_detection_and_end(hass: HomeAssistant, pulls: Pulls) -> None:
    """Test that a detection is on from its start to its end, on any lens."""
    await pulls.release(motion("true"))
    assert hass.states.get(MOTION).state == STATE_ON

    await pulls.release(
        notification(MOTION_TOPIC, {"IsMotion": "true"}, source=SECOND_LENS),
        motion("false"),
    )
    assert hass.states.get(MOTION).state == STATE_ON

    await pulls.release(
        notification(MOTION_TOPIC, {"IsMotion": "false"}, source=SECOND_LENS)
    )
    assert hass.states.get(MOTION).state == STATE_OFF


@pytest.mark.parametrize(
    ("operation", "time", "state"),
    [
        ("Initialized", None, STATE_ON),
        ("Initialized", SYNCHRONIZED, STATE_ON),
        ("Initialized", DETECTED_LATER, STATE_ON),
        ("Deleted", SYNCHRONIZED, STATE_OFF),
    ],
)
async def test_property_operations(
    hass: HomeAssistant, pulls: Pulls, operation: str, time: str | None, state: str
) -> None:
    """Test that the state resent by the camera is applied and a deleted one is off.

    A detection reported with its end shows the state the camera resends,
    however it is dated.
    """
    await pulls.release(motion("true", operation=operation, time=time))

    assert hass.states.get(MOTION).state == state


async def test_instantaneous_detection(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, pulls: Pulls
) -> None:
    """Test that a detection without a reported end turns off after a delay.

    The state resent at a subscription is no new detection, and a new
    detection restarts the delay.
    """
    await pulls.release(line_crossing("true", operation="Initialized"))
    assert hass.states.get(LINE_CROSSING).state == STATE_OFF

    await pulls.release(line_crossing("true"))
    assert hass.states.get(LINE_CROSSING).state == STATE_ON

    await _advance(hass, freezer, 20)
    await pulls.release(line_crossing("true"))
    await _advance(hass, freezer, 20)
    assert hass.states.get(LINE_CROSSING).state == STATE_ON

    await _advance(hass, freezer, 10)
    assert hass.states.get(LINE_CROSSING).state == STATE_OFF


@pytest.mark.parametrize(
    ("time", "state"),
    [
        (None, STATE_OFF),
        (SYNCHRONIZED, STATE_OFF),
        (RESENT_UNTIL, STATE_OFF),
        (DETECTED_LATER, STATE_ON),
    ],
)
@pytest.mark.parametrize(
    ("fixture_name", "entity_id", "item"),
    [
        (DEFAULT_FIXTURE, LINE_CROSSING, "IsLineCross"),
        (DOORBELL, PACKAGE_DELIVERY, "IsPackageDeliver"),
    ],
)
async def test_instantaneous_detection_marked_initialized(
    hass: HomeAssistant,
    pulls: Pulls,
    entity_id: str,
    item: str,
    time: str | None,
    state: str,
) -> None:
    """Test which detections marked Initialized turn an instantaneous sensor on.

    The camera synchronized the subscription at 12:34:56 by its clock. A
    message marked Initialized that is not dated, or dated within five
    seconds of that, only repeats a state, while a later one is a new
    detection, which some firmware marks that way.
    """
    await pulls.release(
        smart_detection(item, "true", operation="Initialized", time=time)
    )

    assert hass.states.get(entity_id).state == state


async def test_instantaneous_detection_renamed(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    pulls: Pulls,
) -> None:
    """Test that a detection still turns off after its delay under another entity ID."""
    renamed = "binary_sensor.entrance"
    await pulls.release(line_crossing("true"))

    entity_registry.async_update_entity(LINE_CROSSING, new_entity_id=renamed)
    await hass.async_block_till_done()
    assert hass.states.get(renamed).state == STATE_ON

    await _advance(hass, freezer, 30)
    assert hass.states.get(renamed).state == STATE_OFF


async def test_reported_end_of_instantaneous_detection(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, pulls: Pulls
) -> None:
    """Test that the end the camera reports turns the detection off at once."""
    await pulls.release(line_crossing("true"))
    assert hass.states.get(LINE_CROSSING).state == STATE_ON

    await pulls.release(line_crossing("false"))
    assert hass.states.get(LINE_CROSSING).state == STATE_OFF

    await pulls.release(line_crossing("true"))
    await _advance(hass, freezer, 30)
    assert hass.states.get(LINE_CROSSING).state == STATE_OFF


@pytest.mark.parametrize(
    ("entity_id", "item", "key"),
    [(VEHICLE, "IsVehicle", "vehicle"), (PET, "IsPet", "pet")],
)
async def test_detection_end_never_reported(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    pulls: Pulls,
    entity_id: str,
    item: str,
    key: str,
) -> None:
    """Test that a vehicle or a pet whose end never comes turns off after a minute.

    Each detection restarts the minute, and turning the detection off without
    its end is logged. The state the camera sends again at a renewal does not
    turn it on again, however long its answer takes.
    """
    caplog.set_level(logging.DEBUG, logger=BINARY_SENSOR_LOGGER)
    await pulls.release(smart_detection(item, "true"))
    assert hass.states.get(entity_id).state == STATE_ON

    await _idle(hass, freezer, onvif, pulls, 40)
    await pulls.release(smart_detection(item, "true"))
    await _idle(hass, freezer, onvif, pulls, 59)
    assert hass.states.get(entity_id).state == STATE_ON
    assert not _platform_logs(caplog)

    await _idle(hass, freezer, onvif, pulls, 1)
    assert hass.states.get(entity_id).state == STATE_OFF
    assert _platform_logs(caplog) == [
        (
            logging.DEBUG,
            f"Living room camera reported no end of detection {key}, turning it off",
        )
    ]

    for seconds in (0, 3):
        freezer.tick(seconds)
        onvif.now += timedelta(seconds=seconds)
        await pulls.release(
            smart_detection(item, "true", operation="Initialized", time=None)
        )
        assert hass.states.get(entity_id).state == STATE_OFF


@pytest.mark.parametrize("seconds", [0, 3])
@pytest.mark.parametrize(
    ("entity_id", "item"),
    [(VEHICLE, "IsVehicle"), (PET, "IsPet"), (LINE_CROSSING, "IsLineCross")],
)
async def test_detections_close_together_never_ended(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    onvif: OnvifWire,
    pulls: Pulls,
    entity_id: str,
    item: str,
    seconds: int,
) -> None:
    """Test that a renewal turns no sensor on, even after many detections.

    The camera tells several of them at pulls in a row, as one that repeats a
    detection does, but ends none, and sends the last one again at the renewal,
    whose answer the network may delay.
    """
    for _ in range(5):
        await pulls.release(smart_detection(item, "true"))
    assert hass.states.get(entity_id).state == STATE_ON
    await _idle(hass, freezer, onvif, pulls, 60)
    assert onvif.operations()[-1] == "Renew"
    assert hass.states.get(entity_id).state == STATE_OFF

    renewed = zulu(onvif.now)
    freezer.tick(seconds)
    onvif.now += timedelta(seconds=seconds)
    await pulls.release(
        smart_detection(item, "true", operation="Initialized", time=renewed)
    )
    assert hass.states.get(entity_id).state == STATE_OFF


@pytest.mark.parametrize(
    ("entity_id", "item"), [(VEHICLE, "IsVehicle"), (PET, "IsPet")]
)
async def test_reported_end_of_vehicle_or_pet(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    pulls: Pulls,
    entity_id: str,
    item: str,
) -> None:
    """Test that the end the camera reports turns a vehicle or a pet off at once.

    The minute after which the sensor turns off without an end is cancelled.
    """
    caplog.set_level(logging.DEBUG, logger=BINARY_SENSOR_LOGGER)
    await pulls.release(smart_detection(item, "true"))
    await pulls.release(smart_detection(item, "false"))
    assert hass.states.get(entity_id).state == STATE_OFF

    await _idle(hass, freezer, onvif, pulls, 60)
    assert hass.states.get(entity_id).state == STATE_OFF
    assert not _platform_logs(caplog)


@pytest.mark.usefixtures("freezer")
@pytest.mark.parametrize("time", [SYNCHRONIZED, "2026-12-20T07:35:00Z", None])
async def test_vehicle_not_told_before(
    hass: HomeAssistant, pulls: Pulls, time: str | None
) -> None:
    """Test that a vehicle told for the first time is shown, whatever its date.

    A camera may send its states one by one, hence after the pull that makes
    the sensors available, or date its messages by another time zone.
    """
    for value, expected in (("true", STATE_ON), ("false", STATE_OFF)) * 2:
        await pulls.release(
            smart_detection("IsVehicle", value, operation="Initialized", time=time)
        )
        assert hass.states.get(VEHICLE).state == expected


async def test_vehicle_repeated_through_a_renewal(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    onvif: OnvifWire,
    pulls: Pulls,
) -> None:
    """Test that a vehicle the camera repeats restarts the minute after a renewal.

    Only the first message that follows may be a state sent again.
    """
    await _idle(hass, freezer, onvif, pulls, 58)
    for _ in range(4):
        onvif.now += timedelta(seconds=1)
        await _advance(hass, freezer, 1)
        await pulls.release(
            smart_detection(
                "IsVehicle", "true", operation="Initialized", time=zulu(onvif.now)
            )
        )
    assert onvif.operations()[-5:] == [
        "PullMessages",
        "PullMessages",
        "Renew",
        "PullMessages",
        "PullMessages",
    ]

    await _idle(hass, freezer, onvif, pulls, 59)
    assert hass.states.get(VEHICLE).state == STATE_ON

    await _idle(hass, freezer, onvif, pulls, 1)
    assert hass.states.get(VEHICLE).state == STATE_OFF


async def test_vehicle_sent_again_at_a_subscription(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    onvif: OnvifWire,
    pulls: Pulls,
) -> None:
    """Test that a vehicle still there is shown again with a new subscription."""
    await pulls.release(smart_detection("IsVehicle", "true"))
    await pulls.expire()
    await until(partial(state_is, hass, VEHICLE, STATE_UNAVAILABLE))
    await _advance(hass, freezer, 10)
    await pulls.wait()

    await pulls.release(smart_detection("IsVehicle", "true", operation="Initialized"))
    assert hass.states.get(VEHICLE).state == STATE_ON

    await _idle(hass, freezer, onvif, pulls, 60)
    assert hass.states.get(VEHICLE).state == STATE_OFF


async def test_person_until_reported_end(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    onvif: OnvifWire,
    pulls: Pulls,
) -> None:
    """Test that a person stays detected until the camera reports the end."""
    await pulls.release(smart_detection("IsPeople", "true"))
    await _idle(hass, freezer, onvif, pulls, 120)
    assert hass.states.get(PERSON).state == STATE_ON

    await pulls.release(smart_detection("IsPeople", "false"))
    assert hass.states.get(PERSON).state == STATE_OFF


async def test_detections_forgotten_without_subscription(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    onvif: OnvifWire,
    pulls: Pulls,
) -> None:
    """Test that the sensors are unavailable while the subscription is lost.

    Their detections are forgotten, and the delay of a detection without a
    reported end is cancelled.
    """
    await pulls.release(motion("true"), line_crossing("true"))
    await pulls.expire()
    await until(partial(state_is, hass, MOTION, STATE_UNAVAILABLE))
    assert hass.states.get(LINE_CROSSING).state == STATE_UNAVAILABLE

    await _advance(hass, freezer, 10)
    await pulls.wait()
    assert hass.states.get(MOTION).state == STATE_UNAVAILABLE

    await pulls.release()
    assert hass.states.get(MOTION).state == STATE_OFF
    assert hass.states.get(LINE_CROSSING).state == STATE_OFF


@pytest.mark.parametrize(
    "platforms", [[Platform.BINARY_SENSOR, Platform.SWITCH]], ids=["with_switches"]
)
@pytest.mark.parametrize(
    ("query", "entity_id"),
    [pytest.param(*item, id=item[0].key) for item in SWITCHED.items()],
)
async def test_follows_its_switch(
    hass: HomeAssistant,
    fake_device: FakeDevice,
    pulls: Pulls,
    mock_config_entry: MockConfigEntry,
    query: TapoKasaQuery,
    entity_id: str,
) -> None:
    """Test that a detection is unknown from the moment its switch is turned off.

    It stays available, since its events are still received, and is followed
    again as soon as the switch is turned on, without a reload of the entry.
    """
    runtime_data = mock_config_entry.runtime_data
    others = {*SWITCHED.values()} - {entity_id}
    positions = keep_position(fake_device, query)
    assert hass.states.get(entity_id).state == STATE_OFF

    for service, written, state in (
        (SERVICE_TURN_OFF, "off", STATE_UNKNOWN),
        (SERVICE_TURN_ON, "on", STATE_OFF),
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            service,
            {ATTR_ENTITY_ID: f"switch.living_room_camera_{query.key}"},
            blocking=True,
        )
        assert positions[-1] == written
        assert hass.states.get(entity_id).state == state
        assert {hass.states.get(other).state for other in others} == {STATE_OFF}
    assert mock_config_entry.runtime_data is runtime_data


@pytest.mark.usefixtures("no_idle_pause")
@pytest.mark.parametrize(
    ("position", "state"),
    [
        ("on", STATE_OFF),
        ("off", STATE_UNKNOWN),
        (True, STATE_OFF),
        (False, STATE_UNKNOWN),
        ("auto", STATE_OFF),
        (0, STATE_OFF),
        (None, STATE_OFF),
    ],
)
async def test_only_a_position_read_as_off_counts(
    hass: HomeAssistant,
    onvif: OnvifWire,
    fake_device: FakeDevice,
    mock_config_entry: MockConfigEntry,
    position: str | float | None,
    state: str,
) -> None:
    """Test that a position the sensor cannot read hides no detection."""
    turn(fake_device, catalog.MOTION_DETECTION, position)
    await _async_pulled(hass, onvif, mock_config_entry)

    assert hass.states.get(MOTION).state == state


async def test_turned_off_while_detecting(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    fake_device: FakeDevice,
    pulls: Pulls,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a detection turned off while it detects is forgotten.

    Its end may never come: the sensor is off once the detection is turned
    on again, and the delay that ends the detection is cancelled.
    """
    caplog.set_level(logging.DEBUG, logger=BINARY_SENSOR_LOGGER)
    await pulls.release(motion("true"), smart_detection("IsVehicle", "true"))
    assert hass.states.get(MOTION).state == STATE_ON
    assert hass.states.get(VEHICLE).state == STATE_ON

    for position, state in (("off", STATE_UNKNOWN), ("on", STATE_OFF)):
        for query in (catalog.MOTION_DETECTION, catalog.VEHICLE_DETECTION):
            turn(fake_device, query, position)
        await _refresh(hass, mock_config_entry)
        assert hass.states.get(MOTION).state == state
        assert hass.states.get(VEHICLE).state == state
        await _idle(hass, freezer, onvif, pulls, 60)
        assert not _platform_logs(caplog)


@pytest.mark.parametrize(
    ("elapsed", "state"),
    [
        pytest.param(59, STATE_ON, id="turned_on_between_two_reads"),
        pytest.param(60, STATE_OFF, id="sent_before_it_was_turned_off"),
    ],
)
async def test_detection_received_while_turned_off(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    fake_device: FakeDevice,
    pulls: Pulls,
    mock_config_entry: MockConfigEntry,
    elapsed: int,
    state: str,
) -> None:
    """Test that a detection received while read as turned off stays hidden.

    It is shown until its end once the setting is read as on soon after, and
    forgotten when that comes too late, since its end may never come. One
    still going on is then shown when the camera sends its states again.
    """
    caplog.set_level(logging.DEBUG, logger=BINARY_SENSOR_LOGGER)
    turn(fake_device, catalog.MOTION_DETECTION, "off")
    await _refresh(hass, mock_config_entry)
    await pulls.release(motion("true"))
    await _idle(hass, freezer, onvif, pulls, elapsed)
    assert hass.states.get(MOTION).state == STATE_UNKNOWN

    turn(fake_device, catalog.MOTION_DETECTION, "on")
    await _refresh(hass, mock_config_entry)
    assert hass.states.get(MOTION).state == state
    await _idle(hass, freezer, onvif, pulls, 61)
    assert hass.states.get(MOTION).state == state
    assert not _platform_logs(caplog)

    await pulls.release(motion("true", operation="Initialized"))
    assert hass.states.get(MOTION).state == STATE_ON


@pytest.mark.parametrize(
    ("query", "item", "hidden", "shown"),
    [
        pytest.param(catalog.VEHICLE_DETECTION, "IsVehicle", 59, 1, id="vehicle"),
        pytest.param(
            catalog.LINE_CROSSING_DETECTION, "IsLineCross", 20, 10, id="line_crossing"
        ),
    ],
)
async def test_hidden_detection_keeps_its_delay(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    onvif: OnvifWire,
    fake_device: FakeDevice,
    pulls: Pulls,
    mock_config_entry: MockConfigEntry,
    query: TapoKasaQuery,
    item: str,
    hidden: int,
    shown: int,
) -> None:
    """Test that the delay of a detection runs while it is hidden.

    Once the setting is read as on, the detection is shown for what is left.
    """
    turn(fake_device, query, "off")
    await _refresh(hass, mock_config_entry)
    await pulls.release(smart_detection(item, "true"))
    await _idle(hass, freezer, onvif, pulls, hidden)
    assert hass.states.get(SWITCHED[query]).state == STATE_UNKNOWN

    turn(fake_device, query, "on")
    await _refresh(hass, mock_config_entry)
    assert hass.states.get(SWITCHED[query]).state == STATE_ON

    await _idle(hass, freezer, onvif, pulls, shown)
    assert hass.states.get(SWITCHED[query]).state == STATE_OFF


async def test_detection_received_while_the_camera_is_not_read(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    onvif: OnvifWire,
    fake_device: FakeDevice,
    pulls: Pulls,
    mock_config_entry: MockConfigEntry,
    camera_wire: PassthroughWire,
) -> None:
    """Test that a detection counts while the setting read as off may be outdated.

    The events of a camera arrive without the channel its settings are read
    through, and the detection may have been turned on meanwhile. One received
    long before stays hidden.
    """
    turn(fake_device, catalog.MOTION_DETECTION, "off")
    await _refresh(hass, mock_config_entry)
    await pulls.release(motion("true"))
    await _idle(hass, freezer, onvif, pulls, 61)
    camera_wire.fail(*[ClientConnectionError()] * (2 * ATTEMPTS))
    for _ in range(2):
        await _refresh(hass, mock_config_entry)
        assert hass.states.get(MOTION).state == STATE_UNKNOWN

    for value, state in (
        ("true", STATE_ON),
        ("false", STATE_UNKNOWN),
        ("true", STATE_ON),
    ):
        await pulls.release(motion(value))
        assert hass.states.get(MOTION).state == state

    await _refresh(hass, mock_config_entry)
    assert hass.states.get(MOTION).state == STATE_UNKNOWN


async def test_setting_no_longer_read(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    onvif: OnvifWire,
    fake_device: FakeDevice,
    pulls: Pulls,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a detection is followed again once its setting is given up.

    The camera no longer answers the setting last read as off, which hides
    the detection until the read is given up.
    """
    device = mock_config_entry.runtime_data.device
    turn(fake_device, catalog.MOTION_DETECTION, "off")
    await _refresh(hass, mock_config_entry)
    fake_device.set(catalog.MOTION_DETECTION.method, NO_SUCH_METHOD)
    for _ in range(MOST_REFRESHES):
        assert hass.states.get(MOTION).state == STATE_UNKNOWN
        await _idle(hass, freezer, onvif, pulls, 30)
        if device.snapshot.get(catalog.MOTION_DETECTION) is None:
            break
    assert device.snapshot.get(catalog.MOTION_DETECTION) is None
    assert hass.states.get(MOTION).state == STATE_OFF

    await pulls.release(motion("true"))
    assert hass.states.get(MOTION).state == STATE_ON


async def test_turned_off_without_subscription(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fake_device: FakeDevice,
    pulls: Pulls,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a detection turned off is unavailable while no event is received."""
    turn(fake_device, catalog.MOTION_DETECTION, "off")
    await _refresh(hass, mock_config_entry)
    await pulls.expire()
    await until(partial(state_is, hass, MOTION, STATE_UNAVAILABLE))

    await _advance(hass, freezer, 10)
    await pulls.wait()
    await pulls.release()
    assert hass.states.get(MOTION).state == STATE_UNKNOWN
    assert hass.states.get(PERSON).state == STATE_OFF


@pytest.mark.usefixtures("no_idle_pause")
@pytest.mark.parametrize(
    ("refused", "refreshes"),
    [
        pytest.param((), 0, id="lenses_listed"),
        pytest.param((0,), 0, id="listed_later"),
        pytest.param(range(1, 1000), MOST_REFRESHES, id="no_longer_listed"),
    ],
)
@pytest.mark.parametrize("fixture_name", [DUAL_LENS])
async def test_detection_of_the_second_lens(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    onvif: OnvifWire,
    fake_device: FakeDevice,
    mock_config_entry: MockConfigEntry,
    refused: Container[int],
    refreshes: int,
) -> None:
    """Test that a sensor shows the second lens while the main one is turned off.

    The camera may list its lenses at a refresh only, after it refused to at
    the connection, or no longer list them once connected.
    """
    reads = count()
    lenses = as_object(fake_device.responses[catalog.LENSES.method])
    fake_device.set(
        catalog.LENSES.method,
        lambda _params: NO_SUCH_METHOD if next(reads) in refused else lenses,
    )
    tampers = as_object(fake_device.responses[catalog.TAMPER_DETECTION.method])
    assert {
        lens: setting["enabled"]
        for lens, setting in tampers["tamper_detection"]["tamper_det_chn"].items()
    } == {"1": "off", "2": "on"}
    pulls = await _async_pulled(hass, onvif, mock_config_entry)
    await _idle(hass, freezer, onvif, pulls, 30 * refreshes)
    snapshot = mock_config_entry.runtime_data.device.snapshot
    assert (snapshot.get(catalog.LENSES) is None) is (refreshes > 0)
    assert hass.states.get(DUAL_LENS_TAMPER).state == STATE_OFF

    for value, state in (("true", STATE_ON), ("false", STATE_OFF)):
        await pulls.release(
            notification(TAMPER_TOPIC, {"IsTamper": value}, source=SECOND_LENS)
        )
        assert hass.states.get(DUAL_LENS_TAMPER).state == state


async def test_removed_sensor_cancels_its_delay(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    pulls: Pulls,
) -> None:
    """Test that a sensor removed while on cancels the delay that turns it off."""
    cancels: list[Mock] = []

    def _call_later(*args: object) -> Mock:
        """Plan the call as Home Assistant does, keeping a spy of its cancellation."""
        cancels.append(cancel := Mock(wraps=async_call_later(*args)))
        return cancel

    with patch(
        "custom_components.tapo_kasa.binary_sensor.async_call_later",
        side_effect=_call_later,
    ):
        await pulls.release(line_crossing("true"))
    assert [cancel.call_count for cancel in cancels] == [0]

    entity_registry.async_remove(LINE_CROSSING)
    await hass.async_block_till_done()
    await _advance(hass, freezer, 30)

    assert [cancel.call_count for cancel in cancels] == [1]
    assert hass.states.get(LINE_CROSSING) is None


@pytest.mark.usefixtures("freezer")
@pytest.mark.parametrize(
    ("entity_id", "key", "topic", "item"),
    [
        (MOTION, "motion", MOTION_TOPIC, "IsMotion"),
        (LINE_CROSSING, "line_crossing", SMART_TOPIC, "IsLineCross"),
    ],
)
async def test_detecting_properties_bounded(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    pulls: Pulls,
    entity_id: str,
    key: str,
    topic: str,
    item: str,
) -> None:
    """Test that a sensor keeps a bounded number of detecting properties.

    A property that ends frees its place, and one reported again moves to
    the end of the order. Beyond the limit, the property reported the
    longest ago is forgotten, which a warning tells once.
    """
    message = partial(ruled, topic, item)
    await pulls.release(*(message("true", rule) for rule in range(PROPERTY_LIMIT)))
    await pulls.release(
        message("false", 1), message("true", 0), message("true", PROPERTY_LIMIT)
    )
    assert not _platform_logs(caplog)

    await pulls.release(
        message("true", PROPERTY_LIMIT + 1), message("true", PROPERTY_LIMIT + 2)
    )
    assert _platform_logs(caplog) == [
        (
            logging.WARNING,
            f"Living room camera reports detection {key} by more than "
            f"{PROPERTY_LIMIT} properties at once, the oldest forgotten",
        )
    ]

    await pulls.release(
        *(message("false", rule) for rule in range(4, PROPERTY_LIMIT + 3))
    )
    assert hass.states.get(entity_id).state == STATE_ON

    await pulls.release(message("false", 0))
    assert hass.states.get(entity_id).state == STATE_OFF


@polled
@pytest.mark.freeze_time(NOW)
@pytest.mark.parametrize("fixture_name", [SMART_HUB, VALVE_HUB, HUB_FIXTURE])
async def test_polled_entities(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    init_integration: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the polled sensors of every kind of device, each created once.

    The reads relayed to paired devices start with their first refresh.
    """
    await advance(hass, freezer, BATTERY_UPDATE_INTERVAL)

    await snapshot_platform(hass, entity_registry, snapshot, init_integration.entry_id)
    assert "does not generate unique IDs" not in caplog.text


@polled
@pytest.mark.freeze_time(NOW)
@pytest.mark.parametrize("fixture_name", fixtures_to_set_up())
async def test_every_fixture(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that every device gets its sensors without a warning, each once."""
    await advance(hass, freezer, BATTERY_UPDATE_INTERVAL)

    assert not [
        record
        for record in caplog.records
        if record.levelno >= logging.WARNING
        and record.name.startswith(("custom_components", "homeassistant"))
    ]


def test_disabled_by_default() -> None:
    """Test which sensors wait for the user to enable them, whatever their read."""
    assert {
        (description.key, description.entity_registry_enabled_default)
        for description in BINARY_SENSORS
    } == {
        ("overheated", True),
        ("cloud_connection", True),
        ("battery_low", True),
        ("motion", True),
        ("contact", True),
        ("moisture", True),
        ("leak_alarm", False),
        ("temperature_warning", False),
        ("humidity_warning", False),
        ("double_press", False),
        ("valve_error", True),
        ("summer_mode", False),
        ("external_sensor", False),
        ("boost", False),
        ("hold", False),
        ("hub_recording", False),
        ("continuous_recording", False),
        ("backup_wifi", False),
    }
    assert {
        description.key
        for description in DETECTIONS
        if not description.entity_registry_enabled_default
    } == {"intrusion", "package_pickup"}


def test_follows_the_position_of_its_switch() -> None:
    """Test that the sensors of the detections with a switch are enabled by default.

    The sensor reads the position of the detection where the switch does.
    """
    detected = {description.query for description in DETECTIONS}
    assert (
        {
            description.query: description.path
            for description in SWITCHES
            if description.query in detected
        }
        == {
            description.query: description.position
            for description in DETECTIONS
            if description.entity_registry_enabled_default
            and description.query is not catalog.DEVICE_INFO
        }
        == POSITIONS
    )
    assert SWITCHED.keys() == POSITIONS.keys()


@polled
@pytest.mark.parametrize(
    ("reported", "state"),
    [
        (False, STATE_OFF),
        (True, STATE_ON),
        ("false", STATE_UNKNOWN),
        (0, STATE_UNKNOWN),
    ],
)
@pytest.mark.parametrize("fixture_name", [SMART_HUB])
async def test_overheated(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    reported: Any,
    state: str,
) -> None:
    """Test the overheating of a hub, which only a JSON boolean tells."""
    fake_device.set(
        "get_device_info",
        fake_device.responses["get_device_info"] | {"overheated": reported},
    )
    await setup_integration(hass, mock_config_entry)

    assert state_of(hass, OVERHEATED) == state


@polled
@pytest.mark.parametrize(
    ("status", "state"),
    [
        (0, STATE_ON),
        ("0", STATE_ON),
        (-1001, STATE_OFF),
        (2, STATE_OFF),
        (True, STATE_UNKNOWN),
        ("connected", STATE_UNKNOWN),
    ],
)
@pytest.mark.parametrize("fixture_name", [SMART_HUB])
async def test_cloud_connection(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    status: Any,
    state: str,
) -> None:
    """Test the connection of a hub and of a paired device to the vendor cloud."""
    fake_device.set("get_connect_cloud_state", {"status": status})
    fake_device.children[MOTION_ID].set("get_connect_cloud_state", {"status": status})
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(MOTION_CLOUD) is None

    await advance(hass, freezer, BATTERY_UPDATE_INTERVAL)
    assert state_of(hass, HUB_CLOUD) == state
    assert state_of(hass, MOTION_CLOUD) == state


@polled
@pytest.mark.parametrize("fixture_name", ["chime_d100c"])
async def test_chime_cloud_connection(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, fake_device: FakeDevice
) -> None:
    """Test the connection of a chime to the vendor cloud, with its component."""
    fake_device.set(
        "component_nego", {"component_list": [{"id": "cloud_connect", "ver_code": 1}]}
    )
    fake_device.set("get_connect_cloud_state", {"status": -1})
    await setup_integration(hass, mock_config_entry)

    assert state_of(hass, "binary_sensor.hallway_chime_cloud_connection") == STATE_OFF


@polled
@pytest.mark.parametrize("fixture_name", [SMART_HUB])
async def test_cloud_connection_given_up(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test that the connection of a hub that stops reporting it goes away."""
    fake_device.set("get_connect_cloud_state", UNKNOWN_METHOD[TapoKasaDialect.SMART])
    device = init_integration.runtime_data.device
    for _ in range(GIVE_UP_REFUSALS * 2):
        if (backoff := device.backoff.get(catalog.SMART_CLOUD.key)) is not None and (
            backoff.failures >= GIVE_UP_REFUSALS
        ):
            break
        await advance(hass, freezer, BATTERY_UPDATE_INTERVAL)
    assert state_of(hass, HUB_CLOUD) == STATE_UNAVAILABLE
    assert state_of(hass, OVERHEATED) == STATE_OFF


@polled
@pytest.mark.parametrize(
    ("changes", "state"),
    [
        ({"at_low_battery": True}, STATE_ON),
        ({"at_low_battery": False, "is_low": True}, STATE_OFF),
        ({"at_low_battery": "true", "is_low": True}, STATE_ON),
        ({"at_low_battery": None, "is_low": False}, STATE_OFF),
        ({"at_low_battery": 1}, STATE_UNKNOWN),
    ],
)
@pytest.mark.parametrize("fixture_name", [SMART_HUB])
async def test_battery_low(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    changes: JsonObject,
    state: str,
) -> None:
    """Test the low battery of a paired device, under either of its names."""
    fake_device.relist(BUTTON_ID, **changes)
    await setup_integration(hass, mock_config_entry)

    assert state_of(hass, BUTTON_BATTERY_LOW) == state
    assert state_of(hass, PORCH_BATTERY_LOW) == STATE_ON


@polled
@pytest.mark.parametrize("fixture_name", [SMART_HUB])
async def test_battery_low_needs_member(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, fake_device: FakeDevice
) -> None:
    """Test that a paired device that tells nothing of its battery gets no sensor."""
    fake_device.relist(BUTTON_ID, at_low_battery=None)
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(BUTTON_BATTERY_LOW) is None
    assert state_of(hass, PORCH_BATTERY_LOW) == STATE_ON


@polled
@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR, Platform.SENSOR]])
@pytest.mark.parametrize(
    ("fixture_name", "child_id", "entity_ids"),
    [
        (SMART_HUB, CLIMATE_ID, CLIMATE_BATTERY),
        (HUB_FIXTURE, HUB_SENSOR_ID, CELLAR_BATTERY),
    ],
)
async def test_battery_appearing_later(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    child_id: str,
    entity_ids: tuple[str, str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the battery of a paired device that its hub lists only after the setup.

    The next state poll of the hub creates the battery sensors, long before
    the paired device is read itself, and the polls after it create nothing
    more.
    """
    fake_device.relist(child_id, at_low_battery=None, battery_percentage=None)
    await setup_integration(hass, mock_config_entry)
    assert [hass.states.get(entity_id) for entity_id in entity_ids] == [None, None]

    fake_device.relist(child_id, at_low_battery=True, battery_percentage=55)
    await advance(hass, freezer, HUB_UPDATE_INTERVAL)
    assert [state_of(hass, entity_id) for entity_id in entity_ids] == [STATE_ON, "55"]

    entities = er.async_entries_for_config_entry(entity_registry, ENTRY_ID)
    await advance(hass, freezer, HUB_UPDATE_INTERVAL)
    assert er.async_entries_for_config_entry(entity_registry, ENTRY_ID) == entities
    assert "does not generate unique IDs" not in caplog.text


@polled
@pytest.mark.parametrize(
    ("changes", "state"),
    [
        ({"open": True}, STATE_ON),
        ({"open": False, "is_open": True}, STATE_OFF),
        ({"open": None, "is_open": True}, STATE_ON),
        ({"open": "open"}, STATE_UNKNOWN),
    ],
)
@pytest.mark.parametrize("fixture_name", [SMART_HUB])
async def test_contact(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    changes: JsonObject,
    state: str,
) -> None:
    """Test whether a contact sensor is open, as current and earlier firmware tell."""
    fake_device.online(DOOR_ID)
    fake_device.relist(DOOR_ID, **changes)
    await setup_integration(hass, mock_config_entry)

    assert state_of(hass, DOOR) == state


@polled
@pytest.mark.parametrize("fixture_name", [SMART_HUB])
async def test_contact_needs_member(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, fake_device: FakeDevice
) -> None:
    """Test that a contact sensor that tells nothing of its state gets no sensor."""
    fake_device.relist(DOOR_ID, open=None)
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(DOOR) is None
    assert state_of(hass, MOTION_SENSOR) == STATE_OFF


@polled
@pytest.mark.parametrize("fixture_name", [SMART_HUB])
async def test_motion_and_reach(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test the motion a sensor detects, and the sensor out of reach of its hub."""
    assert state_of(hass, MOTION_SENSOR) == STATE_OFF
    assert state_of(hass, DOOR) == STATE_UNAVAILABLE

    fake_device.relist(MOTION_ID, detected=True)
    await advance(hass, freezer)
    assert state_of(hass, MOTION_SENSOR) == STATE_ON

    fake_device.relist(MOTION_ID, detected="yes")
    await advance(hass, freezer)
    assert state_of(hass, MOTION_SENSOR) == STATE_UNKNOWN

    fake_device.offline(MOTION_ID)
    await advance(hass, freezer)
    assert state_of(hass, MOTION_SENSOR) == STATE_UNAVAILABLE


@polled
@pytest.mark.parametrize(
    ("status", "alarm", "states"),
    [
        ("normal", False, (STATE_OFF, STATE_OFF)),
        ("water_leak", True, (STATE_ON, STATE_ON)),
        ("water_leak", False, (STATE_ON, STATE_OFF)),
        ("water_dry", False, (STATE_OFF, STATE_OFF)),
        ("flooded", "on", (STATE_UNKNOWN, STATE_UNKNOWN)),
        (["water_leak"], None, (STATE_UNKNOWN, None)),
    ],
)
@pytest.mark.parametrize("fixture_name", [SMART_HUB])
async def test_water(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    status: Any,
    alarm: Any,
    states: tuple[str, str | None],
) -> None:
    """Test the water a leak sensor detects, and its alarm.

    Water that dried is no water, although the sensor reports it until it
    is reset.
    """
    fake_device.relist(LEAK_ID, water_leak_status=status, in_alarm=alarm)
    await setup_integration(hass, mock_config_entry)

    assert (
        state_of(hass, MOISTURE),
        None
        if (leak_alarm := hass.states.get(LEAK_ALARM)) is None
        else leak_alarm.state,
    ) == states


@polled
@pytest.mark.parametrize("status", list(TapoKasaLeakStatus))
@pytest.mark.parametrize("fixture_name", [SMART_HUB])
async def test_every_leak_status_tells_the_water(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    status: TapoKasaLeakStatus,
) -> None:
    """Test that each state of a leak sensor tells whether water is there.

    The states are those the leak status sensor shows, so that a state one
    of the two sensors knows is never unknown to the other.
    """
    fake_device.relist(LEAK_ID, water_leak_status=status)
    await setup_integration(hass, mock_config_entry)

    assert state_of(hass, MOISTURE) == (
        STATE_ON if status is TapoKasaLeakStatus.WATER_LEAK else STATE_OFF
    )


@polled
@pytest.mark.parametrize(
    ("temperature", "humidity", "states"),
    [
        (0, 0, (STATE_OFF, STATE_OFF)),
        (-3, 0.5, (STATE_ON, STATE_ON)),
        (True, "12", (STATE_UNKNOWN, STATE_UNKNOWN)),
    ],
)
@pytest.mark.parametrize("fixture_name", [SMART_HUB])
async def test_comfort_warnings(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    temperature: Any,
    humidity: Any,
    states: tuple[str, str],
) -> None:
    """Test whether readings are outside their comfort ranges."""
    fake_device.relist(
        CLIMATE_ID,
        current_temp_exception=temperature,
        current_humidity_exception=humidity,
    )
    await setup_integration(hass, mock_config_entry)

    assert (
        state_of(hass, TEMPERATURE_WARNING),
        state_of(hass, HUMIDITY_WARNING),
    ) == states


@polled
@pytest.mark.parametrize(
    ("states", "expected"),
    [
        ([], (STATE_OFF, STATE_OFF)),
        (["device_error", "low_battery"], (STATE_ON, STATE_OFF)),
        (["shutdown"], (STATE_OFF, STATE_ON)),
        (["window_open"], (STATE_OFF, STATE_OFF)),
        ([3, "window_open", "device_error"], (STATE_ON, STATE_OFF)),
        ("device_error", (STATE_UNKNOWN, STATE_UNKNOWN)),
    ],
)
@pytest.mark.parametrize("fixture_name", [SMART_HUB])
async def test_valve_states(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    states: Any,
    expected: tuple[str, str],
) -> None:
    """Test the error and the summer mode a radiator valve lists.

    A state unknown here, or an item that is no state, is left out.
    """
    fake_device.relist(OFFICE_ID, trv_states=states)
    await setup_integration(hass, mock_config_entry)

    assert (state_of(hass, VALVE_ERROR), state_of(hass, SUMMER_MODE)) == expected


@polled
@pytest.mark.parametrize(
    ("changes", "states"),
    [
        ({}, (STATE_OFF, STATE_ON)),
        ({"boost": True, "hold_on": False}, (STATE_ON, STATE_OFF)),
        ({"hold_on": True, "trv_states": ["heating"]}, (STATE_OFF, STATE_ON)),
        ({"hold_on": False, "trv_states": ["hold_on"]}, (STATE_OFF, STATE_OFF)),
        ({"boost": "on", "hold_on": 1}, (STATE_UNKNOWN, STATE_UNKNOWN)),
        ({"hold_on": None}, (STATE_OFF, None)),
    ],
)
@pytest.mark.parametrize("fixture_name", [VALVE_HUB])
async def test_boost_and_hold(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    changes: JsonObject,
    states: tuple[str, str | None],
) -> None:
    """Test the boost and hold modes of a valve that has them, and only of it.

    Each mode is read from its own member, whatever the states of the valve
    list, and a valve that does not report the hold mode gets no sensor of it.
    """
    fake_device.relist(BATHROOM_ID, **changes)
    await setup_integration(hass, mock_config_entry)

    assert (
        state_of(hass, BOOST),
        None if (hold := hass.states.get(HOLD)) is None else hold.state,
    ) == states
    assert hass.states.get("binary_sensor.kids_radiator_boost") is None
    assert hass.states.get("binary_sensor.kids_radiator_hold") is None


@polled
@pytest.mark.parametrize(("enabled", "state"), [(True, STATE_ON), (1, STATE_UNKNOWN)])
@pytest.mark.parametrize("fixture_name", [SMART_HUB])
async def test_relayed_settings(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    fake_device: FakeDevice,
    enabled: Any,
    state: str,
) -> None:
    """Test the settings a button and a valve answer when asked through the hub."""
    fake_device.children[BUTTON_ID].set("get_double_click_info", {"enable": enabled})
    valve = fake_device.children[OFFICE_ID]
    valve.set(
        "get_temperature_correction",
        valve.responses["get_temperature_correction"]
        | {"using_other_temp_sensor": enabled},
    )
    await advance(hass, freezer, BATTERY_UPDATE_INTERVAL)

    assert state_of(hass, DOUBLE_PRESS) == state
    assert state_of(hass, EXTERNAL_SENSOR) == state


@polled
@pytest.mark.parametrize(
    ("value", "state"),
    [
        (True, STATE_ON),
        (False, STATE_OFF),
        ("on", STATE_ON),
        ("off", STATE_OFF),
        ("ON", STATE_UNKNOWN),
        (1, STATE_UNKNOWN),
        (None, STATE_UNAVAILABLE),
    ],
)
@pytest.mark.parametrize("fixture_name", [GENERAL_HUB])
async def test_settings_of_a_camera_listed_apart(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    init_integration: MockConfigEntry,
    fake_device: FakeDevice,
    value: Any,
    state: str,
) -> None:
    """Test the settings a hub keeps for a camera it lists apart, at the pace of the hub.

    The list is taken to spell them as booleans or as the words of the
    camera vocabulary, which is unconfirmed: any other spelling is unknown,
    and a setting the list leaves empty is unavailable. The sensors are
    diagnostic ones.
    """
    next(general_entries(fake_device.responses)).update(
        dict.fromkeys(APART_SETTINGS, value)
    )

    await advance(hass, freezer)

    for entity_id in APART_SETTINGS.values():
        assert state_of(hass, entity_id) == state
        entity = entity_registry.async_get(entity_id)
        assert entity is not None
        assert entity.entity_category is EntityCategory.DIAGNOSTIC


@given(DECODED_VALUES)
def test_value_functions_are_total(value: Any) -> None:
    """Test that any JSON value reads as on, off or unknown."""
    for description in BINARY_SENSORS:
        assert description.value_fn is not None
        assert (state := description.value_fn(value)) is None or type(state) is bool


@given(st.integers(-(10**6), 10**6) | st.floats(allow_nan=False, allow_infinity=False))
def test_warning_outside_comfort(deviation: float) -> None:
    """Test that only a deviation from the comfort range is a warning.

    NaN and the infinities, which the JSON parser takes, are no deviation.
    """
    assert _value_fn("temperature_warning")(deviation) is (deviation != 0)
    assert _value_fn("temperature_warning")(float("nan")) is None
    assert _value_fn("temperature_warning")(float("-inf")) is None


@given(st.integers())
def test_cloud_connected_on_success_code(code: int) -> None:
    """Test that only the code of success tells a connection to the cloud."""
    connected = _value_fn("cloud_connection")
    assert connected(code) is (code == 0)
    assert connected(str(code)) is (code == 0 if abs(code) < 10**18 else None)


@given(st.none() | st.booleans() | st.integers(), st.none() | st.booleans())
def test_battery_low_first_boolean(current: Any, earlier: Any) -> None:
    """Test that the first name a battery state is spelled under as a boolean wins."""
    entry = {
        name: value
        for name, value in (("at_low_battery", current), ("is_low", earlier))
        if value is not None
    }
    assert _value_fn("battery_low")(entry) is next(
        (value for value in (current, earlier) if type(value) is bool), None
    )


@pytest.mark.parametrize(
    "fixture_name",
    sorted(set(fixtures_to_set_up()) - WITHOUT_ENTITIES - ONVIF_FIXTURES),
)
async def test_state_follows_device(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entities: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test that every polled sensor follows the device, and every sensor its outage.

    The sensors of detections show the events of a device rather than a
    value it is read for: they only go unavailable with it. The cameras
    that send their detections as ONVIF events have no other sensor, and
    the tests of the events cover them.
    """
    await assert_state_follows_device(
        hass,
        freezer,
        entities,
        fake_device,
        Platform.BINARY_SENSOR,
        (TapoKasaBinarySensor,),
    )
