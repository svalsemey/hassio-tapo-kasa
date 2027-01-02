"""Tests of the repair issue of the detection sensors left disabled.

The sensors of some detections are in the entity registry before the setup,
disabled by the integration, and Home Assistant keeps them so. The simulated
camera has every detection turned on unless a test turns one off, through its
switch or as the Tapo app does.
"""

from collections.abc import Callable, Coroutine
from datetime import timedelta
from functools import partial
from typing import Any, Final
from unittest.mock import Mock, patch

from custom_components.tapo_kasa.binary_sensor import DETECTIONS
from custom_components.tapo_kasa.client import TapoKasaQuery, catalog
from custom_components.tapo_kasa.const import (
    BATTERY_UPDATE_INTERVAL,
    CONF_STREAM_PASSWORD,
    DOMAIN,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_capture_events,
    flush_store,
)

from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.config_entries import RELOAD_AFTER_UPDATE_DELAY, ConfigEntryState
from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)

from .conftest import (
    DEFAULT_FIXTURE,
    ENTRY_ID,
    HUB_FIXTURE,
    NO_SUCH_METHOD,
    advance,
    give_up,
    missed_refresh,
)
from .doorbells import make_hybrid, set_power_mode
from .fake_device import FakeDevice
from .test_binary_sensor import DOORBELL, keep_position, turn

# Repair issue of the sensors left disabled of the test entry.
ISSUE_ID: Final = f"detection_sensors_disabled_{ENTRY_ID}"

# Key of each detection with a switch -> the read of its position, which also
# names its switch.
QUERIES: Final = {
    description.key: description.query
    for description in DETECTIONS
    if description.position is not None
}

# Time after which Home Assistant reloads an entry one of whose entities was
# enabled.
RELOAD: Final = timedelta(seconds=RELOAD_AFTER_UPDATE_DELAY)

# Change of a sensor in the entity registry.
type Change = Callable[[er.EntityRegistry, str], object]

# Who disabled an entity: the integration, whose sensors the issue is about, or
# the user, whose choice it respects.
INTEGRATION: Final = er.RegistryEntryDisabler.INTEGRATION
USER: Final = er.RegistryEntryDisabler.USER


@pytest.fixture(name="platforms")
def platforms_fixture() -> list[Platform]:
    """Limit the integration to the detection sensors and their switches."""
    return [Platform.BINARY_SENSOR, Platform.SWITCH]


@pytest.fixture(name="stream_account")
def stream_account_fixture() -> bool:
    """Give the entry the camera account, without which no detection is received."""
    return True


def turn_all_on(camera: FakeDevice) -> None:
    """Turn every detection of a camera on, which then keeps what it is written."""
    for query in QUERIES.values():
        turn(camera, query, "on")
        keep_position(camera, query)


@pytest.fixture(name="camera")
def camera_fixture(fake_device: FakeDevice) -> FakeDevice:
    """Return the simulated camera, with every detection turned on."""
    turn_all_on(fake_device)
    return fake_device


@pytest.fixture(name="entry")
def entry_fixture(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> MockConfigEntry:
    """Return the entry of the camera, added to Home Assistant and not yet set up."""
    mock_config_entry.add_to_hass(hass)
    return mock_config_entry


def register(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    key: str,
    disabled_by: er.RegistryEntryDisabler | None = INTEGRATION,
    *,
    domain: Platform = Platform.BINARY_SENSOR,
) -> er.RegistryEntry:
    """Register an entity of the device of an entry, before its setup adds it."""
    return er.async_get(hass).async_get_or_create(
        domain,
        DOMAIN,
        f"{entry.unique_id}_{key}",
        config_entry=entry,
        disabled_by=disabled_by,
    )


async def set_up(
    hass: HomeAssistant, entry: MockConfigEntry, *keys: str
) -> list[er.RegistryEntry]:
    """Set an entry up with the sensors of some detections left disabled.

    Return the registry entries of these sensors, in the order given. One that
    is registered already stays as it is.
    """
    sensors = [register(hass, entry, key) for key in keys]
    assert await hass.config_entries.async_setup(ENTRY_ID)
    await hass.async_block_till_done()
    return sensors


def issue_of(hass: HomeAssistant) -> ir.IssueEntry | None:
    """Return the repair issue of the sensors left disabled, None without one."""
    return ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID)


