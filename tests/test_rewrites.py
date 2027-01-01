"""Tests of the writes that send back more than the setting they change.

Some settings only go back to a device within a larger object: the alarm
section of a camera, its automatic reboot, the motion detection of a camera
paired with a hub, the list of the detections that set off an alarm, the
siren of a SMART hub. The simulated device stores what it is written, so that
a write built from an old reading sets back a setting changed since, whether
by another entity at the same time or in the Tapo app.
"""

import asyncio
from copy import deepcopy
from typing import Any, Final, NamedTuple

from custom_components.tapo_kasa.client import JsonObject, catalog
from custom_components.tapo_kasa.const import DOMAIN
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.camera import (
    DOMAIN as CAMERA_DOMAIN,
    SERVICE_DISABLE_MOTION,
)
from homeassistant.components.number import (
    ATTR_VALUE,
    DOMAIN as NUMBER_DOMAIN,
    SERVICE_SET_VALUE,
)
from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SERVICE_SELECT_OPTION,
    SelectServiceArgument,
)
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .conftest import (
    HUB_CAMERA_ID,
    REFUSED,
    TURNS,
    setup_integration,
    unexpected_warnings,
    unlocked,
    until_held,
)
from .fake_device import FakeDevice, FakeResult

pytestmark = [
    pytest.mark.usefixtures("entity_registry_enabled_by_default", "secret_hunt"),
    pytest.mark.parametrize(
        "platforms",
        [[Platform.CAMERA, Platform.NUMBER, Platform.SELECT, Platform.SWITCH]],
    ),
]


class Settings(NamedTuple):
    """Settings object of a simulated device, with the methods that read and write it.

    The child is the device paired with the hub of the fixture that holds the
    object, None for the device of the fixture itself. A read that names the
    refused member is refused.
    """

    fixture_name: str
    child: str | None
    read: str
    write: str
    content: JsonObject
    refused: str = "nothing"

    def holder(self, device: FakeDevice) -> FakeDevice:
        """Return the simulated device that holds the object."""
        return device if self.child is None else device.children[self.child]


class Change(NamedTuple):
    """Action that changes one setting, with the members of the object it changes."""

    domain: str
    service: str
    entity_id: str
    data: dict[str, Any]
    members: JsonObject


def _switched(entity_id: str, service: str, members: JsonObject) -> Change:
    """Return the change a switch makes."""
    return Change(SWITCH_DOMAIN, service, f"switch.{entity_id}", {}, members)


def _picked(entity_id: str, option: str, members: JsonObject) -> Change:
    """Return the change an option picked makes."""
    return Change(
        SELECT_DOMAIN,
        SERVICE_SELECT_OPTION,
        f"select.{entity_id}",
        {SelectServiceArgument.OPTION: option},
        members,
    )


def _numbered(entity_id: str, value: float, members: JsonObject) -> Change:
    """Return the change a number makes."""
    return Change(
        NUMBER_DOMAIN,
        SERVICE_SET_VALUE,
        f"number.{entity_id}",
        {ATTR_VALUE: value},
        members,
    )


def _alarm(members: JsonObject) -> JsonObject:
    """Return members of the alarm section of a camera where the camera keeps them."""
    return {"msg_alarm": {"chn1_msg_alarm_info": members}}


def _reboot(members: JsonObject) -> JsonObject:
    """Return members of an automatic reboot where the camera keeps them."""
    return {"timing_reboot": {"reboot": members}}


def _motion(members: JsonObject) -> JsonObject:
    """Return members of a motion detection where the camera keeps them."""
    return {"motion_detection": {"motion_det": members}}


def _triggers(**positions: str) -> JsonObject:
    """Return the detections that set off an alarm, each with its position."""
    return {
        "msg_alarm": {
            "msg_alarm_type": [
                {"name": name, "enabled": position}
                for name, position in positions.items()
            ]
        }
    }


# Alarm section of a camera, the alarm off.
ALARM_CONTENT: Final = _alarm(
    {
        "enabled": "off",
        "alarm_mode": ["sound"],
        "sound_alarm_enabled": "on",
        "light_alarm_enabled": "off",
        "alarm_type": "0",
        "light_type": "1",
        "alarm_volume": "high",
        "alarm_duration": "0",
    }
)

