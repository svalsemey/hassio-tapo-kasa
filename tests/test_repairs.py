"""Tests of the fix flow of the repair issue of the Tapo / Kasa integration.

The flow is opened and answered through the HTTP API of the repairs, as the
interface does. The sensors of some detections of the simulated camera were
left disabled before the setup, while their switches are on.
"""

from collections.abc import Callable, Coroutine
from datetime import timedelta
from functools import partial
from http import HTTPStatus
from typing import Any, Final

from custom_components.tapo_kasa.const import DOMAIN
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.config_entries import RELOAD_AFTER_UPDATE_DELAY, ConfigEntryState
from homeassistant.const import SERVICE_TURN_OFF, SERVICE_TURN_ON, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component

from .conftest import ENTRY_ID, advance, entered_states
from .fake_device import FakeDevice
from .test_disabled_sensors import (
    INTEGRATION,
    ISSUE_ID,
    QUERIES,
    USER,
    issue_of,
    listed,
    set_up,
    switch,
    turn,
    turn_all_on,
)

# Address of the fix flows in the API of the repairs.
FIX: Final = "/api/repairs/issues/fix"

# Time after which Home Assistant reloads an entry one of whose entities was
# enabled, and the last second of it.
RELOAD: Final = timedelta(seconds=RELOAD_AFTER_UPDATE_DELAY)
SECOND: Final = timedelta(seconds=1)

# Detections the issue is about once the entry is set up.
TOLD: Final = ("person", "tamper")

# Chooses an option of the menu of the flow and returns the result.
type Choose = Callable[[str], Coroutine[Any, Any, dict[str, Any]]]

# Opens the flow of the issue and returns what chooses an option of its menu.
type Open = Callable[[], Coroutine[Any, Any, Choose]]

# What happens to a detection while the dialog of the flow is open.
type Meanwhile = Callable[[HomeAssistant, str], Coroutine[Any, Any, None]]


@pytest.fixture(name="platforms")
def platforms_fixture() -> list[Platform]:
    """Limit the integration to the detection sensors and their switches."""
    return [Platform.BINARY_SENSOR, Platform.SWITCH]


@pytest.fixture(name="stream_account")
def stream_account_fixture() -> bool:
    """Give the entry the camera account, without which no detection is received."""
    return True


@pytest.fixture(name="sensors")
async def sensors_fixture(
    hass: HomeAssistant, fake_device: FakeDevice, mock_config_entry: MockConfigEntry
) -> dict[str, er.RegistryEntry]:
    """Set the entry up with sensors left disabled; return them by detection.

    The vehicle detection is turned off, the other ones are on.
    """
    mock_config_entry.add_to_hass(hass)
    turn_all_on(fake_device)
    turn(fake_device, QUERIES["vehicle"], "off")
    keys = (*TOLD, "vehicle")
    sensors = dict(zip(keys, await set_up(hass, mock_config_entry, *keys), strict=True))
    assert listed(hass) == "- Person\n- Tamper"
    return sensors


@pytest.fixture(name="open_flow")
async def open_flow_fixture(
    hass: HomeAssistant, hass_client: ClientSessionGenerator
) -> Open:
    """Return what opens the fix flow of the issue, as the user does."""
    assert await async_setup_component(hass, "repairs", {})
    client = await hass_client()

    async def answer(url: str, content: dict[str, str]) -> dict[str, Any]:
        """Send a request of the dialog and return what it shows next."""
        response = await client.post(url, json=content)
        assert response.status == HTTPStatus.OK
        await hass.async_block_till_done()
        return await response.json()

    async def open_flow() -> Choose:
        """Open the flow on its menu and return what chooses an option of it."""
        menu = await answer(FIX, {"handler": DOMAIN, "issue_id": ISSUE_ID})
        assert menu["type"] == "menu"
        assert menu["step_id"] == "init"
        assert menu["menu_options"] == ["confirm", "ignore"]
        return lambda option: answer(
            f"{FIX}/{menu['flow_id']}", {"next_step_id": option}
        )

    return open_flow


