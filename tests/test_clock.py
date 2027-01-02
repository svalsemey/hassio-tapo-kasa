"""Tests of the clock synchronisation of the Tapo / Kasa integration.

The camera answers ONVIF through OnvifWire on the HTTP mock, with a clock of
its own that the synchronisation sets. The entry has the camera account and
the option on, so that its setup starts the synchronisation. The tests that
add the detection sensors also run the event manager, which shares the
ONVIF service of the camera.

A SMART hub takes the time through its control channel, on the simulated
device, without the camera account.
"""

from dataclasses import replace
from datetime import timedelta
from functools import partial
import logging
from typing import Any, Final

from aiohttp import ClientConnectionError
from custom_components.tapo_kasa.clock import async_start_clock, sets_own_clock
from custom_components.tapo_kasa.const import CONF_TIME_SYNC
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.const import STATE_OFF, STATE_ON, Platform
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .conftest import missed_refresh, setup_integration
from .fake_device import FakeCall, FakeDevice, FakeResult
from .test_events import (
    EVENTS_LOGGER,
    MOTION,
    RETRY_DELAYS as EVENTS_RETRY_DELAYS,
    Pulls,
    failures,
    motion,
    track_states,
    until,
)
from .wire_onvif import DEVICE_TIME, INVALID, OnvifWire
from .wire_rtsp import async_settle

# Parent of the loggers of the clock synchronisation and of the events.
INTEGRATION_LOGGER: Final = "custom_components.tapo_kasa"

# Logger of the clock synchronisation.
CLOCK_LOGGER: Final = "custom_components.tapo_kasa.clock"

# Message of a failure to set the clock of the simulated camera.
FAILURE: Final = (
    "Clock of Living room camera not set: Unexpected answer from the device"
)

# Message of a turn that leaves the clock of the simulated camera alone.
LEFT_ALONE: Final = "Clock of Living room camera left alone: it is right already"

# Seconds between two readings of the clock, and delays in seconds before the
# attempts that follow a failure, in order.
INTERVAL: Final = 3600
RETRY_DELAYS: Final = (60, 120, 240, 480, 960, 1920, INTERVAL)

# Offset from UTC, in minutes, and time zone the SMART hub answers.
HUB_ZONE: Final = {"time_diff": 60, "region": "Europe/Paris"}

# Offset and time zone picked in the Tapo app while the entry runs.
OTHER_ZONE: Final = {"time_diff": -300, "region": "America/New_York"}


@pytest.fixture(name="platforms")
def platforms_fixture() -> list[Platform]:
    """Set the entry up without any platform."""
    return []


@pytest.fixture(name="stream_account")
def stream_account_fixture() -> bool:
    """Give the entry the camera account, which ONVIF takes."""
    return True


@pytest.fixture(name="options")
def options_fixture() -> dict[str, Any]:
    """Turn the synchronisation of the clock on."""
    return {CONF_TIME_SYNC: True}


def settings(wire: OnvifWire) -> int:
    """Return how many times the clock of the camera was set."""
    return wire.operations().count("SetSystemDateAndTime")


def set_times(wire: OnvifWire, count: int) -> bool:
    """Tell whether the clock of the camera was set a number of times."""
    return settings(wire) == count


def logged(caplog: pytest.LogCaptureFixture) -> list[tuple[int, str]]:
    """Return the level and the message of each record of the synchronisation."""
    return [
        (record.levelno, record.message)
        for record in caplog.records
        if record.name == CLOCK_LOGGER
    ]


def left_alone(caplog: pytest.LogCaptureFixture, count: int) -> bool:
    """Tell whether a right clock was left alone a number of times."""
    return caplog.messages.count(LEFT_ALONE) == count


def hub_settings(device: FakeDevice) -> int:
    """Return how many times the clock of a SMART hub was set."""
    return len(device.requests("set_device_time"))


def hub_setting(timestamp: int) -> FakeCall:
    """Return the request that sets the clock of the SMART hub to Unix seconds."""
    return FakeCall("set_device_time", {"timestamp": timestamp} | HUB_ZONE)


