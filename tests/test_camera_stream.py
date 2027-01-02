"""Tests of the cameras of the Tapo / Kasa integration with real streams.

The other tests replace the streams of Home Assistant, which then always end
when they are told to and always hold a picture. Here its stream integration
runs, with its worker thread and PyAV. The first tests are about the end of a
stream and what it holds: it plays a film kept in a file in place of the address
of the relay. The others are about what the relay makes of the video of a
camera for the stream integration: the real one plays a simulated camera, and
the test decides which pictures that camera sends and when.
"""

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator, Iterator
from fractions import Fraction
from http import HTTPStatus
from io import BytesIO
from itertools import pairwise
import logging
from pathlib import Path
import re
import threading
from typing import Any, Final, NamedTuple, override
from unittest.mock import Mock, patch

from aiohttp.test_utils import TestClient
import av
from custom_components.tapo_kasa.client import (
    TapoKasaAuthError,
    TapoKasaError,
    TapoKasaNoPictureError,
    TapoKasaRefusedError,
    TapoKasaRelay,
    TapoKasaRelayState,
    TapoKasaStream,
    TapoKasaStreamBusyError,
    TapoKasaStreamLockedError,
)
import numpy as np
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import ClientSessionGenerator, WebSocketGenerator
from webrtc_models import RTCIceCandidateInit

from homeassistant.components.camera import (
    DOMAIN as CAMERA_DOMAIN,
    Camera,
    CameraWebRTCProvider,
    WebRTCAnswer,
    WebRTCSendMessage,
    async_get_image,
    async_register_webrtc_provider,
    async_request_stream,
)
from homeassistant.components.camera.helper import get_camera_from_entity_id
from homeassistant.components.stream import Stream, create_stream
from homeassistant.const import ATTR_ENTITY_ID, CONF_FILENAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component

from .conftest import STREAM_ACCOUNT, missed_refresh, setup_integration
from .fake_device import FakeDevice
from .wire_media import MediaWire
from .wire_passthrough import HOST
from .wire_rtsp import FakeRtspCamera, FakeRtspReader, async_until, encode_film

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
    """Set up the simulated device and return its main camera."""
    await setup_integration(hass, mock_config_entry)
    return get_camera_from_entity_id(hass, CAMERA)


def _picture(colour: str) -> np.ndarray:
    """Return a picture of one colour."""
    picture = np.zeros((64, 64, 3), np.uint8)
    picture[..., PLANES[colour]] = 255
    return picture


@pytest.fixture(name="played")
def played_fixture(stream: Mock) -> Generator[None]:
    """Have the stream integration play the streams of the cameras.

    The stills are named after the colour of the picture they come from, the
    JPEG encoder being a library of the system that a machine may lack.
    """

    def encode(picture: np.ndarray) -> bytes:
        """Return the name of the colour that prevails in a picture."""
        return max(PLANES, key=lambda name: picture[..., PLANES[name]].mean()).encode()

    with (
        patch("custom_components.tapo_kasa.camera.create_stream", create_stream),
        patch(
            "homeassistant.components.camera.TurboJPEGSingleton.instance",
            return_value=Mock(encode=encode),
        ),
    ):
        yield