def listed(hass: HomeAssistant) -> str:
    """Return the sensors the repair issue names, one line each."""
    assert (issue := issue_of(hass)) is not None
    assert issue.translation_placeholders is not None
    return issue.translation_placeholders["sensors"]


def ignore(hass: HomeAssistant) -> ir.IssueEntry:
    """Ignore the repair issue, as the user does; return it."""
    ir.async_ignore_issue(hass, DOMAIN, ISSUE_ID, True)
    assert (issue := issue_of(hass)) is not None
    assert issue.dismissed_version is not None
    return issue


async def disable(
    hass: HomeAssistant,
    entity_id: str,
    *,
    disabler: er.RegistryEntryDisabler | None,
) -> None:
    """Enable or disable an entity, as the user does."""
    er.async_get(hass).async_update_entity(entity_id, disabled_by=disabler)
    await hass.async_block_till_done()


async def unload(hass: HomeAssistant) -> None:
    """Unload the entry, as the first half of a reload does."""
    assert await hass.config_entries.async_unload(ENTRY_ID)
    await hass.async_block_till_done()


async def restart(hass: HomeAssistant) -> None:
    """Load the stored repair issues again, as a start does, the entry unloaded.

    Home Assistant only stores that an issue is ignored, not what it says.
    """
    registry = ir.async_get(hass)
    await unload(hass)
    await flush_store(registry._store)
    await registry._async_load()
    assert (issue := issue_of(hass)) is not None
    assert not issue.active
    assert issue.data is None


async def set_up_again(hass: HomeAssistant) -> None:
    """Set the entry up once it is unloaded."""
    assert await hass.config_entries.async_setup(ENTRY_ID)
    await hass.async_block_till_done()


async def switch(hass: HomeAssistant, key: str, service: str) -> None:
    """Turn a detection on or off by its switch."""
    await hass.services.async_call(
        SWITCH_DOMAIN,
        service,
        {ATTR_ENTITY_ID: f"switch.living_room_camera_{QUERIES[key].key}"},
        blocking=True,
    )
    await hass.async_block_till_done()


@pytest.mark.usefixtures("camera")
async def test_sensors_left_disabled(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    entry: MockConfigEntry,
) -> None:
    """Test the issue raised by the setup, with the names the user sees.

    The sensors are listed in the order of the detections. Nothing in the issue
    identifies the device, neither its id, which Home Assistant adds to the
    diagnostics the user shares, nor its data and its texts.
    """
    entity_registry.async_update_entity(
        register(hass, entry, "person").entity_id, name="Someone"
    )
    tamper, person, motion = await set_up(hass, entry, "tamper", "person", "motion")

    issue = issue_of(hass)
    assert issue.active
    assert issue.config_entry_id == ENTRY_ID
    assert issue.data == {"sensors": f"{motion.id},{person.id},{tamper.id}"}
    assert issue.dismissed_version is None
    assert issue.is_fixable
    assert not issue.is_persistent
    assert issue.severity is ir.IssueSeverity.WARNING
    assert issue.translation_key == "detection_sensors_disabled"
    assert issue.translation_placeholders == {
        "name": entry.title,
        "sensors": "- Motion\n- Someone\n- Tamper",
    }
    told = f"{issue.issue_id} {issue.data} {issue.translation_placeholders}"
    assert entry.unique_id not in told
    assert entry.unique_id.replace(":", "") not in told


