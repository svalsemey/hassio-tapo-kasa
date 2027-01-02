"""Tests of the rings a doorbell announces or reports around an outage.

An automation ignores what an unavailable entity becomes, so each ring is
checked through the automations it runs: one on the trigger of Home Assistant
for doorbells, and one on the state of the entity, as the README writes it.
"""

from contextlib import AbstractContextManager
from copy import deepcopy
from datetime import timedelta
import logging
from typing import Final
from unittest.mock import Mock, patch

from custom_components.tapo_kasa import async_remove_config_entry_device
from custom_components.tapo_kasa.client import (
    TapoKasaOtherDeviceError,
    TapoKasaTimeoutError,
)
from custom_components.tapo_kasa.client.const import CODE_DEVICE_TIMEOUT
from custom_components.tapo_kasa.const import (
    BATTERY_UPDATE_INTERVAL,
    CHILD_REMOVAL_LISTS,
)
from custom_components.tapo_kasa.rings import async_receive_rings, rings_announced
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.automation import DOMAIN as AUTOMATION_DOMAIN
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.dispatcher import DATA_DISPATCHER
from homeassistant.setup import async_setup_component

from .conftest import HUB_CAMERA_ID, HUB_FIXTURE, advance, setup_integration
from .doorbells import (
    BACK_DOOR_EVENT,
    BACK_DOOR_ID,
    DOORBELL_EVENT,
    DOORBELL_FIXTURE,
    HUB_LISTS,
    LATER,
    LATEST,
    PORCH_EVENT,
    PORT_BACK,
    PORT_WARNING,
    RETRY,
    deliver_ring,
    event_state,
    pair_back_door,
    pair_doorbells,
    rang_now,
    report_alarm,
    unpair_porch,
)
from .fake_device import FakeDevice
from .wire_passthrough import HOST
from .wire_ring import RingWire

# Names of the two automations of a doorbell, which every ring runs once.
BOTH: Final = ["doorbell", "state"]

# Event the automations fire, with their name.
RAN: Final = "test_automation_ran"

# Child of the hub behind each doorbell that is not reached directly.
CHILDREN: Final = {PORCH_EVENT: HUB_CAMERA_ID, BACK_DOOR_EVENT: BACK_DOOR_ID}

# A doorbell reached directly, and hubs that pair one and two doorbells, with
# the doorbell that rings.
DIRECT = pytest.param(DOORBELL_FIXTURE, 0, DOORBELL_EVENT, id="direct")
PAIRED = pytest.param(HUB_FIXTURE, 1, PORCH_EVENT, id="paired")
PAIRED_WITH_ANOTHER = pytest.param(
    HUB_FIXTURE, 2, BACK_DOOR_EVENT, id="paired_with_another"
)

pytestmark = pytest.mark.usefixtures("freezer")


@pytest.fixture(name="platforms")
def platforms_fixture() -> list[Platform]:
    """Limit the integration to the event platform."""
    return [Platform.EVENT]


@pytest.fixture(name="fixture_name")
def fixture_name_fixture() -> str:
    """Return the doorbell reached directly unless a test names a hub."""
    return DOORBELL_FIXTURE


@pytest.fixture(name="doorbells")
def doorbells_fixture() -> int:
    """Return how many doorbells the hub of a test pairs."""
    return 0


@pytest.fixture(name="fake_device")
def fake_device_fixture(fixture_name: str, doorbells: int) -> FakeDevice:
    """Return the simulated device, with the doorbells it pairs."""
    device = FakeDevice.load(fixture_name)
    pair_doorbells(device, doorbells)
    return device


def _unanswered(device: FakeDevice) -> AbstractContextManager[object]:
    """Leave every request to a simulated device unanswered within the context."""
    return patch.object(device, "handle", side_effect=TimeoutError)


