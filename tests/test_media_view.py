"""Tests for the view that serves the recordings of the Tapo / Kasa devices.

The media session runs for real against MediaWire, the device side of the
media port, and the control channel against the simulated device. The
ffmpeg binary of the ffmpeg integration is a small script that records its
arguments and writes its inputs joined together as the output, so that the
remux command and the spooled files can be checked without a real ffmpeg.
"""

import asyncio
from collections.abc import Callable, Iterator
from dataclasses import fields
from functools import partial
from http import HTTPStatus
import json
import logging
import os
from pathlib import Path
import sys
import time
from typing import Final
from unittest.mock import patch

from aiohttp.test_utils import make_mocked_request
from custom_components.tapo_kasa import media_view
from custom_components.tapo_kasa.client import (
    JsonObject,
    TapoKasaAudioCodec,
    TapoKasaSnapshot,
)
from custom_components.tapo_kasa.client.mpegts import talk_header, talk_packets
from custom_components.tapo_kasa.const import DOMAIN
from custom_components.tapo_kasa.coordinator import entry_key
from custom_components.tapo_kasa.media_source import TapoKasaMediaSource
from custom_components.tapo_kasa.media_view import (
    TapoKasaRecordingView,
    async_erase_recordings,
    async_remove_recordings,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.media_player import (
    BrowseError,
    async_process_play_media_url,
)
from homeassistant.components.media_source import URI_SCHEME, async_browse_media
from homeassistant.components.media_source.const import DATA_MEDIA_SOURCE_PLATFORMS
from homeassistant.const import CONF_DEVICE_ID, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component

from .conftest import (
    ENTRY_ID,
    HUB_CAMERA_ID,
    HUB_FIXTURE,
    advance,
    async_add_own_entry,
    missed_refresh,
    setup_integration,
)
from .fake_device import FakeDevice
from .test_client_mpegts import pat, pmt
from .wire_media import (
    JPEG,
    TS_PAYLOADS,
    MediaAction,
    MediaConnection,
    MediaScript,
    MediaWire,
    device_clock,
)
from .wire_passthrough import PassthroughWire

# Fixed id of a config entry of the domain other than the test entry, and
# synthetic identifiers of registry devices no fixture holds.
OTHER_ENTRY_ID: Final = "01KTAPOKASATESTENTRY000002"
OTHER_IDENTIFIER: Final = "00:00:5e:00:53:e1"
FOREIGN_IDENTIFIER: Final = "00:00:5e:00:53:e2"

# Device id the simulated camera reached directly reports.
CAMERA_ID: Final = "1d038b0f0aa8b83c000bd14fa192791c66895e3a"

# Unix times of recordings of 10 March 2026 in Paris: two detections, from
# 08:00 to 08:01 and from 10:00 to 10:05, and a continuous recording from
# 09:00 to 09:10.
EIGHT: Final = 1773126000
EIGHT_ONE: Final = 1773126060
NINE: Final = 1773129600
NINE_TEN: Final = 1773130200
TEN: Final = 1773133200
TEN_FIVE: Final = 1773133500

# Error codes of a device without memory card, of a refused image and of a
# method the device does not have.
NO_CARD: Final = -71114
NO_IMAGE: Final = -71108
NO_METHOD: Final = -40106

# A-law audio the device sends in its recording, a synthetic ramp.
AUDIO: Final = bytes(range(256)) * 2

# Script of the ffmpeg binary: it records its arguments, fails, hangs or waits
# for a file when asked, and otherwise writes its inputs joined together as the output.
FAKE_FFMPEG: Final = """#!{python}
import json, os, pathlib, sys, time
args = sys.argv[1:]
pathlib.Path(os.environ["FAKE_FFMPEG_LOG"]).write_text(json.dumps(args))
pathlib.Path(os.environ["FAKE_FFMPEG_LOG"] + ".pid").write_text(str(os.getpid()))
mode = os.environ.get("FAKE_FFMPEG_MODE", "")
if mode == "fail":
    sys.stderr.write("synthetic remux failure")
    raise SystemExit(1)
if mode == "hang":
    time.sleep(30)
while mode == "held" and not pathlib.Path(os.environ["FAKE_FFMPEG_LOG"] + ".go").exists():
    time.sleep(0.01)
inputs = [pathlib.Path(args[i + 1]).read_bytes() for i, a in enumerate(args) if a == "-i"]
pathlib.Path(args[-1]).write_bytes(b"|".join([b"MP4", *inputs]))
"""


def video(start: int, end: int, **extra: object) -> JsonObject:
    """Return an entry of a day search, wrapped as the devices do."""
    return {"video_0": {"startTime": str(start), "endTime": str(end), **extra}}


def camera_id(hass: HomeAssistant) -> str:
    """Return the device registry id of the camera, which the URLs hold."""
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, entry_key(hass.config_entries.async_get_known_entry(ENTRY_ID))),
        ENTRY_ID,
    )
    assert device is not None
    return device.id


def url(
    hass: HomeAssistant, start: int, end: int, extension: str = "mp4", **parts: str
) -> str:
    """Return the URL of a file of a recording of the camera."""
    path = {
        "entry_id": ENTRY_ID,
        "device_id": camera_id(hass),
        "day": "20260310",
    } | parts
    return (
        f"/api/{DOMAIN}/recordings/{path['entry_id']}/{path['device_id']}"
        f"/{path['day']}/{start}/{end}.{extension}"
    )


def cache(hass: HomeAssistant, *path: str) -> Path:
    """Return a path in the cache of the integration."""
    return Path(hass.config.cache_path(DOMAIN, *path))


def slow_script(pause: float | asyncio.Event) -> MediaScript:
    """Return a script that answers an image after a pause and a recording at once.

    The pause lasts a number of seconds, or until an event is set.
    """

    def script(
        connection: MediaConnection, request: JsonObject
    ) -> Iterator[MediaAction]:
        """Send an image after the pause, or a recording at once."""
        yield connection.response(request)
        if request["params"]["download"]["media_type"]:
            yield pause
            yield connection.part(JPEG, kind="image/jpeg", sequence=1)
        else:
            for index, payload in enumerate(TS_PAYLOADS, start=1):
                yield connection.part(payload, sequence=index)
        yield connection.finished()

    return script