@pytest.fixture(name="film")
def film_fixture(tmp_path: Path, played: None, relay: Mock) -> Film:
    """Play a red film as the stream of the camera, until another is given."""
    path = tmp_path / "film.mp4"
    relay.address.side_effect = lambda *_, **__: str(path)

    def film(colour: str) -> None:
        """Write three seconds of video of one colour, a keyframe each second."""
        picture = _picture(colour)
        with av.open(str(path), "w") as container:
            video = container.add_stream("h264", rate=10, options={"g": "10"})
            video.width, video.height, video.pix_fmt = 64, 64, "yuv420p"
            for _ in range(30):
                container.mux(
                    video.encode(av.VideoFrame.from_ndarray(picture, format="bgr24"))
                )
            container.mux(video.encode())

    film("red")
    return film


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
    the preferences of the camera. What still holds the camera that left opens
    no other stream.
    """
    preferences = (await _play(hass, camera, preloaded)).dynamic_stream_settings

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert not _workers()
    assert preferences.preload_stream is preloaded
    assert await camera.async_create_stream() is None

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
        assert camera.stream is None

    film("blue")
    await coordinator.async_refresh()
    assert (await async_get_image(hass, CAMERA)).content == b"blue"

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)


# Pictures per second the simulated camera really sends, fewer than the 25 its
# video announces, as the cameras do, and pictures of one of its groups.
RATE: Final = 15
GROUP: Final = 30

# Longest time in seconds between two pictures of a video that moves. The relay
# dates a key picture early, which leaves up to two pictures' time after it,
# while the copies of a still one are nearly a second apart.
MOVING: Final = Fraction(1, 5)

# Address of a segment or of a part in a playlist, after its duration.
SEGMENT: Final = re.compile(r"#EXTINF:([\d.]+),\n\./(segment/\d+\.m4s)")
PART: Final = re.compile(r'#EXT-X-PART:DURATION=([\d.]+),URI="\./(segment/[\d.]+m4s)"')


class Fragment(NamedTuple):
    """Segment or part of the HLS video: what is announced of it and what it holds."""

    duration: float
    data: bytes


class Playlist(NamedTuple):
    """HLS video a player gets: its playlist, its header and what it lists."""

    text: str
    header: bytes
    segments: list[Fragment]
    parts: list[Fragment]

    def pictures(self) -> list[tuple[Fraction, Fraction]]:
        """Return when each picture of the finished segments begins and ends."""
        return [
            times
            for segment in self.segments
            for times in _times(self.header + segment.data)
        ]


def _film(colour: str, codec: str = "H264") -> bytes:
    """Return a group of pictures of one colour, as the simulated camera films it."""
    return encode_film(codec, [_picture(colour)] * GROUP, group=GROUP)


def _times(video: bytes | Path) -> list[tuple[Fraction, Fraction]]:
    """Return when each picture of a video begins and ends, in seconds."""
    with av.open(str(video) if isinstance(video, Path) else BytesIO(video)) as opened:
        return [
            (
                packet.pts * packet.time_base,
                (packet.pts + packet.duration) * packet.time_base,
            )
            for packet in opened.demux(video=0)
            if packet.pts is not None and packet.duration is not None
        ]


@pytest.fixture(name="codec")
def codec_fixture() -> str:
    """Return the codec of the video of the simulated camera."""
    return "H264"


@pytest.fixture(name="served")
async def served_fixture(
    hass: HomeAssistant, played: None, relay: Mock, socket_enabled: None, codec: str
) -> AsyncGenerator[FakeRtspCamera]:
    """Have the real relay play a simulated camera, which films in red."""
    served = FakeRtspCamera(
        **{key.removeprefix("stream_"): value for key, value in STREAM_ACCOUNT.items()},
        codec=codec,
        rate=RATE,
        group=GROUP,
        film=_film("red", codec),
    )
    connect = hass.loop.create_connection

    async def connect_to_camera(
        factory: Callable[[], Any], host: str | None = None, *args: Any, **kwargs: Any
    ) -> Any:
        """Connect to the simulated camera, or to any other address as usual."""
        return await (served.async_connect if host == HOST else connect)(
            factory, host, *args, **kwargs
        )

    with (
        patch("custom_components.tapo_kasa.relay.TapoKasaRelay", TapoKasaRelay),
        patch.object(hass.loop, "create_connection", connect_to_camera),
    ):
        yield served


@pytest.fixture(name="streamed")
async def streamed_fixture(
    hass: HomeAssistant, served: FakeRtspCamera, mock_config_entry: MockConfigEntry
) -> AsyncGenerator[Camera]:
    """Set up the simulated device, whose main camera streams, until the end.

    The camera films as its entry unloads, since a stream ends at its next
    picture. Nothing reads it any more soon after that, even when the relay had
    to end the stream.
    """
    await setup_integration(hass, mock_config_entry)
    yield get_camera_from_entity_id(hass, CAMERA)
    filming = asyncio.ensure_future(served.async_run())
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await async_until(lambda: not _workers() and not served.playing)
    filming.cancel()


async def _playlist(client: TestClient[Any, Any], master: str) -> Playlist:
    """Return the HLS video a player gets at the address of its master playlist."""

    async def content(name: str) -> bytes:
        """Return a file of the video."""
        response = await client.get(master.replace("master_playlist.m3u8", name))
        assert response.status == HTTPStatus.OK
        return await response.read()

    text = (await content("playlist.m3u8")).decode()
    segments, parts = [
        [
            Fragment(float(duration), await content(name))
            for duration, name in kind.findall(listed)
        ]
        # The parts that count are those of the segment being made.
        for kind, listed in ((SEGMENT, text), (PART, text.rpartition("#EXTINF")[2]))
    ]
    return Playlist(text, await content("init.mp4"), segments, parts)


async def _open(
    hass: HomeAssistant, client: TestClient[Any, Any], served: FakeRtspCamera
) -> tuple[str, asyncio.Task[Any]]:
    """Ask for the video as a player does and wait until the camera plays."""
    master = await async_request_stream(hass, CAMERA, "hls")
    opened = asyncio.ensure_future(client.get(master))
    await async_until(lambda: served.playing)
    return master, opened


def _holes(playlist: Playlist) -> Iterator[float]:
    """Yield how long each finished segment lasts after its last picture ended.

    A player that meets such a hole loads the segment again, without end.
    """
    for segment in playlist.segments:
        times = _times(playlist.header + segment.data)
        yield segment.duration - float(times[-1][1] - times[0][0])


@pytest.mark.parametrize("codec", ["H264", "H265"])
@pytest.mark.usefixtures("streamed")
async def test_video_begins_with_the_first_group(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, served: FakeRtspCamera
) -> None:
    """Test that a player begins as soon as the camera sent one group of pictures.

    The stream integration gives nothing before it holds a whole segment and the
    beginning of the next one, which the copies of the key picture make at once.
    The player begins two seconds before the end, which falls in the segment
    being made, past any end of a segment.
    """
    client = await hass_client()
    master, opened = await _open(hass, client, served)
    served.send_group()
    async with asyncio.timeout(10):
        assert (await opened).status == HTTPStatus.OK

    # The segment being made is listed from its first part on, and the stream
    # integration takes its time to cut the others from what it holds.
    playlist = await _playlist(client, master)
    async with asyncio.timeout(10):
        while sum(part.duration for part in playlist.parts) < 2:
            playlist = await _playlist(client, master)
    assert len(playlist.segments) == 1
    assert max(_holes(playlist)) < 0.001
    assert "#EXT-X-START:TIME-OFFSET=-2.000" in playlist.text


@pytest.mark.parametrize("codec", ["H264", "H265"])
@pytest.mark.usefixtures("streamed")
async def test_segments_have_no_hole(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, served: FakeRtspCamera
) -> None:
    """Test that every segment of a video that goes on is full up to its end.

    The camera has every defect of the real ones: it announces more pictures
    than it sends, its reports tell times that jump, notes come after some
    pictures, and two pictures of a session have the same time.
    """
    served.false_reports = served.equal_first = served.marked_parameters = True
    served.notes = "after"
    client = await hass_client()
    master, opened = await _open(hass, client, served)
    served.send_group()
    async with asyncio.timeout(10):
        assert (await opened).status == HTTPStatus.OK
        while len((playlist := await _playlist(client, master)).segments) < 3:
            served.send_group()

    assert max(_holes(playlist)) < 0.001
    assert all(
        begins - ended < MOVING
        for (_, ended), (begins, _) in pairwise(playlist.pictures()[-3 * GROUP :])
    )


async def _record(
    hass: HomeAssistant, camera: Camera, served: FakeRtspCamera, clip: Path
) -> None:
    """Record what the camera films for two seconds, sent faster than it plays."""
    hass.config.allowlist_external_dirs = {str(clip.parent)}
    recording = hass.async_create_task(
        hass.services.async_call(
            CAMERA_DOMAIN,
            "record",
            {ATTR_ENTITY_ID: CAMERA, CONF_FILENAME: str(clip), "duration": 2},
            blocking=True,
        )
    )
    await async_until(lambda: camera.stream is not None and served.playing)
    async with asyncio.timeout(20):
        while not recording.done():
            served.send_group()
            await asyncio.sleep(0.2)
        await recording


@pytest.mark.parametrize("watched", [False, True])
async def test_recording_begins_with_what_the_camera_films(
    hass: HomeAssistant,
    served: FakeRtspCamera,
    streamed: Camera,
    tmp_path: Path,
    watched: bool,
) -> None:
    """Test that a recording holds no copy of a still picture.

    Whatever else reads the stream through the relay goes on meanwhile, and the
    camera serves a single viewer.
    """
    reader = FakeRtspReader()
    if watched:
        assert (source := await streamed.stream_source()) is not None
        assert await reader.async_open(source) == HTTPStatus.OK
        served.send_group()
        await async_until(reader.pictures)

    await _record(hass, streamed, served, clip := tmp_path / "clip.mp4")

    times = await hass.async_add_executor_job(_times, clip)
    assert len(times) >= 5 * RATE
    assert all(later[0] - sooner[0] < MOVING for sooner, later in pairwise(times))
    assert served.connections == 1
    if watched:
        assert len(reader.pictures()) > len(times)
        assert not reader.ended.is_set()


async def test_one_session_for_every_player(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    served: FakeRtspCamera,
    streamed: Camera,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that the camera serves one viewer, whatever plays it in Home Assistant.

    What plays the source gets the sound as well. The camera account is told to
    the camera alone, and the key of the relay stays out of the log.
    """
    caplog.set_level(logging.DEBUG)
    assert (source := await streamed.stream_source()) is not None
    assert await (reader := FakeRtspReader()).async_open(source) == HTTPStatus.OK
    client = await hass_client()
    _, opened = await _open(hass, client, served)
    served.send_group()
    async with asyncio.timeout(10):
        assert (await opened).status == HTTPStatus.OK
    await async_until(reader.pictures)

    assert [track.codec for track in reader.tracks] == ["H264", "PCMA"]
    assert reader.numbers(2)
    assert served.connections == 1
    assert mock_config_entry.runtime_data.relay.states() == {
        TapoKasaStream.HD: TapoKasaRelayState(
            readers=2, sessions=1, codecs=("H264", "PCMA"), trouble=None
        )
    }
    assert streamed.stream is not None
    for address in (source, streamed.stream.source):
        assert address.startswith("rtsp://127.0.0.1:")
        for secret in STREAM_ACCOUNT.values():
            assert secret not in address
        assert address.rpartition("auth=")[2] not in caplog.text
    assert STREAM_ACCOUNT["stream_password"] not in caplog.text


