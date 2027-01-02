"""Tests of the live video relay of a Tapo / Kasa config entry.

The relay itself is replaced: these tests are about when an entry has one, when
it closes and what the log tells of its troubles, which they hand to it the way
the relay does.
"""

from collections.abc import Callable, Generator
import logging
from typing import Final
from unittest.mock import AsyncMock, Mock, patch

from custom_components.tapo_kasa.client import (
    TapoKasaError,
    TapoKasaNoPictureError,
    TapoKasaRefusedError,
    TapoKasaStream,
    TapoKasaStreamBusyError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .conftest import ENTRY_ID, HUB_FIXTURE, missed_refresh, setup_integration
from .fake_device import FakeDevice
from .wire_passthrough import HOST

# Logger of the relay of an entry.
LOGGER: Final = "custom_components.tapo_kasa.relay"

# Class of the relay, where an entry creates its own.
RELAY: Final = "custom_components.tapo_kasa.relay.TapoKasaRelay"

# Tells the entry of a trouble of a stream, or of its end.
type Tell = Callable[[TapoKasaStream, TapoKasaError | None], None]


@pytest.fixture(name="platforms")
def platforms_fixture() -> list[Platform]:
    """Set up no platform, unless a test needs one."""
    return []


@pytest.fixture(name="stream_account")
def stream_account_fixture() -> bool:
    """Return whether the config entry holds a camera account."""
    return True


@pytest.fixture(name="created")
def created_fixture(relay: Mock) -> Generator[Mock]:
    """Return the replacement of the class, which records how a relay is created."""
    with patch(RELAY, return_value=relay) as created:
        yield created


@pytest.fixture(name="tell")
async def tell_fixture(
    hass: HomeAssistant,
    created: Mock,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> Tell:
    """Set the entry up and return how its relay tells a trouble."""
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    await setup_integration(hass, mock_config_entry)
    tell: Tell = created.call_args.kwargs["on_trouble"]
    return tell


def _told(caplog: pytest.LogCaptureFixture) -> list[tuple[int, str]]:
    """Return the level and the text of the records of the relay, and forget them."""
    told = [
        (record.levelno, record.getMessage())
        for record in caplog.records
        if record.name == LOGGER
    ]
    caplog.clear()
    return told


async def test_relay_of_an_entry(
    hass: HomeAssistant, created: Mock, relay: Mock, mock_config_entry: MockConfigEntry
) -> None:
    """Test that an entry starts one relay with its account and closes it at its end.

    The sessions of the relay run as background tasks of the entry.
    """
    await setup_integration(hass, mock_config_entry)
    created.assert_called_once()
    host, account = created.call_args.args
    assert host == HOST
    assert (account.username, account.password) == (
        mock_config_entry.data["stream_username"],
        mock_config_entry.data["stream_password"],
    )
    relay.async_start.assert_awaited_once_with()
    assert mock_config_entry.runtime_data.relay is relay

    ran = Mock()

    async def session() -> None:
        """Stand for a session of the relay."""
        ran()

    task = created.call_args.kwargs["spawn"](session(), "live video")
    await task
    ran.assert_called_once_with()
    assert task.get_name() == "live video"
    relay.close.assert_not_called()

    assert await hass.config_entries.async_unload(ENTRY_ID)
    relay.close.assert_called_once_with()


async def test_pauses_ended_by_the_return_of_the_device(
    hass: HomeAssistant, relay: Mock, mock_config_entry: MockConfigEntry
) -> None:
    """Test that a device that answers again is asked for its video at once.

    It may have restarted, which ends the lock it puts on its video.
    """
    await setup_integration(hass, mock_config_entry)
    (coordinator,) = mock_config_entry.runtime_data.coordinators.values()
    await coordinator.async_refresh()
    with missed_refresh(coordinator):
        await coordinator.async_refresh()
    relay.end_pauses.assert_not_called()

    await coordinator.async_refresh()
    relay.end_pauses.assert_called_once_with()


@pytest.mark.parametrize(
    ("fixture_name", "stream_account"),
    [("camera_c225", False), (HUB_FIXTURE, True), ("chime_d100c", True)],
    ids=["no_account", "hub", "chime"],
)
async def test_no_relay(
    hass: HomeAssistant, created: Mock, mock_config_entry: MockConfigEntry
) -> None:
    """Test that only a device that streams under a camera account has a relay."""
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.runtime_data.relay is None
    created.assert_not_called()


async def test_relay_started_before_the_cameras(
    hass: HomeAssistant, relay: Mock, mock_config_entry: MockConfigEntry
) -> None:
    """Test that the relay is there when Home Assistant asks for a stream source."""
    steps: list[str] = []
    relay.async_start.side_effect = lambda: steps.append("start")
    with patch.object(
        hass.config_entries,
        "async_forward_entry_setups",
        AsyncMock(side_effect=lambda *_: steps.append("platforms")),
    ):
        await setup_integration(hass, mock_config_entry)
    assert steps == ["start", "platforms"]


async def test_no_local_port(
    hass: HomeAssistant, relay: Mock, mock_config_entry: MockConfigEntry
) -> None:
    """Test that a setup that gets no local port tells why and is tried again."""
    relay.async_start.side_effect = OSError(24, "Too many open files")
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_config_entry.error_reason_translation_key == "live_video_unavailable"
    assert mock_config_entry.error_reason_translation_placeholders == {
        "error": "[Errno 24] Too many open files"
    }


async def test_relay_closed_with_a_failed_setup(
    hass: HomeAssistant, relay: Mock, mock_config_entry: MockConfigEntry
) -> None:
    """Test that a setup that fails once the relay runs closes it."""
    with patch.object(
        hass.config_entries,
        "async_forward_entry_setups",
        AsyncMock(side_effect=ZeroDivisionError),
    ):
        await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    relay.close.assert_called_once_with()


async def test_relay_closed_as_home_assistant_stops(
    hass: HomeAssistant, relay: Mock, mock_config_entry: MockConfigEntry
) -> None:
    """Test that the relay closes when Home Assistant stops, which unloads no entry."""
    await setup_integration(hass, mock_config_entry)
    await hass.async_stop(force=True)
    relay.close.assert_called_once_with()


async def test_troubles_told_once(tell: Tell, caplog: pytest.LogCaptureFixture) -> None:
    """Test that each kind of trouble of a stream is a single warning.

    A camera whose places come and go would fill the log with it otherwise. The
    end of a trouble is told as widely as the trouble was.
    """
    busy = (
        "Live video stream1 of Living room camera is not received:"
        " The device serves no more viewers"
    )
    back = "Live video stream1 of Living room camera is received again"

    for _ in range(2):
        tell(TapoKasaStream.HD, TapoKasaStreamBusyError())
    tell(TapoKasaStream.HD, None)
    assert _told(caplog) == [
        (logging.WARNING, busy),
        (logging.DEBUG, busy),
        (logging.INFO, back),
    ]

    tell(TapoKasaStream.HD, TapoKasaStreamBusyError())
    tell(TapoKasaStream.HD, None)
    assert _told(caplog) == [(logging.DEBUG, busy), (logging.DEBUG, back)]

    tell(TapoKasaStream.HD, TapoKasaRefusedError())
    tell(TapoKasaStream.HD, TapoKasaStreamBusyError())
    tell(TapoKasaStream.SD, None)
    tell(TapoKasaStream.HD, None)
    assert [level for level, _ in _told(caplog)] == [
        logging.WARNING,
        logging.DEBUG,
        logging.DEBUG,
        logging.INFO,
    ]

    tell(TapoKasaStream.SD, TapoKasaStreamBusyError())
    assert _told(caplog) == [(logging.WARNING, busy.replace("stream1", "stream2"))]


@pytest.mark.parametrize("masked", [False, True])
async def test_no_picture_in_privacy_mode(
    fake_device: FakeDevice,
    tell: Tell,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    masked: bool,
) -> None:
    """Test that a masked lens that gives no picture is no warning.

    Any other trouble is one, and so is a missing picture once the lens is
    uncovered.
    """
    (coordinator,) = mock_config_entry.runtime_data.coordinators.values()

    async def mask(enabled: str) -> None:
        """Mask or uncover the lens and read the device again."""
        fake_device.set(
            "getLensMaskConfig",
            {"lens_mask": {"lens_mask_info": {"enabled": enabled}}},
        )
        await coordinator.async_refresh()

    await mask("on" if masked else "off")
    _told(caplog)
    tell(TapoKasaStream.HD, TapoKasaNoPictureError())
    tell(TapoKasaStream.HD, None)
    assert [level for level, _ in _told(caplog)] == (
        [logging.DEBUG, logging.DEBUG] if masked else [logging.WARNING, logging.INFO]
    )

    if masked:
        tell(TapoKasaStream.HD, TapoKasaStreamBusyError())
        await mask("off")
        tell(TapoKasaStream.HD, TapoKasaNoPictureError())
        assert [level for level, _ in _told(caplog)] == [logging.WARNING] * 2