@pytest.mark.parametrize(
    ("sensor", "switched", "position"),
    [
        pytest.param(USER, None, "on", id="sensor_disabled_by_the_user"),
        pytest.param(None, None, "on", id="sensor_enabled"),
        pytest.param(INTEGRATION, None, "off", id="turned_off"),
        pytest.param(INTEGRATION, None, "auto", id="position_not_known"),
        pytest.param(INTEGRATION, None, None, id="position_not_reported"),
        pytest.param(INTEGRATION, INTEGRATION, "on", id="switch_left_disabled"),
        pytest.param(INTEGRATION, USER, "on", id="switch_disabled_by_the_user"),
    ],
)
async def test_nothing_to_tell(
    hass: HomeAssistant,
    camera: FakeDevice,
    entry: MockConfigEntry,
    sensor: er.RegistryEntryDisabler | None,
    switched: er.RegistryEntryDisabler | None,
    position: str | None,
) -> None:
    """Test that only a sensor the integration disabled is told, with its switch on."""
    turn(camera, QUERIES["person"], position)
    register(hass, entry, "person", sensor)
    register(
        hass,
        entry,
        QUERIES["person"].key,
        switched,
        domain=Platform.SWITCH,
    )
    (registered,) = await set_up(hass, entry, "person")

    assert registered.disabled_by is sensor
    assert issue_of(hass) is None


@pytest.mark.parametrize("fixture_name", [DOORBELL])
@pytest.mark.usefixtures("camera")
async def test_detections_without_a_switch(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    entry: MockConfigEntry,
) -> None:
    """Test that a sensor disabled by default whose detection has no switch is not told."""
    (pickup, intrusion) = await set_up(hass, entry, "package_pickup", "intrusion")

    for sensor in (pickup, intrusion):
        assert entity_registry.async_get(sensor.entity_id).disabled_by is INTEGRATION
    assert issue_of(hass) is None


