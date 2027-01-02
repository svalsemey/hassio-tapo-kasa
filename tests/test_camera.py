"""Tests of the camera platform of the Tapo / Kasa integration."""

import asyncio
from collections.abc import Iterator
from contextlib import AbstractContextManager, nullcontext
from datetime import timedelta
from functools import partial
from http import HTTPStatus
from itertools import pairwise
import logging
from pathlib import Path
from typing import Any, Final
from unittest.mock import Mock, call, patch
import wave

from aiohttp import ClientResponse
from aiohttp.test_utils import TestClient
from custom_components.tapo_kasa.camera import (
    _PICTURE_WAIT,
    _STILL_WAIT,
    TapoKasaCamera,
)
from custom_components.tapo_kasa.client import (
    JsonObject,
    TapoKasaAuthError,
    TapoKasaError,
    TapoKasaNoPictureError,
    TapoKasaRefusedError,
    TapoKasaRelayOutlet,
    TapoKasaStream,
    TapoKasaStreamBusyError,
    TapoKasaStreamLockedError,
)
from custom_components.tapo_kasa.client.const import CODE_COMMON_FAILED
from custom_components.tapo_kasa.const import BATTERY_UPDATE_INTERVAL
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from pytest_homeassistant.typing import ClientSessionGenerator, WebSocketGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.camera import (
    CAMERA_IMAGE_TIMEOUT,
    DOMAIN as CAMERA_DOMAIN,
    CameraEntityFeature,
    CameraState,
    CameraWebRTCProvider,
    DynamicStreamSettings,
    async_get_image,
    async_get_stream_source,
    async_register_webrtc_provider,
    async_request_stream,
    get_dynamic_camera_stream_settings,
)
from homeassistant.components.camera.helper import get_camera_from_entity_id
from homeassistant.components.stream import async_check_stream_client_error
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_SUPPORTED_FEATURES,
    CONF_DEVICE_ID,
    CONF_FILENAME,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_UNAVAILABLE,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component

from .conftest import (
    ENTRY_ID,
    HUB_CAMERA_ID,
    HUB_FIXTURE,
    NO_SUCH_METHOD,
    STREAM_JPEG,
    advance,
    fixtures_to_set_up,
    missed_refresh,
    setup_integration,
)
from .fake_device import HUB_FIXTURES, LENSED_FIXTURES, FakeCall, FakeDevice
from .wire_media import JPEG, MediaAction, MediaConnection, MediaWire

pytestmark = pytest.mark.usefixtures("entity_registry_enabled_by_default")

# Main camera of the mains camera, its standard definition stream, the
# cameras of the second lens of the dual-lens camera and the camera paired
# with the hub.
CAMERA: Final = "camera.living_room_camera"
SD_STREAM: Final = "camera.living_room_camera_sd_stream"
DUAL_CAMERA: Final = "camera.driveway_camera"
SECOND_LENS: Final = "camera.driveway_camera_second_lens"
SECOND_LENS_SD: Final = "camera.driveway_camera_second_lens_sd_stream"
CHILD_CAMERA: Final = "camera.garden_camera"

# Shortest time before a device that failed to take a still is asked again.
STILL_RETRY: Final = timedelta(minutes=1)

# Time during which a streaming camera takes its stills from its stream once
# its device failed to deliver three in a row.
STREAM_STILLS: Final = timedelta(hours=1)

# Start of the debug message of a camera that turns to its stream for stills.
STREAM_TURN: Final = "did not deliver"

# Function that opens a stream of the stream integration for a camera.
CREATE_STREAM: Final = "custom_components.tapo_kasa.camera.create_stream"

# Error code of a still the media service refuses to take.
NO_IMAGE: Final = -71108

# Camera whose entry is set up without the camera account, so that its
# snapshot holds a camera that serves stills only.
WITHOUT_ACCOUNT: Final = "camera_c100"

# Fixtures of the devices without a lens, which get no camera.
WITHOUT_ENTITIES: Final = frozenset(fixtures_to_set_up()).difference(LENSED_FIXTURES)

# Fixtures of the hubs with a camera paired with them.
HUBS_WITH_CAMERAS: Final = sorted(
    set(fixtures_to_set_up(LENSED_FIXTURES)).intersection(HUB_FIXTURES)
)


@pytest.fixture(name="platforms")
def platforms_fixture() -> list[Platform]:
    """Limit the integration to the camera platform."""
    return [Platform.CAMERA]


@pytest.fixture(name="stream_account")
def stream_account_fixture() -> bool:
    """Return whether the config entry holds a camera account."""
    return True


