"""Tests of the ONVIF event manager of the Tapo / Kasa integration.

The camera answers ONVIF through OnvifWire on the HTTP mock, next to the
wire fake of its control channel, and the manager runs as it does in Home
Assistant, holding its subscription for the detection sensors. Each pull of
the manager is held by the simulated camera until the test releases it, so
that the test decides what every pull brings and when, and how it ends:
with messages, closed without an answer, or with a failure.
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import timedelta
from functools import partial
from itertools import cycle
import logging
from operator import contains
from typing import Final
from unittest.mock import patch

from aiohttp import ClientConnectionError, ServerDisconnectedError
from custom_components.tapo_kasa.binary_sensor import DETECTIONS
from custom_components.tapo_kasa.client import (
    SUBSCRIPTION_LIFETIME,
    TapoKasaOnvifDetection,
)
from custom_components.tapo_kasa.const import CONF_STREAM_PASSWORD, DOMAIN
from custom_components.tapo_kasa.coordinator import TapoKasaCoordinator
from custom_components.tapo_kasa.events import (
    _IDLE_PAUSE,
    TapoKasaDetectionUpdate,
    TapoKasaEventState,
    async_delete_issues,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, Platform
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.helpers.event import async_track_state_change_event

from .conftest import ENTRY_ID, fixtures_to_set_up, missed_refresh, setup_integration
from .fake_device import CAMERA_FIXTURES, HUB_FIXTURES, FakeDevice
from .wire_onvif import (
    NOT_AUTHORIZED,
    NOT_SUPPORTED,
    PASSWORD,
    TEV,
    UNKNOWN_SUBSCRIPTION,
    OnvifFault,
    OnvifWire,
    notification,
    zulu,
)

# Motion sensor of the simulated camera.
MOTION: Final = "binary_sensor.living_room_camera_motion"

# Topic and data item of a motion, and its source on the main lens.
MOTION_TOPIC: Final = "tns1:RuleEngine/CellMotionDetector/Motion"
MAIN_LENS: Final = {"VideoSourceConfigurationToken": "vsconf"}

# Person sensor of the simulated camera, and topic of its messages.
PERSON: Final = "binary_sensor.living_room_camera_person"
PERSON_TOPIC: Final = "tns1:RuleEngine/PeopleDetector/People"

# Topic of a digital input, which no sensor follows.
INPUT_TOPIC: Final = "tns1:Device/Trigger/DigitalInput"

# Loggers of the event manager and of the ONVIF client.
EVENTS_LOGGER: Final = "custom_components.tapo_kasa.events"
ONVIF_LOGGER: Final = "custom_components.tapo_kasa.client.onvif"

# Seconds the manager waits before trying a failed connection again on the
# same subscription.
CONNECTION_PAUSE: Final = 5

# Seconds the connection may keep failing before the subscription is given up.
CONNECTION_DELAY: Final = 75

# Debug record of a failure of the connection tried again.
RETRIED: Final = (
    "Events of Living room camera not pulled, trying again on the same subscription"
)

# Seconds a subscription has to serve for its loss to be made up for at once.
SETTLED: Final = 30

# Debug record of a subscription replaced at once.
SUBSCRIBED_AGAIN: Final = (
    "Subscribing to the events of Living room camera again at once"
)

# Identifier of the repair issue of the test entry.
ISSUE_ID: Final = f"onvif_unavailable_{ENTRY_ID}"

# Seconds a subscription lives without any pull answered before it is reported.
CLOSED_DELAY: Final = 300

# Record of a camera that closes every pull.
CLOSED: Final = (
    "Events of Living room camera are not received: the device closes every request"
    " without an answer"
)

# Identifier of the repair issue of another client of the camera.
SHARED_ID: Final = f"onvif_shared_{ENTRY_ID}"

# Seconds the simulated camera holds a pull that brings nothing.
HELD: Final = 20

# Seconds the client leaves the camera to answer once the wait of a pull ended.
TIME_LIMIT: Final = 10

# Signs of another client that are reported once they come within that many
# seconds, and number of them under which it is gone.
SIGNS: Final = 10
FEW_SIGNS: Final = 8
SIGNS_PERIOD: Final = 900

# How a C260 served the pulls of a client while another subscription was alive,
# one letter for each as in _replay: beside a client that waits as long, with
# somebody walking by then with nobody, twice beside one that waits for a minute,
# beside one that never pulls, and beside one whose pulls are not known.
BESIDE_ANOTHER_CLIENT: Final = {
    "somebody": "HRTRHRRRTTCTTHCHTHTMMMMMMMMMMMMMMMMTMMMMMMMMMMMMMMHTTHTHTHTHT",
    "nobody": "H" + "R" * 46 + "TH" * 11,
    "long waits": "TRRRRCRCRRRRRRRHRRRRRRRRRRRRRRRRRHHTH",
    "long waits, few refusals": "H" + "R" * 66 + "HHH" + "THHTHTHHTHHTHHTHHT" * 9,
    "no pull": "RRRRRRRRRRRRRRRCRRRRHRRRRRRRRRHRHRRRRRRRRRCRTH",
    "not known": (
        "RRRHRRRRRRRRRRRRRRRRRTRHRRRCRHRRRRRRHRCRRHRRRRRTHRRRRRRRRHHR"
        "RRHRRRRRRRRRRTRRRRRRRRCH"
    ),
}

# Time of a message by the clock of the camera, long after the subscription.
LATER: Final = "2026-12-20T13:00:00Z"

# Delays in seconds before the attempts that follow a failure, in order, up to
# the one that raises the repair issue, then the longer ones.
RETRY_DELAYS: Final = (10, 20, 40, 80)
LONG_DELAYS: Final = (160, 320, 600)

# Fixtures of the devices that serve no ONVIF event: the devices of the SMART
# dialect and the hubs, which relay no stream of their cameras.
WITHOUT_EVENTS: Final = sorted(
    set(fixtures_to_set_up())
    .difference(CAMERA_FIXTURES)
    .union(fixtures_to_set_up(HUB_FIXTURES))
)

pytestmark = pytest.mark.usefixtures("no_idle_pause")

# Operations of the camera that create a subscription, in order.
SUBSCRIBE: Final = [
    "GetSystemDateAndTime",
    "GetCapabilities",
    "CreatePullPointSubscription",
    "SetSynchronizationPoint",
]


async def until(condition: Callable[[], object]) -> None:
    """Let the background tasks run until a condition holds."""
    for _ in range(2000):
        if condition():
            return
        await asyncio.sleep(0)
    pytest.fail("The background tasks did not reach the expected state")


def motion(
    value: str, *, operation: str = "Changed", time: str | None = "2026-12-20T12:35:00Z"
) -> str:
    """Return a motion message of the main lens, dated by the device clock."""
    return notification(
        MOTION_TOPIC,
        {"IsMotion": value},
        operation=operation,
        time=time,
        source=MAIN_LENS,
    )


def person(value: str) -> str:
    """Return a person message of the main lens, as a camera that repeats it does."""
    return notification(
        PERSON_TOPIC,
        {"IsPeople": value},
        operation="Initialized",
        time=LATER,
        source=MAIN_LENS,
    )


class Pulls:
    """Hold each pull of the manager until the test releases it."""

    def __init__(self, wire: OnvifWire) -> None:
        """Hold the next pull of the camera, which may have answered others."""
        self._wire = wire
        self._gate = wire.hold("PullMessages")
        self._served = wire.operations().count("PullMessages")

    async def wait(self) -> None:
        """Wait until the manager sent its next pull and the camera holds it."""
        await until(self._held)

    async def release(self, *messages: str, wait: bool = True) -> None:
        """Answer the held pull with messages, then wait for the next pull.

        Without wait, the test goes on as soon as the pull is answered, for a
        pull that ends the subscription.
        """
        self._wire.messages.extend(messages)
        gate, self._gate = self._gate, self._wire.hold("PullMessages")
        self._served += 1
        gate.set()
        await (self.wait() if wait else until(self._answered))

    async def expire(self) -> None:
        """Drop the subscription, then the one that replaces it at once."""
        for wait in (True, False):
            self._wire.expire()
            await self.release(wait=wait)

    def _answered(self) -> bool:
        """Tell whether the camera answered every pull released so far."""
        return self._wire.operations().count("PullMessages") == self._served

    def _held(self) -> bool:
        """Tell whether the camera holds a pull after answering the others."""
        return "PullMessages" in self._wire.waiting and self._answered()


@pytest.fixture(name="platforms")
def platforms_fixture() -> list[Platform]:
    """Limit the integration to the binary sensor platform."""
    return [Platform.BINARY_SENSOR]


@pytest.fixture(name="stream_account")
def stream_account_fixture() -> bool:
    """Give the entry the camera account, which ONVIF takes."""
    return True


@pytest.fixture(name="pulls")
def pulls_fixture(onvif: OnvifWire) -> Pulls:
    """Hold the pulls of the manager from the first one."""
    return Pulls(onvif)


def failures(caplog: pytest.LogCaptureFixture) -> list[int]:
    """Return the level of each failure of the events logged so far."""
    return [
        record.levelno
        for record in caplog.records
        if record.name == EVENTS_LOGGER and "are not received" in record.message
    ]


def failed(caplog: pytest.LogCaptureFixture, count: int) -> bool:
    """Tell whether a number of failures of the events was logged."""
    return len(failures(caplog)) == count


def state_is(hass: HomeAssistant, entity_id: str, state: str) -> bool:
    """Tell whether an entity is in a state."""
    return hass.states.get(entity_id).state == state


def track_states(hass: HomeAssistant, entity_id: str) -> list[str]:
    """Return the list the states an entity takes from now on are added to."""
    states: list[str] = []

    @callback
    def _record(event: Event[EventStateChangedData]) -> None:
        """Record the new state of the entity."""
        if (state := event.data["new_state"]) is not None:
            states.append(state.state)

    async_track_state_change_event(hass, entity_id, _record)
    return states


async def _advance(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float
) -> None:
    """Move the time forward and run what was planned until then."""
    freezer.tick(seconds)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def _pause(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    onvif: OnvifWire,
    seconds: float,
) -> None:
    """Let a pause of the manager pass, on the clock of the camera as well.

    The manager keeps its client, whose tokens follow the local clock.
    """
    onvif.now += timedelta(seconds=seconds)
    await _advance(hass, freezer, seconds)


async def _settle() -> None:
    """Let the background tasks go as far as they can while the time stands still."""
    for _ in range(50):
        await asyncio.sleep(0)


async def _hold(
    freezer: FrozenDateTimeFactory,
    onvif: OnvifWire,
    pulls: Pulls,
    *messages: str,
    count: int = 1,
    seconds: float = HELD,
) -> None:
    """Let the camera hold pulls, then answer the last one with messages."""
    for left in reversed(range(count)):
        freezer.tick(seconds)
        onvif.now += timedelta(seconds=seconds)
        await pulls.release(*(() if left else messages))


async def _refuse(onvif: OnvifWire, pulls: Pulls, count: int = 3) -> None:
    """Let the camera refuse a number of pulls in a row."""
    onvif.fail("PullMessages", *(ServerDisconnectedError() for _ in range(count)))
    for _ in range(count):
        await pulls.release()


async def _close(
    freezer: FrozenDateTimeFactory,
    onvif: OnvifWire,
    pulls: Pulls,
    *,
    count: int,
    seconds: float = HELD,
) -> None:
    """Let the camera close pulls without an answer, each after a time."""
    onvif.fail("PullMessages", *(ServerDisconnectedError() for _ in range(count)))
    await _hold(freezer, onvif, pulls, count=count, seconds=seconds)


async def _lose(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    pulls: Pulls,
    fault: OnvifFault | None = None,
) -> None:
    """Let the camera never answer a pull, or fail it with a fault.

    The manager then renews its subscription and pulls again. Its debug records
    must be captured.
    """
    count = caplog.text.count(RETRIED) + 1
    onvif.fail("PullMessages", fault or TimeoutError())
    await pulls.release(wait=False)
    await until(lambda: caplog.text.count(RETRIED) == count)
    await _pause(hass, freezer, onvif, CONNECTION_PAUSE)
    await pulls.wait()


async def _share(
    freezer: FrozenDateTimeFactory,
    onvif: OnvifWire,
    pulls: Pulls,
    seconds: float,
) -> None:
    """Let another client take turns with the manager for a time.

    Each turn is a sign of it, counted once the first lifetime is spent.
    """
    await _hold(freezer, onvif, pulls)
    for _ in range(round(seconds / HELD)):
        await _refuse(onvif, pulls)
        await _hold(freezer, onvif, pulls)


async def _share_until_reported(
    freezer: FrozenDateTimeFactory, onvif: OnvifWire, pulls: Pulls
) -> None:
    """Let another client take turns with the manager until it is reported."""
    await _share(
        freezer, onvif, pulls, SUBSCRIPTION_LIFETIME + (SIGNS - 1) * HELD - HELD
    )
    await _refuse(onvif, pulls)


async def _replay(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    pulls: Pulls,
    outcomes: str,
) -> None:
    """Serve the pulls of the manager as a camera did, one letter for each.

    A pull is held until the end of its wait (H), closed before it (C), refused
    (R), never answered (T), or answered with a motion that lasts, after a time
    (L) or at once (M). The debug records of the manager must be captured.
    """
    for outcome in outcomes:
        match outcome:
            case "H":
                await _hold(freezer, onvif, pulls)
            case "C":
                await _close(freezer, onvif, pulls, count=1, seconds=11)
            case "R":
                freezer.tick(1)
                onvif.now += timedelta(seconds=1)
                await _refuse(onvif, pulls, 1)
            case "T":
                freezer.tick(HELD + TIME_LIMIT)
                onvif.now += timedelta(seconds=HELD + TIME_LIMIT)
                await _lose(hass, freezer, caplog, onvif, pulls)
            case "L":
                freezer.tick(8)
                onvif.now += timedelta(seconds=8)
                await _repeat(pulls, 1)
            case _:
                freezer.tick(1)
                onvif.now += timedelta(seconds=1)
                await _repeat(pulls, 1)


async def _repeat(pulls: Pulls, count: int = 4) -> None:
    """Let the camera tell a motion at several pulls in a row, answered at once."""
    for _ in range(count):
        await pulls.release(motion("true", operation="Initialized", time=LATER))


def timeouts(onvif: OnvifWire) -> list[str | None]:
    """Return the time limit of each pull the camera received."""
    return [
        call.body.findtext(f"{{{TEV}}}Timeout")
        for call in onvif.calls
        if call.operation == "PullMessages"
    ]


def state(entry: MockConfigEntry) -> TapoKasaEventState:
    """Return the state of the events of an entry, as its diagnostics tell it."""
    return entry.runtime_data.events.state


async def test_subscription(
    hass: HomeAssistant,
    onvif: OnvifWire,
    pulls: Pulls,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the setup subscribes and the unload cancels the subscription.

    The sensors are available once a pull succeeded on the subscription.
    """
    await setup_integration(hass, mock_config_entry)
    await pulls.wait()

    assert onvif.operations() == SUBSCRIBE
    assert len(onvif.subscriptions) == 1
    assert hass.states.get(MOTION).state == STATE_UNAVAILABLE

    await pulls.release()
    assert hass.states.get(MOTION).state == STATE_OFF

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    assert onvif.operations() == [*SUBSCRIBE, "PullMessages", "Unsubscribe"]
    assert not onvif.subscriptions