async def _async_automate(hass: HomeAssistant, entity_id: str) -> list[str]:
    """Automate a doorbell, and return the names of the automations as they run."""
    triggers = {
        "doorbell": {"trigger": "doorbell.rang", "target": {"entity_id": entity_id}},
        "state": {
            "trigger": "state",
            "entity_id": entity_id,
            "not_from": STATE_UNAVAILABLE,
            "not_to": STATE_UNAVAILABLE,
        },
    }
    assert await async_setup_component(
        hass,
        AUTOMATION_DOMAIN,
        {
            AUTOMATION_DOMAIN: [
                {
                    "alias": name,
                    "triggers": [trigger],
                    "actions": [{"event": RAN, "event_data": {"name": name}}],
                }
                for name, trigger in triggers.items()
            ]
        },
    )
    runs: list[str] = []

    @callback
    def _async_ran(event: Event) -> None:
        """Note the automation that ran."""
        runs.append(event.data["name"])

    hass.bus.async_listen(RAN, _async_ran)
    await hass.async_block_till_done()
    return runs


def _report_ring(device: FakeDevice, entity_id: str) -> None:
    """Make the doorbell behind an entity report a new ring as its last alarm."""
    report_alarm(device.children.get(CHILDREN.get(entity_id, ""), device), str(LATER))


def _listeners(hass: HomeAssistant) -> dict[str, int]:
    """Return how many callbacks listen to each signal of the dispatcher."""
    return {
        str(signal): len(targets)
        for signal, targets in hass.data[DATA_DISPATCHER].items()
        if targets
    }