# Settings objects the tests write. The alarm section has one per way a camera
# answers it: with the ranges it accepts, without them, and through the read of
# older firmware.
ALARM: Final = Settings(
    "camera_c225", None, "getAlertConfig", "setAlertConfig", ALARM_CONTENT
)
BASIC_ALARM: Final = ALARM._replace(refused="capability")
LEGACY_ALARM: Final = Settings(
    "camera_c100", None, "getLastAlarmInfo", "set", ALARM_CONTENT
)
REBOOT: Final = Settings(
    "camera_c225",
    None,
    "getReboot",
    "setReboot",
    _reboot(
        {
            "enabled": "off",
            "day": "7",
            "time": "03:00:00",
            "random_range": 30,
            "last_reboot_time": "0",
        }
    ),
)
MOTION: Final = Settings(
    "hub_h200",
    HUB_CAMERA_ID,
    "getDetectionConfig",
    "setDetectionConfig",
    _motion({"enabled": "on", "sensitivity": "medium", "digital_sensitivity": "50"}),
)
TRIGGERS: Final = Settings(
    "camera_c225",
    None,
    "getAlertEventType",
    "setAlertEventType",
    _triggers(motion="on", people="off"),
)
SIREN: Final = Settings(
    "hub_h100",
    None,
    "get_alarm_configure",
    "set_alarm_configure",
    {"type": "Doorbell Ring 1", "volume": "low", "duration": 300},
)

# Changes of these objects, each by the entity that makes it.
ALARM_ON: Final = _picked(
    "living_room_camera_alarm_mode",
    "sound_and_light",
    _alarm(
        {
            "enabled": "on",
            "alarm_mode": ["sound", "light"],
            "sound_alarm_enabled": "on",
            "light_alarm_enabled": "on",
        }
    ),
)
ALARM_SOUND: Final = _picked(
    "living_room_camera_alarm_sound", "Emergency", _alarm({"alarm_type": "3"})
)
ALARM_VOLUME: Final = _numbered(
    "living_room_camera_siren_volume", 1, _alarm({"alarm_volume": "low"})
)
ALARM_DURATION: Final = _numbered(
    "living_room_camera_siren_duration", 60, _alarm({"alarm_duration": "60"})
)
LEGACY_ALARM_SOUND: Final = _picked(
    "workshop_camera_alarm_sound", "tone", _alarm({"alarm_type": "1"})
)
REBOOT_ON: Final = _switched(
    "living_room_camera_automatic_reboot", SERVICE_TURN_ON, _reboot({"enabled": "on"})
)
REBOOT_TIME: Final = _picked(
    "living_room_camera_automatic_reboot_time", "05:00", _reboot({"time": "05:00:00"})
)
MOTION_OFF: Final = _switched(
    "garden_camera_motion_detection", SERVICE_TURN_OFF, _motion({"enabled": "off"})
)
MOTION_DISABLED: Final = Change(
    CAMERA_DOMAIN,
    SERVICE_DISABLE_MOTION,
    "camera.garden_camera",
    {},
    _motion({"enabled": "off"}),
)
MOTION_NUMBER: Final = _numbered(
    "garden_camera_motion_detection_digital_sensitivity",
    80,
    _motion({"digital_sensitivity": "80"}),
)
MOTION_LEVEL: Final = _picked(
    "garden_camera_motion_detection_sensitivity",
    "low",
    _motion({"sensitivity": "low", "digital_sensitivity": "20"}),
)
TRIGGER_MOTION: Final = _switched(
    "living_room_camera_alarm_on_motion_detection",
    SERVICE_TURN_OFF,
    _triggers(motion="off", people="on"),
)
SIREN_DURATION: Final = _numbered("hallway_hub_siren_duration", 60, {"duration": 60})
SIREN_VOLUME: Final = _picked("hallway_hub_siren_volume", "high", {"volume": "high"})


def _merged(content: JsonObject, members: JsonObject) -> JsonObject:
    """Return an object with members changed at every depth."""
    return content | {
        key: _merged(content.get(key, {}), value) if isinstance(value, dict) else value
        for key, value in members.items()
    }


class Store:
    """Simulated device that answers a settings object as it was last written."""

    def __init__(self, device: FakeDevice, settings: Settings) -> None:
        """Have the device that holds the object store it from now on."""
        self.settings = settings
        self.content = deepcopy(settings.content)
        self.device = settings.holder(device)
        self.device.set(settings.read, self.read)
        self.device.set(settings.write, self.write)

    def read(self, params: JsonObject | None) -> FakeResult:
        """Answer the object, unless the read names the refused member."""
        return REFUSED if self.settings.refused in str(params) else self.content

    def write(self, params: JsonObject) -> FakeResult:
        """Store the members written, the others staying as they are."""
        self.content = _merged(self.content, params)
        return {}

    def write_and_fail(self, params: JsonObject) -> FakeResult:
        """Store the members written, and report the write as failed."""
        self.write(params)
        return -1


@pytest.fixture(name="fixture_name")
def fixture_name_fixture(settings: Settings) -> str:
    """Return the fixture of the device that holds the settings object."""
    return settings.fixture_name