@pytest.mark.usefixtures("streamed")
async def test_still_of_a_watched_stream_is_current(
    hass: HomeAssistant,
    served: FakeRtspCamera,
    streamed: Camera,
    media_wire: MediaWire,
) -> None:
    """Test that a still of a stream already watched shows what the camera films now.

    The stream integration begins with the latest key picture the relay holds,
    and none of those before it.
    """
    media_wire.refuse = OSError("Connection refused")
    assert (source := await streamed.stream_source()) is not None
    assert await (reader := FakeRtspReader()).async_open(source) == HTTPStatus.OK
    for _ in range(3):
        served.send_group()
    served.film = _film("blue")
    served.send_group()
    await async_until(lambda: len(reader.pictures()) >= 4 * GROUP - 1)

    filming = asyncio.ensure_future(served.async_run())
    assert (await async_get_image(hass, CAMERA)).content == b"blue"
    filming.cancel()
    assert served.connections == 1


async def test_video_of_short_segments(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    served: FakeRtspCamera,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a player gets the live video alone without low latency HLS.

    The segments are so short that the player would begin within the copies.
    """
    assert await async_setup_component(hass, "stream", {"stream": {"ll_hls": False}})
    await setup_integration(hass, mock_config_entry)
    client = await hass_client()
    master, opened = await _open(hass, client, served)
    async with asyncio.timeout(10):
        while not opened.done():
            served.send_group()
            await asyncio.sleep(0.05)
        assert (await opened).status == HTTPStatus.OK

    playlist = await _playlist(client, master)
    assert playlist.segments
    assert not playlist.parts
    assert max(_holes(playlist)) < 0.001
    pictures = playlist.pictures()
    assert all(later[0] - sooner[0] < MOVING for sooner, later in pairwise(pictures))

    filming = asyncio.ensure_future(served.async_run())
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    filming.cancel()


async def test_silent_stream_ends_with_the_camera(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    served: FakeRtspCamera,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the relay ends a stream whose camera sends nothing any more.

    The stream would only end at its next picture otherwise, or once it gives the
    silent camera up, several seconds later. The camera leaves alone, since the
    relay closes with the entry, which ends every stream as well.
    """
    await setup_integration(hass, mock_config_entry)
    client = await hass_client()
    _, opened = await _open(hass, client, served)
    served.send_group()
    async with asyncio.timeout(10):
        assert (await opened).status == HTTPStatus.OK
    # The stream reads all there is, and waits for the next picture.
    await asyncio.sleep(0.5)
    with patch("custom_components.tapo_kasa.camera._STREAM_END_WAIT", 0.1):
        er.async_get(hass).async_remove(CAMERA)
        async with asyncio.timeout(2):
            await async_until(lambda: not _workers() and not served.playing)
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)