async def _async_refreshed(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Let every device be read, a paired doorbell last, since it runs on a battery."""
    await advance(hass, freezer, BATTERY_UPDATE_INTERVAL)
    await advance(hass, freezer, BATTERY_UPDATE_INTERVAL)


@pytest.mark.parametrize(("fixture_name", "doorbells", "entity_id"), [DIRECT, PAIRED])
async def test_ring_announced_during_an_outage(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fake_device: FakeDevice,
    mock_config_entry: MockConfigEntry,
    ring_port: RingWire,
    entity_id: str,
) -> None:
    """Test that a ring announced while the readings fail runs the automations.

    The last alarm read once the device answers again is that same ring.
    """
    await setup_integration(hass, mock_config_entry)
    runs = await _async_automate(hass, entity_id)
    coordinators = mock_config_entry.runtime_data.coordinators
    read = [
        coordinators[device_id]
        for device_id in coordinators.keys() & {fake_device.device_id, HUB_CAMERA_ID}
    ]

    with _unanswered(fake_device):
        await _async_refreshed(hass, freezer)
        assert not any(coordinator.last_update_success for coordinator in read)
        assert event_state(hass, entity_id).state == STATE_UNKNOWN

        await deliver_ring(hass, ring_port, HOST)
        assert rang_now(hass, entity_id)
        assert sorted(runs) == BOTH

    rang = event_state(hass, entity_id).state
    _report_ring(fake_device, entity_id)
    await _async_refreshed(hass, freezer)

    assert all(coordinator.last_update_success for coordinator in read)
    assert event_state(hass, entity_id).state == rang
    assert sorted(runs) == BOTH


@pytest.mark.parametrize(
    ("fixture_name", "doorbells", "entity_id", "error"),
    [
        pytest.param(*DIRECT.values, OSError("Address in use"), id="direct_unheard"),
        pytest.param(*PAIRED.values, OSError("Address in use"), id="paired_unheard"),
        pytest.param(*PAIRED_WITH_ANOTHER.values, None, id="paired_with_another"),
    ],
)
async def test_ring_read_after_an_outage(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fake_device: FakeDevice,
    mock_config_entry: MockConfigEntry,
    ring_port: RingWire,
    entity_id: str,
    error: OSError | None,
) -> None:
    """Test that a ring learned by the reads that end an outage runs the automations.

    No announcement rings these doorbells at once, since the port is taken
    or the hub pairs another one: they are unavailable with their device.
    """
    ring_port.error = error
    await setup_integration(hass, mock_config_entry)
    runs = await _async_automate(hass, entity_id)

    with _unanswered(fake_device):
        await _async_refreshed(hass, freezer)
        assert event_state(hass, entity_id).state == STATE_UNAVAILABLE

    _report_ring(fake_device, entity_id)
    await _async_refreshed(hass, freezer)

    assert event_state(hass, entity_id).state not in (STATE_UNAVAILABLE, STATE_UNKNOWN)
    assert sorted(runs) == BOTH


@pytest.mark.parametrize(("fixture_name", "doorbells"), [(HUB_FIXTURE, 1)])
async def test_ring_read_while_the_hub_is_silent(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fake_device: FakeDevice,
    mock_config_entry: MockConfigEntry,
    ring_port: RingWire,
) -> None:
    """Test that a ring read before the hub answers is fired at once while available.

    The announcements of the hub keep its only doorbell available, so its
    last alarm has nothing to wait for.
    """
    await setup_integration(hass, mock_config_entry)
    runs = await _async_automate(hass, PORCH_EVENT)
    coordinators = mock_config_entry.runtime_data.coordinators
    with _unanswered(fake_device):
        await _async_refreshed(hass, freezer)
    _report_ring(fake_device, PORCH_EVENT)

    await coordinators[HUB_CAMERA_ID].async_refresh()
    await hass.async_block_till_done()

    assert not coordinators[fake_device.device_id].last_update_success
    assert rang_now(hass, PORCH_EVENT)
    assert sorted(runs) == BOTH


@pytest.mark.parametrize(("fixture_name", "doorbells"), [(HUB_FIXTURE, 1)])
async def test_announced_ring_fired_once_around_a_lost_port(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fake_device: FakeDevice,
    mock_config_entry: MockConfigEntry,
    ring_port: RingWire,
) -> None:
    """Test that an announced ring is not fired again by the alarm that waited.

    The port is lost after the announcement, so the alarm that reports the
    ring waits for the hub: it is still the ring already fired.
    """
    await setup_integration(hass, mock_config_entry)
    runs = await _async_automate(hass, PORCH_EVENT)
    coordinators = mock_config_entry.runtime_data.coordinators
    hub, porch = coordinators[fake_device.device_id], coordinators[HUB_CAMERA_ID]
    with _unanswered(fake_device):
        await _async_refreshed(hass, freezer)
        await deliver_ring(hass, ring_port, HOST)
    ring_port.lose()
    _report_ring(fake_device, PORCH_EVENT)

    await porch.async_refresh()
    await hass.async_block_till_done()
    assert event_state(hass, PORCH_EVENT).state == STATE_UNAVAILABLE
    await hub.async_refresh()
    await hass.async_block_till_done()

    assert event_state(hass, PORCH_EVENT).state != STATE_UNAVAILABLE
    assert sorted(runs) == BOTH


@pytest.mark.parametrize(("fixture_name", "doorbells"), [(HUB_FIXTURE, 1)])
async def test_first_alarm_read_during_an_outage(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fake_device: FakeDevice,
    mock_config_entry: MockConfigEntry,
    ring_port: RingWire,
) -> None:
    """Test a doorbell that reports its first alarm while its entity is unavailable.

    The first alarm known is history even then, and the next one is a ring
    that waits for the hub.
    """
    ring_port.error = OSError("Address in use")
    device = fake_device.children[HUB_CAMERA_ID]
    report_alarm(device, None)
    await setup_integration(hass, mock_config_entry)
    runs = await _async_automate(hass, PORCH_EVENT)
    coordinators = mock_config_entry.runtime_data.coordinators
    hub, porch = coordinators[fake_device.device_id], coordinators[HUB_CAMERA_ID]
    with _unanswered(fake_device):
        await _async_refreshed(hass, freezer)

    for time in (LATER, LATEST):
        report_alarm(device, str(time))
        await porch.async_refresh()
        await hass.async_block_till_done()
        assert event_state(hass, PORCH_EVENT).state == STATE_UNAVAILABLE
    await hub.async_refresh()
    await hass.async_block_till_done()

    assert rang_now(hass, PORCH_EVENT)
    assert sorted(runs) == BOTH


@pytest.mark.parametrize(
    ("fixture_name", "doorbells", "entity_id"), [PAIRED, PAIRED_WITH_ANOTHER]
)
async def test_ring_waits_for_the_hub(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fake_device: FakeDevice,
    mock_config_entry: MockConfigEntry,
    ring_port: RingWire,
    entity_id: str,
) -> None:
    """Test that a ring read before the hub answers itself is fired once it does.

    The doorbell stays unavailable until then, since its hub has not been
    read again yet.
    """
    ring_port.error = OSError("Address in use")
    await setup_integration(hass, mock_config_entry)
    runs = await _async_automate(hass, entity_id)
    hub, *children = mock_config_entry.runtime_data.coordinators.values()

    with _unanswered(fake_device):
        await _async_refreshed(hass, freezer)
    _report_ring(fake_device, entity_id)
    for child in children:
        await child.async_refresh()
        assert child.last_update_success
    await hass.async_block_till_done()
    assert event_state(hass, entity_id).state == STATE_UNAVAILABLE

    await hub.async_refresh()
    await hass.async_block_till_done()

    assert rang_now(hass, entity_id)
    assert sorted(runs) == BOTH


@pytest.mark.parametrize(("fixture_name", "doorbells"), [(HUB_FIXTURE, 1)])
async def test_ring_waits_for_the_port(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fake_device: FakeDevice,
    mock_config_entry: MockConfigEntry,
    ring_port: RingWire,
) -> None:
    """Test that a ring read while the hub fails is fired once the port is open.

    The press announced next rings once as well, although the hub and then
    its doorbell report both presses later.
    """
    ring_port.error = OSError("Address in use")
    await setup_integration(hass, mock_config_entry)
    runs = await _async_automate(hass, PORCH_EVENT)
    coordinators = mock_config_entry.runtime_data.coordinators
    hub, porch = coordinators[fake_device.device_id], coordinators[HUB_CAMERA_ID]

    with patch.object(hub.device, "async_refresh", side_effect=TapoKasaTimeoutError):
        await _async_refreshed(hass, freezer)
        _report_ring(fake_device, PORCH_EVENT)
        await porch.async_refresh()
        assert porch.last_update_success
        assert event_state(hass, PORCH_EVENT).state == STATE_UNAVAILABLE

        ring_port.error = None
        await advance(hass, freezer, RETRY)
        assert rang_now(hass, PORCH_EVENT)
        assert sorted(runs) == BOTH

        await deliver_ring(hass, ring_port, HOST)
        assert sorted(runs) == BOTH
        freezer.tick(RETRY)
        await deliver_ring(hass, ring_port, HOST)
        assert rang_now(hass, PORCH_EVENT)

    rang = event_state(hass, PORCH_EVENT).state
    await hub.async_refresh()
    report_alarm(fake_device.children[HUB_CAMERA_ID], str(LATEST))
    await porch.async_refresh()
    await hass.async_block_till_done()

    assert event_state(hass, PORCH_EVENT).state == rang
    assert sorted(runs) == sorted(BOTH * 2)


@pytest.mark.parametrize(("fixture_name", "doorbells"), [(HUB_FIXTURE, 2)])
async def test_ring_waiting_for_the_hub_not_told_lost(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fake_device: FakeDevice,
    mock_config_entry: MockConfigEntry,
    ring_port: RingWire,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an announcement whose doorbells are read while their hub still fails.

    The doorbell that rang reports it, but stays unavailable until the hub
    answers: the ring is fired then, and is not told lost meanwhile.
    """
    await setup_integration(hass, mock_config_entry)
    runs = await _async_automate(hass, BACK_DOOR_EVENT)
    hub = mock_config_entry.runtime_data.coordinators[fake_device.device_id]
    with _unanswered(fake_device):
        await _async_refreshed(hass, freezer)
    _report_ring(fake_device, BACK_DOOR_EVENT)

    with (
        caplog.at_level(logging.DEBUG),
        patch.object(hub.device, "async_refresh", side_effect=TapoKasaTimeoutError),
    ):
        await deliver_ring(hass, ring_port, HOST)

    assert event_state(hass, BACK_DOOR_EVENT).state == STATE_UNAVAILABLE
    assert " is lost: " not in caplog.text
    assert (
        "Ring announced by Hallway hub (H200) not found: Porch (D230), Back door"
        " (D230) could not report it" in caplog.text
    )

    await hub.async_refresh()
    await hass.async_block_till_done()

    assert rang_now(hass, BACK_DOOR_EVENT)
    assert sorted(runs) == BOTH


@pytest.mark.parametrize(("fixture_name", "doorbells"), [(HUB_FIXTURE, 2)])
@pytest.mark.parametrize(
    "read",
    [
        pytest.param((), id="nothing_read_yet"),
        pytest.param((HUB_CAMERA_ID, BACK_DOOR_ID), id="ring_waiting_for_the_hub"),
    ],
)
async def test_hub_announcement_ends_the_outage(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fake_device: FakeDevice,
    mock_config_entry: MockConfigEntry,
    ring_port: RingWire,
    caplog: pytest.LogCaptureFixture,
    read: tuple[str, ...],
) -> None:
    """Test that the announcement of a hub not read again yet rings its doorbell at once.

    The hub is read before its two doorbells, which would stay unavailable
    otherwise, and the ring would be told lost. It is not told lost either
    when the read of the hub is what fires it, its doorbell having reported
    it before.
    """
    await setup_integration(hass, mock_config_entry)
    runs = await _async_automate(hass, BACK_DOOR_EVENT)
    with _unanswered(fake_device):
        await _async_refreshed(hass, freezer)
    _report_ring(fake_device, BACK_DOOR_EVENT)
    for device_id in read:
        await mock_config_entry.runtime_data.coordinators[device_id].async_refresh()
    await hass.async_block_till_done()
    assert event_state(hass, BACK_DOOR_EVENT).state == STATE_UNAVAILABLE

    await deliver_ring(hass, ring_port, HOST)

    assert rang_now(hass, BACK_DOOR_EVENT)
    assert sorted(runs) == BOTH
    assert event_state(hass, PORCH_EVENT).state == STATE_UNKNOWN
    assert "Ring announced by" not in caplog.text


@pytest.mark.parametrize(("fixture_name", "doorbells"), [(HUB_FIXTURE, 2)])
async def test_hub_read_before_its_doorbells_are_chosen(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fake_device: FakeDevice,
    mock_config_entry: MockConfigEntry,
    ring_port: RingWire,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that a doorbell the hub no longer pairs is not read for an announcement.

    The list that lets the porch go is the one the announcement has the hub
    read, at the end of an outage. No doorbell reports the ring, so the
    warning names those it may come from.
    """
    await setup_integration(hass, mock_config_entry)
    coordinators = mock_config_entry.runtime_data.coordinators
    unpair_porch(fake_device)
    for _ in range(CHILD_REMOVAL_LISTS - 1):
        await advance(hass, freezer)
    with _unanswered(fake_device):
        await _async_refreshed(hass, freezer)
    assert HUB_CAMERA_ID in coordinators
    porch = fake_device.children[HUB_CAMERA_ID]
    reads = len(porch.requests("getLastAlarmInfo"))

    await deliver_ring(hass, ring_port, HOST)

    assert HUB_CAMERA_ID not in coordinators
    assert len(porch.requests("getLastAlarmInfo")) == reads
    assert "is lost: none of its doorbells (Back door (D230)) reports" in caplog.text


@pytest.mark.parametrize(("fixture_name", "doorbells"), [(HUB_FIXTURE, 2)])
async def test_announcement_leaves_no_listener(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, ring_port: RingWire
) -> None:
    """Test that the reads an announcement starts leave nothing listening."""
    await setup_integration(hass, mock_config_entry)
    listeners = _listeners(hass)

    await deliver_ring(hass, ring_port, HOST)

    assert _listeners(hass) == listeners


@pytest.mark.parametrize(("fixture_name", "doorbells"), [(HUB_FIXTURE, 2)])
async def test_ring_while_the_client_and_the_entry_differ(
    hass: HomeAssistant,
    fake_device: FakeDevice,
    mock_config_entry: MockConfigEntry,
    ring_port: RingWire,
) -> None:
    """Test the announcements while the hub lets one of its two doorbells go.

    The client keeps the doorbells of its latest list, which the entry
    follows a moment later. The one left rings at once as soon as the client
    keeps no other, and a doorbell the client no longer keeps never does.
    """
    await setup_integration(hass, mock_config_entry)
    hub = mock_config_entry.runtime_data.device
    coordinators = mock_config_entry.runtime_data.coordinators
    porch, back_door = coordinators[HUB_CAMERA_ID], coordinators[BACK_DOOR_ID]

    with patch.object(hub, "children", (porch.device,)):
        assert rings_announced(hass, porch)
        assert not rings_announced(hass, back_door)

    held = {
        device_id: coordinator
        for device_id, coordinator in coordinators.items()
        if coordinator is not back_door
    }
    with (
        patch.object(hub, "children", (back_door.device,)),
        patch.dict(coordinators, held, clear=True),
    ):
        assert not rings_announced(hass, porch)
        await deliver_ring(hass, ring_port, HOST)
    assert event_state(hass, PORCH_EVENT).state == STATE_UNKNOWN


async def test_receiver_stopped(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, ring_port: RingWire
) -> None:
    """Test that a receiver that stopped is told of no ring and no change any more."""
    await setup_integration(hass, mock_config_entry)
    (coordinator,) = mock_config_entry.runtime_data.coordinators.values()
    target, follow = Mock(), Mock()

    async_receive_rings(hass, coordinator, target, follow)()
    await deliver_ring(hass, ring_port, HOST)
    ring_port.lose()
    await hass.async_block_till_done()

    target.assert_not_called()
    follow.assert_not_called()


@pytest.mark.parametrize(("fixture_name", "doorbells", "entity_id"), [DIRECT, PAIRED])
async def test_availability_follows_the_port(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fake_device: FakeDevice,
    mock_config_entry: MockConfigEntry,
    ring_port: RingWire,
    caplog: pytest.LogCaptureFixture,
    entity_id: str,
) -> None:
    """Test a doorbell whose readings fail while the port is taken, open, then lost.

    The port is tried again on its own, the warning is logged once and its
    end as well.
    """
    caplog.set_level(logging.INFO)
    ring_port.error = OSError("Address in use")
    await setup_integration(hass, mock_config_entry)
    runs = await _async_automate(hass, entity_id)

    with _unanswered(fake_device):
        await _async_refreshed(hass, freezer)
        assert event_state(hass, entity_id).state == STATE_UNAVAILABLE
        assert caplog.text.count(PORT_WARNING) == 1

        ring_port.error = None
        await advance(hass, freezer, RETRY)
        assert event_state(hass, entity_id).state == STATE_UNKNOWN
        assert caplog.text.count(PORT_BACK) == 1

        ring_port.lose()
        await hass.async_block_till_done()
        assert event_state(hass, entity_id).state == STATE_UNAVAILABLE

        await advance(hass, freezer, RETRY)
        assert len(ring_port.transports) == 2
        await deliver_ring(hass, ring_port, HOST)
        assert rang_now(hass, entity_id)

    assert sorted(runs) == BOTH
    assert caplog.text.count(PORT_WARNING) == 1
    assert caplog.text.count(PORT_BACK) == 1


@pytest.mark.parametrize(("fixture_name", "doorbells"), [(HUB_FIXTURE, 1)])
async def test_port_lost_while_the_readings_work(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    ring_port: RingWire,
) -> None:
    """Test that a doorbell that answers stays available without the announcements."""
    await setup_integration(hass, mock_config_entry)

    ring_port.lose()
    await hass.async_block_till_done()
    assert event_state(hass, PORCH_EVENT).state == STATE_UNKNOWN

    await advance(hass, freezer, RETRY)
    await deliver_ring(hass, ring_port, HOST)
    assert rang_now(hass, PORCH_EVENT)


async def test_lost_port_opened_after_the_wait(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    ring_port: RingWire,
) -> None:
    """Test that a lost port is opened again once the whole wait is over."""
    await setup_integration(hass, mock_config_entry)
    ring_port.lose()

    await advance(hass, freezer, RETRY - timedelta(seconds=1))
    assert len(ring_port.transports) == 1

    await advance(hass, freezer, timedelta(seconds=1))
    assert len(ring_port.transports) == 2


@pytest.mark.parametrize(("fixture_name", "doorbells"), [(HUB_FIXTURE, 1)])
async def test_attempts_dropped_on_unload(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fake_device: FakeDevice,
    mock_config_entry: MockConfigEntry,
    ring_port: RingWire,
) -> None:
    """Test that nothing opens the port once the entry unloaded.

    A doorbell paired meanwhile had the port tried a second time, which
    leaves a single attempt to cancel.
    """
    ring_port.error = OSError("Address in use")
    await setup_integration(hass, mock_config_entry)
    hub = mock_config_entry.runtime_data.coordinators[fake_device.device_id]
    pair_back_door(fake_device)
    await hub.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)
    await hass.config_entries.async_unload(mock_config_entry.entry_id)

    ring_port.error = None
    await advance(hass, freezer, RETRY)

    assert ring_port.transports == []


@pytest.mark.parametrize(("fixture_name", "doorbells"), [(HUB_FIXTURE, 1)])
async def test_attempt_dropped_with_the_last_doorbell(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fake_device: FakeDevice,
    mock_config_entry: MockConfigEntry,
    ring_port: RingWire,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that the port is no longer tried once the hub has no doorbell left.

    It is tried anew for a doorbell paired later, and warned about again.
    """
    ring_port.error = OSError("Address in use")
    await setup_integration(hass, mock_config_entry)
    lists = deepcopy({name: fake_device.responses[name] for name, _member in HUB_LISTS})
    unpair_porch(fake_device)
    for _ in range(CHILD_REMOVAL_LISTS):
        await advance(hass, freezer)
    assert hass.states.get(PORCH_EVENT) is None

    ring_port.error = None
    await advance(hass, freezer, RETRY)
    assert ring_port.transports == []
    assert caplog.text.count(PORT_WARNING) == 1

    ring_port.error = OSError("Address in use")
    fake_device.responses.update(lists)
    await advance(hass, freezer)
    assert event_state(hass, PORCH_EVENT).state == STATE_UNKNOWN
    assert caplog.text.count(PORT_WARNING) == 2


@pytest.mark.parametrize(("fixture_name", "doorbells"), [(HUB_FIXTURE, 1)])
async def test_attempt_replaced_by_a_new_doorbell(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fake_device: FakeDevice,
    mock_config_entry: MockConfigEntry,
    ring_port: RingWire,
) -> None:
    """Test that a doorbell paired meanwhile opens the port, which then stays open."""
    ring_port.error = OSError("Address in use")
    await setup_integration(hass, mock_config_entry)
    ring_port.error = None
    hub = mock_config_entry.runtime_data.coordinators[fake_device.device_id]

    pair_back_door(fake_device)
    await hub.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert ring_port.listening

    await advance(hass, freezer, RETRY)
    assert len(ring_port.transports) == 1


@pytest.mark.parametrize(("fixture_name", "doorbells"), [(HUB_FIXTURE, 2)])
async def test_available_once_alone_on_the_hub(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fake_device: FakeDevice,
    mock_config_entry: MockConfigEntry,
    ring_port: RingWire,
) -> None:
    """Test a doorbell that fails its reads when the other one leaves the hub.

    The announcements of the hub then ring it at once, without any read.
    """
    await setup_integration(hass, mock_config_entry)
    fake_device.refusals[BACK_DOOR_ID] = CODE_DEVICE_TIMEOUT
    await _async_refreshed(hass, freezer)
    assert event_state(hass, BACK_DOOR_EVENT).state == STATE_UNAVAILABLE

    unpair_porch(fake_device)
    for _ in range(CHILD_REMOVAL_LISTS):
        await advance(hass, freezer)
    assert event_state(hass, BACK_DOOR_EVENT).state == STATE_UNKNOWN

    await deliver_ring(hass, ring_port, HOST)
    assert rang_now(hass, BACK_DOOR_EVENT)


@pytest.mark.parametrize(("fixture_name", "doorbells"), [(HUB_FIXTURE, 2)])
async def test_available_once_the_other_doorbell_is_deleted(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    fake_device: FakeDevice,
    mock_config_entry: MockConfigEntry,
    ring_port: RingWire,
) -> None:
    """Test a doorbell that fails its reads when the other one is deleted.

    The user deletes the device as soon as the hub no longer lists it, before
    the client drops it: the announcements ring the one left from then on.
    """
    await setup_integration(hass, mock_config_entry)
    runs = await _async_automate(hass, BACK_DOOR_EVENT)
    porch = device_registry.async_get(
        mock_config_entry.runtime_data.coordinators[HUB_CAMERA_ID].device_id
    )
    assert porch is not None
    fake_device.refusals[BACK_DOOR_ID] = CODE_DEVICE_TIMEOUT
    await _async_refreshed(hass, freezer)

    unpair_porch(fake_device)
    await advance(hass, freezer)
    assert await async_remove_config_entry_device(hass, mock_config_entry, porch)
    device_registry.async_remove_device(porch.id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert event_state(hass, BACK_DOOR_EVENT).state == STATE_UNAVAILABLE

    for _ in range(CHILD_REMOVAL_LISTS):
        await advance(hass, freezer)
    assert event_state(hass, BACK_DOOR_EVENT).state == STATE_UNKNOWN

    await deliver_ring(hass, ring_port, HOST)
    assert rang_now(hass, BACK_DOOR_EVENT)
    assert sorted(runs) == BOTH


@pytest.mark.parametrize(("fixture_name", "doorbells"), [(HUB_FIXTURE, 1)])
async def test_unavailable_out_of_reach_of_the_hub(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fake_device: FakeDevice,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a doorbell its hub lists out of reach is unavailable."""
    await setup_integration(hass, mock_config_entry)

    fake_device.offline(HUB_CAMERA_ID)
    await advance(hass, freezer)
    assert event_state(hass, PORCH_EVENT).state == STATE_UNAVAILABLE

    fake_device.online(HUB_CAMERA_ID)
    await advance(hass, freezer)
    assert event_state(hass, PORCH_EVENT).state == STATE_UNKNOWN


async def test_unavailable_once_its_address_changed_hands(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test that a doorbell is unavailable while another device has its address."""
    await setup_integration(hass, mock_config_entry)
    (root,) = mock_config_entry.runtime_data.coordinators.values()

    with patch.object(
        root.device, "async_refresh", side_effect=TapoKasaOtherDeviceError
    ):
        await root.async_refresh()
    assert event_state(hass, DOORBELL_EVENT).state == STATE_UNAVAILABLE

    await root.async_refresh()
    assert event_state(hass, DOORBELL_EVENT).state == STATE_UNKNOWN


@pytest.mark.parametrize(("fixture_name", "doorbells"), [(HUB_FIXTURE, 1)])
async def test_unavailable_once_the_address_of_its_hub_changed_hands(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fake_device: FakeDevice,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a silent hub whose address another device then takes.

    Its doorbell stays available through the silence, and is unavailable as
    soon as the other device is met, without a read of its own.
    """
    await setup_integration(hass, mock_config_entry)
    hub = mock_config_entry.runtime_data.coordinators[fake_device.device_id]
    with _unanswered(fake_device):
        await _async_refreshed(hass, freezer)
    assert event_state(hass, PORCH_EVENT).state == STATE_UNKNOWN

    with patch.object(
        hub.device, "async_refresh", side_effect=TapoKasaOtherDeviceError
    ):
        await hub.async_refresh()
    assert event_state(hass, PORCH_EVENT).state == STATE_UNAVAILABLE

    await hub.async_refresh()
    await hass.async_block_till_done()
    assert event_state(hass, PORCH_EVENT).state == STATE_UNKNOWN