@pytest.fixture(name="store")
async def store_fixture(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    settings: Settings,
) -> Store:
    """Set the entry up on a device that stores the settings object."""
    store = Store(fake_device, settings)
    await setup_integration(hass, mock_config_entry)
    return store


async def _change(hass: HomeAssistant, change: Change) -> None:
    """Call the action of a change."""
    await hass.services.async_call(
        change.domain,
        change.service,
        {ATTR_ENTITY_ID: change.entity_id} | change.data,
        blocking=True,
    )


@pytest.mark.parametrize("held", ["read", "write"])
@pytest.mark.parametrize("order", [1, -1], ids=["in_order", "reversed"])
@pytest.mark.parametrize(
    ("settings", "changes"),
    [
        pytest.param(ALARM, (ALARM_VOLUME, ALARM_ON), id="alarm_volume_and_mode"),
        pytest.param(
            ALARM, (ALARM_DURATION, ALARM_SOUND), id="alarm_duration_and_sound"
        ),
        pytest.param(BASIC_ALARM, (ALARM_VOLUME, ALARM_ON), id="alarm_without_ranges"),
        pytest.param(REBOOT, (REBOOT_ON, REBOOT_TIME), id="reboot_and_time"),
        pytest.param(MOTION, (MOTION_OFF, MOTION_NUMBER), id="motion_and_number"),
        pytest.param(MOTION, (MOTION_OFF, MOTION_LEVEL), id="motion_and_level"),
        pytest.param(MOTION, (MOTION_DISABLED, MOTION_NUMBER), id="camera_and_number"),
        pytest.param(SIREN, (SIREN_DURATION, SIREN_VOLUME), id="siren_of_hub"),
    ],
)
async def test_settings_changed_together(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    store: Store,
    settings: Settings,
    changes: tuple[Change, Change],
    order: int,
    held: str,
) -> None:
    """Test two settings of one object changed at once by entities of two platforms.

    The first request of the object is held until both actions are under
    way: its read, which the connection would serve to the second action
    before the write of the first one, or its write, which an action built on
    the latest refresh does not wait for.
    """
    gate = fake_device.gate(getattr(settings, held))

    actions = [
        hass.async_create_task(_change(hass, change)) for change in changes[::order]
    ]
    await until_held(fake_device)
    for _ in range(TURNS):
        await asyncio.sleep(0)
    gate.set()
    await asyncio.gather(*actions)

    assert store.content == _merged(
        _merged(settings.content, changes[0].members), changes[1].members
    )
    assert unlocked(mock_config_entry.runtime_data.device)
    assert not unexpected_warnings(caplog)


@pytest.mark.parametrize(
    ("settings", "change", "elsewhere"),
    [
        pytest.param(ALARM, ALARM_ON, ALARM_VOLUME.members, id="alarm_mode"),
        pytest.param(ALARM, ALARM_SOUND, ALARM_ON.members, id="alarm_sound"),
        pytest.param(ALARM, ALARM_VOLUME, ALARM_ON.members, id="alarm_volume"),
        pytest.param(ALARM, ALARM_DURATION, ALARM_ON.members, id="alarm_duration"),
        pytest.param(
            BASIC_ALARM, ALARM_VOLUME, ALARM_ON.members, id="alarm_without_ranges"
        ),
        pytest.param(
            BASIC_ALARM, ALARM_ON, ALARM_VOLUME.members, id="alarm_mode_without_ranges"
        ),
        pytest.param(
            LEGACY_ALARM, LEGACY_ALARM_SOUND, ALARM_ON.members, id="legacy_alarm"
        ),
        pytest.param(REBOOT, REBOOT_ON, REBOOT_TIME.members, id="reboot"),
        pytest.param(REBOOT, REBOOT_TIME, REBOOT_ON.members, id="reboot_time"),
        pytest.param(MOTION, MOTION_OFF, MOTION_LEVEL.members, id="motion"),
        pytest.param(MOTION, MOTION_DISABLED, MOTION_LEVEL.members, id="camera"),
        pytest.param(
            TRIGGERS,
            TRIGGER_MOTION,
            _triggers(motion="on", people="on"),
            id="alarm_trigger",
        ),
        pytest.param(SIREN, SIREN_DURATION, SIREN_VOLUME.members, id="siren_of_hub"),
    ],
)
async def test_setting_changed_elsewhere(
    hass: HomeAssistant, store: Store, change: Change, elsewhere: JsonObject
) -> None:
    """Test that a setting changed in the Tapo app since the latest refresh is kept."""
    store.content = changed = _merged(store.content, elsewhere)

    await _change(hass, change)

    assert store.content == _merged(changed, change.members)