def paused_script(pause: float | asyncio.Event) -> MediaScript:
    """Return a script that sends a recording after a pause.

    The pause lasts a number of seconds, or until an event is set.
    """

    def script(
        connection: MediaConnection, request: JsonObject
    ) -> Iterator[MediaAction]:
        """Send the recording after the pause."""
        yield connection.response(request)
        yield pause
        for index, payload in enumerate(TS_PAYLOADS, start=1):
            yield connection.part(payload, sequence=index)
        yield connection.finished()

    return script


def media_requests(media_wire: MediaWire) -> list[JsonObject]:
    """Return the requests of every connection the media service received."""
    return [
        request
        for connection in media_wire.connections
        for request in connection.requests
    ]


async def device_state(
    hass: HomeAssistant, device_id: str = CAMERA_ID
) -> media_view._DeviceState:
    """Return the turns of a camera the view keeps, the root one by default."""
    source = await hass.data[DATA_MEDIA_SOURCE_PLATFORMS].async_get_platform(DOMAIN)
    assert isinstance(source, TapoKasaMediaSource)
    return source._view._devices[ENTRY_ID, device_id]


def production_tasks(kind: str) -> int:
    """Return the number of files of a kind the view is producing."""
    return [task.get_name() for task in asyncio.all_tasks()].count(
        f"{DOMAIN} recording {kind}"
    )


async def browse_day(hass: HomeAssistant, device_id: str | None = None) -> None:
    """Browse the day of the recordings of a camera, the root one by default."""
    await async_browse_media(
        hass,
        f"{URI_SCHEME}{DOMAIN}/{ENTRY_ID}/{device_id or camera_id(hass)}/20260310",
    )


def process_gone(pid: int) -> bool:
    """Tell whether a process ended and was reaped."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


def folder_empty(folder: Path) -> bool:
    """Tell whether a folder holds nothing."""
    return not any(folder.iterdir())


async def wait_for(condition: Callable[[], bool]) -> None:
    """Wait until a condition holds."""
    async with asyncio.timeout(5):
        while not condition():
            await asyncio.sleep(0.01)


@pytest.fixture(name="platforms")
def platforms_fixture() -> list[Platform]:
    """Set the entry up without any platform: the view needs none."""
    return []


@pytest.fixture(name="ffmpeg_log")
def ffmpeg_log_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Write the fake ffmpeg binary and return the file of its arguments."""
    binary = tmp_path / "bin" / "ffmpeg"
    binary.parent.mkdir()
    binary.write_text(FAKE_FFMPEG.format(python=sys.executable))
    binary.chmod(0o755)
    monkeypatch.setenv("FAKE_FFMPEG_LOG", str(log := tmp_path / "ffmpeg.json"))
    return log


@pytest.fixture
async def init_integration(
    hass: HomeAssistant,
    tmp_path: Path,
    ffmpeg_log: Path,
    mock_config_entry: MockConfigEntry,
) -> MockConfigEntry:
    """Set up ffmpeg on the fake binary, then the entry, which depends on it."""
    hass.config.config_dir = str(tmp_path)
    assert await async_setup_component(
        hass, "ffmpeg", {"ffmpeg": {"ffmpeg_bin": str(tmp_path / "bin" / "ffmpeg")}}
    )
    await setup_integration(hass, mock_config_entry)
    return mock_config_entry


@pytest.fixture(autouse=True)
async def view_fixture(
    hass: HomeAssistant,
    media_wire: MediaWire,
    fake_device: FakeDevice,
    init_integration: MockConfigEntry,
) -> None:
    """Set up the entry and the media source, with recordings on the camera.

    The clock of the camera follows the time of the test.
    """
    fake_device.set("getClockStatus", device_clock())
    fake_device.set(
        "searchVideoOfDay",
        {
            "playback": {
                "search_video_results": [
                    video(EIGHT, EIGHT_ONE, vedio_type=2),
                    video(NINE, NINE_TEN, vedio_type=1),
                    video(TEN, TEN_FIVE, vedio_type=4),
                ]
            }
        },
    )
    assert await async_setup_component(hass, "media_source", {})
    # The view is registered with the media source platform, loaded on demand.
    await async_browse_media(hass, f"{URI_SCHEME}{DOMAIN}")


async def test_recording(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    media_wire: MediaWire,
    fake_device: FakeDevice,
    ffmpeg_log: Path,
) -> None:
    """Test that a recording is downloaded, remuxed, cached and served with ranges."""
    client = await hass_client()
    response = await client.get(url(hass, EIGHT, EIGHT_ONE))
    assert response.status == HTTPStatus.OK
    assert response.content_type == "video/mp4"
    assert await response.read() == b"|".join([b"MP4", b"".join(TS_PAYLOADS)])
    (request,) = media_requests(media_wire)
    assert request["params"]["download"] | {"player_id": None} == {
        "client_id": 1,
        "channels": [0],
        "media_type": 0,
        "start_time": str(EIGHT),
        "end_time": str(EIGHT_ONE),
        "player_id": None,
    }
    args = json.loads(ffmpeg_log.read_text())
    work = Path(args[args.index("-i") + 1]).parent
    assert args == [
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-protocol_whitelist",
        "file",
        "-f",
        "mpegts",
        "-i",
        str(work / "video.ts"),
        "-map",
        "0:v:0",
        "-map",
        "0:a:0?",
        "-c:v",
        "copy",
        "-c:a",
        "aac",
        "-movflags",
        "+faststart",
        "-f",
        "mp4",
        "-y",
        str(work / "output.mp4"),
    ]
    assert work.parent == cache(hass, ENTRY_ID)
    assert [path.name for path in work.parent.iterdir()] == [
        f"{camera_id(hass)}-{EIGHT}-{EIGHT_ONE}.mp4"
    ]

    searches = len(fake_device.requests("searchVideoOfDay"))
    response = await client.get(
        url(hass, EIGHT, EIGHT_ONE), headers={"Range": "bytes=0-2"}
    )
    assert response.status == HTTPStatus.PARTIAL_CONTENT
    assert await response.read() == b"MP4"
    assert len(media_requests(media_wire)) == 1
    assert len(fake_device.requests("searchVideoOfDay")) == searches


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_recording_of_a_paired_camera(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    init_integration: MockConfigEntry,
    media_wire: MediaWire,
    fake_device: FakeDevice,
) -> None:
    """Test a hub that serves its card by the MAC address of the camera alone.

    It accepts the other request as well, to which it never sends anything.
    """
    camera = fake_device.children[HUB_CAMERA_ID]
    camera.set("getClockStatus", device_clock())
    camera.set(
        "searchVideoWithUTC",
        {"playback": {"search_video_results": [video(EIGHT, EIGHT_ONE, vedio_type=2)]}},
    )
    device_id = init_integration.runtime_data.coordinators[HUB_CAMERA_ID].device_id
    assert device_id is not None
    scripts: dict[str, MediaScript] = {
        "download": media_wire.scripts["download"],
        "sdvod": lambda connection, request: [connection.response(request)],
    }
    media_wire.scripts["download"] = lambda connection, request: scripts[
        connection.query["type"]
    ](connection, request)

    client = await hass_client()
    recording = await client.get(url(hass, EIGHT, EIGHT_ONE, device_id=device_id))
    assert recording.status == HTTPStatus.OK
    assert await recording.read() == b"|".join([b"MP4", b"".join(TS_PAYLOADS)])
    thumbnail = await client.get(
        url(hass, EIGHT, EIGHT_ONE, "jpg", device_id=device_id)
    )
    assert thumbnail.status == HTTPStatus.OK
    assert await thumbnail.read() == JPEG

    assert [
        (connection.query["camera_mac"], connection.query["media_type"])
        for connection in media_wire.connections
    ] == [("02000000C420", "0"), ("02000000C420", "2")]