async def _advance(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float = INTERVAL
) -> None:
    """Move the time, to the next hourly setting by default, and run what is due."""
    freezer.tick(seconds)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def test_clock_set_hourly(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    onvif: OnvifWire,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the clock of the camera is set at once, then every hour."""
    await setup_integration(hass, mock_config_entry)
    await until(partial(set_times, onvif, 1))
    assert onvif.now == dt_util.utcnow().replace(microsecond=0)

    onvif.now -= timedelta(minutes=7)
    await _advance(hass, freezer)
    await until(partial(set_times, onvif, 2))

    assert onvif.now == dt_util.utcnow().replace(microsecond=0)


async def test_right_clock_left_alone(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the clock of the camera is only set once it is off.

    It loses two seconds an hour, and is more than five seconds late at the
    fourth turn.
    """
    caplog.set_level(logging.DEBUG, logger=CLOCK_LOGGER)
    onvif.now = dt_util.utcnow().replace(microsecond=0)
    await setup_integration(hass, mock_config_entry)
    await until(partial(left_alone, caplog, 1))
    for turn in (2, 3):
        onvif.now += timedelta(seconds=INTERVAL - 2)
        await _advance(hass, freezer)
        await until(partial(left_alone, caplog, turn))
    assert settings(onvif) == 0

    onvif.now += timedelta(seconds=INTERVAL - 2)
    await _advance(hass, freezer)
    await until(partial(set_times, onvif, 1))

    assert onvif.now == dt_util.utcnow().replace(microsecond=0)
    assert left_alone(caplog, 3)


async def test_right_clock_ends_the_failures(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a clock that became right by itself after a setting that failed."""
    caplog.set_level(logging.DEBUG, logger=CLOCK_LOGGER)
    onvif.fail("SetSystemDateAndTime", INVALID)
    await setup_integration(hass, mock_config_entry)
    await until(partial(set_times, onvif, 1))

    onvif.now = dt_util.utcnow() + timedelta(seconds=RETRY_DELAYS[0])
    await _advance(hass, freezer, RETRY_DELAYS[0])
    await until(partial(left_alone, caplog, 1))

    assert settings(onvif) == 1
    assert logged(caplog) == [
        (logging.WARNING, FAILURE),
        (logging.DEBUG, LEFT_ALONE),
        (logging.INFO, "Clock of Living room camera is in step again"),
    ]


async def test_failures_logged_once(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a failure is a warning once, then debug until the clock is set."""
    caplog.set_level(logging.DEBUG, logger=CLOCK_LOGGER)
    onvif.fail("SetSystemDateAndTime", INVALID, INVALID)

    await setup_integration(hass, mock_config_entry)
    await until(partial(set_times, onvif, 1))
    for count, delay in enumerate((*RETRY_DELAYS[:2], INTERVAL), 2):
        await _advance(hass, freezer, delay)
        await until(partial(set_times, onvif, count))

    assert logged(caplog) == [
        (logging.WARNING, FAILURE),
        (logging.DEBUG, FAILURE),
        (logging.INFO, "Clock of Living room camera is in step again"),
    ]


async def test_failures_retried_sooner(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    onvif: OnvifWire,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a failed setting is tried again after a minute, then less often.

    The delays grow up to the hour, and start again after a success.
    """
    attempts = len(RETRY_DELAYS) + 1
    onvif.fail("SetSystemDateAndTime", *(INVALID for _ in range(attempts)))
    await setup_integration(hass, mock_config_entry)
    await until(partial(set_times, onvif, 1))

    for count, delay in enumerate((*RETRY_DELAYS, INTERVAL, INTERVAL), 1):
        await _advance(hass, freezer, delay - 1)
        assert settings(onvif) == count
        await _advance(hass, freezer, 1)
        await until(partial(set_times, onvif, count + 1))

    onvif.fail("SetSystemDateAndTime", INVALID)
    await _advance(hass, freezer)
    await until(partial(set_times, onvif, attempts + 3))
    await _advance(hass, freezer, RETRY_DELAYS[0])
    await until(partial(set_times, onvif, attempts + 4))


@pytest.mark.parametrize(
    "missed", [pytest.param(1, id="restart"), pytest.param(4, id="outage")]
)
@pytest.mark.usefixtures("freezer")
async def test_clock_set_after_an_outage(
    hass: HomeAssistant,
    onvif: OnvifWire,
    mock_config_entry: MockConfigEntry,
    missed: int,
) -> None:
    """Test that a camera that lost its clock gets the time as soon as it is back.

    A restart may be short enough for a single refresh to miss it.
    """
    await setup_integration(hass, mock_config_entry)
    await until(partial(set_times, onvif, 1))
    (root,) = mock_config_entry.runtime_data.coordinators.values()

    with missed_refresh(root):
        for _ in range(missed):
            await root.async_refresh()
    onvif.now -= timedelta(days=300)
    await root.async_refresh()
    await until(partial(set_times, onvif, 2))

    assert onvif.now == dt_util.utcnow().replace(microsecond=0)


@pytest.mark.parametrize("fixture_name", ["hub_h100"])
@pytest.mark.parametrize("stream_account", [False])
async def test_hub_clock_set_after_an_outage(
    hass: HomeAssistant, fake_device: FakeDevice, mock_config_entry: MockConfigEntry
) -> None:
    """Test that a SMART hub gets the time as soon as it is back."""
    await setup_integration(hass, mock_config_entry)
    await until(lambda: hub_settings(fake_device) == 1)
    root = mock_config_entry.runtime_data.coordinators[fake_device.device_id]

    with missed_refresh(root):
        await root.async_refresh()
    await root.async_refresh()

    await until(lambda: hub_settings(fake_device) == 2)


@pytest.mark.parametrize("fixture_name", ["hub_h100"])
@pytest.mark.parametrize("stream_account", [False])
@pytest.mark.usefixtures("freezer")
@pytest.mark.parametrize(
    ("answer", "zones"),
    [
        pytest.param(OTHER_ZONE, [HUB_ZONE, OTHER_ZONE], id="other_zone"),
        pytest.param(-1002, [HUB_ZONE], id="refused"),
    ],
)
async def test_hub_zone_read_before_the_clock_is_set(
    hass: HomeAssistant,
    fake_device: FakeDevice,
    mock_config_entry: MockConfigEntry,
    answer: FakeResult,
    zones: list[dict[str, Any]],
) -> None:
    """Test a zone changed in the Tapo app since the hourly read of the clock.

    The clock is set with the zone the hub has now, and left alone when the
    hub does not tell it. The first setting made the clock due, so it is read
    before the zone changes: no refresh brings the new one.
    """
    await setup_integration(hass, mock_config_entry)
    await until(lambda: hub_settings(fake_device) == 1)
    root = mock_config_entry.runtime_data.coordinators[fake_device.device_id]
    await root.async_refresh()
    reads = len(fake_device.requests("get_device_time"))
    fake_device.set("get_device_time", answer)

    with missed_refresh(root):
        await root.async_refresh()
    await root.async_refresh()
    await until(lambda: len(fake_device.requests("get_device_time")) > reads)
    await async_settle()

    now = int(dt_util.utcnow().timestamp())
    assert [call.params for call in fake_device.requests("set_device_time")] == [
        {"timestamp": now} | zone for zone in zones
    ]


@pytest.mark.parametrize(("platforms", "options"), [([Platform.BINARY_SENSOR], {})])
async def test_option_off(
    hass: HomeAssistant, onvif: OnvifWire, mock_config_entry: MockConfigEntry
) -> None:
    """Test that the clock is left alone unless the option asks for it.

    The events of the detection sensors tell when the setup is over.
    """
    await setup_integration(hass, mock_config_entry)
    await until(lambda: "PullMessages" in onvif.operations())

    assert settings(onvif) == 0


@pytest.mark.parametrize("stream_account", [False])
async def test_without_camera_account(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that an entry without the camera account cannot have its clock set."""
    await setup_integration(hass, mock_config_entry)
    await hass.async_block_till_done()

    assert not onvif.calls
    assert (
        "Clock of Living room camera cannot be set: it needs the camera account"
        in caplog.text
    )


async def test_stops_with_entry(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    onvif: OnvifWire,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the synchronisation ends when the entry is unloaded."""
    await setup_integration(hass, mock_config_entry)
    await until(partial(set_times, onvif, 1))

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await _advance(hass, freezer)

    assert settings(onvif) == 1


@pytest.mark.usefixtures("no_idle_pause")
@pytest.mark.parametrize(("platforms", "options"), [([Platform.BINARY_SENSOR], {})])
async def test_clock_set_under_events(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that setting the clock leaves the events of the entry working.

    The subscription held under the former clock is refused once, then
    replaced at once, without any failure reported. The clock is set while
    the camera holds a pull, the way it happens most of the time: that pull is
    answered, and the next one refused.
    """
    freezer.move_to(DEVICE_TIME + timedelta(minutes=2))
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    pulls = Pulls(onvif)
    await setup_integration(hass, mock_config_entry)
    await pulls.wait()

    hass.config_entries.async_update_entry(
        mock_config_entry, options={CONF_TIME_SYNC: True}
    )
    async_start_clock(hass, mock_config_entry)
    await until(partial(set_times, onvif, 1))

    await pulls.release()
    assert onvif.operations().count("CreatePullPointSubscription") == 1
    await pulls.release()
    await pulls.release(motion("true"))

    assert onvif.operations().count("CreatePullPointSubscription") == 2
    assert hass.states.get(MOTION).state == STATE_ON
    assert not failures(caplog)


@pytest.mark.usefixtures("no_idle_pause")
@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
async def test_restart_with_a_wrong_clock_under_events(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the detections stay through a short restart that loses the clock.

    The events subscribe again before the coordinator finds the camera back. The
    clock set then gets that young subscription refused, for the second time in a
    row, and it is replaced at once as well.
    """
    freezer.move_to(DEVICE_TIME)
    caplog.set_level(logging.DEBUG, logger=INTEGRATION_LOGGER)
    pulls = Pulls(onvif)
    await setup_integration(hass, mock_config_entry)
    await until(partial(left_alone, caplog, 1))
    await pulls.wait()
    await pulls.release()
    (root,) = mock_config_entry.runtime_data.coordinators.values()
    states = track_states(hass, MOTION)

    with missed_refresh(root):
        await root.async_refresh()
    onvif.now -= timedelta(days=300)
    onvif.expire()
    await pulls.release()
    await root.async_refresh()
    await until(partial(set_times, onvif, 1))
    await pulls.release()
    await pulls.release()
    await pulls.release(motion("true"))

    assert states == [STATE_ON]
    assert not failures(caplog)


@pytest.mark.usefixtures("no_idle_pause")
@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
async def test_right_clock_under_events(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a clock left alone changes nothing for the events.

    The subscription goes on. A young one lost for the second time in a row is
    a failure, which only a clock set meanwhile would explain.
    """
    freezer.move_to(DEVICE_TIME)
    caplog.set_level(logging.DEBUG, logger=INTEGRATION_LOGGER)
    pulls = Pulls(onvif)
    await setup_integration(hass, mock_config_entry)
    await until(partial(left_alone, caplog, 1))
    await pulls.wait()
    await pulls.release()
    assert onvif.operations().count("CreatePullPointSubscription") == 1
    (root,) = mock_config_entry.runtime_data.coordinators.values()

    onvif.expire()
    await pulls.release()
    with missed_refresh(root):
        await root.async_refresh()
    await root.async_refresh()
    await until(partial(left_alone, caplog, 2))
    onvif.expire()
    await pulls.release(wait=False)
    await until(lambda: failures(caplog) == [logging.WARNING])

    assert onvif.operations().count("CreatePullPointSubscription") == 2
    assert settings(onvif) == 0


@pytest.mark.usefixtures("no_idle_pause")
@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
async def test_outage_with_a_wrong_clock_under_events(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the detections are back at once after an outage that loses the clock.

    The camera answers the events first. Its clock is only set once the subscription
    under way is created, whose refusal is the second in a row.
    """
    freezer.move_to(DEVICE_TIME)
    caplog.set_level(logging.DEBUG, logger=INTEGRATION_LOGGER)
    pulls = Pulls(onvif)
    await setup_integration(hass, mock_config_entry)
    await until(partial(left_alone, caplog, 1))
    await pulls.wait()
    await pulls.release()
    (root,) = mock_config_entry.runtime_data.coordinators.values()

    onvif.fail("CreatePullPointSubscription", ClientConnectionError())
    onvif.expire()
    with missed_refresh(root):
        await root.async_refresh()
        await pulls.release(wait=False)
        await until(lambda: failures(caplog) == [logging.WARNING])
    onvif.now -= timedelta(days=300)
    subscribing = onvif.hold("GetCapabilities")
    await _advance(hass, freezer, EVENTS_RETRY_DELAYS[0])
    await until(lambda: "GetCapabilities" in onvif.waiting)
    await root.async_refresh()
    await async_settle()
    assert set_times(onvif, 0)
    subscribing.set()
    await until(partial(set_times, onvif, 1))
    await pulls.wait()
    await pulls.release()
    await pulls.release()

    assert onvif.operations().count("CreatePullPointSubscription") == 4
    assert hass.states.get(MOTION).state == STATE_OFF
    assert failures(caplog) == [logging.WARNING]


@pytest.mark.usefixtures("no_idle_pause")
@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
async def test_refusal_while_the_clock_is_set(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a camera whose clock moves before it answers the setting.

    It then refuses the young subscription that followed its restart. The next one
    waits for the end of the setting, and nothing is reported.
    """
    freezer.move_to(DEVICE_TIME)
    caplog.set_level(logging.DEBUG, logger=INTEGRATION_LOGGER)
    pulls = Pulls(onvif)
    await setup_integration(hass, mock_config_entry)
    await until(partial(left_alone, caplog, 1))
    await pulls.wait()
    await pulls.release()
    (root,) = mock_config_entry.runtime_data.coordinators.values()
    states = track_states(hass, MOTION)

    with missed_refresh(root):
        await root.async_refresh()
    onvif.now -= timedelta(days=300)
    onvif.expire()
    await pulls.release()
    setting = onvif.hold("SetSystemDateAndTime")
    await root.async_refresh()
    await until(lambda: "SetSystemDateAndTime" in onvif.waiting)
    onvif.now += timedelta(days=300)
    await pulls.release(wait=False)
    await async_settle()
    assert onvif.operations().count("CreatePullPointSubscription") == 2

    setting.set()
    await pulls.wait()
    await pulls.release(motion("true"))
    assert onvif.operations().count("CreatePullPointSubscription") == 3
    assert states == [STATE_ON]
    assert not failures(caplog)


@pytest.mark.parametrize("fixture_name", ["hub_h100"])
@pytest.mark.parametrize("stream_account", [False])
async def test_hub_clock_set_hourly(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fake_device: FakeDevice,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the clock of a SMART hub is set at once, then every hour.

    The offset from UTC and the time zone go back as the hub answered them.
    """
    await setup_integration(hass, mock_config_entry)
    await until(lambda: hub_settings(fake_device) == 1)
    first = int(dt_util.utcnow().timestamp())

    await _advance(hass, freezer)
    await until(lambda: hub_settings(fake_device) == 2)

    assert fake_device.requests("set_device_time") == [
        hub_setting(first),
        hub_setting(first + INTERVAL),
    ]


@pytest.mark.parametrize("fixture_name", ["hub_h100"])
@pytest.mark.parametrize("stream_account", [False])
@pytest.mark.parametrize(
    ("gap", "times"),
    [
        pytest.param(-5, 0, id="late_within"),
        pytest.param(5, 0, id="ahead_within"),
        pytest.param(-6, 1, id="late"),
        pytest.param(6, 1, id="ahead"),
    ],
)
async def test_right_hub_clock_left_alone(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    fake_device: FakeDevice,
    mock_config_entry: MockConfigEntry,
    gap: int,
    times: int,
) -> None:
    """Test that the clock of a SMART hub is only set once it is off."""
    freezer.move_to(DEVICE_TIME)
    caplog.set_level(logging.DEBUG, logger=CLOCK_LOGGER)
    fake_device.set(
        "get_device_time", {"timestamp": int(DEVICE_TIME.timestamp()) + gap} | HUB_ZONE
    )
    await setup_integration(hass, mock_config_entry)
    await until(
        lambda: hub_settings(fake_device) + caplog.text.count("left alone") == 1
    )

    assert hub_settings(fake_device) == times


@pytest.mark.parametrize("fixture_name", ["hub_h100"])
@pytest.mark.parametrize("stream_account", [False])
async def test_hub_clock_without_zone(
    hass: HomeAssistant, fake_device: FakeDevice, mock_config_entry: MockConfigEntry
) -> None:
    """Test a SMART hub that does not answer its clock: only the time is sent."""
    fake_device.set("get_device_time", -1002)

    await setup_integration(hass, mock_config_entry)
    await until(lambda: hub_settings(fake_device) == 1)

    assert fake_device.requests("set_device_time") == [
        FakeCall("set_device_time", {"timestamp": int(dt_util.utcnow().timestamp())})
    ]


@pytest.mark.parametrize("fixture_name", ["hub_h100"])
@pytest.mark.parametrize("stream_account", [False])
async def test_hub_clock_failures_logged_once(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    fake_device: FakeDevice,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a failure of a SMART hub is a warning once, then debug."""
    caplog.set_level(logging.DEBUG, logger=CLOCK_LOGGER)
    fake_device.set("set_device_time", [-1008, -1008, 0])

    await setup_integration(hass, mock_config_entry)
    await until(lambda: hub_settings(fake_device) == 1)
    for count in (2, 3):
        await _advance(hass, freezer)
        await until(lambda count=count: hub_settings(fake_device) == count)

    assert [(level, message.split(":")[0]) for level, message in logged(caplog)] == [
        (logging.WARNING, "Clock of Hallway hub not set"),
        (logging.DEBUG, "Clock of Hallway hub not set"),
        (logging.INFO, "Clock of Hallway hub is in step again"),
    ]


@pytest.mark.parametrize("fixture_name", ["chime_d100c"])
@pytest.mark.parametrize("stream_account", [False])
async def test_chime_clock_left_alone(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    fake_device: FakeDevice,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a chime, which only reads the time, cannot have its clock set."""
    await setup_integration(hass, mock_config_entry)
    await hass.async_block_till_done()

    assert not fake_device.requests("set_device_time")
    assert "Clock of Hallway chime cannot be set" in caplog.text


@pytest.mark.parametrize(
    ("fixture_name", "expected"),
    [("hub_h100", True), ("hub_h100_legacy", True), ("chime_d100c", False)],
)
@pytest.mark.parametrize("stream_account", [False])
async def test_sets_own_clock(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, expected: bool
) -> None:
    """Test which devices take the time through their control channel."""
    await setup_integration(hass, mock_config_entry)

    assert sets_own_clock(mock_config_entry.runtime_data.device.info) is expected
    assert not sets_own_clock(
        replace(mock_config_entry.runtime_data.device.info, components={})
    )


@pytest.mark.parametrize(
    ("fixture_name", "stream_account"), [("camera_c225", True), ("hub_h100", False)]
)
async def test_clock_of_another_device_left_alone(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    fake_device: FakeDevice,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the device that took the address keeps its clock.

    The turns skipped are failures like the others, each waited for so that
    none is still asking the device when the next one starts, and the clock of
    the device is set again as soon as it answers.
    """
    caplog.set_level(logging.DEBUG, logger=CLOCK_LOGGER)

    def set_count() -> int:
        """Return how many times the clock at the address was set."""
        return settings(onvif) + hub_settings(fake_device)

    await setup_integration(hass, mock_config_entry)
    await until(lambda: set_count() == 1)
    root = mock_config_entry.runtime_data.coordinators[fake_device.device_id]

    with fake_device.displaced():
        await root.async_refresh()
        for turn in (1, 2):
            await _advance(hass, freezer)
            await until(lambda turn=turn: len(logged(caplog)) == turn)
    assert set_count() == 1
    assert [level for level, _ in logged(caplog)] == [logging.WARNING, logging.DEBUG]

    await root.async_refresh()
    await until(lambda: set_count() == 2)
