"""Tests of the cameras of the Tapo / Kasa integration with real streams.

The other tests replace the streams of Home Assistant, which then always end
when they are told to and always hold a picture. Here its stream integration
runs, with its worker thread and PyAV, and plays a film kept in a file in
place of the address of the camera.
"""

import asyncio
from collections.abc import Callable, Generator
from pathlib import Path
import threading
from typing import Final
from unittest.mock import Mock, patch

import av
import numpy as np
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.camera import (
    DOMAIN as CAMERA_DOMAIN,
    Camera,
    async_get_image,
    async_request_stream,
)
from homeassistant.components.camera.helper import get_camera_from_entity_id
from homeassistant.components.stream import (
    CONF_USE_WALLCLOCK_AS_TIMESTAMPS,
    Stream,
    create_stream,
)
from homeassistant.const import ATTR_ENTITY_ID, CONF_FILENAME, Platform
from homeassistant.core import HomeAssistant

from .conftest import setup_integration
from .fake_device import FakeDevice
from .wire_media import MediaWire

# Main camera of the simulated device.
CAMERA: Final = "camera.living_room_camera"

# Plane of each colour in the pictures a stream hands to the JPEG encoder.
PLANES: Final = {"blue": 0, "red": 2}

# Films the stream integration plays, by the colour of their pictures.
type Film = Callable[[str], None]


@pytest.fixture(name="platforms")
def platforms_fixture() -> list[Platform]:
    """Limit the integration to the camera platform."""
    return [Platform.CAMERA]


@pytest.fixture(name="stream_account")
def stream_account_fixture() -> bool:
    """Return that the config entry holds a camera account."""
    return True


@pytest.fixture(name="camera")
async def camera_fixture(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> Camera:
    """Set up the simulated device and return its main camera.

    A file is read at once: its packets keep their own times, since nearly
    all of them would share the time of their arrival and be dropped.
    """
    await setup_integration(hass, mock_config_entry)
    camera = get_camera_from_entity_id(hass, CAMERA)
    camera.stream_options[CONF_USE_WALLCLOCK_AS_TIMESTAMPS] = False
    return camera


@pytest.fixture(name="film")
def film_fixture(tmp_path: Path) -> Generator[Film]:
    """Play a red film as the stream of the camera, until another is given.

    The stills are named after the colour of the picture they come from, the
    JPEG encoder being a library of the system that a machine may lack.
    """
    path = tmp_path / "film.mp4"

    def film(colour: str) -> None:
        """Write three seconds of video of one colour, a keyframe each second."""
        picture = np.zeros((64, 64, 3), np.uint8)
        picture[..., PLANES[colour]] = 255
        with av.open(str(path), "w") as container:
            video = container.add_stream("h264", rate=10, options={"g": "10"})
            video.width, video.height, video.pix_fmt = 64, 64, "yuv420p"
            for _ in range(30):
                container.mux(
                    video.encode(av.VideoFrame.from_ndarray(picture, format="bgr24"))
                )
            container.mux(video.encode())

    def encode(picture: np.ndarray) -> bytes:
        """Return the name of the colour that prevails in a picture."""
        return max(PLANES, key=lambda name: picture[..., PLANES[name]].mean()).encode()

    film("red")
    with (
        patch("homeassistant.components.camera.entity.create_stream", create_stream),
        patch(
            "homeassistant.components.camera.TurboJPEGSingleton.instance",
            return_value=Mock(encode=encode),
        ),
        patch("custom_components.tapo_kasa.camera.rtsp_url", return_value=str(path)),
    ):
        yield film


def _workers() -> int:
    """Return the number of streams being played."""
    return sum(thread.name == "stream_worker" for thread in threading.enumerate())


async def _play(hass: HomeAssistant, camera: Camera, preloaded: bool) -> Stream:
    """Play the stream of a camera, which its preferences may preload.

    A stream already played for a still goes on.
    """
    await async_request_stream(hass, CAMERA, "hls")
    assert (played := camera.stream) is not None
    played.dynamic_stream_settings.preload_stream = preloaded
    assert _workers() == 1
    return played


@pytest.mark.parametrize("preloaded", [False, True])
@pytest.mark.usefixtures("film")
async def test_stream_ends_with_the_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    camera: Camera,
    preloaded: bool,
) -> None:
    """Test that a stream ends with its entry, which can be played again once back.

    A stream that Home Assistant preloads ends as well, without a change to
    the preferences of the camera.
    """
    preferences = (await _play(hass, camera, preloaded)).dynamic_stream_settings

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert not _workers()
    assert preferences.preload_stream is preloaded

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert (again := get_camera_from_entity_id(hass, CAMERA)) is not camera
    assert (await _play(hass, again, preloaded)).dynamic_stream_settings is preferences

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert not _workers()


@pytest.mark.parametrize("displaced", [False, True])
@pytest.mark.usefixtures("film")
async def test_recording_ends_with_the_stream(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    camera: Camera,
    fake_device: FakeDevice,
    tmp_path: Path,
    displaced: bool,
) -> None:
    """Test that a recording under way is written when its stream ends.

    The stream ends with the entry, or once another device answers at the
    address of the camera.
    """
    (coordinator,) = mock_config_entry.runtime_data.coordinators.values()
    hass.config.allowlist_external_dirs = {str(tmp_path)}
    recording = hass.async_create_task(
        hass.services.async_call(
            CAMERA_DOMAIN,
            "record",
            {ATTR_ENTITY_ID: CAMERA, CONF_FILENAME: str(clip := tmp_path / "clip.mp4")},
            blocking=True,
        )
    )
    async with asyncio.timeout(10):
        while camera.stream is None or not any(
            output.last_segment for output in camera.stream.outputs().values()
        ):
            await asyncio.sleep(0.01)

    if displaced:
        with fake_device.displaced():
            await coordinator.async_refresh()
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    async with asyncio.timeout(10):
        await recording
    with av.open(str(clip)) as container:
        assert next(container.decode(video=0)).width == 64


async def test_stills_of_the_stream_are_current(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    camera: Camera,
    film: Film,
    media_wire: MediaWire,
) -> None:
    """Test that a still taken from the stream shows what the camera films now.

    The stream holds no picture before it plays, and the one of its last
    playback once it stopped, as it does when nobody watches it any more.
    """
    media_wire.refuse = OSError("Connection refused")
    assert (await async_get_image(hass, CAMERA)).content == b"red"

    assert camera.stream is not None
    for output in camera.stream.outputs().values():
        await camera.stream.remove_provider(output)
    # The end of the worker, which it announces itself, would stop the next one.
    await hass.async_block_till_done()
    film("blue")
    assert (await async_get_image(hass, CAMERA)).content == b"blue"

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)


@pytest.mark.parametrize("preloaded", [False, True])
async def test_stream_of_another_device_forgotten(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    camera: Camera,
    film: Film,
    fake_device: FakeDevice,
    media_wire: MediaWire,
    preloaded: bool,
) -> None:
    """Test that nothing another device films is shown once the camera is back.

    The other device took the address while the stream was being played, which
    ends even when Home Assistant preloads it.
    """
    (coordinator,) = mock_config_entry.runtime_data.coordinators.values()
    media_wire.refuse = OSError("Connection refused")
    assert (await async_get_image(hass, CAMERA)).content == b"red"
    await _play(hass, camera, preloaded)

    with fake_device.displaced():
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert not _workers()

    film("blue")
    await coordinator.async_refresh()
    assert (await async_get_image(hass, CAMERA)).content == b"blue"

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