@pytest.mark.parametrize(
    ("sampling_rate", "rate"), [("8", "8000"), ("16", "16000"), ("44", "8000")]
)
async def test_recording_audio(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    init_integration: MockConfigEntry,
    fake_device: FakeDevice,
    media_wire: MediaWire,
    ffmpeg_log: Path,
    sampling_rate: str,
    rate: str,
) -> None:
    """Test that the G.711 audio is remuxed as a second input, at the rate of the microphone."""
    fake_device.set(
        "getAudioConfig",
        {"audio_config": {"microphone": {"sampling_rate": sampling_rate}}},
    )
    await init_integration.runtime_data.coordinators[CAMERA_ID].async_refresh()
    stream = talk_header() + talk_packets(AUDIO, samples=0, counter=0)[0]

    def script(
        connection: MediaConnection, request: JsonObject
    ) -> Iterator[MediaAction]:
        """Send a recording whose stream carries G.711 audio."""
        yield connection.response(request)
        yield connection.part(stream, sequence=1)
        yield connection.finished()

    media_wire.scripts["download"] = script
    with patch.object(media_view, "_SPOOL_BATCH", 64):
        response = await (await hass_client()).get(url(hass, EIGHT, EIGHT_ONE))
    assert response.status == HTTPStatus.OK
    assert await response.read() == b"|".join([b"MP4", stream, AUDIO])
    args = json.loads(ffmpeg_log.read_text())
    work = Path(args[args.index("-i") + 1]).parent
    assert args[4:16] == [
        "-protocol_whitelist",
        "file",
        "-f",
        "mpegts",
        "-i",
        str(work / "video.ts"),
        "-protocol_whitelist",
        "file",
        "-f",
        "alaw",
        "-ar",
        rate,
    ]
    assert args[16:22] == [
        "-i",
        str(work / "audio.g711"),
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
    ]


@pytest.mark.parametrize(
    ("kinds", "expected"),
    [
        ((0x1B,), ["-c:v", "copy", "-c:a"]),
        ((0x24, 0x24), ["-c:v", "copy", "-tag:v", "hvc1", "-c:a"]),
    ],
    ids=["h264", "h265"],
)
async def test_recording_video(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    media_wire: MediaWire,
    ffmpeg_log: Path,
    kinds: tuple[int, ...],
    expected: list[str],
) -> None:
    """Test that H.265 video, and it alone, is given the tag Apple players ask for."""
    stream = pat([(1, 0x12)]) + pmt(
        0x12, [(kind, 0x44 + index) for index, kind in enumerate(kinds)]
    )

    def script(
        connection: MediaConnection, request: JsonObject
    ) -> Iterator[MediaAction]:
        """Send a recording that declares its video."""
        yield connection.response(request)
        yield connection.part(stream, sequence=1)
        yield connection.finished()

    media_wire.scripts["download"] = script
    response = await (await hass_client()).get(url(hass, EIGHT, EIGHT_ONE))
    assert response.status == HTTPStatus.OK
    args = json.loads(ffmpeg_log.read_text())
    assert args[(start := args.index("-c:v")) : start + len(expected)] == expected


async def test_recording_headers(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, media_wire: MediaWire
) -> None:
    """Test that a player gets the headers of a recording alone, then the recording.

    The recording is only asked from the device once.
    """
    client = await hass_client()
    response = await client.head(url(hass, EIGHT, EIGHT_ONE))
    assert response.status == HTTPStatus.OK
    assert response.content_type == "video/mp4"
    assert await response.read() == b""
    size = response.content_length

    response = await client.get(url(hass, EIGHT, EIGHT_ONE))
    assert len(await response.read()) == size
    assert len(media_requests(media_wire)) == 1