class Provider(CameraWebRTCProvider):
    """WebRTC provider that plays the source of a camera when a page offers to."""

    def __init__(self) -> None:
        """Prepare the player of the source."""
        self.source: str | None = None
        self.player = FakeRtspReader()

    @property
    @override
    def domain(self) -> str:
        """Return the name of the provider."""
        return "provider"

    @override
    def async_is_supported(self, stream_source: str) -> bool:
        """Play every address of the same kind as the one of the relay."""
        return stream_source.startswith("rtsp://")

    @override
    async def async_handle_async_webrtc_offer(
        self,
        camera: Camera,
        offer_sdp: str,
        session_id: str,
        send_message: WebRTCSendMessage,
    ) -> None:
        """Play the source of the camera, then answer."""
        self.source = await camera.stream_source()
        assert self.source is not None
        assert await self.player.async_open(self.source) == HTTPStatus.OK
        send_message(WebRTCAnswer(offer_sdp))

    @override
    async def async_on_webrtc_candidate(
        self, session_id: str, candidate: RTCIceCandidateInit
    ) -> None:
        """Need no address of the page."""


async def _unload(hass: HomeAssistant, entry_id: str) -> None:
    """Unload the entry."""
    assert await hass.config_entries.async_unload(entry_id)


async def _remove_entry(hass: HomeAssistant, entry_id: str) -> None:
    """Remove the entry."""
    await hass.config_entries.async_remove(entry_id)