def disabled_by(
    hass: HomeAssistant, sensors: dict[str, er.RegistryEntry]
) -> dict[str, er.RegistryEntryDisabler | None]:
    """Return what disables each of some sensors now, by detection."""
    registry = er.async_get(hass)
    return {
        key: registry.async_get(sensor.entity_id).disabled_by
        for key, sensor in sensors.items()
    }


async def change(
    hass: HomeAssistant,
    key: str,
    *,
    disabler: er.RegistryEntryDisabler | None,
) -> None:
    """Enable or disable the sensor of a detection, as the user does."""
    registry = er.async_get(hass)
    (entity_id,) = (
        entity.entity_id
        for entity in er.async_entries_for_config_entry(registry, ENTRY_ID)
        if entity.domain == Platform.BINARY_SENSOR and entity.translation_key == key
    )
    registry.async_update_entity(entity_id, disabled_by=disabler)


async def turn_off(hass: HomeAssistant, key: str) -> None:
    """Turn a detection off by its switch."""
    await switch(hass, key, SERVICE_TURN_OFF)


async def test_enable(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    sensors: dict[str, er.RegistryEntry],
    open_flow: Open,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the flow enables the sensors of the issue, which then show.

    Home Assistant reloads the entry by itself, once, half a minute later.
    """
    states = entered_states(mock_config_entry)
    choose = await open_flow()
    result = await choose("confirm")

    assert result["type"] == "create_entry"
    assert disabled_by(hass, sensors) == {
        "person": None,
        "tamper": None,
        "vehicle": INTEGRATION,
    }
    assert issue_of(hass) is None

    await advance(hass, freezer, RELOAD - SECOND)
    assert states == []
    await advance(hass, freezer, SECOND)
    reloaded = [
        ConfigEntryState.UNLOAD_IN_PROGRESS,
        ConfigEntryState.NOT_LOADED,
        ConfigEntryState.SETUP_IN_PROGRESS,
        ConfigEntryState.LOADED,
    ]
    assert states == reloaded
    await advance(hass, freezer, 2 * RELOAD)
    assert states == reloaded
    assert [
        key for key, sensor in sensors.items() if hass.states.get(sensor.entity_id)
    ] == [*TOLD]
    assert issue_of(hass) is None


@pytest.mark.parametrize(
    ("meanwhile", "disabler"),
    [
        pytest.param(partial(change, disabler=USER), USER, id="disabled_by_the_user"),
        pytest.param(partial(change, disabler=None), None, id="enabled"),
        pytest.param(turn_off, INTEGRATION, id="turned_off"),
    ],
)
async def test_sensor_changed_while_the_dialog_is_open(
    hass: HomeAssistant,
    sensors: dict[str, er.RegistryEntry],
    open_flow: Open,
    meanwhile: Meanwhile,
    disabler: er.RegistryEntryDisabler | None,
) -> None:
    """Test that the flow leaves a sensor that no longer waits for it as it is."""
    choose = await open_flow()
    await meanwhile(hass, "person")
    result = await choose("confirm")

    assert result["type"] == "create_entry"
    assert disabled_by(hass, sensors) == {
        "person": disabler,
        "tamper": None,
        "vehicle": INTEGRATION,
    }
    assert issue_of(hass) is None


async def test_detection_turned_on_while_the_dialog_is_open(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    sensors: dict[str, er.RegistryEntry],
    open_flow: Open,
) -> None:
    """Test that the flow enables the sensors it showed only.

    The issue comes back for the other one as the entry is set up again.
    """
    choose = await open_flow()
    await switch(hass, "vehicle", SERVICE_TURN_ON)
    assert listed(hass) == "- Person\n- Vehicle\n- Tamper"
    result = await choose("confirm")

    assert result["type"] == "create_entry"
    assert disabled_by(hass, sensors) == {
        "person": None,
        "tamper": None,
        "vehicle": INTEGRATION,
    }

    await advance(hass, freezer, RELOAD)
    assert listed(hass) == "- Vehicle"


@pytest.mark.parametrize("option", ["confirm", "ignore"])
@pytest.mark.parametrize(
    "meanwhile",
    [
        pytest.param(partial(change, disabler=USER), id="disabled_by_the_user"),
        pytest.param(partial(change, disabler=None), id="enabled"),
        pytest.param(turn_off, id="turned_off"),
    ],
)
async def test_nothing_left_to_enable(
    hass: HomeAssistant,
    sensors: dict[str, er.RegistryEntry],
    open_flow: Open,
    meanwhile: Meanwhile,
    option: str,
) -> None:
    """Test that the flow tells that the issue went while its dialog was open."""
    choose = await open_flow()
    for key in TOLD:
        await meanwhile(hass, key)
    before = disabled_by(hass, sensors)
    result = await choose(option)

    assert result["type"] == "abort"
    assert result["reason"] == "nothing_to_enable"
    assert disabled_by(hass, sensors) == before
    assert issue_of(hass) is None


async def test_other_sensor_left_to_enable(
    hass: HomeAssistant, sensors: dict[str, er.RegistryEntry], open_flow: Open
) -> None:
    """Test that the issue stays for a sensor the dialog did not show."""
    choose = await open_flow()
    await switch(hass, "vehicle", SERVICE_TURN_ON)
    for key in TOLD:
        await turn_off(hass, key)
    result = await choose("confirm")

    assert result["type"] == "abort"
    assert result["reason"] == "nothing_to_enable"
    assert {*disabled_by(hass, sensors).values()} == {INTEGRATION}
    assert listed(hass) == "- Vehicle"


@pytest.mark.usefixtures("sensors")
@pytest.mark.parametrize("option", ["confirm", "ignore"])
async def test_entry_removed_while_the_dialog_is_open(
    hass: HomeAssistant, open_flow: Open, option: str
) -> None:
    """Test that the flow of a camera removed meanwhile ends without a failure."""
    choose = await open_flow()
    await hass.config_entries.async_remove(ENTRY_ID)
    await hass.async_block_till_done()
    result = await choose(option)

    assert result["type"] == "abort"
    assert result["reason"] == "nothing_to_enable"
    assert issue_of(hass) is None


async def test_enable_without_the_camera(
    hass: HomeAssistant,
    sensors: dict[str, er.RegistryEntry],
    open_flow: Open,
) -> None:
    """Test that the sensors of an entry that is not loaded show after its next setup."""
    assert await hass.config_entries.async_unload(ENTRY_ID)
    choose = await open_flow()
    result = await choose("confirm")

    assert result["type"] == "create_entry"
    assert issue_of(hass) is None
    assert await hass.config_entries.async_setup(ENTRY_ID)
    await hass.async_block_till_done()
    assert hass.states.get(sensors["person"].entity_id) is not None
    assert hass.states.get(sensors["tamper"].entity_id) is not None


@pytest.mark.parametrize(
    "change_entity",
    [
        pytest.param(
            partial(er.EntityRegistry.async_update_entity, disabled_by=USER),
            id="disabled_by_the_user",
        ),
        pytest.param(er.EntityRegistry.async_remove, id="removed"),
    ],
)
async def test_nothing_left_to_enable_without_the_camera(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    sensors: dict[str, er.RegistryEntry],
    open_flow: Open,
    change_entity: Callable[[er.EntityRegistry, str], object],
) -> None:
    """Test that the flow ends an issue that an entry not loaded no longer follows."""
    assert await hass.config_entries.async_unload(ENTRY_ID)
    for key in TOLD:
        change_entity(entity_registry, sensors[key].entity_id)
    await hass.async_block_till_done()
    assert issue_of(hass) is not None

    choose = await open_flow()
    result = await choose("confirm")

    assert result["type"] == "abort"
    assert result["reason"] == "nothing_to_enable"
    assert issue_of(hass) is None


async def test_ignore(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    sensors: dict[str, er.RegistryEntry],
    open_flow: Open,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the flow ignores the issue and leaves the sensors as they are."""
    states = entered_states(mock_config_entry)
    choose = await open_flow()
    result = await choose("ignore")

    assert result["type"] == "abort"
    assert result["reason"] == "issue_ignored"
    assert listed(hass) == "- Person\n- Tamper"
    assert issue_of(hass).dismissed_version is not None
    assert {*disabled_by(hass, sensors).values()} == {INTEGRATION}

    await advance(hass, freezer, 2 * RELOAD)
    assert states == []