async def test_recording_signed(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    """Test that the view refuses anonymous requests and accepts a URL signed for a player."""
    client = await hass_client_no_auth()
    assert (
        await client.get(url(hass, EIGHT, EIGHT_ONE))
    ).status == HTTPStatus.UNAUTHORIZED
    response = await client.get(
        async_process_play_media_url(
            hass, url(hass, EIGHT, EIGHT_ONE), allow_relative_url=True
        )
    )
    assert response.status == HTTPStatus.OK


async def test_recording_in_progress(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, media_wire: MediaWire
) -> None:
    """Test that a recording that may still be written is refused without reading the device."""
    end = int(time.time()) - 30
    response = await (await hass_client()).get(url(hass, end - 60, end))
    assert response.status == HTTPStatus.CONFLICT
    assert media_wire.connections == []


def listed(fake_device: FakeDevice, start: int, end: int) -> None:
    """Make the camera list one recording for every day."""
    fake_device.set(
        "searchVideoOfDay",
        {"playback": {"search_video_results": [video(start, end, vedio_type=2)]}},
    )


@pytest.mark.parametrize(
    ("shift", "ended", "status"),
    [(3600, 120, HTTPStatus.OK), (-3600, 30, HTTPStatus.CONFLICT)],
    ids=["ahead", "behind"],
)
async def test_recording_by_the_device_clock(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    media_wire: MediaWire,
    fake_device: FakeDevice,
    shift: int,
    ended: int,
    status: HTTPStatus,
) -> None:
    """Test that the end of a recording is read on the clock of its device.

    Read on the clock of Home Assistant, the recording that ended two
    minutes ago on a clock an hour ahead looks still written, and the one
    still written on a clock an hour behind looks long closed: the offset
    of the device clock tells both apart.
    """
    fake_device.set("getClockStatus", device_clock(shift))
    end = int(time.time() + shift) - ended
    listed(fake_device, end - 60, end)
    reads = len(fake_device.requests("getClockStatus"))

    response = await (await hass_client()).get(url(hass, end - 60, end))

    assert response.status == status
    assert len(fake_device.requests("getClockStatus")) == reads + 1
    assert len(media_requests(media_wire)) == (status == HTTPStatus.OK)


async def test_device_clock_kept(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, fake_device: FakeDevice
) -> None:
    """Test that the offset of the device clock is measured again after a while."""
    client = await hass_client()
    end = int(time.time()) - 30
    reads = len(fake_device.requests("getClockStatus"))

    for _ in range(2):
        response = await client.get(url(hass, end - 60, end))
        assert response.status == HTTPStatus.CONFLICT
    assert len(fake_device.requests("getClockStatus")) == reads + 1

    with patch.object(media_view, "_OFFSET_LIFETIME", 0):
        response = await client.get(url(hass, end - 60, end))
    assert response.status == HTTPStatus.CONFLICT
    assert len(fake_device.requests("getClockStatus")) == reads + 2


async def test_clock_of_another_device_never_measured(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    init_integration: MockConfigEntry,
    media_wire: MediaWire,
    camera_wire: PassthroughWire,
    fake_device: FakeDevice,
) -> None:
    """Test that the clock of the camera that took the address judges no recording.

    A camera of the same account takes the login, with a clock on time, while
    the clock of the camera of the entry runs an hour behind. Its clock is not
    read, before a refresh meets it nor after, so that no offset of it is kept
    for the camera of the entry: once that one answers again, a recording it is
    still writing is refused, which the other clock would tell long closed.
    """
    client = await hass_client()
    (coordinator,) = init_integration.runtime_data.coordinators.values()

    async def status_unread() -> int:
        """Return the status of a recording not listed, the clock being left alone."""
        reads = len(fake_device.requests("getClockStatus"))
        response = await client.get(url(hass, EIGHT, NINE))
        assert len(fake_device.requests("getClockStatus")) == reads
        return response.status

    with fake_device.displaced():
        camera_wire.expire()
        assert await status_unread() == HTTPStatus.NOT_FOUND
        await coordinator.async_refresh()
        assert coordinator.displaced
        assert await status_unread() == HTTPStatus.SERVICE_UNAVAILABLE

    camera_wire.expire()
    fake_device.set("getClockStatus", device_clock(-3600))
    end = int(time.time()) - 3600 - 30
    listed(fake_device, end - 60, end)
    await coordinator.async_refresh()
    response = await client.get(url(hass, end - 60, end))

    assert response.status == HTTPStatus.CONFLICT
    assert media_requests(media_wire) == []


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (NO_METHOD, "getClockStatus"),
        ({"system": {"clock_status": {"seconds_from_1970": 0}}}, "no time"),
    ],
    ids=["refused", "no_time"],
)
async def test_device_clock_unread(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    init_integration: MockConfigEntry,
    fake_device: FakeDevice,
    caplog: pytest.LogCaptureFixture,
    answer: object,
    reason: str,
) -> None:
    """Test that a device clock that cannot be read counts as on time, logged once."""
    fake_device.set("getClockStatus", answer)
    client = await hass_client()
    end = int(time.time())

    with caplog.at_level(logging.DEBUG, logger=media_view.__name__):
        for ended in (30, 90):
            listed(fake_device, end - ended - 60, end - ended)
            response = await client.get(url(hass, end - ended - 60, end - ended))
            assert response.status == (
                HTTPStatus.CONFLICT if ended == 30 else HTTPStatus.OK
            )

    (message,) = (
        record.getMessage()
        for record in caplog.records
        if record.getMessage().startswith(f"Clock of {init_integration.title} not")
    )
    assert reason in message


async def test_cached_recording_not_judged(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    media_wire: MediaWire,
    fake_device: FakeDevice,
) -> None:
    """Test that a recording already converted is served without a read of the clock."""
    client = await hass_client()
    assert (await client.get(url(hass, EIGHT, EIGHT_ONE))).status == HTTPStatus.OK
    fake_device.set("getClockStatus", device_clock(-(10**8)))
    reads = len(fake_device.requests("getClockStatus"))

    with patch.object(media_view, "_OFFSET_LIFETIME", 0):
        response = await client.get(url(hass, EIGHT, EIGHT_ONE))

    assert response.status == HTTPStatus.OK
    assert len(fake_device.requests("getClockStatus")) == reads
    assert len(media_requests(media_wire)) == 1


@pytest.mark.parametrize(
    ("span", "extension", "parts"),
    [
        ((EIGHT, EIGHT_ONE), "mp4", {"entry_id": "01KUNKNOWNENTRY"}),
        ((EIGHT, EIGHT_ONE), "mp4", {"device_id": "0" * 32}),
        ((EIGHT, EIGHT_ONE), "mp4", {"device_id": CAMERA_ID}),
        ((EIGHT, EIGHT_ONE), "mp4", {"day": "20261340"}),
        ((EIGHT_ONE, EIGHT), "mp4", {}),
        ((EIGHT, EIGHT_ONE), "png", {}),
        ((EIGHT, NINE), "mp4", {}),
        ((NINE, NINE_TEN), "jpg", {}),
    ],
)
async def test_not_found(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    media_wire: MediaWire,
    span: tuple[int, int],
    extension: str,
    parts: dict[str, str],
) -> None:
    """Test that unknown identifiers, recordings and images give 404 without any media request.

    The identifier the device reports does not name it: only its registry
    id does.
    """
    path = url(hass, *span, extension, **parts)
    assert (await (await hass_client()).get(path)).status == HTTPStatus.NOT_FOUND
    assert media_wire.connections == []