# One change of each object, by an entity that sends the object back.
REWRITES: Final = [
    pytest.param(ALARM, ALARM_ON, id="alarm_mode"),
    pytest.param(ALARM, ALARM_VOLUME, id="alarm_volume"),
    pytest.param(LEGACY_ALARM, LEGACY_ALARM_SOUND, id="legacy_alarm"),
    pytest.param(REBOOT, REBOOT_ON, id="reboot"),
    pytest.param(REBOOT, REBOOT_TIME, id="reboot_time"),
    pytest.param(MOTION, MOTION_OFF, id="motion"),
    pytest.param(MOTION, MOTION_DISABLED, id="camera"),
    pytest.param(TRIGGERS, TRIGGER_MOTION, id="alarm_trigger"),
    pytest.param(SIREN, SIREN_DURATION, id="siren_of_hub"),
]


@pytest.mark.parametrize(("settings", "change"), REWRITES)
@pytest.mark.parametrize(
    ("answer", "error"),
    [
        pytest.param(REFUSED, "invalid_params", id="refused"),
        pytest.param({}, "camera_setting_unsupported", id="without_the_setting"),
    ],
)
async def test_object_not_read(
    hass: HomeAssistant,
    store: Store,
    settings: Settings,
    change: Change,
    answer: FakeResult,
    error: str,
) -> None:
    """Test that nothing is written when the object cannot be read just before.

    Writing it from the latest refresh could set back a setting changed
    since, without telling anyone.
    """
    store.device.set(settings.read, answer)

    with pytest.raises(HomeAssistantError) as raised:
        await _change(hass, change)

    assert raised.value.translation_domain == DOMAIN
    assert raised.value.translation_key == error
    assert not store.device.requests(settings.write)
    assert store.content == settings.content


@pytest.mark.parametrize("settings", [pytest.param(SIREN, id="siren_of_hub")])
async def test_object_back_at_the_next_refresh(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    store: Store,
    settings: Settings,
) -> None:
    """Test that an object answered without its settings once is read again soon.

    A hub is asked for its siren settings every hour: the entities would stay
    unavailable until then.
    """
    store.device.set(settings.read, {})
    with pytest.raises(HomeAssistantError):
        await _change(hass, SIREN_DURATION)
    store.device.set(settings.read, store.read)
    root = mock_config_entry.runtime_data.coordinators[fake_device.device_id]

    await root.async_refresh()

    assert hass.states.get(SIREN_DURATION.entity_id).state == "300"
    await _change(hass, SIREN_DURATION)
    assert store.content == settings.content | SIREN_DURATION.members


@pytest.mark.parametrize("settings", [pytest.param(MOTION, id="motion")])
async def test_setting_gone_while_waiting(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    store: Store,
    settings: Settings,
) -> None:
    """Test a setting a refresh misses while its write waits for its turn.

    The write sends back nothing but its own setting, and is refused all the
    same.
    """
    coordinator = mock_config_entry.runtime_data.coordinators[HUB_CAMERA_ID]
    async with coordinator.write_locks[catalog.MOTION_DETECTION]:
        action = hass.async_create_task(_change(hass, MOTION_LEVEL))
        for _ in range(TURNS):
            await asyncio.sleep(0)
        store.device.set(settings.read, {})
        await coordinator.async_refresh()

    with pytest.raises(HomeAssistantError) as raised:
        await action

    assert raised.value.translation_key == "camera_setting_unsupported"
    assert not store.device.requests(settings.write)


@pytest.mark.parametrize(
    "settings",
    [
        pytest.param(
            MOTION._replace(content=_merged(MOTION.content, MOTION_OFF.members)),
            id="motion",
        )
    ],
)
async def test_failed_write_found_applied(
    hass: HomeAssistant, store: Store, settings: Settings
) -> None:
    """Test a write a hub reports as failed although the camera applied it.

    The motion detection was off at the latest refresh, then switched on in
    the Tapo app: the read made before the write tells that the write is what
    switched it off.
    """
    store.content = _merged(store.content, MOTION.content)
    store.device.set(settings.write, store.write_and_fail)

    await _change(hass, MOTION_OFF)

    assert store.content == settings.content
    assert hass.states.get(MOTION_OFF.entity_id).state == STATE_OFF


@pytest.mark.parametrize("settings", [pytest.param(LEGACY_ALARM, id="legacy_alarm")])
async def test_legacy_alarm_written_natively(
    hass: HomeAssistant, fake_device: FakeDevice, store: Store
) -> None:
    """Test that the alarm of older firmware is written with its native verb.

    That firmware only takes the section next to the verb, outside the query
    that gathers the requests of current firmware.
    """
    await _change(hass, LEGACY_ALARM_SOUND)

    assert [
        request for request in fake_device.wire if request.get("method") == "set"
    ] == [{"method": "set"} | store.content]