@pytest.mark.parametrize("missed", [False, True])
async def test_another_device_at_the_address(
    hass: HomeAssistant,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
    fake_device: FakeDevice,
    missed: bool,
) -> None:
    """Test that a camera never shows what the camera that took its address detects.

    That camera may take the camera account, so that nothing but the refreshes
    tells it from the camera of the entry: from the one that meets it to the
    one that reaches the camera again, no subscription is held, whether the
    camera was out of reach before or not and whatever refreshes nothing
    answers in between. The one given up is left to expire, since cancelling
    it would write to that camera.
    """
    (root,) = init_integration.runtime_data.coordinators.values()
    await pulls.wait()
    await pulls.release()
    assert hass.states.get(MOTION).state == STATE_OFF
    if missed:
        with missed_refresh(root):
            for _ in range(2):
                await root.async_refresh()
    held = onvif.operations()

    with fake_device.displaced():
        await root.async_refresh()
        with missed_refresh(root):
            await root.async_refresh()
        await root.async_refresh()
        await hass.async_block_till_done()
    assert onvif.operations() == held
    assert init_integration.runtime_data.events.available is False
    assert hass.states.get(MOTION).state == STATE_UNAVAILABLE

    pulls = Pulls(onvif)
    await root.async_refresh()
    await pulls.wait()
    assert onvif.operations() == [*held, *SUBSCRIBE]
    await pulls.release(motion("true"))
    assert hass.states.get(MOTION).state == STATE_ON