async def test_thumbnail(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, media_wire: MediaWire
) -> None:
    """Test that the image of a detection recording is fetched once, then served from the cache."""
    media_wire.scripts["download"] = slow_script(0.5)
    client = await hass_client()
    responses = await asyncio.gather(
        client.get(url(hass, EIGHT, EIGHT_ONE, "jpg")),
        client.get(url(hass, EIGHT, EIGHT_ONE, "jpg")),
    )
    for response in responses:
        assert response.status == HTTPStatus.OK
        assert response.content_type == "image/jpeg"
        assert await response.read() == JPEG
    (request,) = media_requests(media_wire)
    assert request["params"]["download"]["media_type"] == 2
    assert request["params"]["download"]["start_time"] == str(EIGHT)
    assert (
        cache(hass, ENTRY_ID) / f"{camera_id(hass)}-{EIGHT}-{EIGHT_ONE}.jpg"
    ).read_bytes() == JPEG


async def test_thumbnail_refused(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, media_wire: MediaWire
) -> None:
    """Test that a device that has no image for a recording gives 404."""

    def script(
        connection: MediaConnection, request: JsonObject
    ) -> Iterator[MediaAction]:
        """Refuse the image with the error of a recording without one."""
        yield connection.response(request, code=NO_IMAGE)

    media_wire.scripts["download"] = script
    response = await (await hass_client()).get(url(hass, EIGHT, EIGHT_ONE, "jpg"))
    assert response.status == HTTPStatus.NOT_FOUND


async def test_thumbnail_gives_way(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, media_wire: MediaWire
) -> None:
    """Test that a thumbnail queued before a recording that waits for the device is refused.

    The device holds the first image until the recording waits for its
    turn, and the second thumbnail waits for its own before it.
    """
    media_wire.scripts["download"] = slow_script(release := asyncio.Event())
    client = await hass_client()
    first = asyncio.create_task(client.get(url(hass, EIGHT, EIGHT_ONE, "jpg")))
    await wait_for(lambda: any(c.requests for c in media_wire.connections))
    second = asyncio.create_task(client.get(url(hass, TEN, TEN_FIVE, "jpg")))
    await wait_for(lambda: production_tasks("jpg") == 2)
    recording = asyncio.create_task(client.get(url(hass, NINE, NINE_TEN)))
    state = await device_state(hass)
    await wait_for(lambda: state.urgent == 1)
    release.set()
    assert (await first).status == HTTPStatus.OK
    assert (await second).status == HTTPStatus.SERVICE_UNAVAILABLE
    assert (await recording).status == HTTPStatus.OK


@pytest.mark.parametrize(("extension", "logged"), [("mp4", True), ("jpg", False)])
async def test_device_failure(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    init_integration: MockConfigEntry,
    fake_device: FakeDevice,
    caplog: pytest.LogCaptureFixture,
    extension: str,
    logged: bool,
) -> None:
    """Test that a device that fails gives 502, logged for a recording only."""
    fake_device.set("searchVideoOfDay", NO_CARD)
    response = await (await hass_client()).get(url(hass, EIGHT, EIGHT_ONE, extension))
    assert response.status == HTTPStatus.BAD_GATEWAY
    assert (
        f"Could not read a recording of {init_integration.title}" in caplog.text
    ) is logged


@pytest.mark.parametrize(
    ("payloads", "limit"),
    [((), media_view._MAX_DOWNLOAD), (TS_PAYLOADS, 300)],
)
async def test_unusable_download(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    media_wire: MediaWire,
    payloads: tuple[bytes, ...],
    limit: int,
) -> None:
    """Test that a recording without data, or with more than any recording, gives 502."""

    def script(
        connection: MediaConnection, request: JsonObject
    ) -> Iterator[MediaAction]:
        """Send the parts of the test, possibly none."""
        yield connection.response(request)
        for index, payload in enumerate(payloads, start=1):
            yield connection.part(payload, sequence=index)
        yield connection.finished()

    media_wire.scripts["download"] = script
    with patch.object(media_view, "_MAX_DOWNLOAD", limit):
        response = await (await hass_client()).get(url(hass, EIGHT, EIGHT_ONE))
    assert response.status == HTTPStatus.BAD_GATEWAY
    assert list(cache(hass, ENTRY_ID).iterdir()) == []


async def test_media_closed(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    init_integration: MockConfigEntry,
) -> None:
    """Test that a media service closed meanwhile gives 503."""
    (coordinator,) = init_integration.runtime_data.coordinators.values()
    await coordinator.media.async_close()
    response = await (await hass_client()).get(url(hass, EIGHT, EIGHT_ONE))
    assert response.status == HTTPStatus.SERVICE_UNAVAILABLE


async def test_another_device_at_the_address(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    init_integration: MockConfigEntry,
    media_wire: MediaWire,
    fake_device: FakeDevice,
) -> None:
    """Test that the recordings of the camera that took the address are never served.

    A camera of the same account accepts the credentials of the entry, so that
    only its identity tells it from the camera of the entry: from the refresh
    that meets it to the one that reaches the camera again, no recording is
    listed, produced or kept, whatever number of refreshes nothing answered in
    between.
    """
    client = await hass_client()
    (coordinator,) = init_integration.runtime_data.coordinators.values()

    async def check_refused() -> None:
        """Check that the recordings are neither listed nor produced."""
        with pytest.raises(BrowseError) as raised:
            await browse_day(hass)
        assert raised.value.translation_key == "unexpected_device"
        for extension in ("mp4", "jpg"):
            response = await client.get(url(hass, EIGHT, EIGHT_ONE, extension))
            assert response.status == HTTPStatus.SERVICE_UNAVAILABLE
        assert media_requests(media_wire) == []
        assert not (folder := cache(hass, ENTRY_ID)).exists() or folder_empty(folder)
        assert fake_device.requests("searchVideoOfDay") == []

    with fake_device.displaced():
        await coordinator.async_refresh()
        await check_refused()
        with missed_refresh(coordinator):
            await coordinator.async_refresh()
            await check_refused()
        await coordinator.async_refresh()
        await check_refused()
    with missed_refresh(coordinator):
        await coordinator.async_refresh()
    await check_refused()

    await coordinator.async_refresh()
    await browse_day(hass)
    response = await client.get(url(hass, EIGHT, EIGHT_ONE))
    assert response.status == HTTPStatus.OK