@pytest.fixture
async def init_integration(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> MockConfigEntry:
    """Set up the simulated device, with access tokens that do not change."""
    with patch("random.SystemRandom.getrandbits", return_value=123123123123):
        await setup_integration(hass, mock_config_entry)
    return mock_config_entry


def _silent_script(
    connection: MediaConnection, request: JsonObject
) -> Iterator[MediaAction]:
    """Accept a request of the media service and send nothing for an hour."""
    yield connection.response(request)
    yield 3600.0


def _held_script(
    delivered: asyncio.Event, connection: MediaConnection, request: JsonObject
) -> Iterator[MediaAction]:
    """Send a still once the test lets the device deliver it."""
    yield connection.response(request)
    yield delivered
    yield connection.part(JPEG, kind="image/jpeg", sequence=1)
    yield connection.finished()


def _still_requests(media_wire: MediaWire) -> int:
    """Return the number of stills the media service was asked for."""
    return sum(
        "download" in request["params"]
        for connection in media_wire.connections
        for request in connection.requests
    )


async def _call(hass: HomeAssistant, service: str, entity_id: str) -> None:
    """Call an action of the camera domain on a camera and wait for the outcome."""
    await hass.services.async_call(
        CAMERA_DOMAIN, service, {ATTR_ENTITY_ID: entity_id}, blocking=True
    )


@pytest.mark.parametrize(
    ("fixture_name", "stream_account"),
    [(name, name != WITHOUT_ACCOUNT) for name in fixtures_to_set_up(LENSED_FIXTURES)],
)
async def test_entities(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the cameras of every kind of device.

    The descriptions that share a key never both apply to one device.
    """
    await snapshot_platform(hass, entity_registry, snapshot, init_integration.entry_id)
    assert not [
        record
        for record in caplog.get_records("setup")
        if record.levelno >= logging.ERROR
    ]


@pytest.mark.parametrize("fixture_name", sorted(WITHOUT_ENTITIES))
@pytest.mark.usefixtures("init_integration")
async def test_no_entities(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test that a chime, or a hub without a camera paired, has no camera."""
    assert not hass.states.async_entity_ids(CAMERA_DOMAIN)
    assert not er.async_entries_for_config_entry(entity_registry, ENTRY_ID)


@pytest.mark.parametrize("entity_registry_enabled_by_default", [False])
@pytest.mark.parametrize("fixture_name", ["camera_c246d"])
async def test_disabled_by_default(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that the standard definition streams wait for the user to enable them."""
    assert {
        entry.entity_id
        for entry in er.async_entries_for_config_entry(entity_registry, ENTRY_ID)
        if entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    } == {"camera.driveway_camera_sd_stream", SECOND_LENS_SD}


@pytest.mark.parametrize("options", [{}, {"rtsp_transport": "udp"}])
@pytest.mark.parametrize(
    ("fixture_name", "entity_id", "path"),
    [
        ("camera_c225", CAMERA, "stream1"),
        ("camera_c225", SD_STREAM, "stream2"),
        ("camera_c246d", SECOND_LENS, "stream6"),
        ("camera_c246d", SECOND_LENS_SD, "stream7"),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_stream(
    hass: HomeAssistant, stream: Mock, entity_id: str, path: str
) -> None:
    """Test that a camera gives its two local addresses to what plays its stream.

    What asks for its source gets the one with the sound, and the stream
    integration the one made for it. The transport some entries still store
    changes nothing.
    """
    source = "rtsp://127.0.0.1:8554/{}/{}?auth=synthetic-key"
    assert await async_get_stream_source(hass, entity_id) == source.format("live", path)

    with patch(CREATE_STREAM, return_value=stream) as create_stream:
        for _ in range(2):
            await async_request_stream(hass, entity_id, "hls")

    create_stream.assert_called_once()
    assert create_stream.call_args.args == (hass, source.format("segments", path))
    assert create_stream.call_args.kwargs["options"] == {"rtsp_transport": "tcp"}
    assert create_stream.call_args.kwargs["stream_label"] == entity_id
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes[ATTR_SUPPORTED_FEATURES] == (
        CameraEntityFeature.STREAM | CameraEntityFeature.ON_OFF
    )


@pytest.mark.usefixtures("init_integration")
async def test_stream_asked_for_twice_at_once(
    hass: HomeAssistant, stream: Mock
) -> None:
    """Test that two requests made at the same time play one stream.

    Both wait for the preferences of the camera, which may be read from a file.
    """

    async def read(*args: Any) -> DynamicStreamSettings:
        """Read the preferences of a camera at a later turn of the event loop."""
        await asyncio.sleep(0)
        return await get_dynamic_camera_stream_settings(*args)

    with (
        patch(
            "custom_components.tapo_kasa.camera.get_dynamic_camera_stream_settings",
            read,
        ),
        patch(CREATE_STREAM, return_value=stream) as create_stream,
    ):
        await asyncio.gather(
            *(async_request_stream(hass, CAMERA, "hls") for _ in range(2))
        )
    create_stream.assert_called_once()


@pytest.mark.usefixtures("init_integration")
async def test_stream_options_open_a_stream(
    hass: HomeAssistant, tmp_path: Path
) -> None:
    """Test that PyAV itself opens a stream with the options of a camera.

    PyAV refuses any value that is not exactly a string, which a comparison
    cannot show: a member of a string enumeration equals its value.
    """
    with wave.open(str(source := tmp_path / "source.wav"), "wb") as sound:
        sound.setparams((1, 2, 8000, 0, "NONE", ""))
        sound.writeframes(bytes(1600))

    await async_check_stream_client_error(
        hass,
        str(source),
        get_camera_from_entity_id(hass, CAMERA).stream_options,
    )


async def test_webrtc(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a WebRTC provider plays a camera, set up before it or after.

    Home Assistant looks for one that takes the source of the stream before it
    adds the camera, and again each time a provider comes or goes.
    """

    def provider(name: str) -> Mock:
        """Return a provider that plays the local address of the cameras."""
        return Mock(
            spec=CameraWebRTCProvider,
            domain=name,
            async_is_supported=Mock(
                side_effect=lambda source: source.startswith("rtsp://127.0.0.1:")
            ),
        )

    async def types() -> list[str]:
        """Return the ways the frontend may play the camera."""
        await client.send_json_auto_id(
            {"type": "camera/capabilities", "entity_id": CAMERA}
        )
        answer = await client.receive_json()
        return sorted(answer["result"]["frontend_stream_types"])

    assert await async_setup_component(hass, CAMERA_DOMAIN, {})
    forget = async_register_webrtc_provider(hass, provider("before"))
    await setup_integration(hass, mock_config_entry)
    client = await hass_ws_client(hass)
    assert await types() == ["hls", "web_rtc"]

    forget()
    await hass.async_block_till_done()
    assert await types() == ["hls"]

    async_register_webrtc_provider(hass, provider("after"))
    await hass.async_block_till_done()
    assert await types() == ["hls", "web_rtc"]


@pytest.mark.usefixtures("init_integration")
async def test_first_segment(hass: HomeAssistant, relay: Mock, stream: Mock) -> None:
    """Test when the relay completes the first segment of a stream at once.

    It asks as the stream integration begins to read. A recording would begin
    with a still picture, and a player that holds segments needs none.
    """
    assert await async_get_stream_source(hass, CAMERA)
    relay.address.assert_called_once_with(
        TapoKasaStream.HD, TapoKasaRelayOutlet.LIVE, wait=None
    )
    await async_request_stream(hass, CAMERA, "hls")
    wait = relay.address.call_args.kwargs["wait"]
    hls = Mock(last_segment=None)
    hls.stream_settings.min_segment_duration = 5.9

    assert wait() == 0
    stream.outputs.return_value = {"hls": hls}
    assert wait() == 5.9
    stream.outputs.return_value = {"hls": hls, "recorder": Mock()}
    assert wait() == 0
    stream.outputs.return_value = {"recorder": Mock()}
    assert wait() == 0
    stream.outputs.return_value = {"hls": hls}
    hls.last_segment = Mock()
    assert wait() == 0

    hls.last_segment = None
    get_camera_from_entity_id(hass, CAMERA).stream = None
    assert wait() == 0


@pytest.mark.usefixtures("init_integration")
async def test_stream_of_renamed_camera(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, stream: Mock
) -> None:
    """Test that a camera plays its stream on under another entity ID."""
    renamed = "camera.entrance"
    await async_request_stream(hass, CAMERA, "hls")
    entity_registry.async_update_entity(CAMERA, new_entity_id=renamed)
    await hass.async_block_till_done()

    stream.stop.assert_not_called()
    assert await async_get_stream_source(hass, renamed)
    assert await async_request_stream(hass, renamed, "hls")


@pytest.mark.parametrize("played", [False, True])
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_relay_hangs_up_last(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    relay: Mock,
    stream: Mock,
    played: bool,
) -> None:
    """Test that the relay hangs up on the readers of a camera that leaves.

    The stream of the stream integration has stopped by then, which would log
    an error otherwise, and a WebRTC provider may be the only reader. The
    camera that left gives no address any more, which would have the relay
    take readers again.
    """
    camera = get_camera_from_entity_id(hass, CAMERA)
    if played:
        await async_request_stream(hass, CAMERA, "hls")
    steps = Mock()
    steps.attach_mock(stream.stop, "stop")
    steps.attach_mock(relay.hang_up, "hang_up")

    assert await hass.config_entries.async_unload(init_integration.entry_id)
    assert steps.mock_calls == [
        *([call.stop()] if played else []),
        *(call.hang_up(path) for path in (TapoKasaStream.HD, TapoKasaStream.SD)),
    ]

    relay.address.reset_mock()
    assert await camera.stream_source() is None
    assert await camera.async_create_stream() is None
    relay.address.assert_not_called()


@pytest.mark.usefixtures("init_integration")
async def test_stream_asked_for_as_the_former_one_ends(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_device: FakeDevice,
    relay: Mock,
    stream: Mock,
) -> None:
    """Test that a stream asked for while the former one ends waits for that end.

    The relay hangs up on the stream at that end, and would refuse an address
    given before it. The refresh that meets the device again asks for one too,
    as Home Assistant looks for a WebRTC provider.
    """
    (coordinator,) = init_integration.runtime_data.coordinators.values()
    await async_request_stream(hass, CAMERA, "hls")
    stopped = asyncio.Event()
    stream.stop.side_effect = stopped.wait
    relay.address.reset_mock()

    with fake_device.displaced():
        for _ in range(2):
            await coordinator.async_refresh()
    await coordinator.async_refresh()
    asked = asyncio.gather(
        async_get_stream_source(hass, CAMERA), async_request_stream(hass, CAMERA, "hls")
    )
    for _ in range(20):
        await asyncio.sleep(0)
    stream.stop.assert_awaited_once()
    relay.address.assert_not_called()
    relay.hang_up.assert_not_called()

    given: list[int] = []
    relay.hang_up.side_effect = lambda _: given.append(relay.address.call_count)
    stopped.set()
    assert all(await asked)
    relay.hang_up.assert_called_once_with(TapoKasaStream.HD)
    assert given == [0]


async def test_camera_that_leaves_as_its_stream_ends(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_device: FakeDevice,
    relay: Mock,
    stream: Mock,
) -> None:
    """Test that a camera whose stream is already ending leaves after that end.

    The relay would otherwise hang up on a stream that has not stopped.
    """
    (coordinator,) = init_integration.runtime_data.coordinators.values()
    await async_request_stream(hass, CAMERA, "hls")
    stopped = asyncio.Event()
    stream.stop.side_effect = stopped.wait

    with fake_device.displaced():
        await coordinator.async_refresh()
    unloading = asyncio.ensure_future(
        hass.config_entries.async_unload(init_integration.entry_id)
    )
    for _ in range(20):
        await asyncio.sleep(0)
    assert not unloading.done()
    assert call(TapoKasaStream.HD) not in relay.hang_up.mock_calls

    stopped.set()
    assert await unloading
    stream.stop.assert_awaited_once()
    assert relay.hang_up.mock_calls.count(call(TapoKasaStream.HD)) == 1


async def test_stream_that_does_not_end(
    hass: HomeAssistant, init_integration: MockConfigEntry, stream: Mock
) -> None:
    """Test that a stream still connecting to a silent device lets its entry go.

    What waits for the video, such as a recording, is told that it ended, and
    the stream goes on ending by itself.
    """
    await async_request_stream(hass, CAMERA, "hls")
    stream.outputs.return_value = {"recorder": (recording := Mock())}
    ended: list[bool] = []

    async def stop() -> None:
        """End the stream once the device let its worker go."""
        await answered.wait()
        ended.append(True)

    answered = asyncio.Event()
    stream.stop.side_effect = stop

    with patch("custom_components.tapo_kasa.camera._STREAM_END_WAIT", 0):
        assert await hass.config_entries.async_unload(init_integration.entry_id)
    recording.cleanup.assert_called_once_with()
    assert not ended

    answered.set()
    await hass.async_block_till_done()
    assert ended


async def test_players_told_last(
    hass: HomeAssistant, init_integration: MockConfigEntry, stream: Mock
) -> None:
    """Test that a player learns the end of a stream once its worker has ended.

    The worker may give a last part of the video until then, which a player
    already told to leave would look for in an output that holds none.
    """
    await async_request_stream(hass, CAMERA, "hls")
    stream.outputs.return_value = {"hls": (output := Mock())}
    told: list[bool] = []
    stream.stop.side_effect = lambda: told.append(output.cleanup.called)

    assert await hass.config_entries.async_unload(init_integration.entry_id)
    assert told == [False]
    output.cleanup.assert_called_once_with()


@pytest.mark.usefixtures("init_integration")
async def test_failed_stream_of_disabled_camera(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    stream: Mock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that a failed stream ends quietly with a camera being disabled.

    A stream that failed tells its listener that it is available again as it
    stops, while a disabled entity has no state to write.
    """
    await async_request_stream(hass, CAMERA, "hls")
    stream.available = False
    stream.stop.side_effect = lambda: stream.set_update_callback.call_args.args[0]()

    entity_registry.async_update_entity(
        CAMERA, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()
    stream.stop.assert_awaited_once()
    assert hass.states.get(CAMERA) is None
    assert not [
        record for record in caplog.records if record.levelno >= logging.WARNING
    ]


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_stream_unavailable(hass: HomeAssistant, stream: Mock) -> None:
    """Test that a camera whose stream fails is unavailable until it recovers."""
    await async_request_stream(hass, CAMERA, "hls")
    write_state = stream.set_update_callback.call_args.args[0]

    stream.available = False
    write_state()
    assert (state := hass.states.get(CAMERA)) is not None
    assert state.state == STATE_UNAVAILABLE

    stream.available = True
    write_state()
    assert (state := hass.states.get(CAMERA)) is not None
    assert state.state == CameraState.IDLE


@pytest.mark.parametrize(
    ("fixture_name", "stream_account", "entity_id"),
    [
        ("camera_c225", True, CAMERA),
        ("camera_c225", False, CAMERA),
        (HUB_FIXTURE, False, CHILD_CAMERA),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_still_from_device(
    hass: HomeAssistant, media_wire: MediaWire, stream: Mock, entity_id: str
) -> None:
    """Test that the still of a camera comes from the media service of its device."""
    image = await async_get_image(hass, entity_id)

    assert image.content == JPEG
    assert image.content_type == "image/jpeg"
    assert _still_requests(media_wire) == 1
    stream.async_get_image.assert_not_awaited()


@pytest.mark.parametrize("fixture_name", HUBS_WITH_CAMERAS)
@pytest.mark.usefixtures("init_integration")
async def test_still_of_paired_camera(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    media_wire: MediaWire,
) -> None:
    """Test that each camera paired with a hub takes its still through the hub.

    The media service of the hub is asked for the camera by its device id.
    """
    cameras = er.async_entries_for_config_entry(entity_registry, ENTRY_ID)
    assert cameras
    prefix = f"{hass.config_entries.async_get_known_entry(ENTRY_ID).unique_id}_"
    for camera in cameras:
        assert (device := device_registry.async_get(camera.device_id or "")) is not None
        (link,) = (value for _, value in device.identifiers if value.startswith(prefix))
        assert (await async_get_image(hass, camera.entity_id)).content == JPEG
        assert media_wire.last.lines[0].startswith(
            f"POST /stream?deviceId={link.removeprefix(prefix)}&"
        )


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_still_from_stream(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    media_wire: MediaWire,
    stream: Mock,
) -> None:
    """Test that a streaming camera takes its still from its stream as a fallback.

    A device that failed to take a still is not asked again before the
    retry delay, the stream standing in meanwhile. A still keeps the stream
    going, which would otherwise end while the stills are still asked for.
    """
    media_wire.refuse = OSError("Connection refused")

    assert (await async_get_image(hass, CAMERA)).content == STREAM_JPEG
    stream.async_get_image.assert_awaited_once_with(
        width=None, height=None, wait_for_next_keyframe=True
    )
    stream.add_provider.assert_called_with("hls")
    stream.add_provider.return_value.idle_timer.awake.assert_called_once_with()

    media_wire.refuse = None
    freezer.tick(STILL_RETRY - timedelta(seconds=1))
    assert (await async_get_image(hass, CAMERA)).content == STREAM_JPEG
    assert len(media_wire.dials) == 1

    freezer.tick(timedelta(seconds=1))
    assert (await async_get_image(hass, CAMERA)).content == JPEG
    assert len(media_wire.dials) == 2


@pytest.mark.parametrize(
    ("stream_account", "cached", "shown"),
    [(True, False, STREAM_JPEG), (False, True, JPEG)],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_still_of_busy_device(
    hass: HomeAssistant, media_wire: MediaWire, cached: bool, shown: bytes
) -> None:
    """Test a camera whose media service keeps a still waiting.

    After a short wait, a streaming camera shows the still of its stream
    and a camera without stream its latest still, while the still of the
    device goes on being taken for the next request rather than asked again.
    """
    if cached:
        assert (await async_get_image(hass, CAMERA)).content == JPEG
    media_wire.scripts["download"] = _silent_script

    with patch("custom_components.tapo_kasa.camera._STILL_WAIT", 0.01):
        for _ in range(2):
            assert (await async_get_image(hass, CAMERA)).content == shown

    assert _still_requests(media_wire) == (2 if cached else 1)


async def _assert_still(
    hass: HomeAssistant, media_wire: MediaWire, shown: bytes, dials: int
) -> None:
    """Assert the still the camera shows and the dials of its device so far."""
    assert (await async_get_image(hass, CAMERA)).content == shown
    assert len(media_wire.dials) == dials


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_stills_from_stream_after_failures(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    media_wire: MediaWire,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a streaming camera whose device fails three stills in a row.

    A request made before the device is due again does not count. After the
    third failure the stills come from the stream for an hour, without the
    device being asked; then the device is asked again, a single failure
    more starting the hour again, and a still delivered clearing the count.
    """
    media_wire.refuse = OSError("Connection refused")
    with caplog.at_level(logging.DEBUG, logger="custom_components.tapo_kasa.camera"):
        await _assert_still(hass, media_wire, STREAM_JPEG, 1)
        await _assert_still(hass, media_wire, STREAM_JPEG, 1)
        for dials in (2, 3):
            freezer.tick(STILL_RETRY)
            assert STREAM_TURN not in caplog.text
            await _assert_still(hass, media_wire, STREAM_JPEG, dials)
        assert caplog.text.count(STREAM_TURN) == 1

        media_wire.refuse = None
        freezer.tick(STREAM_STILLS - timedelta(seconds=1))
        await _assert_still(hass, media_wire, STREAM_JPEG, 3)

        media_wire.refuse = OSError("Connection refused")
        freezer.tick(timedelta(seconds=1))
        await _assert_still(hass, media_wire, STREAM_JPEG, 4)
        assert caplog.text.count(STREAM_TURN) == 2

    media_wire.refuse = None
    freezer.tick(STREAM_STILLS - timedelta(seconds=1))
    await _assert_still(hass, media_wire, STREAM_JPEG, 4)
    freezer.tick(timedelta(seconds=1))
    await _assert_still(hass, media_wire, JPEG, 5)

    script = media_wire.scripts["download"]
    media_wire.scripts["download"] = lambda connection, request: [
        connection.response(request, code=NO_IMAGE)
    ]
    await _assert_still(hass, media_wire, STREAM_JPEG, 5)
    media_wire.scripts["download"] = script
    freezer.tick(STILL_RETRY)
    await _assert_still(hass, media_wire, JPEG, 6)
    assert _still_requests(media_wire) == 3


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_stills_from_stream_after_late_stills(
    hass: HomeAssistant, media_wire: MediaWire
) -> None:
    """Test a streaming camera whose device delivers its stills too late.

    A still delivered after the wait counts as a failure of the request
    that asked for it, and a request that joins a still already being taken
    does not count: the stills come from the stream after three stills
    asked in a row.
    """

    def late(connection: MediaConnection, request: JsonObject) -> Iterator[MediaAction]:
        """Send a still after the time a camera waits for it."""
        yield connection.response(request)
        yield 0.2
        yield connection.part(JPEG, kind="image/jpeg", sequence=1)
        yield connection.finished()

    media_wire.scripts["download"] = late
    with patch("custom_components.tapo_kasa.camera._STILL_WAIT", 0.01):
        for joined in (True, False, False, False):
            assert (await async_get_image(hass, CAMERA)).content == STREAM_JPEG
            if joined:
                assert (await async_get_image(hass, CAMERA)).content == STREAM_JPEG
            await hass.async_block_till_done(wait_background_tasks=True)

    assert _still_requests(media_wire) == 3


@pytest.mark.parametrize("fixture_name", ["camera_c246d"])
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_still_of_second_lens(
    hass: HomeAssistant, media_wire: MediaWire, stream: Mock
) -> None:
    """Test that the cameras of the second lens take their stills from their stream."""
    assert (await async_get_image(hass, SECOND_LENS)).content == STREAM_JPEG
    assert (await async_get_image(hass, DUAL_CAMERA)).content == JPEG
    assert _still_requests(media_wire) == 1


@pytest.mark.parametrize("stream_account", [False])
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_still_unavailable(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, media_wire: MediaWire
) -> None:
    """Test a camera without stream whose device takes no still.

    The device is not asked again before the retry delay, even once it
    would answer.
    """
    media_wire.refuse = OSError("Connection refused")

    with pytest.raises(HomeAssistantError):
        await async_get_image(hass, CAMERA)

    media_wire.refuse = None
    freezer.tick(STILL_RETRY - timedelta(seconds=1))
    with pytest.raises(HomeAssistantError):
        await async_get_image(hass, CAMERA)
    assert len(media_wire.dials) == 1

    freezer.tick(timedelta(seconds=1))
    assert (await async_get_image(hass, CAMERA)).content == JPEG


@pytest.mark.parametrize("deleted", [False, True])
@pytest.mark.parametrize("stream_account", [False])
async def test_still_after_unload(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    init_integration: MockConfigEntry,
    media_wire: MediaWire,
    deleted: bool,
) -> None:
    """Test that a camera removed while it takes a still stops taking it.

    A request that stops waiting leaves the still being taken, and the next
    request waits for that one rather than asking the device again.
    """
    media_wire.hang = True

    for _ in range(2):
        with pytest.raises(HomeAssistantError):
            await async_get_image(hass, CAMERA, timeout=0.05)
    assert len(media_wire.dials) == 1
    assert media_wire.hanging == 1

    if deleted:
        entity_registry.async_remove(CAMERA)
    else:
        assert await hass.config_entries.async_unload(init_integration.entry_id)
    await hass.async_block_till_done()
    assert len(media_wire.dials) == 1
    assert media_wire.hanging == 0


@pytest.mark.parametrize("stream_account", [False, True])
@pytest.mark.usefixtures("init_integration")
async def test_unexpected_failure_of_a_still(hass: HomeAssistant) -> None:
    """Test that a failure nothing foresees reaches the request for the still."""
    with (
        patch(
            "custom_components.tapo_kasa.camera._async_take_still",
            side_effect=ZeroDivisionError,
        ),
        pytest.raises(ZeroDivisionError),
    ):
        await async_get_image(hass, CAMERA)


@pytest.mark.parametrize(("stream_account", "earlier"), [(False, 0), (True, 1)])
async def test_snapshot_awaited_as_the_camera_leaves(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    media_wire: MediaWire,
    stream: Mock,
    tmp_path: Path,
    earlier: int,
) -> None:
    """Test that a snapshot fails once its camera is gone.

    A cancellation would end the script that asked for it without a word, and
    no still at all would have it go on without the file. Nor does the camera
    turn to its stream, which nothing would end any more.
    """
    for _ in range(earlier):
        assert (await async_get_image(hass, CAMERA)).content == JPEG
    hass.config.allowlist_external_dirs = {str(tmp_path)}
    media_wire.scripts["download"] = _silent_script
    asked = hass.async_create_task(
        hass.services.async_call(
            CAMERA_DOMAIN,
            "snapshot",
            {ATTR_ENTITY_ID: CAMERA, CONF_FILENAME: str(tmp_path / "still.jpg")},
            blocking=True,
        )
    )
    while _still_requests(media_wire) == earlier:
        await asyncio.sleep(0)

    assert await hass.config_entries.async_unload(init_integration.entry_id)
    with pytest.raises(HomeAssistantError) as raised:
        await asked
    assert raised.value.translation_key == "camera_removed"
    stream.async_get_image.assert_not_awaited()


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize("stream_account", [False, True])
async def test_still_awaited_as_home_assistant_stops(
    hass: HomeAssistant, media_wire: MediaWire, stream: Mock
) -> None:
    """Test that a still awaited as Home Assistant stops opens no stream."""
    media_wire.scripts["download"] = _silent_script
    # A task of Home Assistant would be cancelled as well.
    asked = asyncio.create_task(async_get_image(hass, CAMERA))
    while not _still_requests(media_wire):
        await asyncio.sleep(0)

    await hass.async_stop(force=True)
    with pytest.raises(HomeAssistantError) as raised:
        await asked
    assert raised.value.translation_key == "camera_removed"
    stream.async_get_image.assert_not_awaited()


@pytest.mark.parametrize("stream_account", [False, True])
async def test_view_open_as_the_camera_leaves(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    init_integration: MockConfigEntry,
    media_wire: MediaWire,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that the MJPEG view of a camera ends with it, without an error."""
    client = await hass_client()
    response = await client.get(f"/api/camera_proxy_stream/{CAMERA}")
    await response.content.readuntil(JPEG)
    media_wire.scripts["download"] = _silent_script
    while _still_requests(media_wire) == 1:
        await asyncio.sleep(0.01)

    assert await hass.config_entries.async_unload(init_integration.entry_id)
    async with asyncio.timeout(5):
        await response.content.read()
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize("disabled", [False, True])
@pytest.mark.parametrize("stream_account", [False, True])
async def test_view_takes_no_still_of_a_camera_that_left(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    entity_registry: er.EntityRegistry,
    media_wire: MediaWire,
    disabled: bool,
) -> None:
    """Test that a view between two stills ends with a camera whose entry stays."""
    client = await hass_client()
    response = await client.get(f"/api/camera_proxy_stream/{CAMERA}?interval=0.5")
    await response.content.readuntil(JPEG)

    if disabled:
        entity_registry.async_update_entity(
            CAMERA, disabled_by=er.RegistryEntryDisabler.USER
        )
    else:
        entity_registry.async_remove(CAMERA)
    async with asyncio.timeout(5):
        await response.content.read()
    assert _still_requests(media_wire) == 1


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    ("stream_account", "trouble", "key"),
    [
        (False, None, "camera_no_picture"),
        (True, None, "camera_no_picture"),
        (True, TapoKasaStreamBusyError(), "stream_busy"),
        (True, TapoKasaStreamLockedError(), "stream_locked"),
        (True, TapoKasaNoPictureError(), "stream_no_picture"),
        (True, TapoKasaAuthError(), "camera_account_refused"),
        (True, TapoKasaRefusedError(), "cannot_connect"),
    ],
)
async def test_snapshot_without_still(
    hass: HomeAssistant,
    media_wire: MediaWire,
    relay: Mock,
    stream: Mock,
    tmp_path: Path,
    trouble: TapoKasaError | None,
    key: str,
) -> None:
    """Test that a snapshot of a camera without still fails and tells why.

    The action would otherwise succeed without writing the file.
    """
    hass.config.allowlist_external_dirs = {str(tmp_path)}
    media_wire.refuse = OSError("Connection refused")
    stream.async_get_image.return_value = None
    relay.trouble.side_effect = {TapoKasaStream.HD: trouble}.__getitem__

    with pytest.raises(HomeAssistantError) as raised:
        await hass.services.async_call(
            CAMERA_DOMAIN,
            "snapshot",
            {ATTR_ENTITY_ID: CAMERA, CONF_FILENAME: str(tmp_path / "still.jpg")},
            blocking=True,
        )
    assert raised.value.translation_key == key
    assert raised.value.__cause__ is trouble
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("device_waited_for", [False, True])
@pytest.mark.usefixtures("init_integration")
async def test_still_that_never_comes(
    hass: HomeAssistant, media_wire: MediaWire, stream: Mock, device_waited_for: bool
) -> None:
    """Test that a still fails before Home Assistant gives it up without a reason.

    The wait for the device counts in the time of the request.
    """
    assert _STILL_WAIT < _PICTURE_WAIT < CAMERA_IMAGE_TIMEOUT
    if device_waited_for:
        media_wire.scripts["download"] = _silent_script
    else:
        media_wire.refuse = OSError("Connection refused")

    async def next_picture(**_: Any) -> None:
        """Wait for a picture that never comes."""
        await asyncio.Future()

    stream.async_get_image.side_effect = next_picture
    with (
        patch("custom_components.tapo_kasa.camera._PICTURE_WAIT", 0.05),
        pytest.raises(HomeAssistantError) as raised,
    ):
        await async_get_image(hass, CAMERA, timeout=_STILL_WAIT / 2)
    assert raised.value.translation_key == "camera_no_picture"
    assert stream.async_get_image.await_count == (not device_waited_for)


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_still_of_battery_device(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, media_wire: MediaWire
) -> None:
    """Test that a battery powered device is asked for a still at its reading pace.

    Requests made at the same time share one still, and the still is kept
    until the device is due for another.
    """
    images = await asyncio.gather(
        async_get_image(hass, CHILD_CAMERA), async_get_image(hass, CHILD_CAMERA)
    )
    assert [image.content for image in images] == [JPEG, JPEG]
    assert _still_requests(media_wire) == 1

    freezer.tick(BATTERY_UPDATE_INTERVAL / 2)
    assert (await async_get_image(hass, CHILD_CAMERA)).content == JPEG
    assert _still_requests(media_wire) == 1

    freezer.tick(BATTERY_UPDATE_INTERVAL / 2)
    assert (await async_get_image(hass, CHILD_CAMERA)).content == JPEG
    assert _still_requests(media_wire) == 2


@pytest.mark.parametrize("played", [False, True])
@pytest.mark.parametrize("missed", [False, True])
async def test_another_device_at_the_address(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_ws_client: WebSocketGenerator,
    init_integration: MockConfigEntry,
    fake_device: FakeDevice,
    media_wire: MediaWire,
    stream: Mock,
    played: bool,
    missed: bool,
) -> None:
    """Test that a camera never shows what the camera that took its address films.

    That camera may take the camera account and the account of the entry, so
    that nothing but the refreshes tells it from the camera of the entry:
    from the one that meets it to the one that reaches the camera again,
    there is no stream and no still, whether the camera was out of reach
    before or not and whatever refreshes nothing answers in between. The
    stream being played is stopped, since its worker connects again on its own.
    """
    (coordinator,) = init_integration.runtime_data.coordinators.values()
    client = await hass_client()
    websocket = await hass_ws_client(hass)

    async def play() -> bool:
        """Tell whether the frontend gets a stream of the camera."""
        await websocket.send_json_auto_id(
            {"type": "camera/stream", "entity_id": CAMERA}
        )
        success: bool = (await websocket.receive_json())["success"]
        return success

    async def check_hidden() -> None:
        """Check that nothing asks the device for what it films."""
        assert (state := hass.states.get(CAMERA)) is not None
        assert state.state == STATE_UNAVAILABLE
        assert state.attributes[ATTR_SUPPORTED_FEATURES] == CameraEntityFeature.ON_OFF
        assert await async_get_stream_source(hass, CAMERA) is None
        with pytest.raises(HomeAssistantError) as raised:
            await async_get_image(hass, CAMERA)
        assert raised.value.translation_key == "unexpected_device"
        response = await client.get(f"/api/camera_proxy/{CAMERA}")
        assert response.status == HTTPStatus.INTERNAL_SERVER_ERROR
        assert not await play()
        assert _still_requests(media_wire) == 0
        stream.async_get_image.assert_not_awaited()

    if played:
        assert await play()
    if missed:
        with missed_refresh(coordinator):
            for _ in range(2):
                await coordinator.async_refresh()
    stream.stop.assert_not_awaited()

    with fake_device.displaced():
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert stream.stop.await_count == played
        await check_hidden()
        with missed_refresh(coordinator):
            await coordinator.async_refresh()
        await check_hidden()

    await coordinator.async_refresh()
    assert (state := hass.states.get(CAMERA)) is not None
    assert state.state == CameraState.IDLE
    assert state.attributes[ATTR_SUPPORTED_FEATURES] == (
        CameraEntityFeature.STREAM | CameraEntityFeature.ON_OFF
    )
    assert await play()
    assert (await async_get_image(hass, CAMERA)).content == JPEG


async def test_still_waited_for_as_another_device_answers(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    init_integration: MockConfigEntry,
    fake_device: FakeDevice,
    media_wire: MediaWire,
    stream: Mock,
) -> None:
    """Test that no stream stands in for a still waited for as the address changes hands.

    The stream was played before, so that Home Assistant would start it again
    at the address, where another camera answers by now.
    """
    (coordinator,) = init_integration.runtime_data.coordinators.values()
    websocket = await hass_ws_client(hass)
    await websocket.send_json_auto_id({"type": "camera/stream", "entity_id": CAMERA})
    assert (await websocket.receive_json())["success"]
    media_wire.scripts["download"] = partial(_held_script, delivered := asyncio.Event())
    asked = asyncio.ensure_future(async_get_image(hass, CAMERA))
    while not _still_requests(media_wire):
        await asyncio.sleep(0)

    with fake_device.displaced():
        await coordinator.async_refresh()
        delivered.set()
        with pytest.raises(HomeAssistantError) as raised:
            await asked
    assert raised.value.translation_key == "unexpected_device"
    stream.stop.assert_awaited_once()
    stream.async_get_image.assert_not_awaited()


async def test_picture_waited_for_as_another_device_answers(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_device: FakeDevice,
    media_wire: MediaWire,
    stream: Mock,
) -> None:
    """Test that a picture of the stream is dropped once a refresh met another device.

    The stream may have connected to that device again before the refresh.
    """
    (coordinator,) = init_integration.runtime_data.coordinators.values()
    media_wire.refuse = OSError("Connection refused")

    async def next_picture(**_: Any) -> bytes:
        """Give the next picture of the stream once a refresh met the other device."""
        await coordinator.async_refresh()
        return STREAM_JPEG

    stream.async_get_image.side_effect = next_picture
    with fake_device.displaced(), pytest.raises(HomeAssistantError) as raised:
        await async_get_image(hass, CAMERA)
    assert raised.value.translation_key == "unexpected_device"
    stream.async_get_image.assert_awaited_once()
    stream.stop.assert_awaited_once()


async def _view(
    client: TestClient[Any, Any], interval: float = 0, entity_id: str = CAMERA
) -> ClientResponse:
    """Open the MJPEG view of a camera, at a pace of the test."""
    with patch.object(TapoKasaCamera, "frame_interval", interval):
        return await client.get(f"/api/camera_proxy_stream/{entity_id}")


@pytest.mark.parametrize(
    ("interval", "retry"), [(0, 0.05), (0.05, 0)], ids=["shortest", "asked"]
)
@pytest.mark.usefixtures("init_integration")
async def test_view_goes_on_after_a_missing_still(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    media_wire: MediaWire,
    stream: Mock,
    interval: float,
    retry: float,
) -> None:
    """Test that a view shows the stills that come after some are missing.

    A missing still is asked for again at the pace of the view, and not at once
    when the pace is faster than what is left to a device in trouble.
    """
    media_wire.refuse = OSError("Connection refused")
    asked: list[float] = []

    async def next_picture(**_: Any) -> bytes | None:
        """Give a picture at the first request and at the fourth one."""
        asked.append(hass.loop.time())
        return {1: STREAM_JPEG, 4: JPEG}.get(len(asked))

    stream.async_get_image.side_effect = next_picture
    with patch("custom_components.tapo_kasa.camera._VIEW_RETRY", retry):
        response = await _view(await hass_client(), interval)
        async with asyncio.timeout(5):
            assert STREAM_JPEG in await response.content.readuntil(JPEG)
        response.close()
    # The clock of the event loop may wake a sleep up to its resolution early.
    assert all(later - earlier > 0.045 for earlier, later in pairwise(asked[1:4]))


@pytest.mark.parametrize(
    ("fixture_name", "stream_account", "entity_id", "pace"),
    [
        ("camera_c225", False, CAMERA, "_STILL_RETRY"),
        (HUB_FIXTURE, True, CHILD_CAMERA, "_BATTERY_STILL_INTERVAL"),
    ],
    ids=["mains", "battery"],
)
async def test_view_of_stills_waits_for_the_device(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    media_wire: MediaWire,
    entity_id: str,
    pace: str,
) -> None:
    """Test that the view of a camera without a stream outlasts a failure of the device.

    The device is left alone for a while after it, longer than a view goes on
    without a still for a camera whose stream may give the next one.
    """
    media_wire.refuse = OSError("Connection refused")
    with (
        patch("custom_components.tapo_kasa.camera._VIEW_PATIENCE", 0.5),
        patch("custom_components.tapo_kasa.camera._VIEW_RETRY", 0.01),
        patch("custom_components.tapo_kasa.camera._STILL_RETRY", timedelta(0)),
        patch(f"custom_components.tapo_kasa.camera.{pace}", timedelta(seconds=0.6)),
    ):
        await setup_integration(hass, mock_config_entry)
        response = await _view(await hass_client(), entity_id=entity_id)
        async with asyncio.timeout(5):
            while not media_wire.dials:
                await asyncio.sleep(0.01)
            media_wire.refuse = None
            assert JPEG in await response.content.readuntil(JPEG)
        response.close()
    assert len(media_wire.dials) == 2


@pytest.mark.usefixtures("init_integration")
async def test_view_without_stills_ends(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    media_wire: MediaWire,
    stream: Mock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that a view ends when no still comes for a while, without an error."""
    caplog.set_level(logging.DEBUG, logger="custom_components.tapo_kasa.camera")
    media_wire.refuse = OSError("Connection refused")
    shown: list[float] = []

    async def next_picture(**_: Any) -> bytes | None:
        """Give three pictures, then none any more."""
        if len(shown) == 3:
            return None
        await asyncio.sleep(0.05)
        shown.append(hass.loop.time())
        return STREAM_JPEG

    stream.async_get_image.side_effect = next_picture
    with (
        patch("custom_components.tapo_kasa.camera._VIEW_PATIENCE", 0.1),
        patch("custom_components.tapo_kasa.camera._VIEW_RETRY", 0.01),
    ):
        response = await _view(await hass_client())
        async with asyncio.timeout(5):
            assert STREAM_JPEG in await response.read()
    assert len(shown) == 3
    assert hass.loop.time() - shown[-1] > 0.095
    assert f"The view of {CAMERA} ends: " in caplog.text
    assert not [
        record for record in caplog.records if record.levelno >= logging.WARNING
    ]


@pytest.mark.parametrize("stream_account", [False, True])
@pytest.mark.usefixtures("init_integration", "media_wire")
async def test_view_left_open(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    caplog: pytest.LogCaptureFixture,
    stream_account: bool,
) -> None:
    """Test that a view left open ends after a while for a camera that streams.

    The view of a camera that takes stills alone holds no place on the device.
    """
    caplog.set_level(logging.DEBUG, logger="custom_components.tapo_kasa.camera")
    with patch("custom_components.tapo_kasa.camera._VIEW_LIMIT", 0.1):
        response = await _view(await hass_client(), 0.01)
        reading = asyncio.ensure_future(response.read())
        await asyncio.wait({reading}, timeout=5 if stream_account else 0.5)
        assert reading.done() is stream_account
        reading.cancel()
        response.close()
    assert (
        f"The view of {CAMERA} ends after its longest time" in caplog.text
    ) is stream_account


@pytest.mark.parametrize("taken", [True, False])
@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_still_of_another_hub_forgotten(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fake_device: FakeDevice,
    media_wire: MediaWire,
    taken: bool,
) -> None:
    """Test that the still of a battery powered camera leaves with its hub.

    The hub that took the address may have delivered it before a refresh of
    the hub met it, while a still is kept until the camera is due for another.
    One still being taken by then is not kept either.
    """
    root = init_integration.runtime_data.coordinators[
        init_integration.data[CONF_DEVICE_ID]
    ]
    delivered = asyncio.Event()
    if taken:
        delivered.set()

    media_wire.scripts["download"] = partial(_held_script, delivered)
    asked = asyncio.ensure_future(async_get_image(hass, CHILD_CAMERA))
    while not _still_requests(media_wire) or (taken and not asked.done()):
        await asyncio.sleep(0)

    with fake_device.displaced():
        await root.async_refresh()
        delivered.set()
        if taken:
            assert (await asked).content == JPEG
        else:
            with pytest.raises(HomeAssistantError):
                await asked
        with pytest.raises(HomeAssistantError):
            await async_get_image(hass, CHILD_CAMERA)
    assert _still_requests(media_wire) == 1

    await root.async_refresh()
    assert (await async_get_image(hass, CHILD_CAMERA)).content == JPEG
    assert _still_requests(media_wire) == 2


@pytest.mark.parametrize(
    ("fixture_name", "entity_id", "child_id"),
    [("camera_c225", CAMERA, None), (HUB_FIXTURE, CHILD_CAMERA, HUB_CAMERA_ID)],
)
async def test_privacy_mode(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    entity_id: str,
    child_id: str | None,
) -> None:
    """Test that the camera is off while privacy mode masks its lens."""
    device = fake_device if child_id is None else fake_device.children[child_id]
    masked = {"lens_mask": {"lens_mask_info": {"enabled": "on"}}}
    device.set("setLensMaskConfig", 0)
    await setup_integration(hass, mock_config_entry)

    await _call(hass, SERVICE_TURN_OFF, entity_id)
    assert device.requests("setLensMaskConfig") == [
        FakeCall("setLensMaskConfig", masked)
    ]

    device.set("getLensMaskConfig", masked)
    await advance(hass, freezer, BATTERY_UPDATE_INTERVAL)
    with pytest.raises(HomeAssistantError, match=r"^Camera (camera\.\w+ )?is off$"):
        await async_get_image(hass, entity_id)

    await _call(hass, SERVICE_TURN_ON, entity_id)
    assert device.requests("setLensMaskConfig")[1] == FakeCall(
        "setLensMaskConfig", {"lens_mask": {"lens_mask_info": {"enabled": "off"}}}
    )


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.parametrize(
    ("masked", "outcome"),
    [
        pytest.param("on", nullcontext(), id="applied"),
        pytest.param("off", pytest.raises(HomeAssistantError), id="not_applied"),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_privacy_mode_of_paired_camera_despite_failure(
    hass: HomeAssistant,
    fake_device: FakeDevice,
    masked: str,
    outcome: AbstractContextManager[Any],
) -> None:
    """Test a privacy mode write that a camera paired with a hub reports as failed.

    The camera is read again at once, and the write is not sent again: the
    lens mask read on, as written, proves that the camera applied the write
    and nothing is raised, while a mask still read off raises the failure.
    """
    camera = fake_device.children[HUB_CAMERA_ID]
    reads = len(camera.requests("getLensMaskConfig"))

    def failed(_params: Any) -> int:
        """Answer the write with a failure, the lens mask read as the test sets it."""
        camera.set(
            "getLensMaskConfig", {"lens_mask": {"lens_mask_info": {"enabled": masked}}}
        )
        return CODE_COMMON_FAILED

    camera.set("setLensMaskConfig", failed)

    with outcome:
        await _call(hass, SERVICE_TURN_OFF, CHILD_CAMERA)

    assert camera.writes() == [
        FakeCall(
            "setLensMaskConfig", {"lens_mask": {"lens_mask_info": {"enabled": "on"}}}
        )
    ]
    assert len(camera.requests("getLensMaskConfig")) == reads + 1
    if masked == "on":
        with pytest.raises(HomeAssistantError, match=r"^Camera (camera\.\w+ )?is off$"):
            await async_get_image(hass, CHILD_CAMERA)


@pytest.mark.parametrize(
    ("fixture_name", "entity_id", "child_id", "service", "write"),
    [
        pytest.param(
            "camera_c225",
            CAMERA,
            None,
            "disable_motion_detection",
            {"motion_detection": {"motion_det": {"enabled": "off"}}},
            id="camera",
        ),
        pytest.param(
            "camera_c246d",
            DUAL_CAMERA,
            None,
            "disable_motion_detection",
            {
                "motion_detection": {
                    "chn_id": [1],
                    "motion_det_chn": {"1": {"enabled": "off"}},
                }
            },
            id="dual_lens",
        ),
        pytest.param(
            HUB_FIXTURE,
            CHILD_CAMERA,
            HUB_CAMERA_ID,
            "enable_motion_detection",
            {
                "motion_detection": {
                    "motion_det": {
                        "enabled": "on",
                        "digital_sensitivity": "50",
                        "sensitivity": "medium",
                    }
                }
            },
            id="hub_child",
        ),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_motion_detection(
    hass: HomeAssistant,
    fake_device: FakeDevice,
    entity_id: str,
    child_id: str | None,
    service: str,
    write: dict[str, object],
) -> None:
    """Test that motion detection is written the way its switch writes it."""
    device = fake_device if child_id is None else fake_device.children[child_id]
    assert (state := hass.states.get(entity_id)) is not None
    assert state.attributes["motion_detection"] is True

    await _call(hass, service, entity_id)

    assert device.requests("setDetectionConfig") == [
        FakeCall("setDetectionConfig", write)
    ]


@pytest.mark.parametrize("fixture_name", ["camera_c225"])
@pytest.mark.usefixtures("init_integration")
async def test_motion_detection_followed(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, fake_device: FakeDevice
) -> None:
    """Test that the camera shows the motion detection the device reports.

    The camera is the only entity of the entry, so that no other entity
    listens to the read of the setting: the camera still follows a change
    made elsewhere, at the next refresh, and the setting it writes itself,
    which the device then reports. Home Assistant shows the setting only
    while it is on.
    """
    reported = fake_device.responses["getDetectionConfig"]
    assert isinstance(reported, dict)

    def reporting(enabled: str) -> JsonObject:
        """Return the motion detection the device reports, switched on or off."""
        return {
            "motion_detection": {
                "motion_det": reported["motion_detection"]["motion_det"]
                | {"enabled": enabled}
            }
        }

    def written(params: JsonObject) -> int:
        """Apply the motion detection written, as the device does."""
        fake_device.set(
            "getDetectionConfig",
            reporting(params["motion_detection"]["motion_det"]["enabled"]),
        )
        return 0

    fake_device.set("getDetectionConfig", reporting("off"))
    await advance(hass, freezer)
    assert (state := hass.states.get(CAMERA)) is not None
    assert "motion_detection" not in state.attributes

    fake_device.set("setDetectionConfig", written)
    await _call(hass, "enable_motion_detection", CAMERA)

    assert (state := hass.states.get(CAMERA)) is not None
    assert state.attributes["motion_detection"] is True


@pytest.mark.parametrize("stream_account", [False])
async def test_settings_unsupported(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, fake_device: FakeDevice
) -> None:
    """Test a camera that reports neither privacy mode nor motion detection."""
    fake_device.set("getLensMaskConfig", NO_SUCH_METHOD)
    fake_device.set("getDetectionConfig", NO_SUCH_METHOD)
    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(CAMERA)) is not None
    assert state.attributes[ATTR_SUPPORTED_FEATURES] == 0
    assert "motion_detection" not in state.attributes
    assert await async_get_stream_source(hass, CAMERA) is None

    with pytest.raises(ServiceValidationError) as raised:
        await _call(hass, "enable_motion_detection", CAMERA)
    assert raised.value.translation_key == "camera_setting_unsupported"
    assert not fake_device.writes()

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_still_failure_of_battery_device(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, media_wire: MediaWire
) -> None:
    """Test that a battery powered device that failed a still is left to sleep.

    It is asked again at its reading pace, not after the shorter retry
    delay of a mains powered device.
    """
    media_wire.refuse = OSError("Connection refused")
    with pytest.raises(HomeAssistantError):
        await async_get_image(hass, CHILD_CAMERA)

    media_wire.refuse = None
    freezer.tick(STILL_RETRY)
    with pytest.raises(HomeAssistantError):
        await async_get_image(hass, CHILD_CAMERA)
    assert len(media_wire.dials) == 1

    freezer.tick(BATTERY_UPDATE_INTERVAL - STILL_RETRY)
    assert (await async_get_image(hass, CHILD_CAMERA)).content == JPEG