async def test_renewal(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that the subscription is renewed once half its lifetime is spent."""
    await pulls.wait()
    await pulls.release()
    assert "Renew" not in onvif.operations()

    await _hold(freezer, onvif, pulls, seconds=SUBSCRIPTION_LIFETIME / 2)

    assert onvif.operations()[-1] == "Renew"
    assert hass.states.get(MOTION).state == STATE_OFF


async def test_short_lifetime_granted(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    onvif: OnvifWire,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a camera that grants less than asked is not renewed at every pull.

    What it repeats is then told from the states sent again at a renewal, so
    that a detection whose end was not received is over there as well.
    """
    onvif.granted = 60
    pulls = Pulls(onvif)
    await setup_integration(hass, mock_config_entry)
    await pulls.wait()
    await pulls.release()
    for _ in range(60):
        told = zulu(onvif.now + timedelta(seconds=1))
        await _hold(
            freezer,
            onvif,
            pulls,
            motion("true", operation="Initialized", time=told),
            seconds=1,
        )

    assert onvif.operations().count("Renew") == 4
    assert state(mock_config_entry).repeated == (TapoKasaOnvifDetection.MOTION,)

    await _refuse(onvif, pulls)
    await _hold(freezer, onvif, pulls, count=5, seconds=5)
    assert hass.states.get(MOTION).state == STATE_OFF


async def test_lifetime_hardly_longer_than_a_pull(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    onvif: OnvifWire,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a subscription outlasts a pull that brings nothing and its pause.

    The camera grants 25 s whatever it is asked, and a message leaves the next
    pull too little of them.
    """
    pulls = Pulls(onvif)
    with (
        patch.object(
            onvif, "_termination", lambda _: onvif.now + timedelta(seconds=25)
        ),
        patch("custom_components.tapo_kasa.events._IDLE_PAUSE", _IDLE_PAUSE),
    ):
        await setup_integration(hass, mock_config_entry)
        await pulls.wait()
        await _hold(freezer, onvif, pulls, motion("true"), seconds=4.5)
        freezer.tick(HELD)
        onvif.now += timedelta(seconds=HELD)
        await pulls.release(wait=False)
        await _settle()
        await _pause(hass, freezer, onvif, _IDLE_PAUSE)
        await pulls.wait()

    assert onvif.operations().count("CreatePullPointSubscription") == 1
    assert hass.states.get(MOTION).state == STATE_ON


async def test_state(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test what the diagnostics tell of the events, received then lost.

    The refusals met on a subscription are over with it.
    """
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    await pulls.wait()
    await pulls.release(motion("true"), motion("false"))
    await _share(freezer, onvif, pulls, SUBSCRIPTION_LIFETIME + HELD)
    received = TapoKasaEventState(
        available=True,
        failures=0,
        answered=9,
        messages=2,
        refusals=21,
        unanswered=0,
        signs=2,
        shared=False,
        repeated=(),
        silent_ends=0,
    )
    assert state(init_integration) == received

    onvif.refused = {onvif.port}
    onvif.expire()
    await pulls.release(wait=False)
    await until(partial(failed, caplog, 1))
    lost = replace(received, available=False, failures=1, signs=0)
    assert state(init_integration) == lost

    await _pause(hass, freezer, onvif, RETRY_DELAYS[0])
    await until(partial(failed, caplog, 2))
    assert state(init_integration) == replace(lost, failures=2)


async def test_events_dispatched(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that a detection reaches its sensor and other events are ignored.

    Each ignored topic is logged once, up to a number of topics.
    """
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    await pulls.wait()

    with patch("custom_components.tapo_kasa.events._NAMES_LIMIT", 2):
        await pulls.release(
            notification(INPUT_TOPIC, {"LogicalState": "true"}),
            notification(INPUT_TOPIC, {"LogicalState": "false"}),
            notification(MOTION_TOPIC, {"IsMotion": "maybe"}, source=MAIN_LENS),
            notification(f"{INPUT_TOPIC}/Other", {"LogicalState": "true"}),
            motion("true"),
        )

    assert hass.states.get(MOTION).state == STATE_ON
    assert [
        record.message
        for record in caplog.records
        if record.name == EVENTS_LOGGER and record.levelno == logging.DEBUG
    ] == [
        f"Ignoring events of topic {INPUT_TOPIC}",
        f"Ignoring events of topic {MOTION_TOPIC}",
    ]


async def test_lost_subscription(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that a subscription dropped twice in a row is replaced after a delay.

    The detections of the sensors are forgotten meanwhile, and the camera
    sends them again with the new subscription: a detection still going on
    goes from unavailable to on, which no motion trigger counts as a new
    detection, without passing through off.
    """
    await pulls.wait()
    await pulls.release(motion("true"))
    assert hass.states.get(MOTION).state == STATE_ON

    caplog.set_level(logging.INFO, logger=EVENTS_LOGGER)
    await pulls.expire()
    await until(partial(state_is, hass, MOTION, STATE_UNAVAILABLE))
    assert failures(caplog) == [logging.WARNING]

    states = track_states(hass, MOTION)
    await _advance(hass, freezer, RETRY_DELAYS[0])
    await pulls.wait()
    assert onvif.operations()[-5:] == ["PullMessages", *SUBSCRIBE]
    assert hass.states.get(MOTION).state == STATE_UNAVAILABLE

    await pulls.release(motion("true", operation="Initialized"))
    assert hass.states.get(MOTION).state == STATE_ON
    assert states == [STATE_ON]
    assert "Events of Living room camera are received again" in caplog.text
    assert "Unsubscribe" not in onvif.operations()


async def test_device_clock_moved(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that a refusal after a move of the device clock is retried at once.

    The tokens of the client are dated by the clock it read: the new client
    reads it again, without any delay, any failure reported or any change of
    the sensors. The subscription refused is left to expire on the device.
    """
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    await pulls.wait()
    await pulls.release(motion("true"))
    states = track_states(hass, MOTION)

    onvif.now += timedelta(minutes=1)
    await pulls.release()
    await pulls.release()
    assert onvif.operations()[-5:] == ["PullMessages", *SUBSCRIBE]
    assert [call.status for call in onvif.calls[-5:]] == [400, 200, 200, 200, 200]
    assert len(onvif.subscriptions) == 2
    assert "Unsubscribe" not in onvif.operations()

    await pulls.release(motion("true", operation="Initialized"))
    assert not failures(caplog)
    assert SUBSCRIBED_AGAIN in caplog.text
    assert hass.states.get(MOTION).state == STATE_ON
    assert not states


async def test_refused_account_retried_once(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the camera account refused twice in a row is a failure.

    Only the first refusal since a subscription last served is retried at once.
    """
    onvif.password = "another-camera-password"
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    await setup_integration(hass, mock_config_entry)
    await until(partial(failed, caplog, 1))
    assert onvif.operations().count("GetCapabilities") == 2

    await _advance(hass, freezer, RETRY_DELAYS[0])
    await until(partial(failed, caplog, 2))
    assert onvif.operations().count("GetCapabilities") == 3
    assert failures(caplog) == [logging.WARNING, logging.DEBUG]


@pytest.mark.parametrize(
    ("failure", "translation_key"),
    [
        ("auth", "onvif_auth"),
        ("unsupported", "onvif_unsupported"),
        ("unreachable", "onvif_unreachable"),
        ("refused", "onvif_failed"),
    ],
)
async def test_repair_issue(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    issue_registry: ir.IssueRegistry,
    onvif: OnvifWire,
    mock_config_entry: MockConfigEntry,
    failure: str,
    translation_key: str,
) -> None:
    """Test that failures in a row raise a repair issue that explains them.

    The issue goes away as soon as the events are received again.
    """
    match failure:
        case "auth":
            onvif.password = "another-camera-password"
        case "unsupported":
            onvif.capabilities = onvif.services = False
        case "unreachable":
            onvif.fail(
                "CreatePullPointSubscription",
                *(ClientConnectionError() for _ in range(5)),
            )
        case _:
            onvif.fail("CreatePullPointSubscription", *(500 for _ in range(5)))
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    await setup_integration(hass, mock_config_entry)
    await until(partial(failed, caplog, 1))

    for count, delay in enumerate(RETRY_DELAYS, 2):
        assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None
        await _advance(hass, freezer, delay)
        await until(partial(failed, caplog, count))

    issue = issue_registry.async_get_issue(DOMAIN, ISSUE_ID)
    assert issue.translation_key == translation_key
    assert issue.translation_placeholders == {"name": "Living room camera"}
    assert issue.config_entry_id == ENTRY_ID
    assert not issue.is_fixable
    assert failures(caplog) == [logging.WARNING, *(logging.DEBUG for _ in RETRY_DELAYS)]
    assert hass.states.get(MOTION).state == STATE_UNAVAILABLE

    onvif.password = PASSWORD
    onvif.capabilities = onvif.services = True
    pulls = Pulls(onvif)
    await _advance(hass, freezer, 160)
    await pulls.wait()
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is not None
    assert hass.states.get(MOTION).state == STATE_UNAVAILABLE

    await pulls.release()
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None
    assert hass.states.get(MOTION).state == STATE_OFF


async def test_longest_retry_delay(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the delay between attempts stops growing at ten minutes."""
    onvif.fail("CreatePullPointSubscription", *(500 for _ in range(10)))
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    await setup_integration(hass, mock_config_entry)
    await until(partial(failed, caplog, 1))

    for count, delay in enumerate((*RETRY_DELAYS, *LONG_DELAYS), 2):
        await _advance(hass, freezer, delay)
        await until(partial(failed, caplog, count))
    await _advance(hass, freezer, 599)
    assert len(failures(caplog)) == 8

    await _advance(hass, freezer, 1)
    await until(partial(failed, caplog, 9))


def _cut_off(onvif: OnvifWire, attempts: int) -> None:
    """Let the connection fail at a number of attempts to subscribe."""
    onvif.fail(
        "CreatePullPointSubscription",
        *(ClientConnectionError() for _ in range(attempts)),
    )


async def _miss(root: TapoKasaCoordinator) -> None:
    """Let the camera miss as many refreshes as its entities need to leave."""
    for _ in range(2):
        await root.async_refresh()
    assert not root.last_update_success


@pytest.mark.parametrize(
    "delays",
    [
        pytest.param((), id="short"),
        pytest.param(RETRY_DELAYS, id="minutes"),
        pytest.param((*RETRY_DELAYS, *LONG_DELAYS), id="long"),
    ],
)
async def test_detections_back_with_the_camera(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    issue_registry: ir.IssueRegistry,
    onvif: OnvifWire,
    mock_config_entry: MockConfigEntry,
    delays: tuple[int, ...],
) -> None:
    """Test that the detections follow the camera at once after an outage.

    No time passes once the camera answers again, however long the delay under
    way. The outage is not a failure of the events alone, and raises no issue.
    """
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    _cut_off(onvif, len(delays) + 1)
    await setup_integration(hass, mock_config_entry)
    await until(partial(failed, caplog, 1))
    (root,) = mock_config_entry.runtime_data.coordinators.values()

    with missed_refresh(root):
        await _miss(root)
        for count, delay in enumerate(delays, 2):
            await _advance(hass, freezer, delay)
            await until(partial(failed, caplog, count))
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None
    assert hass.states.get(MOTION).state == STATE_UNAVAILABLE

    pulls = Pulls(onvif)
    await root.async_refresh()
    await pulls.wait()
    await pulls.release()

    assert hass.states.get(MOTION).state == STATE_OFF
    assert len(failures(caplog)) == len(delays) + 1
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None


async def test_events_later_than_the_camera(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    issue_registry: ir.IssueRegistry,
    onvif: OnvifWire,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a camera whose events stay out of reach once it is back.

    The delays start again from the first one, and the failures of the outage do
    not count for the repair issue. The outage is logged once.
    """
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    outage = (*RETRY_DELAYS, LONG_DELAYS[0])
    _cut_off(onvif, len(outage) + 1 + len(RETRY_DELAYS) + 1)
    await setup_integration(hass, mock_config_entry)
    await until(partial(failed, caplog, 1))
    (root,) = mock_config_entry.runtime_data.coordinators.values()
    with missed_refresh(root):
        await _miss(root)
        for count, delay in enumerate(outage, 2):
            await _advance(hass, freezer, delay)
            await until(partial(failed, caplog, count))

    await root.async_refresh()
    await until(partial(failed, caplog, len(outage) + 2))
    for count, delay in enumerate(RETRY_DELAYS, len(outage) + 3):
        assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None
        await _advance(hass, freezer, delay - 1)
        assert len(failures(caplog)) == count - 1
        await _advance(hass, freezer, 1)
        await until(partial(failed, caplog, count))

    issue = issue_registry.async_get_issue(DOMAIN, ISSUE_ID)
    assert issue.translation_key == "onvif_unreachable"
    assert failures(caplog).count(logging.WARNING) == 1


async def test_camera_back_during_an_attempt(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that an attempt the return of the camera overtakes is followed at once.

    It started while the camera was still away, and fails after its return.
    """
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    attempt = onvif.hold("CreatePullPointSubscription")
    _cut_off(onvif, 1)
    await setup_integration(hass, mock_config_entry)
    await until(lambda: "CreatePullPointSubscription" in onvif.waiting)
    (root,) = mock_config_entry.runtime_data.coordinators.values()
    with missed_refresh(root):
        await _miss(root)
    await root.async_refresh()
    assert not failures(caplog)

    pulls = Pulls(onvif)
    attempt.set()
    await pulls.wait()
    await pulls.release()

    assert failures(caplog) == [logging.WARNING]
    assert hass.states.get(MOTION).state == STATE_OFF


async def test_ignored_issue_through_an_outage(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    issue_registry: ir.IssueRegistry,
    onvif: OnvifWire,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that an outage leaves the repair issue the user ignored as it is."""
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    onvif.fail("CreatePullPointSubscription", *(500 for _ in range(5)))
    _cut_off(onvif, 2)
    await setup_integration(hass, mock_config_entry)
    await until(partial(failed, caplog, 1))
    for count, delay in enumerate(RETRY_DELAYS, 2):
        await _advance(hass, freezer, delay)
        await until(partial(failed, caplog, count))
    ir.async_ignore_issue(hass, DOMAIN, ISSUE_ID, True)
    ignored = issue_registry.async_get_issue(DOMAIN, ISSUE_ID)
    assert ignored.translation_key == "onvif_failed"
    assert ignored.dismissed_version is not None

    (root,) = mock_config_entry.runtime_data.coordinators.values()
    with missed_refresh(root):
        await _miss(root)
        await _advance(hass, freezer, LONG_DELAYS[0])
        await until(partial(failed, caplog, 6))
    await root.async_refresh()
    await until(partial(failed, caplog, 7))

    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) == ignored


async def test_ignored_issue_through_a_reload(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    issue_registry: ir.IssueRegistry,
    onvif: OnvifWire,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the repair issue the user ignored stays so while the events fail.

    An outage reloads the entry of a camera a hub relays as well. The issue goes
    once the events work.
    """
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    attempts = len(RETRY_DELAYS) + 1
    onvif.fail("CreatePullPointSubscription", *(500 for _ in range(attempts + 1)))
    await setup_integration(hass, mock_config_entry)
    await until(partial(failed, caplog, 1))
    for count, delay in enumerate(RETRY_DELAYS, 2):
        await _advance(hass, freezer, delay)
        await until(partial(failed, caplog, count))
    ir.async_ignore_issue(hass, DOMAIN, ISSUE_ID, True)
    ignored = issue_registry.async_get_issue(DOMAIN, ISSUE_ID)
    assert ignored.dismissed_version is not None

    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await until(partial(failed, caplog, attempts + 1))
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) == ignored

    pulls = Pulls(onvif)
    await _advance(hass, freezer, RETRY_DELAYS[0])
    await pulls.wait()
    await pulls.release()
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None


async def test_issue_despite_missed_refreshes(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    issue_registry: ir.IssueRegistry,
    onvif: OnvifWire,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a camera without events that misses a refresh now and then.

    Each return of the camera starts the delays again, but not the time after which
    the repair issue is raised, since the camera never left.
    """
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    rounds = 4
    _cut_off(onvif, 2 * rounds + 1)
    await setup_integration(hass, mock_config_entry)
    await until(partial(failed, caplog, 1))
    (root,) = mock_config_entry.runtime_data.coordinators.values()

    for count in range(2, 2 * rounds + 1, 2):
        assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None
        with missed_refresh(root):
            await root.async_refresh()
        assert root.last_update_success
        await root.async_refresh()
        await until(partial(failed, caplog, count))
        await _advance(hass, freezer, 30)
        await until(partial(failed, caplog, count + 1))

    issue = issue_registry.async_get_issue(DOMAIN, ISSUE_ID)
    assert issue.translation_key == "onvif_unreachable"


async def test_failures_long_apart(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    issue_registry: ir.IssueRegistry,
    onvif: OnvifWire,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the time the events worked is not counted as a time they failed."""
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    onvif.fail("CreatePullPointSubscription", 500)
    await setup_integration(hass, mock_config_entry)
    await until(partial(failed, caplog, 1))
    pulls = Pulls(onvif)
    await _advance(hass, freezer, RETRY_DELAYS[0])
    await pulls.wait()
    await _hold(freezer, onvif, pulls, count=sum(RETRY_DELAYS) // HELD + 1)

    onvif.fail("CreatePullPointSubscription", 500)
    onvif.expire()
    await pulls.release(wait=False)
    await until(partial(failed, caplog, 2))
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None


async def test_failures_around_another_device(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    issue_registry: ir.IssueRegistry,
    onvif: OnvifWire,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test that the time another device answered is not counted as failures."""
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    onvif.fail("CreatePullPointSubscription", 500, 500)
    await setup_integration(hass, mock_config_entry)
    await until(partial(failed, caplog, 1))
    (root,) = mock_config_entry.runtime_data.coordinators.values()

    with fake_device.displaced():
        await root.async_refresh()
        freezer.tick(sum(RETRY_DELAYS))
    await root.async_refresh()
    await until(partial(failed, caplog, 2))
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None


async def test_first_answers_after_an_outage(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    issue_registry: ir.IssueRegistry,
    onvif: OnvifWire,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that an error of a camera that starts raises no issue by itself.

    Its events answer before the coordinator finds it back. The issue is raised once
    such errors last.
    """
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    attempts = len(RETRY_DELAYS) + 1
    _cut_off(onvif, attempts)
    onvif.fail("CreatePullPointSubscription", 503, 503)
    await setup_integration(hass, mock_config_entry)
    await until(partial(failed, caplog, 1))
    (root,) = mock_config_entry.runtime_data.coordinators.values()

    with missed_refresh(root):
        await _miss(root)
        for count, delay in enumerate((*RETRY_DELAYS, LONG_DELAYS[0]), 2):
            await _advance(hass, freezer, delay)
            await until(partial(failed, caplog, count))
        assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None

        await _advance(hass, freezer, LONG_DELAYS[1])
        await until(partial(failed, caplog, attempts + 2))
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is not None


async def test_refused_account_told_through_an_outage(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    issue_registry: ir.IssueRegistry,
    onvif: OnvifWire,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that what the events answer is told while nothing else answers.

    The logins of a camera may be suspended while it refuses the camera account.
    """
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    onvif.password = "another-camera-password"
    await setup_integration(hass, mock_config_entry)
    await until(partial(failed, caplog, 1))
    (root,) = mock_config_entry.runtime_data.coordinators.values()

    with missed_refresh(root):
        await _miss(root)
        for count, delay in enumerate(RETRY_DELAYS, 2):
            await _advance(hass, freezer, delay)
            await until(partial(failed, caplog, count))

    issue = issue_registry.async_get_issue(DOMAIN, ISSUE_ID)
    assert issue.translation_key == "onvif_auth"


async def test_unload_with_silent_camera(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that a camera silent at the cancellation does not hold the unload."""
    await pulls.wait()
    onvif.hold("Unsubscribe")

    unload = hass.async_create_task(
        hass.config_entries.async_unload(init_integration.entry_id)
    )
    await until(partial(contains, onvif.waiting, "Unsubscribe"))
    freezer.tick(3)
    async_fire_time_changed(hass)

    assert await unload
    assert init_integration.state is ConfigEntryState.NOT_LOADED


async def test_unload_during_the_cancellation(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that the unload waits for the cancellation the last sensor started.

    The sensors of an entry are gone before its other platforms, whose unload may
    take longer, and the tasks of the entry are only cancelled after them.
    """
    await pulls.wait()
    answer = onvif.hold("Unsubscribe")
    for sensor in er.async_entries_for_config_entry(entity_registry, ENTRY_ID):
        entity_registry.async_update_entity(
            sensor.entity_id, disabled_by=er.RegistryEntryDisabler.USER
        )
    await until(partial(contains, onvif.waiting, "Unsubscribe"))

    unload = hass.async_create_task(hass.config_entries.async_unload(ENTRY_ID))
    await _settle()
    answer.set()

    assert await unload
    assert onvif.operations()[-1] == "Unsubscribe"
    assert not onvif.subscriptions


@pytest.mark.parametrize("fixture_name", WITHOUT_EVENTS)
async def test_device_without_events(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    entity_registry: er.EntityRegistry,
    onvif: OnvifWire,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a device that serves no ONVIF event gets no manager.

    A repair issue left from an earlier setup is deleted.
    """
    ir.async_create_issue(
        hass,
        DOMAIN,
        ISSUE_ID,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="onvif_failed",
    )

    await setup_integration(hass, mock_config_entry)

    assert not onvif.calls
    assert not [
        entry
        for entry in er.async_entries_for_config_entry(entity_registry, ENTRY_ID)
        if entry.translation_key in {description.key for description in DETECTIONS}
    ]
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None


async def test_entry_without_camera_account(
    hass: HomeAssistant,
    onvif: OnvifWire,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that an entry without the camera account does not subscribe."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id=mock_config_entry.entry_id,
        unique_id=mock_config_entry.unique_id,
        title=mock_config_entry.title,
        data={
            key: value
            for key, value in mock_config_entry.data.items()
            if key != CONF_STREAM_PASSWORD
        },
    )

    await setup_integration(hass, entry)

    assert entry.state is ConfigEntryState.LOADED
    assert not onvif.calls
    assert hass.states.get(MOTION) is None


async def test_delete_issue(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test that the repair issue of an entry can be deleted, even when absent."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        ISSUE_ID,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="onvif_failed",
    )

    async_delete_issues(hass, ENTRY_ID)
    async_delete_issues(hass, ENTRY_ID)

    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None


async def test_subscription_follows_sensors(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    entity_registry: er.EntityRegistry,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that the subscription is held only while a detection sensor is enabled.

    Disabling the last sensor cancels the subscription and deletes the repair
    issue, and an entry set up without any enabled sensor does not subscribe.
    """
    await pulls.wait()
    await pulls.release()
    ir.async_create_issue(
        hass,
        DOMAIN,
        ISSUE_ID,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="onvif_failed",
    )
    others = [
        sensor.entity_id
        for sensor in er.async_entries_for_config_entry(entity_registry, ENTRY_ID)
        if sensor.disabled_by is None and sensor.entity_id != MOTION
    ]
    assert others
    for entity_id in others:
        entity_registry.async_update_entity(
            entity_id, disabled_by=er.RegistryEntryDisabler.USER
        )
    await hass.async_block_till_done()
    assert "Unsubscribe" not in onvif.operations()
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is not None

    entity_registry.async_update_entity(
        MOTION, disabled_by=er.RegistryEntryDisabler.USER
    )
    await until(lambda: "Unsubscribe" in onvif.operations())
    assert not onvif.subscriptions
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None

    assert await hass.config_entries.async_reload(init_integration.entry_id)
    await hass.async_block_till_done()
    assert init_integration.state is ConfigEntryState.LOADED
    assert onvif.operations().count("CreatePullPointSubscription") == 1


async def test_synchronization_point(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    onvif: OnvifWire,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that every subscription asks the camera to send its states again.

    The states sent again reach the sensors with the first pull, before they
    become available, on the first subscription and on the one that
    replaces it.
    """
    onvif.resend = [motion("true", operation="Initialized")]
    pulls = Pulls(onvif)
    await setup_integration(hass, mock_config_entry)
    await pulls.wait()
    assert onvif.operations() == SUBSCRIBE
    states = track_states(hass, MOTION)

    await pulls.release()
    assert states == [STATE_ON]

    await pulls.expire()
    await until(partial(state_is, hass, MOTION, STATE_UNAVAILABLE))
    await _advance(hass, freezer, RETRY_DELAYS[0])
    await pulls.wait()
    assert onvif.operations()[-4:] == SUBSCRIBE
    assert onvif.operations().count("SetSynchronizationPoint") == 3

    await pulls.release()
    assert states == [STATE_ON, STATE_UNAVAILABLE, STATE_ON]


@pytest.mark.parametrize(
    "fault",
    [(500, NOT_SUPPORTED), ClientConnectionError(), TimeoutError()],
    ids=["refused", "connection_failed", "timed_out"],
)
async def test_synchronization_point_refused(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    mock_config_entry: MockConfigEntry,
    fault: OnvifFault,
) -> None:
    """Test that a synchronization point refused or unanswered keeps the subscription.

    The subscription just created is pulled, no failure is reported and no
    other subscription is created, so that none of the few the camera
    grants stays taken until it expires.
    """
    caplog.set_level(logging.DEBUG, logger=ONVIF_LOGGER)
    onvif.fail("SetSynchronizationPoint", fault)
    pulls = Pulls(onvif)
    await setup_integration(hass, mock_config_entry)
    await pulls.wait()
    await pulls.release(motion("true"))

    assert hass.states.get(MOTION).state == STATE_ON
    assert "ONVIF synchronization point not set" in caplog.text
    assert onvif.operations() == [*SUBSCRIBE, "PullMessages"]
    assert not failures(caplog)


async def test_detector_topic_outside_the_table(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test the vendor items of a detector topic that the topic table does not list.

    An intrusion reaches the listeners of the intrusion, a person the person
    sensor, and any other item of the topic is ignored, which is logged once.
    """
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    topic = "tns1:RuleEngine/IntrusionDetector/Intrusion"
    events = init_integration.runtime_data.events
    assert events is not None
    updates: list[TapoKasaDetectionUpdate] = []
    events.async_listen(TapoKasaOnvifDetection.INTRUSION, updates.append)
    await pulls.wait()

    await pulls.release(
        notification(topic, {"IsIntrusion": "true"}, source=MAIN_LENS),
        notification(topic, {"IsPeople": "1"}, source=MAIN_LENS),
        notification(topic, {"State": "true"}, source=MAIN_LENS),
    )

    assert updates == [
        TapoKasaDetectionUpdate(
            source=(topic, frozenset(MAIN_LENS.items())),
            detected=True,
            resent=False,
            known=False,
        )
    ]
    assert hass.states.get("binary_sensor.living_room_camera_person").state == STATE_ON
    assert f"Ignoring events of topic {topic}" in caplog.text


@pytest.mark.parametrize(
    ("operation", "time", "resent"),
    [
        ("Initialized", "2026-12-20T12:35:30Z", False),
        ("Initialized", "2026-12-20T12:35:01Z", True),
        ("Initialized", "2026-12-20T12:30:00Z", True),
        ("Initialized", None, True),
        ("Changed", "2026-12-20T12:30:00Z", False),
        ("Changed", None, False),
    ],
)
async def test_states_sent_again(
    hass: HomeAssistant,
    pulls: Pulls,
    init_integration: MockConfigEntry,
    operation: str,
    time: str | None,
    resent: bool,
) -> None:
    """Test which messages only repeat a state the camera sends again.

    The camera synchronized the subscription at 12:34:56 by its clock: a
    message marked Initialized repeats a state when it is not dated or dated
    within five seconds of that, and is a new state when it is dated later,
    as some firmware marks its new detections.
    """
    events = init_integration.runtime_data.events
    assert events is not None
    updates: list[TapoKasaDetectionUpdate] = []
    events.async_listen(TapoKasaOnvifDetection.MOTION, updates.append)
    await pulls.wait()

    await pulls.release(motion("true", operation=operation, time=time))

    assert [update.resent for update in updates] == [resent]


@pytest.mark.usefixtures("freezer")
async def test_pull_closed_without_answer(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that a pull the camera closes without answering is pulled again.

    The sensors neither become available nor unavailable for it, no failure
    is reported, and the subscription is kept.
    """
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    await pulls.wait()
    onvif.fail("PullMessages", ServerDisconnectedError())
    await pulls.release()
    assert hass.states.get(MOTION).state == STATE_UNAVAILABLE

    await pulls.release(motion("true"))
    states = track_states(hass, MOTION)
    onvif.fail("PullMessages", *(ServerDisconnectedError() for _ in range(3)))
    for _ in range(3):
        await pulls.release()
    await pulls.release(motion("false"))

    assert states == [STATE_OFF]
    assert not failures(caplog)
    assert RETRIED not in caplog.text
    assert onvif.operations() == [*SUBSCRIBE, *("PullMessages" for _ in range(6))]


@pytest.mark.parametrize(
    ("seconds", "count"),
    [
        pytest.param(1, CLOSED_DELAY, id="closed at once"),
        pytest.param(11, 28, id="closed after a wait"),
    ],
)
async def test_pulls_always_closed(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    issue_registry: ir.IssueRegistry,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
    seconds: int,
    count: int,
) -> None:
    """Test that a camera that never answers a pull is reported, until it does.

    It renews its subscription all along, which hides from the user that no
    detection comes. It is asked no more than before the report.
    """
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    await pulls.wait()
    await _close(freezer, onvif, pulls, count=count - 1, seconds=seconds)
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None
    assert not failures(caplog)

    await _close(freezer, onvif, pulls, count=1, seconds=seconds)
    issue = issue_registry.async_get_issue(DOMAIN, ISSUE_ID)
    assert issue.translation_key == "onvif_closed"
    assert issue.translation_placeholders == {"name": "Living room camera"}
    assert issue.config_entry_id == ENTRY_ID
    assert issue.severity is ir.IssueSeverity.WARNING
    assert not issue.is_fixable

    await _close(freezer, onvif, pulls, count=2 * count, seconds=seconds)
    told = state(init_integration)
    assert (told.available, told.failures, told.answered) == (False, 1, 0)
    assert hass.states.get(MOTION).state == STATE_UNAVAILABLE
    assert onvif.operations().count("CreatePullPointSubscription") == 1
    assert "Unsubscribe" not in onvif.operations()
    assert timeouts(onvif) == ["PT20S"] * 3 * count

    await pulls.release()
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None
    assert hass.states.get(MOTION).state == STATE_OFF
    assert state(init_integration).answered == 1
    assert [
        (record.levelno, record.message)
        for record in caplog.records
        if record.name == EVENTS_LOGGER
    ] == [
        (logging.WARNING, CLOSED),
        (logging.INFO, "Events of Living room camera are received again"),
    ]


async def test_closed_pulls_among_unanswered_ones(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    issue_registry: ir.IssueRegistry,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that a camera that leaves some pulls without an answer is reported too.

    Only a pull it closes tells it: those never answered have a limit of their own.
    """
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    await pulls.wait()
    await _replay(hass, freezer, caplog, onvif, pulls, "CTTTT" * 2)
    assert not failures(caplog)

    await _replay(hass, freezer, caplog, onvif, pulls, "R")
    assert failures(caplog) == [logging.WARNING]
    issue = issue_registry.async_get_issue(DOMAIN, ISSUE_ID)
    assert issue.translation_key == "onvif_closed"


@pytest.mark.parametrize(
    ("outcomes", "available"),
    [
        pytest.param(
            "R" * (round(SUBSCRIPTION_LIFETIME) + 66) + "H",
            True,
            id="left behind, then another client",
        ),
        pytest.param("H" + "C" * 330, True, id="idle pulls closed for an hour"),
        pytest.param("R" * (CLOSED_DELAY - 1), False, id="not for long enough"),
    ],
)
async def test_closed_pulls_not_reported(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    issue_registry: ir.IssueRegistry,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
    outcomes: str,
    available: bool,
) -> None:
    """Test that closed pulls are no failure for a camera that answers some.

    A subscription the entry left behind, then another client, may have them
    refused for three minutes in a row, and some cameras close every idle pull.
    """
    await pulls.wait()
    await _replay(hass, freezer, caplog, onvif, pulls, outcomes)

    assert state(init_integration).available is available
    assert not failures(caplog)
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None


async def test_closed_pulls_on_another_subscription(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    issue_registry: ir.IssueRegistry,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that the repair issue of closed pulls stays while a subscription is replaced.

    The next report is only logged at debug level, and what the subscription
    fails with has to last anew to take the place of the explanation.
    """
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    await pulls.wait()
    await _close(freezer, onvif, pulls, count=CLOSED_DELAY, seconds=1)
    reported = issue_registry.async_get_issue(DOMAIN, ISSUE_ID)
    assert reported.translation_key == "onvif_closed"

    await pulls.expire()
    await until(partial(failed, caplog, 2))
    await _pause(hass, freezer, onvif, RETRY_DELAYS[0])
    await pulls.wait()
    await _close(freezer, onvif, pulls, count=CLOSED_DELAY, seconds=1)
    assert failures(caplog) == [logging.WARNING, logging.DEBUG, logging.DEBUG]
    assert caplog.messages.count(CLOSED) == 2

    onvif.fail("CreatePullPointSubscription", *(500 for _ in RETRY_DELAYS[1:]))
    onvif.expire()
    await pulls.release(wait=False)
    for count, delay in enumerate(RETRY_DELAYS[1:], 4):
        await until(partial(failed, caplog, count))
        assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) == reported
        await _advance(hass, freezer, delay)
    await until(partial(failed, caplog, 7))
    issue = issue_registry.async_get_issue(DOMAIN, ISSUE_ID)
    assert issue.translation_key == "onvif_failed"


async def test_closed_pulls_after_a_failure(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    issue_registry: ir.IssueRegistry,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that a camera that worked, failed, then closes every pull is reported.

    What it answered before the failure tells nothing of the events since.
    """
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    await pulls.wait()
    await _hold(freezer, onvif, pulls, count=2)
    await pulls.expire()
    await until(partial(failed, caplog, 1))
    await _pause(hass, freezer, onvif, RETRY_DELAYS[0])
    await pulls.wait()

    await _close(freezer, onvif, pulls, count=CLOSED_DELAY - 1, seconds=1)
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None

    await _close(freezer, onvif, pulls, count=1, seconds=1)
    issue = issue_registry.async_get_issue(DOMAIN, ISSUE_ID)
    assert issue.translation_key == "onvif_closed"
    assert hass.states.get(MOTION).state == STATE_UNAVAILABLE
    assert state(init_integration).answered == 2


async def test_closed_pulls_on_a_subscription_replaced_at_once(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    issue_registry: ir.IssueRegistry,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that a camera that closes its idle pulls is not reported after a restart.

    Its first subscription lost is replaced at once, and the events still work: a
    camera that answers only when it detects something would otherwise be reported
    each time it restarts while nothing moves.
    """
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    await pulls.wait()
    await _hold(freezer, onvif, pulls, count=2)
    onvif.expire()
    await pulls.release()
    assert onvif.operations().count("CreatePullPointSubscription") == 2

    await _close(freezer, onvif, pulls, count=2 * CLOSED_DELAY, seconds=1)
    assert hass.states.get(MOTION).state == STATE_OFF
    assert not failures(caplog)
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None


async def test_closed_pulls_on_a_new_firmware(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test that a camera whose new firmware closes every pull is reported.

    The refresh that reads the firmware reloads the entry, which forgets that the
    events worked on the former one.
    """
    await pulls.wait()
    await _hold(freezer, onvif, pulls)
    assert hass.states.get(MOTION).state == STATE_OFF

    runtime = init_integration.runtime_data
    fake_device.set(
        "getDeviceInfo",
        {
            "device_info": {
                "basic_info": fake_device.identity
                | {"sw_version": "9.9.9 Build 261222 Rel.12345"}
            }
        },
    )
    (root,) = runtime.coordinators.values()
    pulls = Pulls(onvif)
    await root.async_refresh()
    await hass.async_block_till_done()
    await pulls.wait()
    assert init_integration.runtime_data is not runtime
    assert hass.states.get(MOTION).state == STATE_UNAVAILABLE

    await _close(freezer, onvif, pulls, count=CLOSED_DELAY, seconds=1)
    issue = issue_registry.async_get_issue(DOMAIN, ISSUE_ID)
    assert issue.translation_key == "onvif_closed"


async def test_ignored_closed_pulls_through_a_reload(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that the repair issue of closed pulls the user ignored stays so."""
    await pulls.wait()
    await _close(freezer, onvif, pulls, count=CLOSED_DELAY, seconds=1)
    ir.async_ignore_issue(hass, DOMAIN, ISSUE_ID, True)
    ignored = issue_registry.async_get_issue(DOMAIN, ISSUE_ID)
    assert ignored.translation_key == "onvif_closed"
    assert ignored.dismissed_version is not None

    assert await hass.config_entries.async_unload(init_integration.entry_id)
    pulls = Pulls(onvif)
    assert await hass.config_entries.async_setup(init_integration.entry_id)
    await pulls.wait()
    await _close(freezer, onvif, pulls, count=CLOSED_DELAY, seconds=1)
    assert state(init_integration).failures == 1
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) == ignored


@pytest.mark.parametrize("fault", [ClientConnectionError(), TimeoutError()])
async def test_connection_failures_retried(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
    fault: OnvifFault,
) -> None:
    """Test that pulls losing their connection are tried again on the same subscription.

    A renewal tells first whether the camera still serves it. The sensors keep
    their state, no failure is reported and nothing is cancelled.
    """
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    await pulls.wait()
    await pulls.release(motion("true"))
    states = track_states(hass, MOTION)

    for _ in range(9):
        await _lose(hass, freezer, caplog, onvif, pulls, fault)
    assert not states
    await pulls.release(motion("false"))

    assert states == [STATE_OFF]
    assert state(init_integration).unanswered == 9 * isinstance(fault, TimeoutError)
    assert not failures(caplog)
    assert onvif.operations() == [
        *SUBSCRIBE,
        "PullMessages",
        *("PullMessages", "Renew") * 9,
        "PullMessages",
    ]


@pytest.mark.parametrize("fault", [ClientConnectionError(), TimeoutError()])
async def test_pulls_never_served(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
    fault: OnvifFault,
) -> None:
    """Test that a subscription through which no pull is served is given up.

    The camera renews it all along, which hides from the user that no detection
    comes. A pull the camera ended in between, even without an answer, starts
    the count again. The subscription that replaces it at once and is not served
    either is a failure, told as a subscription the camera does not serve rather
    than as a camera out of reach.
    """
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    await pulls.wait()
    await pulls.release()
    for _ in range(2):
        for _ in range(9):
            await _lose(hass, freezer, caplog, onvif, pulls, fault)
        await _refuse(onvif, pulls, 1)
    for _ in range(9):
        await _lose(hass, freezer, caplog, onvif, pulls, fault)
    assert onvif.operations().count("CreatePullPointSubscription") == 1

    onvif.fail("PullMessages", fault)
    await pulls.release()
    assert onvif.operations().count("CreatePullPointSubscription") == 2
    assert hass.states.get(MOTION).state == STATE_OFF
    assert not failures(caplog)

    for _ in range(9):
        await _lose(hass, freezer, caplog, onvif, pulls, fault)
    onvif.fail("PullMessages", fault)
    await pulls.release(wait=False)
    await until(partial(state_is, hass, MOTION, STATE_UNAVAILABLE))
    assert failures(caplog) == [logging.WARNING]
    assert (
        "are not received: Event subscription not served by the device" in caplog.text
    )


async def test_pause_after_a_connection_failure(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that the renewal that follows a lost connection waits for the pause.

    Such a loss tells no other client: it is not a refusal.
    """
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    await pulls.wait()
    await _hold(freezer, onvif, pulls)
    for count in range(1, 5):
        onvif.fail("PullMessages", ClientConnectionError())
        await pulls.release(wait=False)
        await until(lambda count=count: caplog.text.count(RETRIED) == count)
        await _settle()
        await _pause(hass, freezer, onvif, CONNECTION_PAUSE - 1)
        await _settle()
        assert onvif.operations().count("Renew") == count - 1

        await _pause(hass, freezer, onvif, 1)
        await pulls.wait()
        assert onvif.operations().count("Renew") == count

    told = state(init_integration)
    assert (told.refusals, told.unanswered, told.signs) == (0, 0, 0)
    assert set(timeouts(onvif)) == {"PT20S"}


async def test_state_sent_again_after_a_connection_failure(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that the renewal that follows a failure makes the camera send its states.

    The first message about a detection that was going on is one of them, not a
    new detection.
    """
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    updates: list[TapoKasaDetectionUpdate] = []
    init_integration.runtime_data.events.async_listen(
        TapoKasaOnvifDetection.MOTION, updates.append
    )
    await pulls.wait()
    await pulls.release(motion("true", time=LATER))
    freezer.tick(30)
    onvif.now += timedelta(seconds=30)
    await _lose(hass, freezer, caplog, onvif, pulls)
    await pulls.release(motion("true", operation="Initialized", time=zulu(onvif.now)))

    assert [update.resent for update in updates] == [False, True]


async def test_renewal_never_answered(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that a renewal the camera never answers is a sign of another client."""
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    await pulls.wait()
    await _hold(freezer, onvif, pulls, count=8)
    onvif.fail("Renew", TimeoutError())
    freezer.tick(HELD)
    onvif.now += timedelta(seconds=HELD)
    await pulls.release(wait=False)
    await until(lambda: RETRIED in caplog.text)

    told = state(init_integration)
    assert (told.unanswered, told.signs) == (1, 1)
    await _pause(hass, freezer, onvif, CONNECTION_PAUSE)
    await pulls.wait()


async def test_renewal_failure_retried(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that a renewal losing its connection is tried again on the same subscription."""
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    await pulls.wait()
    await pulls.release(motion("true"))
    states = track_states(hass, MOTION)

    # The pending pull carries a token of the earlier time, so the clock of
    # the camera only moves once the renewal is on its way.
    onvif.fail("Renew", ClientConnectionError())
    renewal = onvif.hold("Renew")
    freezer.tick(SUBSCRIPTION_LIFETIME / 2)
    await pulls.release(wait=False)
    await until(partial(contains, onvif.waiting, "Renew"))
    onvif.now += timedelta(seconds=SUBSCRIPTION_LIFETIME / 2 + CONNECTION_PAUSE)
    renewal.set()
    await until(lambda: RETRIED in caplog.text)
    await _advance(hass, freezer, CONNECTION_PAUSE)
    await pulls.wait()

    assert onvif.operations()[-2:] == ["Renew", "Renew"]
    assert [call.status for call in onvif.calls[-2:]] == [0, 200]
    assert not states
    assert not failures(caplog)


async def test_connections_refused_for_a_minute(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that a subscription is kept while connections are refused for a minute.

    The tries of that minute count as one failure: the subscription would
    otherwise be given up like one whose pulls are never served.
    """
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    await pulls.wait()
    await pulls.release(motion("true"))
    states = track_states(hass, MOTION)

    tries = 60 // CONNECTION_PAUSE
    onvif.fail("PullMessages", ConnectionRefusedError())
    onvif.fail("Renew", *(ConnectionRefusedError() for _ in range(tries)))
    await pulls.release(wait=False)
    for count in range(1, tries + 2):
        await until(lambda count=count: caplog.text.count(RETRIED) == count)
        await _pause(hass, freezer, onvif, CONNECTION_PAUSE)
    await pulls.wait()

    assert not states
    assert not failures(caplog)
    assert onvif.operations() == [
        *SUBSCRIBE,
        *("PullMessages" for _ in range(2)),
        *("Renew" for _ in range(tries + 1)),
    ]


async def test_connection_failures_given_up(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that a subscription whose connection keeps failing is given up.

    Failures in a row for more than a minute, renewals included, are reported,
    the sensors become unavailable, and a new subscription follows the delay of
    a failure, without the one given up being cancelled.
    """
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    await pulls.wait()
    await pulls.release(motion("true"))

    tries = CONNECTION_DELAY // CONNECTION_PAUSE
    onvif.fail("PullMessages", ClientConnectionError())
    onvif.fail("Renew", *(ClientConnectionError() for _ in range(tries)))
    await pulls.release(wait=False)
    for count in range(1, tries + 1):
        await until(lambda count=count: caplog.text.count(RETRIED) == count)
        assert hass.states.get(MOTION).state == STATE_ON
        await _pause(hass, freezer, onvif, CONNECTION_PAUSE)
    await until(partial(state_is, hass, MOTION, STATE_UNAVAILABLE))
    assert failures(caplog) == [logging.WARNING]

    await _advance(hass, freezer, RETRY_DELAYS[0])
    await pulls.wait()
    assert onvif.operations() == [
        *SUBSCRIBE,
        "PullMessages",
        "PullMessages",
        *("Renew" for _ in range(tries)),
        *SUBSCRIBE,
    ]
    await pulls.release()
    assert hass.states.get(MOTION).state == STATE_OFF


@pytest.mark.parametrize(
    "fault", [500, (400, UNKNOWN_SUBSCRIPTION), (500, b"<html/>"), (404, NOT_SUPPORTED)]
)
async def test_subscription_replaced_at_once(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
    fault: OnvifFault,
) -> None:
    """Test that a fault or an error status replaces the subscription at once.

    It is neither renewed first nor cancelled, and the sensors keep their
    state. Only the first loss since a subscription served for a while is made up
    for so: the next one is a failure.
    """
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    await pulls.wait()
    await pulls.release(motion("true"))
    states = track_states(hass, MOTION)
    for _ in range(2):
        onvif.fail("PullMessages", fault)
        await pulls.release()
        freezer.tick(SETTLED + 1)
        await pulls.release()

    assert not states
    assert not failures(caplog)
    assert RETRIED not in caplog.text
    assert caplog.text.count(SUBSCRIBED_AGAIN) == 2
    assert onvif.operations() == [
        *SUBSCRIBE,
        "PullMessages",
        *("PullMessages", *SUBSCRIBE, "PullMessages") * 2,
    ]

    onvif.fail("PullMessages", fault, fault)
    await pulls.release()
    await pulls.release(wait=False)
    await until(partial(state_is, hass, MOTION, STATE_UNAVAILABLE))
    assert failures(caplog) == [logging.WARNING]
    await _advance(hass, freezer, RETRY_DELAYS[0])
    await pulls.wait()
    assert onvif.operations()[-5:] == ["PullMessages", *SUBSCRIBE]


async def test_subscriptions_dropped_soon(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test a camera that drops each subscription soon after it served a pull.

    It is not asked for new ones without a pause, and the user is told. A
    subscription that serves for longer is replaced at once again.
    """
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    await pulls.wait()
    onvif.expire()
    await pulls.release()
    for count in range(1, 3):
        freezer.tick(SETTLED - 1)
        await pulls.release()
        onvif.expire()
        await pulls.release(wait=False)
        await until(partial(failed, caplog, count))
        assert hass.states.get(MOTION).state == STATE_UNAVAILABLE
        await _advance(hass, freezer, RETRY_DELAYS[0])
        await pulls.wait()
    assert failures(caplog) == [logging.WARNING] * 2
    assert caplog.text.count(SUBSCRIBED_AGAIN) == 1

    freezer.tick(SETTLED + 1)
    await pulls.release()
    onvif.expire()
    await pulls.release()
    assert hass.states.get(MOTION).state == STATE_OFF
    assert len(failures(caplog)) == 2
    assert caplog.text.count(SUBSCRIBED_AGAIN) == 2


async def test_expired_subscription(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that a subscription whose lifetime is spent is replaced at once.

    Neither a renewal nor a pull is sent to it any more.
    """
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    await pulls.wait()
    freezer.tick(SUBSCRIPTION_LIFETIME)
    await pulls.release()

    assert not failures(caplog)
    assert SUBSCRIBED_AGAIN in caplog.text
    assert onvif.operations() == [*SUBSCRIBE, "PullMessages", *SUBSCRIBE]


async def test_pull_point_port_kept_for_the_entry(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the port a pull point answered on serves the next subscriptions.

    The camera refuses the port it announces for each pull point: once its
    own port answered, the next client goes there at once.
    """
    caplog.set_level(logging.DEBUG, logger=ONVIF_LOGGER)
    onvif.refused = {1024, 1025}
    pulls = Pulls(onvif)
    await setup_integration(hass, mock_config_entry)
    await pulls.wait()
    await pulls.release()

    await pulls.expire()
    await until(partial(state_is, hass, MOTION, STATE_UNAVAILABLE))
    await _advance(hass, freezer, RETRY_DELAYS[0])
    await pulls.wait()
    await pulls.release()

    assert hass.states.get(MOTION).state == STATE_OFF
    assert [
        (call.operation, call.port, call.status)
        for call in onvif.calls
        if call.port != 2020
    ] == [("SetSynchronizationPoint", 1024, 0)]
    assert onvif.calls[-1].path == "/event-1026_1026"
    assert caplog.text.count("ONVIF pull points refused") == 1


async def test_another_client_reported(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    issue_registry: ir.IssueRegistry,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that another client that stays is reported once, until it leaves.

    Fewer signs than the report took are enough to keep it. The sensors stay
    available meanwhile.
    """
    caplog.set_level(logging.INFO, logger=EVENTS_LOGGER)
    await pulls.wait()
    await _share(freezer, onvif, pulls, SUBSCRIPTION_LIFETIME + (SIGNS - 2) * HELD)
    assert issue_registry.async_get_issue(DOMAIN, SHARED_ID) is None
    assert state(init_integration).signs == SIGNS - 1
    assert not state(init_integration).shared

    await _refuse(onvif, pulls)
    issue = issue_registry.async_get_issue(DOMAIN, SHARED_ID)
    assert issue.translation_key == "onvif_shared"
    assert issue.translation_placeholders == {"name": "Living room camera"}
    assert issue.config_entry_id == ENTRY_ID
    assert not issue.is_fixable
    assert state(init_integration).shared
    assert hass.states.get(MOTION).state == STATE_OFF

    await _hold(freezer, onvif, pulls, count=SIGNS_PERIOD // HELD - (FEW_SIGNS - 1) - 1)
    assert issue_registry.async_get_issue(DOMAIN, SHARED_ID) is not None
    assert state(init_integration).signs == FEW_SIGNS

    await _hold(freezer, onvif, pulls)
    assert issue_registry.async_get_issue(DOMAIN, SHARED_ID) is None
    assert state(init_integration).signs == FEW_SIGNS - 1
    assert set(timeouts(onvif)) == {"PT20S"}
    assert [
        (record.levelno, record.message)
        for record in caplog.records
        if record.name == EVENTS_LOGGER
    ] == [
        (
            logging.WARNING,
            "Events of Living room camera are shared with another client: some"
            " detections arrive late or never",
        ),
        (logging.INFO, "Events of Living room camera are no longer shared"),
    ]


async def test_another_client_leaves_pulls_unanswered(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    issue_registry: ir.IssueRegistry,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that pulls never answered tell another client as well."""
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    await pulls.wait()
    await _replay(hass, freezer, caplog, onvif, pulls, "HT" * 11)
    assert issue_registry.async_get_issue(DOMAIN, SHARED_ID) is None

    await _replay(hass, freezer, caplog, onvif, pulls, "HT")
    assert issue_registry.async_get_issue(DOMAIN, SHARED_ID) is not None
    assert state(init_integration).unanswered == 12
    assert hass.states.get(MOTION).state == STATE_OFF
    assert set(timeouts(onvif)) == {"PT20S"}
    assert not failures(caplog)


async def test_signs_needed_for_the_report(
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that ten signs in a quarter of an hour tell another client, not nine."""
    await pulls.wait()
    await _hold(freezer, onvif, pulls, count=round(SUBSCRIPTION_LIFETIME / HELD))
    await _refuse(onvif, pulls)
    await _hold(freezer, onvif, pulls, count=22)
    for _ in range(SIGNS - 1):
        await _refuse(onvif, pulls)
        assert issue_registry.async_get_issue(DOMAIN, SHARED_ID) is None
        await _hold(freezer, onvif, pulls, count=3)

    await _refuse(onvif, pulls)
    assert issue_registry.async_get_issue(DOMAIN, SHARED_ID) is not None


async def test_rare_signs_after_the_report(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    issue_registry: ir.IssueRegistry,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that a pull lost every two or three minutes does not keep the report.

    A C260 did so for half an hour with no other known client. It does not raise
    the report again either.
    """
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    await pulls.wait()
    await _share_until_reported(freezer, onvif, pulls)
    assert issue_registry.async_get_issue(DOMAIN, SHARED_ID) is not None

    await _replay(hass, freezer, caplog, onvif, pulls, ("H" * 6 + "T") * 6)
    for _ in range(12):
        assert issue_registry.async_get_issue(DOMAIN, SHARED_ID) is None
        assert 0 < state(init_integration).signs < FEW_SIGNS
        await _replay(hass, freezer, caplog, onvif, pulls, "H" * 6 + "T")


@pytest.mark.parametrize("trial", BESIDE_ANOTHER_CLIENT)
async def test_another_client_as_measured(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    issue_registry: ir.IssueRegistry,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
    trial: str,
) -> None:
    """Test that a camera that serves two clients as a real one did tells it.

    The report comes within twenty minutes, then stays for as long as the other
    client. The subscription is kept all along.
    """
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    await pulls.wait()
    start = freezer()
    outcomes = cycle(BESIDE_ANOTHER_CLIENT[trial])
    while issue_registry.async_get_issue(DOMAIN, SHARED_ID) is None:
        await _replay(hass, freezer, caplog, onvif, pulls, next(outcomes))
        assert freezer() - start < timedelta(minutes=20)

    start = freezer()
    while freezer() - start < timedelta(minutes=30):
        await _replay(hass, freezer, caplog, onvif, pulls, next(outcomes))
        assert issue_registry.async_get_issue(DOMAIN, SHARED_ID) is not None
    assert onvif.operations().count("CreatePullPointSubscription") == 1
    assert not failures(caplog)


@pytest.mark.parametrize(
    "outcomes",
    [
        pytest.param("H" * 5 + "T", id="poor network"),
        pytest.param("HT" * 6 + "H" * 24, id="poor network, losses together"),
        pytest.param(
            ("H" * 6 + "T") * 4 + "HHTHHHT" * 2, id="a few more losses than usual"
        ),
        pytest.param("MMMTTT", id="idle pulls never answered"),
        pytest.param("LTT", id="idle pulls never answered, late messages"),
    ],
)
async def test_unanswered_pulls_without_another_client(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    issue_registry: ir.IssueRegistry,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
    outcomes: str,
) -> None:
    """Test that pulls never answered for another reason tell no other client.

    A poor network loses one now and then, here one out of six, not always
    evenly. A camera that only answers a pull with a message, however late,
    answers none of the others.
    """
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    await pulls.wait()
    for _ in range(20):
        await _replay(hass, freezer, caplog, onvif, pulls, outcomes)
        assert issue_registry.async_get_issue(DOMAIN, SHARED_ID) is None

    assert hass.states.get(MOTION).state != STATE_UNAVAILABLE


async def test_another_client_gone(
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that the pulls closed at the end of their wait are no refusals."""
    await pulls.wait()
    await _share_until_reported(freezer, onvif, pulls)
    assert issue_registry.async_get_issue(DOMAIN, SHARED_ID) is not None

    await _close(freezer, onvif, pulls, count=SIGNS_PERIOD // HELD)

    assert issue_registry.async_get_issue(DOMAIN, SHARED_ID) is None


async def test_subscription_left_behind(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that the subscriptions an entry leaves behind are no other client.

    Each is refused no pull once its lifetime is spent: the signs met until then
    do not count, and those met later are forgotten when the events stop working.
    """
    await pulls.wait()
    for _ in range(2 * SIGNS):
        await _share(freezer, onvif, pulls, SUBSCRIPTION_LIFETIME)
        await pulls.expire()
        await until(partial(state_is, hass, MOTION, STATE_UNAVAILABLE))
        await _pause(hass, freezer, onvif, RETRY_DELAYS[0])
        await pulls.wait()
        assert issue_registry.async_get_issue(DOMAIN, SHARED_ID) is None

    assert state(init_integration).signs == 0


async def test_long_lived_subscription_left_behind(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    onvif: OnvifWire,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that another client is reported later by a camera that grants an hour.

    The subscription the entry left behind may be alive for as long. The client
    is gone as soon as with a shorter lifetime.
    """
    onvif.granted = 3600
    pulls = Pulls(onvif)
    await setup_integration(hass, mock_config_entry)
    await pulls.wait()
    await _share(freezer, onvif, pulls, onvif.granted + (SIGNS - 2) * HELD)
    assert issue_registry.async_get_issue(DOMAIN, SHARED_ID) is None

    await _refuse(onvif, pulls)
    assert issue_registry.async_get_issue(DOMAIN, SHARED_ID) is not None

    await _hold(freezer, onvif, pulls, count=SIGNS_PERIOD // HELD)
    assert issue_registry.async_get_issue(DOMAIN, SHARED_ID) is None


@pytest.mark.parametrize("told", [False, True])
@pytest.mark.parametrize("seconds", [5, 10])
async def test_another_client_between_closed_pulls(
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
    seconds: int,
    told: bool,
) -> None:
    """Test that the pulls a camera closes long before the end of their wait count.

    They show as well as an answer that the camera holds the pulls it does not
    refuse, even when a message comes before the refusals.
    """
    await pulls.wait()
    for turn in range(round(SUBSCRIPTION_LIFETIME / seconds) + SIGNS - 1):
        assert issue_registry.async_get_issue(DOMAIN, SHARED_ID) is None
        await _close(freezer, onvif, pulls, count=1, seconds=seconds)
        if told:
            await pulls.release(motion("false" if turn % 2 else "true"))
        await _refuse(onvif, pulls)

    assert issue_registry.async_get_issue(DOMAIN, SHARED_ID) is not None


async def test_another_client_while_somebody_stays(
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that the short pulls of a detection in doubt tell another client too."""
    await pulls.wait()
    await _repeat(pulls)
    for _ in range(round(SUBSCRIPTION_LIFETIME / 15) + SIGNS - 1):
        await _refuse(onvif, pulls)
        await _hold(freezer, onvif, pulls, count=3, seconds=5)
        await _repeat(pulls, 1)
    assert timeouts(onvif)[-4:] == ["PT5S"] * 4
    await _refuse(onvif, pulls)

    assert issue_registry.async_get_issue(DOMAIN, SHARED_ID) is not None


async def test_pulls_turned_away_after_each_answer(
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that a camera that turns two pulls away after each answer has no other client."""
    await pulls.wait()
    for _ in range(2 * SIGNS_PERIOD // HELD):
        await _hold(freezer, onvif, pulls)
        await _refuse(onvif, pulls, 2)
        await pulls.release()
        await _refuse(onvif, pulls, 2)
        assert issue_registry.async_get_issue(DOMAIN, SHARED_ID) is None

    assert state(init_integration).signs == 0
    assert state(init_integration).refusals == 8 * SIGNS_PERIOD // HELD


async def test_pulls_never_held(
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that a camera that never holds a pull is not said to have another client."""
    await pulls.wait()
    for turn in range(SIGNS_PERIOD // 16):
        await _close(freezer, onvif, pulls, count=10, seconds=1.5)
        freezer.tick(1)
        onvif.now += timedelta(seconds=1)
        await pulls.release(motion("false" if turn % 2 else "true"))

    assert state(init_integration).signs == 0
    assert issue_registry.async_get_issue(DOMAIN, SHARED_ID) is None


@pytest.mark.parametrize(
    ("first", "seconds"),
    [
        pytest.param(HELD, 1, id="one pull that waited"),
        pytest.param(1, 3, id="answers delayed"),
    ],
)
async def test_idle_pulls_closed_at_once(
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
    first: float,
    seconds: float,
) -> None:
    """Test that a camera that closes its idle pulls at once has no other client.

    Neither one answer that took as long as a pull that waits, nor answers the
    network keeps delaying by a few seconds, make its refusals tell one.
    """
    await pulls.wait()
    await _hold(freezer, onvif, pulls, seconds=first)
    for _ in range(SIGNS_PERIOD // 15):
        await _hold(freezer, onvif, pulls, seconds=seconds)
        await _close(freezer, onvif, pulls, count=9, seconds=1.5)
        assert issue_registry.async_get_issue(DOMAIN, SHARED_ID) is None

    assert state(init_integration).signs == 0


async def test_another_client_through_a_new_subscription(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that another client stays reported until a new subscription is served.

    The report is kept for as long as the new subscription needs to meet as many
    signs.
    """
    await pulls.wait()
    await _share_until_reported(freezer, onvif, pulls)
    await pulls.expire()
    await until(partial(state_is, hass, MOTION, STATE_UNAVAILABLE))
    await _pause(hass, freezer, onvif, RETRY_DELAYS[0])
    await pulls.wait()

    await _hold(
        freezer,
        onvif,
        pulls,
        count=round((SUBSCRIPTION_LIFETIME + SIGNS_PERIOD) / HELD) - 1,
    )
    assert issue_registry.async_get_issue(DOMAIN, SHARED_ID) is not None

    await _hold(freezer, onvif, pulls)
    assert issue_registry.async_get_issue(DOMAIN, SHARED_ID) is None


async def test_another_client_while_a_detection_lasts(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    issue_registry: ir.IssueRegistry,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that another client stays reported while no pull waits.

    The camera answers each pull it serves at once for as long as somebody moves.
    """
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    await pulls.wait()
    await _share_until_reported(freezer, onvif, pulls)
    for outcomes in ("M" * 30 + "T", "M" * 30 + "RRR"):
        for _ in range(2 * SIGNS_PERIOD // 30):
            await _replay(hass, freezer, caplog, onvif, pulls, outcomes)
            assert issue_registry.async_get_issue(DOMAIN, SHARED_ID) is not None


@pytest.mark.parametrize("granted", [SUBSCRIPTION_LIFETIME, 3600])
async def test_another_client_that_takes_the_subscription_along(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    onvif: OnvifWire,
    mock_config_entry: MockConfigEntry,
    granted: float,
) -> None:
    """Test that another client that subscribes again stays reported.

    It ends the subscription of the entry as well, which is replaced at once.
    """
    onvif.granted = round(granted)
    pulls = Pulls(onvif)
    await setup_integration(hass, mock_config_entry)
    await pulls.wait()
    await _share(freezer, onvif, pulls, granted + (SIGNS - 1) * HELD)
    assert issue_registry.async_get_issue(DOMAIN, SHARED_ID) is not None

    onvif.expire()
    await pulls.release()
    assert onvif.operations().count("CreatePullPointSubscription") == 2
    for _ in range(round((granted + 2 * SIGNS_PERIOD) / HELD)):
        await _refuse(onvif, pulls)
        await _hold(freezer, onvif, pulls)
        assert issue_registry.async_get_issue(DOMAIN, SHARED_ID) is not None


async def test_another_client_that_often_subscribes_again(
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that another client that keeps ending the subscription is reported.

    The signs met on one subscription add to those of the one that replaces it
    at once.
    """
    await pulls.wait()
    for signs in (6, SIGNS):
        await _share(freezer, onvif, pulls, SUBSCRIPTION_LIFETIME + 5 * HELD)
        assert state(init_integration).signs == signs
        onvif.expire()
        await pulls.release()

    assert issue_registry.async_get_issue(DOMAIN, SHARED_ID) is not None
    assert onvif.operations().count("CreatePullPointSubscription") == 3


async def test_another_client_forgotten_with_the_sensors(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that the issue of another client goes with the subscription."""
    await pulls.wait()
    await _share_until_reported(freezer, onvif, pulls)
    assert issue_registry.async_get_issue(DOMAIN, SHARED_ID) is not None

    events = init_integration.runtime_data.events
    await hass.config_entries.async_unload(init_integration.entry_id)
    await hass.async_block_till_done()

    assert issue_registry.async_get_issue(DOMAIN, SHARED_ID) is None
    assert not events.state.shared
    assert events.state.signs == 0


@pytest.mark.parametrize("missed", ["refused", "lost", "account refused"])
async def test_end_not_received(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
    missed: str,
) -> None:
    """Test that a repeated detection ends once the camera stops repeating it.

    Its end went to another client, which takes the turns of the refused
    pulls, or got lost with a pull never answered or with one that found the
    clock of the camera moved. Five held pulls tell so, whatever ends them and
    however many are refused in between, and they are shorter than the others.
    Each message about the detection starts again.
    """
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    await pulls.wait()
    states = track_states(hass, MOTION)
    for _ in range(2):
        await _repeat(pulls)
        match missed:
            case "refused":
                await _refuse(onvif, pulls)
            case "lost":
                await _lose(hass, freezer, caplog, onvif, pulls)
            case _:
                onvif.fail("PullMessages", (400, NOT_AUTHORIZED))
                await pulls.release()
        # Long enough for the next refusal to be made up for at once as well.
        await _hold(freezer, onvif, pulls, count=4, seconds=SETTLED / 4)
        assert states == [STATE_ON]
    assert state(init_integration).repeated == (TapoKasaOnvifDetection.MOTION,)

    await _refuse(onvif, pulls)
    onvif.fail("PullMessages", ServerDisconnectedError())
    await _hold(freezer, onvif, pulls, seconds=5)

    assert states == [STATE_ON, STATE_OFF]
    assert state(init_integration).silent_ends == 1
    assert (
        "Living room camera no longer repeats detection motion, whose end was not"
        " received"
    ) in caplog.text
    assert timeouts(onvif)[:4] == ["PT20S"] * 4
    assert timeouts(onvif)[-5:] == ["PT5S"] * 5


async def test_detection_told_by_the_last_silent_pull(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that a detection the fifth held pull tells again never ends meanwhile."""
    await pulls.wait()
    states = track_states(hass, MOTION)
    await _repeat(pulls)
    await _refuse(onvif, pulls)
    told = motion("true", operation="Initialized", time=LATER)
    await _hold(freezer, onvif, pulls, told, count=5, seconds=5)

    assert states == [STATE_ON]


async def test_end_received_after_a_refusal(
    freezer: FrozenDateTimeFactory,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that a detection whose end was received is not ended again."""
    await pulls.wait()
    await _repeat(pulls)
    await _refuse(onvif, pulls)
    await pulls.release(motion("false"))
    await _hold(freezer, onvif, pulls, count=6)

    assert state(init_integration).silent_ends == 0
    assert timeouts(onvif)[-6:] == ["PT20S"] * 6


async def test_detection_hidden_by_another(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that a detection goes on while the messages of another one hide it.

    The camera answers at once then, and tells one detection at a time.
    """
    await pulls.wait()
    await _repeat(pulls)
    await _refuse(onvif, pulls)
    for _ in range(15):
        await _hold(freezer, onvif, pulls, person("true"), seconds=1)
    assert hass.states.get(MOTION).state == STATE_ON
    assert state(init_integration).silent_ends == 0

    await _hold(freezer, onvif, pulls, count=5, seconds=5)
    assert hass.states.get(MOTION).state == STATE_OFF


async def test_silence_about_one_detection(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that silence only ends the detection the camera is known to repeat.

    The pulls wait as long as usual once none of those is in doubt.
    """
    await pulls.wait()
    await pulls.release(motion("true"))
    for _ in range(4):
        await pulls.release(person("true"))
    await _refuse(onvif, pulls)
    await _hold(freezer, onvif, pulls, count=5, seconds=5)
    assert hass.states.get(PERSON).state == STATE_OFF

    await _hold(freezer, onvif, pulls, count=6)
    assert hass.states.get(MOTION).state == STATE_ON
    assert state(init_integration).silent_ends == 1
    assert timeouts(onvif)[-11:] == ["PT5S"] * 5 + ["PT20S"] * 6


@pytest.mark.parametrize(
    ("repeats", "refused", "end"),
    [
        pytest.param(3, 3, _hold, id="too few repeats"),
        pytest.param(4, 0, _hold, id="no refusal"),
        pytest.param(4, 0, _close, id="idle pulls closed"),
    ],
)
async def test_silence_is_no_end(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
    repeats: int,
    refused: int,
    end: Callable[..., Awaitable[None]],
) -> None:
    """Test that nothing is concluded from the silence of other cameras.

    A camera that reports changes only repeats nothing, and one that serves
    every pull reports the end of every detection, even when it closes the
    pulls that bring nothing at the end of their wait.
    """
    await pulls.wait()
    await _repeat(pulls, repeats)
    await _refuse(onvif, pulls, refused)
    await end(freezer, onvif, pulls, count=15)

    assert hass.states.get(MOTION).state == STATE_ON
    assert state(init_integration).refusals == refused
    assert state(init_integration).silent_ends == 0
    assert set(timeouts(onvif)) == {"PT20S"}


async def test_silence_after_a_lost_subscription(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that a detection forgotten with its subscription is not ended later.

    What the camera repeats stays known: one message is then enough for the next
    detection to end by silence.
    """
    await pulls.wait()
    await _repeat(pulls)
    await _refuse(onvif, pulls)
    await pulls.expire()
    await until(partial(state_is, hass, MOTION, STATE_UNAVAILABLE))
    await _pause(hass, freezer, onvif, RETRY_DELAYS[0])
    await pulls.wait()

    await _refuse(onvif, pulls)
    await _hold(freezer, onvif, pulls, count=6)
    assert state(init_integration).silent_ends == 0

    await _repeat(pulls, 1)
    await _refuse(onvif, pulls)
    await _hold(freezer, onvif, pulls, count=5, seconds=5)
    assert hass.states.get(MOTION).state == STATE_OFF
    assert state(init_integration).silent_ends == 1


@pytest.mark.parametrize(
    ("between", "missing"),
    [("held", 3), ("lost", 3), ("ended", 3), ("twice", 1), ("refused", 1)],
)
async def test_repeats_in_a_row(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
    between: str,
    missing: int,
) -> None:
    """Test which pulls show that the camera repeats a detection while it lasts.

    A pull that is held or never answered, or that tells the end, starts the
    count again. A pull counts once however many times it tells the detection,
    and a refused one tells nothing.
    """
    caplog.set_level(logging.DEBUG, logger=EVENTS_LOGGER)
    told = motion("true", operation="Initialized", time=LATER)
    await pulls.wait()
    await _repeat(pulls, 2 if between == "twice" else 3)
    match between:
        case "held":
            await _hold(freezer, onvif, pulls, told, seconds=2)
        case "lost":
            await _lose(hass, freezer, caplog, onvif, pulls)
        case "ended":
            await pulls.release(motion("false"), told)
        case "twice":
            await pulls.release(told, told)
        case _:
            await _refuse(onvif, pulls, 1)

    await _repeat(pulls, missing - 1)
    assert state(init_integration).repeated == ()
    await _repeat(pulls, 1)
    assert state(init_integration).repeated == (TapoKasaOnvifDetection.MOTION,)


@pytest.mark.usefixtures("freezer")
async def test_states_sent_again_are_no_repeats(
    pulls: Pulls, init_integration: MockConfigEntry
) -> None:
    """Test that the states sent again at a subscription show no repeat."""
    await pulls.wait()
    for _ in range(5):
        await pulls.release(motion("true", operation="Initialized"))

    assert state(init_integration).repeated == ()


async def test_repeated_detection_paced(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test that a pause follows each pull but those that change a detection.

    A pause of a second, made sixty times longer, leaves no doubt about the pull
    that waits for its end.
    """
    await pulls.wait()
    with patch("custom_components.tapo_kasa.events._IDLE_PAUSE", 60 * _IDLE_PAUSE):
        await pulls.release(motion("true"))
        for messages in ((motion("true"),), ()):
            sent = len(onvif.calls)
            await pulls.release(*messages, wait=False)
            await _settle()
            await _pause(hass, freezer, onvif, 30)
            await _settle()
            assert len(onvif.calls) == sent + 1
            assert not onvif.waiting
            await _pause(hass, freezer, onvif, 30)
            await pulls.wait()
        await pulls.release(motion("false"))

    assert hass.states.get(MOTION).state == STATE_OFF


@pytest.mark.usefixtures("freezer")
async def test_limit_of_followed_detections(
    pulls: Pulls, init_integration: MockConfigEntry
) -> None:
    """Test that the detections followed at once stay few, whatever the camera sends."""
    await pulls.wait()
    other = notification(MOTION_TOPIC, {"IsMotion": "true"}, time=LATER)
    with patch("custom_components.tapo_kasa.events._NAMES_LIMIT", 1):
        await _repeat(pulls)
        for _ in range(4):
            await pulls.release(other)
        events = init_integration.runtime_data.events
        assert len(events._repeats) == 1

        await pulls.release(motion("false", time=LATER))
        for _ in range(4):
            await pulls.release(other)
        assert len(events._repeats) == len(events._repeated) == 1


async def test_detection_after_a_renewal(
    freezer: FrozenDateTimeFactory,
    onvif: OnvifWire,
    pulls: Pulls,
    init_integration: MockConfigEntry,
) -> None:
    """Test which detections a renewal makes the camera send again.

    Only one that was going on then may be, once, and it is dated by the
    renewal, a few seconds off: a detection that was not known, was told since,
    ended meanwhile or is dated during a held pull has started or goes on,
    unlike one dated by the renewal whose answer took long.
    """
    events = init_integration.runtime_data.events
    updates: list[TapoKasaDetectionUpdate] = []
    events.async_listen(TapoKasaOnvifDetection.MOTION, updates.append)
    await pulls.wait()

    resent: list[list[bool]] = []
    for seconds, dated, values in (
        (0, 0, ("true",)),
        (0, 5, ("true",)),
        (0, 6, ("true",)),
        (2, 0, ("true",)),
        (2, 4, ("true",)),
        (0, 0, ("false", "true")),
    ):
        await _hold(freezer, onvif, pulls, seconds=SUBSCRIPTION_LIFETIME / 2)
        assert onvif.operations()[-1] == "Renew"
        time = zulu(onvif.now + timedelta(seconds=dated))
        updates.clear()
        await _hold(
            freezer,
            onvif,
            pulls,
            *(motion(value, operation="Initialized", time=time) for value in values),
            seconds=seconds,
        )
        await pulls.release(motion("true", operation="Initialized", time=time))
        resent.append([update.resent for update in updates if update.detected])

    assert resent == [
        [False, False],
        [True, False],
        [False, False],
        [True, False],
        [False, False],
        [False, False],
    ]