async def test_recordings_of_a_camera_that_missed_refreshes(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    init_integration: MockConfigEntry,
) -> None:
    """Test that a camera whose refreshes failed serves its recordings nonetheless.

    Nothing tells that another device answers in its place, and the media
    service may answer while the control channel does not.
    """
    client = await hass_client()
    (coordinator,) = init_integration.runtime_data.coordinators.values()
    with missed_refresh(coordinator):
        for _ in range(2):
            await coordinator.async_refresh()
    assert not coordinator.last_update_success

    await browse_day(hass)
    response = await client.get(url(hass, EIGHT, EIGHT_ONE))
    assert response.status == HTTPStatus.OK


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_another_hub_at_the_address(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    init_integration: MockConfigEntry,
    media_wire: MediaWire,
    fake_device: FakeDevice,
) -> None:
    """Test that a camera gives no recording while another hub answers for its own.

    The hub is the device reached directly, so that its refreshes tell what
    the media service of the cameras paired with it would be asked for.
    """
    coordinators = init_integration.runtime_data.coordinators
    camera = coordinators[HUB_CAMERA_ID]
    device = dr.async_get(hass).async_get(camera.device_id or "")
    assert device is not None
    client = await hass_client()
    address = url(hass, EIGHT, EIGHT_ONE, "jpg", device_id=device.id)

    with fake_device.displaced():
        await coordinators[init_integration.data[CONF_DEVICE_ID]].async_refresh()
        response = await client.get(address)
        with pytest.raises(BrowseError) as raised:
            await browse_day(hass, device.id)
    assert response.status == HTTPStatus.SERVICE_UNAVAILABLE
    assert raised.value.translation_key == "unexpected_device"
    assert media_requests(media_wire) == []


@pytest.mark.parametrize(
    ("mode", "timeout", "message"),
    [
        ("fail", 600, "exit code 1: synthetic remux failure"),
        ("hang", 1, "no result within"),
    ],
)
async def test_conversion_failure(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    mode: str,
    timeout: int,
    message: str,
) -> None:
    """Test that a conversion that fails or takes too long gives 500 and leaves nothing behind."""
    monkeypatch.setenv("FAKE_FFMPEG_MODE", mode)
    with patch.object(media_view, "_CONVERSION_TIMEOUT", timeout):
        response = await (await hass_client()).get(url(hass, EIGHT, EIGHT_ONE))
    assert response.status == HTTPStatus.INTERNAL_SERVER_ERROR
    assert "Could not convert a recording of Living room camera" in caplog.text
    assert message in caplog.text
    assert list(cache(hass, ENTRY_ID).iterdir()) == []


def age(path: Path, days: float, size: int | None = None) -> Path:
    """Create a file or set the age of a path, in days before now."""
    if size is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(bytes(size))
    os.utime(path, (stamp := time.time() - days * 86400, stamp))
    return path


async def test_cache_cleaning(
    hass: HomeAssistant, hass_client: ClientSessionGenerator
) -> None:
    """Test that old files and work folders go, then the least recently used beyond the size."""
    folder = cache(hass, ENTRY_ID)
    expired = age(folder / "expired.mp4", 4, 10)
    oldest = age(folder / "oldest.mp4", 2, 300)
    recent = age(folder / "recent.mp4", 1, 200)
    other = age(cache(hass, "01KOTHERENTRY") / "other.mp4", 0.5, 250)
    (stale := folder / ".stale").mkdir()
    age(stale, 4)
    (fresh := folder / ".fresh").mkdir()
    cache(hass, "stray").write_bytes(b"")
    with patch.object(media_view, "_CACHE_MAX_SIZE", 600):
        response = await (await hass_client()).get(url(hass, EIGHT, EIGHT_ONE, "jpg"))
    assert response.status == HTTPStatus.OK
    assert not expired.exists()
    assert not stale.exists()
    assert not oldest.exists()
    assert recent.exists()
    assert other.exists()
    assert fresh.exists()
    with patch.object(media_view, "_CACHE_MAX_SIZE", 1):
        response = await (await hass_client()).get(url(hass, TEN, TEN_FIVE, "jpg"))
    assert response.status == HTTPStatus.OK
    assert sorted(path.name for path in folder.iterdir()) == [
        ".fresh",
        f"{camera_id(hass)}-{TEN}-{TEN_FIVE}.jpg",
    ]
    assert not other.exists()


async def test_clean_without_cache(tmp_path: Path) -> None:
    """Test that cleaning a cache that does not exist does nothing."""
    media_view._clean(tmp_path / "missing", tmp_path / "missing" / "file")
    assert not (tmp_path / "missing").exists()


def test_device_state_keyword_only() -> None:
    """Test that the turns of a device keep no instance dictionary and take no positions."""
    state = media_view._DeviceState()
    assert not hasattr(state, "__dict__")
    assert all(item.kw_only for item in fields(state))
    with pytest.raises(TypeError):
        type(state)(*(getattr(state, item.name) for item in fields(state)))


async def test_remove_recordings(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    init_integration: MockConfigEntry,
    fake_device: FakeDevice,
) -> None:
    """Test that the cache of a config entry is deleted, and the device asked again.

    A recording the device no longer lists is then not found.
    """
    client = await hass_client()
    for extension in ("jpg", "mp4"):
        response = await client.get(url(hass, EIGHT, EIGHT_ONE, extension))
        assert response.status == HTTPStatus.OK
    assert cache(hass, ENTRY_ID).exists()

    await async_remove_recordings(hass, init_integration)
    assert not cache(hass, ENTRY_ID).exists()

    searches = len(fake_device.requests("searchVideoOfDay"))
    fake_device.set(
        "searchVideoOfDay",
        {"playback": {"search_video_results": [video(NINE, NINE_TEN, vedio_type=1)]}},
    )
    response = await client.get(url(hass, EIGHT, EIGHT_ONE))
    assert response.status == HTTPStatus.NOT_FOUND
    assert len(fake_device.requests("searchVideoOfDay")) == searches + 1