async def _remove_entity(hass: HomeAssistant, entry_id: str) -> None:
    """Remove the camera alone, whose entry stays."""
    er.async_get(hass).async_remove(CAMERA)


@pytest.mark.parametrize("leave", [_unload, _remove_entry, _remove_entity])
async def test_session_ends_with_the_camera(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_ws_client: WebSocketGenerator,
    served: FakeRtspCamera,
    mock_config_entry: MockConfigEntry,
    leave: Callable[[HomeAssistant, str], Awaitable[None]],
) -> None:
    """Test that the camera is left at once, whatever plays it, and for good.

    A WebRTC provider that was there before the camera and the stream
    integration play it. What the provider still knows of it leads nowhere.
    """
    assert await async_setup_component(hass, CAMERA_DOMAIN, {})
    async_register_webrtc_provider(hass, provider := Provider())
    await setup_integration(hass, mock_config_entry)
    page = await hass_ws_client(hass)
    await page.send_json_auto_id(
        {"type": "camera/webrtc/offer", "entity_id": CAMERA, "offer": "offer"}
    )
    async with asyncio.timeout(10):
        while (await page.receive_json()).get("event", {}).get("type") != "answer":
            pass
    _, opened = await _open(hass, await hass_client(), served)
    served.send_group()
    async with asyncio.timeout(10):
        assert (await opened).status == HTTPStatus.OK
    await async_until(lambda: len(provider.player.pictures()) >= GROUP - 1)
    assert served.connections == 1

    filming = asyncio.ensure_future(served.async_run())
    await leave(hass, mock_config_entry.entry_id)
    await async_until(lambda: not served.opened)
    await async_until(provider.player.ended.is_set)
    filming.cancel()
    assert served.requests[-1].method == "TEARDOWN"
    assert not _workers()

    assert provider.source is not None
    if leave is _remove_entity:
        status = await FakeRtspReader().async_open(provider.source)
        assert status == HTTPStatus.NOT_FOUND
        await _unload(hass, mock_config_entry.entry_id)
    else:
        with pytest.raises(ConnectionRefusedError):
            await FakeRtspReader().async_open(provider.source)
    assert served.connections == 1