@pytest.mark.parametrize(
    ("fixture_name", "stream_account"),
    [
        pytest.param(DEFAULT_FIXTURE, False, id="camera_without_its_account"),
        pytest.param(HUB_FIXTURE, True, id="hub"),
    ],
)
async def test_entry_without_detections(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    """Test that an entry that receives no detection tells nothing of their sensors."""
    await set_up(hass, entry, *QUERIES)

    assert entry.state is ConfigEntryState.LOADED
    assert issue_of(hass) is None


@pytest.mark.usefixtures("camera")
@pytest.mark.parametrize(
    "ignored", [pytest.param(False, id="shown"), pytest.param(True, id="ignored")]
)
async def test_camera_account_removed(
    hass: HomeAssistant, entry: MockConfigEntry, ignored: bool
) -> None:
    """Test that the issue goes with the camera account, which brings the detections."""
    await set_up(hass, entry, "person")
    ir.async_ignore_issue(hass, DOMAIN, ISSUE_ID, ignored)

    data = dict(entry.data)
    del data[CONF_STREAM_PASSWORD]
    hass.config_entries.async_update_entry(entry, data=data)
    assert await hass.config_entries.async_reload(ENTRY_ID)
    await hass.async_block_till_done()

    assert issue_of(hass) is None


@pytest.mark.parametrize("fixture_name", [DOORBELL])
@pytest.mark.parametrize(
    "ignored", [pytest.param(False, id="shown"), pytest.param(True, id="ignored")]
)
async def test_doorbell_on_its_battery_for_a_time(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    camera: FakeDevice,
    entry: MockConfigEntry,
    ignored: bool,
) -> None:
    """Test a hybrid doorbell whose wiring fails, as during a power cut.

    It sends no detection on its battery, so that the issue goes meanwhile. One
    the user ignored stays, and is not shown again once the wiring is back.
    """
    make_hybrid(camera, "W-ALWAYS-ON")
    await set_up(hass, entry, "person")
    ir.async_ignore_issue(hass, DOMAIN, ISSUE_ID, ignored)

    set_power_mode(camera, None)
    await advance(hass, freezer)
    assert entry.runtime_data.events is None
    assert (issue_of(hass) is not None) is ignored

    set_power_mode(camera, "W-ALWAYS-ON")
    await advance(hass, freezer, BATTERY_UPDATE_INTERVAL)
    assert entry.runtime_data.events is not None
    assert listed(hass) == "- Person"
    assert (issue_of(hass).dismissed_version is not None) is ignored


@pytest.mark.usefixtures("camera")
async def test_device_disabled_by_the_user(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    entry: MockConfigEntry,
) -> None:
    """Test that the sensors of a device the user disabled are not told.

    They stay disabled by the integration, unlike the switches, which Home
    Assistant disables with the device.
    """
    (person,) = await set_up(hass, entry, "person")
    (device,) = dr.async_entries_for_config_entry(device_registry, ENTRY_ID)
    assert issue_of(hass) is not None

    device_registry.async_update_device(
        device.id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    await hass.async_block_till_done()
    assert entity_registry.async_get(person.entity_id).disabled_by is INTEGRATION
    assert issue_of(hass) is None

    assert await hass.config_entries.async_reload(ENTRY_ID)
    await hass.async_block_till_done()
    assert issue_of(hass) is None


@pytest.mark.usefixtures("camera")
async def test_ignored_issue_through_a_reload(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    """Test that the issue the user ignored stays so while the entry is unloaded or not."""
    await set_up(hass, entry, "person")
    ignored = ignore(hass)

    await unload(hass)
    assert issue_of(hass) == ignored

    await set_up_again(hass)
    assert issue_of(hass) == ignored


@pytest.mark.usefixtures("camera")
async def test_ignored_issue_through_an_outage(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entry: MockConfigEntry,
) -> None:
    """Test that a camera out of reach leaves the issue the user ignored as it is."""
    await set_up(hass, entry, "person")
    (root,) = entry.runtime_data.coordinators.values()
    ignored = ignore(hass)

    with missed_refresh(root):
        for _ in range(3):
            await advance(hass, freezer)
        assert not root.last_update_success
        assert issue_of(hass) == ignored
    await root.async_refresh()
    assert root.last_update_success
    assert issue_of(hass) == ignored


async def test_ignored_issue_once_the_position_is_given_up(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    camera: FakeDevice,
    entry: MockConfigEntry,
) -> None:
    """Test that a position the camera no longer gives is not taken as turned off."""
    await set_up(hass, entry, "person")
    ignored = ignore(hass)
    device = entry.runtime_data.device

    camera.set((query := QUERIES["person"]).method, NO_SUCH_METHOD)
    await give_up(hass, freezer, device, query)

    assert device.snapshot.get(query) is None
    assert issue_of(hass) == ignored


@pytest.mark.usefixtures("camera")
async def test_ignored_issue_through_a_restart(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    """Test that the issue the user ignored stays so once Home Assistant started again."""
    await set_up(hass, entry, "person")
    ignored = ignore(hass)

    await restart(hass)
    await set_up_again(hass)

    assert issue_of(hass) == ignored


@pytest.mark.usefixtures("camera")
async def test_last_detection_turned_off_by_its_switch(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    """Test that the issue follows the switch of the only detection it is about.

    Turning the detection on again shows the issue again, although the user had
    ignored it.
    """
    await set_up(hass, entry, "person")
    ignore(hass)

    await switch(hass, "person", SERVICE_TURN_OFF)
    assert issue_of(hass) is None

    await switch(hass, "person", SERVICE_TURN_ON)
    assert listed(hass) == "- Person"
    assert issue_of(hass).dismissed_version is None


async def test_last_detection_turned_off_in_the_tapo_app(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    camera: FakeDevice,
    entry: MockConfigEntry,
) -> None:
    """Test that the issue follows a detection turned off and on outside Home Assistant."""
    await set_up(hass, entry, "person")
    ignore(hass)

    turn(camera, QUERIES["person"], "off")
    await advance(hass, freezer)
    assert issue_of(hass) is None

    turn(camera, QUERIES["person"], "on")
    await advance(hass, freezer)
    assert listed(hass) == "- Person"
    assert issue_of(hass).dismissed_version is None


@pytest.mark.usefixtures("camera")
async def test_one_detection_of_two_turned_off(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    """Test that a sensor leaves the list of the issue, which stays ignored.

    Turning its detection on again brings it back and shows the issue again.
    """
    await set_up(hass, entry, "person", "tamper")
    ignored = ignore(hass)
    assert listed(hass) == "- Person\n- Tamper"

    await switch(hass, "person", SERVICE_TURN_OFF)
    assert listed(hass) == "- Tamper"
    assert issue_of(hass).dismissed_version == ignored.dismissed_version

    await switch(hass, "person", SERVICE_TURN_ON)
    assert listed(hass) == "- Person\n- Tamper"
    assert issue_of(hass).dismissed_version is None


@pytest.mark.usefixtures("camera")
async def test_detection_shown_turned_off_then_on(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    """Test that the switch of a detection whose sensor is enabled changes nothing."""
    await set_up(hass, entry, "person")
    ignored = ignore(hass)

    for service in (SERVICE_TURN_OFF, SERVICE_TURN_ON):
        await switch(hass, "motion", service)
        assert issue_of(hass) == ignored


async def test_position_read_after_the_setup(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    camera: FakeDevice,
    entry: MockConfigEntry,
) -> None:
    """Test that a detection found turned on later joins the list of an ignored issue.

    Nothing tells that it was turned on meanwhile, so that the issue is not
    shown again.
    """
    turn(camera, QUERIES["tamper"], "auto")
    await set_up(hass, entry, "person", "tamper")
    ignored = ignore(hass)
    assert listed(hass) == "- Person"

    turn(camera, QUERIES["tamper"], "on")
    await advance(hass, freezer)

    assert listed(hass) == "- Person\n- Tamper"
    assert issue_of(hass).dismissed_version == ignored.dismissed_version


@pytest.mark.parametrize(
    "stop",
    [pytest.param(unload, id="reload"), pytest.param(restart, id="restart")],
)
async def test_ignored_issue_until_the_position_is_read(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    camera: FakeDevice,
    entry: MockConfigEntry,
    stop: Callable[[HomeAssistant], Coroutine[Any, Any, None]],
) -> None:
    """Test that a setup that does not read the position leaves the issue as it is.

    It stays ignored once the detection is read as turned on, and goes once it is
    read as turned off.
    """
    await set_up(hass, entry, "person")
    ignored = ignore(hass)

    turn(camera, QUERIES["person"], "auto")
    await stop(hass)
    left = issue_of(hass)
    await set_up_again(hass)
    assert issue_of(hass) == left

    turn(camera, QUERIES["person"], "on")
    await advance(hass, freezer)
    assert issue_of(hass) == ignored

    turn(camera, QUERIES["person"], "off")
    await advance(hass, freezer)
    assert issue_of(hass) is None


async def test_sensor_listed_until_its_position_is_read(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    camera: FakeDevice,
    entry: MockConfigEntry,
) -> None:
    """Test a reload after which only one of the two positions of the issue is read.

    The sensor whose detection is turned off leaves the list, and the other one
    stays on it with its last known position.
    """
    await set_up(hass, entry, "person", "tamper")
    ignored = ignore(hass)

    await unload(hass)
    turn(camera, QUERIES["person"], "auto")
    turn(camera, QUERIES["tamper"], "off")
    await set_up_again(hass)
    assert listed(hass) == "- Person"
    assert issue_of(hass).dismissed_version == ignored.dismissed_version

    turn(camera, QUERIES["person"], "off")
    await advance(hass, freezer)
    assert issue_of(hass) is None


@pytest.mark.parametrize(
    "leave",
    [
        pytest.param(
            lambda hass, _: switch(hass, "person", SERVICE_TURN_OFF), id="turned_off"
        ),
        pytest.param(partial(disable, disabler=None), id="enabled"),
        pytest.param(partial(disable, disabler=USER), id="disabled_by_the_user"),
    ],
)
@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(
            lambda camera, query: turn(camera, query, "auto"), id="not_understood"
        ),
        pytest.param(
            lambda camera, query: camera.set(query.method, NO_SUCH_METHOD),
            id="read_refused",
        ),
    ],
)
async def test_position_of_another_sensor_never_read(
    hass: HomeAssistant,
    camera: FakeDevice,
    entry: MockConfigEntry,
    answer: Callable[[FakeDevice, TapoKasaQuery], None],
    leave: Callable[[HomeAssistant, str], Coroutine[Any, Any, None]],
) -> None:
    """Test that a sensor the issue never listed does not keep it.

    The position of the tamper detection is unknown since the setup, while the
    last sensor of the issue leaves it. Its switch was added when the camera
    still told it.
    """
    answer(camera, (query := QUERIES["tamper"]))
    register(hass, entry, query.key, None, domain=Platform.SWITCH)
    person, _ = await set_up(hass, entry, "person", "tamper")
    assert listed(hass) == "- Person"

    await leave(hass, person.entity_id)
    assert issue_of(hass) is None


@pytest.mark.parametrize(
    ("switched", "disabling"),
    [
        pytest.param(INTEGRATION, (), id="left_disabled"),
        pytest.param(None, (USER,), id="disabled_since_the_setup"),
    ],
)
@pytest.mark.parametrize(
    ("position", "told"),
    [
        pytest.param("off", False, id="turned_off_meanwhile"),
        pytest.param("on", True, id="still_on"),
    ],
)
async def test_switch_enabled(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    camera: FakeDevice,
    entity_registry: er.EntityRegistry,
    entry: MockConfigEntry,
    switched: er.RegistryEntryDisabler | None,
    disabling: tuple[er.RegistryEntryDisabler, ...],
    position: str,
    told: bool,
) -> None:
    """Test that the issue waits for the position to be read once a switch is enabled.

    The camera is not asked for it while the switch is disabled. Home Assistant
    reloads the entry for the entities enabled, whatever else changes meanwhile.
    """
    query = QUERIES["person"]
    enabled = register(hass, entry, query.key, switched, domain=Platform.SWITCH)
    other = register(hass, entry, "motion", USER)
    await set_up(hass, entry, "person")
    for disabler in disabling:
        entity_registry.async_update_entity(enabled.entity_id, disabled_by=disabler)
    await hass.async_block_till_done()
    camera.calls.clear()
    turn(camera, query, position)
    await advance(hass, freezer)
    assert not camera.requests(query.method)
    assert issue_of(hass) is None

    for entity in (enabled, other):
        entity_registry.async_update_entity(entity.entity_id, disabled_by=None)
    await hass.async_block_till_done()
    assert issue_of(hass) is None

    await advance(hass, freezer, RELOAD)
    assert (issue_of(hass) is not None) is told


@pytest.mark.usefixtures("camera")
@pytest.mark.parametrize(
    "change",
    [
        pytest.param(
            lambda registry, entity_id: registry.async_update_entity(
                entity_id, disabled_by=None
            ),
            id="enabled",
        ),
        pytest.param(
            lambda registry, entity_id: registry.async_update_entity(
                entity_id, disabled_by=USER
            ),
            id="disabled_by_the_user",
        ),
        pytest.param(er.EntityRegistry.async_remove, id="removed"),
    ],
)
async def test_sensor_leaves_the_list(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    entry: MockConfigEntry,
    change: Change,
) -> None:
    """Test that a sensor changed by the user leaves the issue, and the last one ends it."""
    person, tamper = await set_up(hass, entry, "person", "tamper")
    ignored = ignore(hass)

    change(entity_registry, person.entity_id)
    await hass.async_block_till_done()
    assert listed(hass) == "- Tamper"
    assert issue_of(hass).data == {"sensors": tamper.id}
    assert issue_of(hass).dismissed_version == ignored.dismissed_version

    change(entity_registry, tamper.entity_id)
    await hass.async_block_till_done()
    assert issue_of(hass) is None


@pytest.mark.usefixtures("camera")
async def test_sensor_renamed(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    entry: MockConfigEntry,
) -> None:
    """Test that the issue gives the latest name of a sensor and stays ignored."""
    (person,) = await set_up(hass, entry, "person")
    ignored = ignore(hass)

    entity_registry.async_update_entity(person.entity_id, name="Visitor")
    await hass.async_block_till_done()

    assert listed(hass) == "- Visitor"
    assert issue_of(hass).dismissed_version == ignored.dismissed_version


async def test_sensor_registered_after_the_setup(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    camera: FakeDevice,
    entity_registry: er.EntityRegistry,
    entry: MockConfigEntry,
) -> None:
    """Test a sensor that comes with a later answer, where new entities stay disabled.

    The switch of the detection was enabled before, and the camera did not
    answer its position at the setup.
    """
    answer = camera.responses[(query := QUERIES["tamper"]).method]
    camera.set(query.method, NO_SUCH_METHOD)
    hass.config_entries.async_update_entry(entry, pref_disable_new_entities=True)
    register(hass, entry, query.key, None, domain=Platform.SWITCH)
    await set_up(hass, entry)
    assert issue_of(hass) is None

    camera.set(query.method, answer)
    await advance(hass, freezer, timedelta(hours=1))

    assert listed(hass) == "- Tamper"


@pytest.mark.usefixtures("camera")
async def test_sensor_registered_apart_from_a_refresh(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, entry: MockConfigEntry
) -> None:
    """Test that a sensor registered once its position is known joins the issue.

    It goes by its entity id while it has no name.
    """
    (person,) = await set_up(hass, entry, "person")
    entity_registry.async_remove(person.entity_id)
    await hass.async_block_till_done()
    assert issue_of(hass) is None

    person = register(hass, entry, "person")
    await hass.async_block_till_done()

    assert issue_of(hass).data == {"sensors": person.id}
    assert listed(hass) == f"- {person.entity_id}"


async def test_position_lost_while_another_changes(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    camera: FakeDevice,
    entry: MockConfigEntry,
) -> None:
    """Test that the last known position of a detection outlives those read since."""
    await set_up(hass, entry, "person", "tamper")

    turn(camera, QUERIES["person"], "auto")
    turn(camera, QUERIES["tamper"], "off")
    await advance(hass, freezer)

    assert listed(hass) == "- Person"


async def test_position_lost_between_off_and_on(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    camera: FakeDevice,
    entry: MockConfigEntry,
) -> None:
    """Test that a detection turned off, lost, then read as on shows the issue again."""
    await set_up(hass, entry, "person", "tamper")
    ignored = ignore(hass)

    turn(camera, QUERIES["person"], "off")
    await advance(hass, freezer)
    turn(camera, QUERIES["person"], "auto")
    turn(camera, QUERIES["motion"], "off")
    await advance(hass, freezer)
    assert listed(hass) == "- Tamper"
    assert issue_of(hass).dismissed_version == ignored.dismissed_version

    turn(camera, QUERIES["person"], "on")
    await advance(hass, freezer)
    assert listed(hass) == "- Person\n- Tamper"
    assert issue_of(hass).dismissed_version is None


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(
            lambda camera: camera.set(
                catalog.LED.method, {"led": {"config": {"enabled": "off"}}}
            ),
            id="another_setting",
        ),
        pytest.param(
            lambda camera: turn(camera, QUERIES["person"], "auto"),
            id="position_no_longer_known",
        ),
    ],
)
async def test_nothing_done_at_a_refresh(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    camera: FakeDevice,
    entry: MockConfigEntry,
    change: Callable[[FakeDevice], None],
) -> None:
    """Test that a refresh that tells no new position does not weigh the issue.

    The coordinator only tells its listeners of a snapshot that changed.
    """
    await set_up(hass, entry, "person")
    (root,) = entry.runtime_data.coordinators.values()
    entry.async_on_unload(root.async_add_listener(told := Mock()))
    change(camera)

    with patch(
        "custom_components.tapo_kasa.disabled_sensors.async_raise_issue"
    ) as raised:
        await advance(hass, freezer)
        await advance(hass, freezer)

    told.assert_called_once_with()
    raised.assert_not_called()


@pytest.mark.usefixtures("camera")
async def test_entity_of_another_integration(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, entry: MockConfigEntry
) -> None:
    """Test that an entity of another integration leaves the issue as it is."""
    await set_up(hass, entry, "person")
    events = async_capture_events(hass, ir.EVENT_REPAIRS_ISSUE_REGISTRY_UPDATED)

    other = entity_registry.async_get_or_create(Platform.BINARY_SENSOR, "test", "1")
    entity_registry.async_update_entity(other.entity_id, name="Other", disabled_by=USER)
    await hass.async_block_till_done()

    assert not events


@pytest.mark.usefixtures("camera")
async def test_nothing_followed_once_unloaded(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    entry: MockConfigEntry,
) -> None:
    """Test that an unloaded entry no longer follows its sensors, until its next setup."""
    (person,) = await set_up(hass, entry, "person")
    (root,) = entry.runtime_data.coordinators.values()
    issue = issue_of(hass)
    await unload(hass)
    assert not root._listeners

    entity_registry.async_update_entity(person.entity_id, disabled_by=USER)
    await hass.async_block_till_done()
    assert issue_of(hass) is issue

    await set_up_again(hass)
    assert issue_of(hass) is None