async def test_browse_after_unload(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test that a listing that waits for the device while its entry unloads is refused.

    It gives the translated error of the media service closed meanwhile.
    """
    await browse_day(hass)
    state = await device_state(hass)
    async with state.lock:
        listing = asyncio.create_task(browse_day(hass))
        await wait_for(lambda: state.urgent == 1)
        assert await hass.config_entries.async_unload(init_integration.entry_id)
    with pytest.raises(BrowseError) as raised:
        await listing
    assert raised.value.translation_domain == DOMAIN
    assert raised.value.translation_key == "media_closed"


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_camera_taken_by_its_own_entry_meanwhile(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    fake_device: FakeDevice,
    init_integration: MockConfigEntry,
    media_wire: MediaWire,
) -> None:
    """Test the requests that wait for a camera while its own entry takes it over.

    The hub let the camera go when their turn comes: a download gives 503 and
    a listing its translated error, and neither opens a session through the
    hub.
    """
    fake_device.children[HUB_CAMERA_ID].set("getClockStatus", device_clock())
    camera = init_integration.runtime_data.coordinators[HUB_CAMERA_ID]
    assert (device_id := camera.device_id) is not None
    own = await async_add_own_entry(
        hass, aioclient_mock, fake_device, HUB_CAMERA_ID, reachable=True
    )
    client = await hass_client()
    state = await device_state(hass, HUB_CAMERA_ID)
    async with state.lock:
        download = asyncio.create_task(
            client.get(url(hass, EIGHT, EIGHT_ONE, device_id=device_id))
        )
        listing = asyncio.create_task(browse_day(hass, device_id))
        await wait_for(lambda: state.urgent == 2)
        assert await hass.config_entries.async_setup(own.entry.entry_id)
        await hass.async_block_till_done()
        assert not camera.kept
    assert (await download).status == HTTPStatus.SERVICE_UNAVAILABLE
    with pytest.raises(BrowseError) as raised:
        await listing
    assert raised.value.translation_domain == DOMAIN
    assert raised.value.translation_key == "request_failed"
    assert media_wire.dials == []


async def test_located_by_registry_id(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    init_integration: MockConfigEntry,
) -> None:
    """Test that a recording device is found by the registry id its coordinator keeps.

    The id names the device whatever identifiers its registry device
    carries, and a device of the domain that belongs to another entry names
    nothing under the entry.
    """
    device_id = camera_id(hass)
    runtime = init_integration.runtime_data
    located = (init_integration, runtime.coordinators[runtime.device.info.device_id])
    assert media_view.locate_device(hass, ENTRY_ID, device_id) == located

    device_registry.async_update_device(
        device_id, new_identifiers={(DOMAIN, OTHER_IDENTIFIER)}
    )
    assert media_view.locate_device(hass, ENTRY_ID, device_id) == located

    other = MockConfigEntry(
        domain=DOMAIN,
        entry_id=OTHER_ENTRY_ID,
    )
    other.add_to_hass(hass)
    foreign = device_registry.async_get_or_create(
        config_entry_id=other.entry_id, identifiers={(DOMAIN, FOREIGN_IDENTIFIER)}
    )
    assert media_view.locate_device(hass, ENTRY_ID, foreign.id) is None
    assert media_view.locate_device(hass, other.entry_id, foreign.id) is None


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
async def test_held_camera_not_located(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    fake_device: FakeDevice,
    init_integration: MockConfigEntry,
) -> None:
    """Test that a hub never serves a camera another entry owns.

    Once the entry of its own of the camera is set up, the relays of the
    hub keep a coordinator of the camera that reads nothing, and the
    registry id of the device names the camera under the entry of its own
    only. That stays so while the device goes back to the hub, as when the
    entry of its own is removed, until the hub replaces that coordinator.
    """
    own = await async_add_own_entry(
        hass, aioclient_mock, fake_device, HUB_CAMERA_ID, reachable=True
    )
    await hass.config_entries.async_setup(own.entry.entry_id)
    # The relay that sees the owner change lets the coordinator of the hub
    # go, and the next one gives the camera its held coordinator.
    for _ in range(2):
        await advance(hass, freezer)
    held = init_integration.runtime_data.coordinators[HUB_CAMERA_ID]
    runtime = own.entry.runtime_data
    root = runtime.coordinators[runtime.device.info.device_id]
    assert held.held
    assert media_view.has_recordings(held.device.info)
    assert (device_id := held.device_id) is not None
    assert media_view.locate_device(hass, ENTRY_ID, device_id) is None
    assert media_view.locate_device(hass, own.entry.entry_id, device_id) == (
        own.entry,
        root,
    )

    device_registry.async_update_device(device_id, new_config_entry_id=ENTRY_ID)

    assert media_view.locate_device(hass, ENTRY_ID, device_id) is None
    assert media_view.locate_device(hass, own.entry.entry_id, device_id) is None


@pytest.mark.parametrize(
    ("code", "message"),
    [(1, f"exit code 1: {'x' * (media_view._ERROR_TAIL - 3)}end"), (0, None)],
)
async def test_run_error_output(code: int, message: str | None) -> None:
    """Test that only the end of the error output of a process is kept, read as it comes."""
    command = [
        sys.executable,
        "-c",
        f"import sys; sys.stderr.write('x' * 3_000_000 + 'end'); sys.exit({code})",
    ]
    assert await media_view._async_run(command) == message


@pytest.mark.parametrize(
    ("codec", "rate"),
    [(TapoKasaAudioCodec.ALAW, 8000), (TapoKasaAudioCodec.MULAW, 16000)],
)
async def test_audio_rate_by_codec(
    init_integration: MockConfigEntry, codec: TapoKasaAudioCodec, rate: int
) -> None:
    """Test that a device that gives no sampling rate records at the usual rate of the codec."""
    info = init_integration.runtime_data.coordinators[CAMERA_ID].data.info
    assert media_view._audio_rate(TapoKasaSnapshot(info=info, values={}), codec) == rate


@pytest.mark.parametrize(("lifetime", "searches"), [(60, 1), (0, 3)])
async def test_thumbnails_reuse_listing(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_device: FakeDevice,
    lifetime: int,
    searches: int,
) -> None:
    """Test that thumbnails reuse a recent listing of their day, a recording searches it again."""
    client = await hass_client()
    with patch.object(media_view, "_LISTING_LIFETIME", lifetime):
        await browse_day(hass)
        for start, end in ((EIGHT, EIGHT_ONE), (TEN, TEN_FIVE)):
            response = await client.get(url(hass, start, end, "jpg"))
            assert response.status == HTTPStatus.OK
        assert len(fake_device.requests("searchVideoOfDay")) == searches
        assert (await client.get(url(hass, EIGHT, EIGHT_ONE))).status == HTTPStatus.OK
    assert len(fake_device.requests("searchVideoOfDay")) == searches + 1


async def test_thumbnail_after_failed_search(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, fake_device: FakeDevice
) -> None:
    """Test that a search that fails leaves no listing behind for the thumbnails."""
    await browse_day(hass)
    answer = fake_device.responses["searchVideoOfDay"]
    fake_device.set("searchVideoOfDay", NO_CARD)
    client = await hass_client()
    assert (
        await client.get(url(hass, NINE, NINE_TEN))
    ).status == HTTPStatus.BAD_GATEWAY
    fake_device.set("searchVideoOfDay", answer)
    assert (
        await client.get(url(hass, EIGHT, EIGHT_ONE, "jpg"))
    ).status == HTTPStatus.OK
    assert len(fake_device.requests("searchVideoOfDay")) == 3


async def test_listing_waits_for_download(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    media_wire: MediaWire,
    fake_device: FakeDevice,
) -> None:
    """Test that the media source searches a device only once its download is over."""
    media_wire.scripts["download"] = paused_script(release := asyncio.Event())
    recording = asyncio.create_task(
        (await hass_client()).get(url(hass, EIGHT, EIGHT_ONE))
    )
    await wait_for(lambda: bool(media_requests(media_wire)))
    listing = asyncio.create_task(browse_day(hass))
    state = await device_state(hass)
    await wait_for(lambda: state.urgent == 2)
    assert not listing.done()
    assert len(fake_device.requests("searchVideoOfDay")) == 1
    release.set()
    assert (await recording).status == HTTPStatus.OK
    await listing
    assert len(fake_device.requests("searchVideoOfDay")) == 2


async def test_unload_during_download(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    init_integration: MockConfigEntry,
    media_wire: MediaWire,
) -> None:
    """Test that unloading the entry stops a download, its request gets 503 and nothing stays."""
    media_wire.scripts["download"] = paused_script(asyncio.Event())
    recording = asyncio.create_task(
        (await hass_client()).get(url(hass, EIGHT, EIGHT_ONE))
    )
    await wait_for(lambda: bool(media_requests(media_wire)))
    assert await hass.config_entries.async_unload(init_integration.entry_id)
    assert (await recording).status == HTTPStatus.SERVICE_UNAVAILABLE
    assert list(cache(hass, ENTRY_ID).iterdir()) == []


@pytest.mark.parametrize(
    ("extension", "converting"), [("mp4", False), ("mp4", True), ("jpg", False)]
)
@pytest.mark.parametrize("erased", [True, False])
async def test_erased_during_production(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    media_wire: MediaWire,
    monkeypatch: pytest.MonkeyPatch,
    ffmpeg_log: Path,
    extension: str,
    converting: bool,
    erased: bool,
) -> None:
    """Test a file whose recording is erased while it is downloaded or converted.

    The file is neither served nor kept, unless the recordings erased are
    those of another device. A request made after the erase is served what the
    device still lists.
    """
    client, file = await hass_client(), url(hass, EIGHT, EIGHT_ONE, extension)
    if converting:
        monkeypatch.setenv("FAKE_FFMPEG_MODE", "held")
    else:
        media_wire.scripts["download"] = (
            slow_script if extension == "jpg" else paused_script
        )(release := asyncio.Event())
    request = asyncio.create_task(client.get(file))
    await wait_for(
        Path(f"{ffmpeg_log}.pid").exists
        if converting
        else lambda: bool(media_requests(media_wire))
    )

    await async_erase_recordings(hass, [camera_id(hass) if erased else "other", None])
    if converting:
        Path(f"{ffmpeg_log}.go").touch()
    else:
        release.set()

    assert (await request).status == (HTTPStatus.NOT_FOUND if erased else HTTPStatus.OK)
    assert folder_empty(cache(hass, ENTRY_ID)) is erased
    assert (await client.get(file)).status == HTTPStatus.OK
    assert not folder_empty(cache(hass, ENTRY_ID))


@pytest.mark.parametrize("extension", ["mp4", "jpg"])
async def test_erased_during_the_search(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_device: FakeDevice,
    extension: str,
) -> None:
    """Test a file whose recording is erased while the device searches its day.

    The list of the day may have been read before the erase: what the device
    then gives of the recording is neither served nor kept.
    """
    release = fake_device.gate("searchVideoOfDay")
    request = asyncio.create_task(
        (await hass_client()).get(url(hass, EIGHT, EIGHT_ONE, extension))
    )
    await wait_for(lambda: bool(fake_device.held))
    await async_erase_recordings(hass, [camera_id(hass)])
    release.set()
    assert (await request).status == HTTPStatus.NOT_FOUND
    assert folder_empty(cache(hass, ENTRY_ID))


async def test_cancelled_request(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    ffmpeg_log: Path,
) -> None:
    """Test that cancelling a request stops its conversion and leaves nothing behind."""
    monkeypatch.setenv("FAKE_FFMPEG_MODE", "hang")
    pid_file = Path(f"{ffmpeg_log}.pid")
    request = asyncio.create_task(
        TapoKasaRecordingView(hass).get(
            make_mocked_request("GET", url(hass, EIGHT, EIGHT_ONE)),
            ENTRY_ID,
            camera_id(hass),
            "20260310",
            str(EIGHT),
            str(EIGHT_ONE),
            "mp4",
        )
    )
    await wait_for(pid_file.exists)
    await asyncio.sleep(0.1)
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request
    # The production ends on its own once cancelled, as a background task of
    # the entry, which async_block_till_done does not wait for.
    pid = int(pid_file.read_text())
    await wait_for(partial(process_gone, pid))
    await wait_for(partial(folder_empty, cache(hass, ENTRY_ID)))


async def test_ffmpeg_missing(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that a remuxer that cannot be started gives 500 and a warning."""
    (tmp_path / "bin" / "ffmpeg").unlink()
    response = await (await hass_client()).get(url(hass, EIGHT, EIGHT_ONE))
    assert response.status == HTTPStatus.INTERNAL_SERVER_ERROR
    assert "cannot start ffmpeg: No such file or directory" in caplog.text
    assert list(cache(hass, ENTRY_ID).iterdir()) == []