def _told(caplog: pytest.LogCaptureFixture) -> list[tuple[int, str]]:
    """Return the level and the text of what the log tells of the live video."""
    return [
        (record.levelno, record.getMessage())
        for record in caplog.records
        if record.name == "custom_components.tapo_kasa.relay"
    ]


@pytest.fixture(name="impatient")
def impatient_fixture() -> Generator[None]:
    """Shorten the waits of a stream in trouble, which its tests go through."""
    with (
        patch("custom_components.tapo_kasa.client.rtsp_feed._PAUSES", (0.05,)),
        patch("custom_components.tapo_kasa.camera._PICTURE_WAIT", 1),
        patch("custom_components.tapo_kasa.camera._STREAM_END_WAIT", 0.1),
    ):
        yield


@pytest.mark.usefixtures("impatient")
async def test_full_camera(
    hass: HomeAssistant,
    served: FakeRtspCamera,
    streamed: Camera,
    media_wire: MediaWire,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test what becomes of the live video of a camera that serves others already.

    A player waits, and gets the pictures as soon as there is a place. A still
    fails and tells why. The log tells it once, however often the place comes
    and goes.
    """
    caplog.set_level(logging.INFO)
    media_wire.refuse = OSError("Connection refused")
    served.limit = 0
    assert (source := await streamed.stream_source()) is not None
    assert await (reader := FakeRtspReader()).async_open(source) == HTTPStatus.OK
    await async_until(lambda: served.connections > 3)
    with pytest.raises(HomeAssistantError) as raised:
        await async_get_image(hass, CAMERA)
    assert raised.value.translation_key == "stream_busy"
    assert isinstance(raised.value.__cause__, TapoKasaStreamBusyError)
    assert not reader.pictures()

    title = "Living room camera"
    lost = f"Live video stream1 of {title} is not received: {raised.value.__cause__}"
    back = f"Live video stream1 of {title} is received again"
    assert _told(caplog) == [(logging.WARNING, lost)]

    filming = asyncio.ensure_future(served.async_run())
    for pictures in (1, GROUP):
        served.limit = 1
        await async_until(lambda count=pictures: len(reader.pictures()) > count)
        served.limit = 0
        served.cut()
        tried = served.connections
        await async_until(lambda count=tried: served.connections > count + 2)
    filming.cancel()

    assert not reader.ended.is_set()
    times = [picture.time for picture in reader.pictures()]
    assert all(sooner < later for sooner, later in pairwise(times))
    assert _told(caplog) == [(logging.WARNING, lost), (logging.INFO, back)]


@pytest.mark.usefixtures("impatient")
async def test_missing_picture_told_once_the_lens_is_uncovered(
    fake_device: FakeDevice,
    mock_config_entry: MockConfigEntry,
    served: FakeRtspCamera,
    streamed: Camera,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that a camera that gives no picture is a warning once privacy mode is off.

    A masked lens may be the reason until then, whatever the time it lasts.
    """
    (coordinator,) = mock_config_entry.runtime_data.coordinators.values()
    caplog.set_level(logging.INFO)
    served.mute_from = 1

    async def failures(enabled: str) -> list[tuple[int, str]]:
        """Mask or uncover the lens and return what the log tells of the failures."""
        fake_device.set(
            "getLensMaskConfig",
            {"lens_mask": {"lens_mask_info": {"enabled": enabled}}},
        )
        await coordinator.async_refresh()
        tried = served.connections
        await async_until(lambda: served.connections > tried + 4)
        return _told(caplog)

    with patch(
        "custom_components.tapo_kasa.client.rtsp_session._PICTURE_TIMEOUT", 0.05
    ):
        assert (source := await streamed.stream_source()) is not None
        assert await (reader := FakeRtspReader()).async_open(source) == HTTPStatus.OK
        assert await failures("on") == []
        assert [level for level, _ in await failures("off")] == [logging.WARNING]
    reader.close()


@pytest.mark.parametrize(
    ("defects", "key", "cause"),
    [
        ({"limit": 0}, "stream_busy", TapoKasaStreamBusyError),
        ({"locked": True}, "stream_locked", TapoKasaStreamLockedError),
        ({"mute_from": 1}, "stream_no_picture", TapoKasaNoPictureError),
        ({"password": "another"}, "camera_account_refused", TapoKasaAuthError),
        (
            {"unreachable": ConnectionRefusedError()},
            "cannot_connect",
            TapoKasaRefusedError,
        ),
        ({}, "camera_no_picture", type(None)),
    ],
    ids=["full", "locked", "mute", "account", "unreachable", "silent"],
)
@pytest.mark.usefixtures("impatient", "streamed")
async def test_still_tells_what_the_stream_lacks(
    hass: HomeAssistant,
    served: FakeRtspCamera,
    media_wire: MediaWire,
    defects: dict[str, Any],
    key: str,
    cause: type[TapoKasaError | None],
) -> None:
    """Test the reason a still gives when neither the device nor its stream has one."""
    media_wire.refuse = OSError("Connection refused")
    for name, value in defects.items():
        setattr(served, name, value)
    with (
        patch(
            "custom_components.tapo_kasa.client.rtsp_session._PICTURE_TIMEOUT",
            0.2 if defects else 5,
        ),
        pytest.raises(HomeAssistantError) as raised,
    ):
        await async_get_image(hass, CAMERA)
    assert raised.value.translation_key == key
    assert isinstance(raised.value.__cause__, cause)


async def test_corrected_account_plays_at_once(
    hass: HomeAssistant,
    served: FakeRtspCamera,
    streamed: Camera,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a corrected camera account does not wait for the end of a pause.

    The form reloads the entry, whose new relay knows nothing of the refusals.
    """
    account = STREAM_ACCOUNT | {"stream_password": "corrected password"}
    served.password = account["stream_password"]
    assert (source := await streamed.stream_source()) is not None
    for _ in range(2):
        status = await FakeRtspReader().async_open(source)
        assert status == HTTPStatus.UNAUTHORIZED
    assert served.connections == 1

    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "reconfigure_stream"}
    )
    with patch(
        "custom_components.tapo_kasa.config_flow.async_check_stream_client_error"
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], account
        )
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()

    camera = get_camera_from_entity_id(hass, CAMERA)
    assert (corrected := await camera.stream_source()) is not None
    assert await (reader := FakeRtspReader()).async_open(corrected) == HTTPStatus.OK
    assert served.connections == 2
    reader.close()


async def test_restarted_camera_plays_at_once(
    served: FakeRtspCamera, streamed: Camera, mock_config_entry: MockConfigEntry
) -> None:
    """Test that a locked camera gives its video as soon as it is back from a restart."""
    (coordinator,) = mock_config_entry.runtime_data.coordinators.values()
    served.locked = True
    assert (source := await streamed.stream_source()) is not None
    for _ in range(2):
        status = await FakeRtspReader().async_open(source)
        assert status == HTTPStatus.SERVICE_UNAVAILABLE
    assert served.connections == 1

    served.locked = False
    with missed_refresh(coordinator):
        await coordinator.async_refresh()
    await coordinator.async_refresh()
    assert await (reader := FakeRtspReader()).async_open(source) == HTTPStatus.OK
    assert served.connections == 2
    reader.close()
