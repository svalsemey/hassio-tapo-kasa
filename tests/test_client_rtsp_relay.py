"""Tests for the local server that gives the streams of a device to the players.

The relay runs with all that is behind it, from the simulated camera of
wire_rtsp to the simulated player of the same module, in memory and under a
clock of the event loop that only moves by hand. A stage holds the camera, the
relay, the server that stands for the one of the event loop, and the tasks. At
the end of each test nothing may be left of what the relay did, whatever the
test did to it.

A program that connects is not trusted: one part of the tests sends what no
player would, up to random requests in a random order.

The last tests listen on real ports: there the program is FFmpeg, opened with
the options the stream integration of Home Assistant gives it, then that
integration itself.
"""

import asyncio
from collections.abc import AsyncGenerator, Callable, Coroutine, Iterator
import gc
from itertools import islice, pairwise
import logging
import re
from typing import Any, Final, override
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

import av
from custom_components.tapo_kasa.client import rtsp_player
from custom_components.tapo_kasa.client.errors import (
    TapoKasaAuthError,
    TapoKasaError,
    TapoKasaRefusedError,
    TapoKasaStreamBusyError,
    TapoKasaStreamLockedError,
    TapoKasaTimeoutError,
)
from custom_components.tapo_kasa.client.models import TapoKasaCredentials
from custom_components.tapo_kasa.client.rtsp_feed import TapoKasaRtspFeed
from custom_components.tapo_kasa.client.rtsp_player import send
from custom_components.tapo_kasa.client.rtsp_relay import (
    TapoKasaRelay,
    TapoKasaRelayOutlet,
    TapoKasaRelayState,
)
from custom_components.tapo_kasa.client.stream import TapoKasaStream
from hypothesis import given, strategies as st
import numpy as np
import pytest

from homeassistant.components.camera import DynamicStreamSettings
from homeassistant.components.stream import (
    CONF_RTSP_TRANSPORT,
    HLS_PROVIDER,
    Stream,
    create_stream,
)
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from .loop_clock import LoopClock, stopped_clock
from .wire_rtsp import (
    FIRST_TIME,
    SOUND_RATE,
    TIME_STEP,
    VIDEO_RATE,
    FakeMessage,
    FakeRtspCamera,
    FakeRtspReader,
    async_settle,
    async_until,
    connect_in_memory,
    encode_film,
)

LIVE: Final = TapoKasaRelayOutlet.LIVE
SEGMENTS: Final = TapoKasaRelayOutlet.SEGMENTS
HD: Final = TapoKasaStream.HD
SD: Final = TapoKasaStream.SD

# Address and account of the simulated camera.
HOST: Final = "192.0.2.40"
ACCOUNT: Final = TapoKasaCredentials(
    username="camera-viewer", password="synthetic@camera-password"
)

# Port the server of the event loop is given.
PORT: Final = 40404

# Seconds a connection has to begin to play, seconds a description is waited
# for, and seconds from one empty report to the next.
PATIENCE: Final = 20
DESCRIPTION: Final = 4
REPORT_PAUSE: Final = 2

# Connections at once without the key, and most bytes each may send.
STRANGERS: Final = 32
MAX_SAID: Final = 8 * 2**10

# Seconds a session outlives its last reader.
LINGER: Final = 10

# Most bytes a player may leave unread.
UNREAD_LIMIT: Final = 32 * 2**20

# Channels of the pictures, of their reports and of the sound.
PICTURES: Final = 0
REPORTS: Final = 1
SOUND: Final = 2

# Report of a receiver that receives nothing.
EMPTY_REPORT: Final = bytes.fromhex("80c9000100000000")

# Ticks from one picture of the camera to the next, and time of the first one
# of the first session.
STEP: Final = VIDEO_RATE // 25
START: Final = FIRST_TIME + TIME_STEP

# Packets of a key picture of the camera.
KEY: Final = 5

# Requests of the opening of a session with the camera.
OPEN: Final = ["DESCRIBE", "DESCRIBE", "SETUP", "SETUP", "PLAY"]
TEARDOWN: Final = "TEARDOWN"

# Shortest segment of the stream integration, in seconds, and the dates of the
# copies made for it, in seconds from the second one, the key picture last.
SEGMENT: Final = 5.9
LEAD_IN: Final = [
    *(-0.04, 0, 0.95, 1.9, 2.85, 3.8, 4.75, 5.7, 5.8, 5.82, 5.84, 5.86, 5.88, 5.9),
    *(6.85, 7.8, 8.75),
]

# Transport a player asks for.
TCP: Final = "RTP/AVP/TCP;unicast;interleaved=0-1"


class Server:
    """Server of the event loop, whose connections are in memory."""

    def __init__(self, factory: Callable[[], asyncio.Protocol]) -> None:
        """Serve every connection with a protocol of the factory."""
        self._factory = factory
        self.sockets = [Mock(getsockname=lambda: ("127.0.0.1", PORT))]
        self.protocols: list[Any] = []
        self.closed = False

    def accept(self) -> asyncio.Protocol:
        """Return what serves the next connection."""
        assert not self.closed
        self.protocols.append(protocol := self._factory())
        return protocol

    def close(self) -> None:
        """Accept nobody any more."""
        self.closed = True

    def abort_clients(self) -> None:
        """Cut every connection."""
        for protocol in self.protocols:
            protocol.transport.abort()

    @property
    def open(self) -> list[bool]:
        """Tell which connections are open, in the order they came."""
        return [not protocol.transport.is_closing() for protocol in self.protocols]


class Program(asyncio.Protocol):
    """Program that connects, says anything and keeps all it receives."""

    transport: asyncio.Transport

    def __init__(self) -> None:
        """Begin without a word."""
        self.received = bytearray()

    @override
    def data_received(self, data: bytes) -> None:
        """Keep what arrives."""
        self.received += data

    def ask(self, *requests: str) -> None:
        """Send requests, numbered from 1, all at once."""
        self.transport.write(
            "".join(
                f"{request} RTSP/1.0\r\nCSeq: {number}\r\nTransport: {TCP}\r\n\r\n"
                for number, request in enumerate(requests, 1)
            ).encode("latin-1")
        )

    @property
    def answers(self) -> list[tuple[int, int]]:
        """Return the number and the status of each answer, in their order."""
        return [
            (int(number), int(status))
            for status, number in re.findall(
                rb"RTSP/1\.0 (\d+) [^\r]+\r\nCSeq: (\d+)", self.received
            )
        ]


class Stage:
    """Camera, relay and all that runs between them."""

    def __init__(
        self, clock: LoopClock, camera: FakeRtspCamera, *, eager: bool = True
    ) -> None:
        """Prepare the relay of a camera."""
        self.clock = clock
        self.camera = camera
        self._eager = eager
        self.tasks: list[asyncio.Task[None]] = []
        self.troubles: list[tuple[TapoKasaStream, TapoKasaError | None]] = []
        self.failures: list[dict[str, Any]] = []
        self.server: Server
        self.relay = TapoKasaRelay(
            HOST,
            ACCOUNT,
            spawn=self._spawn,
            on_trouble=lambda *told: self.troubles.append(told),
        )

    def _spawn(self, work: Coroutine[Any, Any, None], name: str) -> asyncio.Task[None]:
        """Run a task of the relay, which may begin before it is returned."""
        self.tasks.append(
            task := asyncio.Task(
                work,
                loop=asyncio.get_running_loop(),
                name=name,
                eager_start=self._eager,
            )
        )
        return task

    async def async_listen(
        self, factory: Callable[[], asyncio.Protocol], host: str, port: int
    ) -> Server:
        """Listen in memory, on no other address than the one of this machine."""
        assert (host, port) == ("127.0.0.1", 0)
        self.server = Server(factory)
        return self.server

    def reader(self) -> FakeRtspReader:
        """Return a player that is still to connect."""
        return FakeRtspReader(self.server.accept)

    def program(self) -> Program:
        """Return a program that is connected."""
        program = Program()
        program.transport = connect_in_memory(program, self.server.accept())
        return program

    async def async_connect(self) -> FakeRtspReader:
        """Return a program that is connected and says nothing."""
        await (reader := self.reader()).async_connect("")
        await async_settle()
        return reader

    async def async_open(
        self, outlet: TapoKasaRelayOutlet = LIVE, stream: TapoKasaStream = HD
    ) -> FakeRtspReader:
        """Return a player that plays a stream, with what it got at once."""
        reader = self.reader()
        assert await reader.async_open(self.relay.address(stream, outlet)) == 200
        await async_settle()
        return reader

    async def async_send(self, pictures: int = 1) -> None:
        """Have the camera send pictures and let them arrive."""
        self.camera.send(pictures)
        await async_settle()

    async def async_play(self, seconds: int) -> None:
        """Let time pass while the camera sends a picture every second."""
        for _ in range(seconds):
            await self.clock.async_pass(1)
            await self.async_send()

    @property
    def readers(self) -> int:
        """Return how many players read the first stream."""
        return self.relay.states()[HD].readers

    @property
    def running(self) -> list[str]:
        """Return the names of the tasks that are not over."""
        return [task.get_name() for task in self.tasks if not task.done()]

    @property
    def methods(self) -> list[str]:
        """Return the methods of the requests the camera received."""
        return [request.method for request in self.camera.requests]

    def assert_idle(self) -> None:
        """Check that nothing is open, running nor planned."""
        assert not self.camera.opened
        assert not any(self.server.open)
        assert not self.relay.strangers
        assert not self.clock.timers
        assert not self.running


@pytest.fixture(name="camera")
def camera_fixture() -> FakeRtspCamera:
    """Return a camera without any defect, whose options a test changes."""
    return FakeRtspCamera()


@pytest.fixture(name="eager", params=[True, False], ids=["eager", "lazy"])
def eager_fixture(request: pytest.FixtureRequest) -> bool:
    """Tell whether a task begins before it is returned: the owner decides."""
    return bool(request.param)


@pytest.fixture(name="stage")
async def stage_fixture(camera: FakeRtspCamera, eager: bool) -> AsyncGenerator[Stage]:
    """Return the relay of the camera; nothing of it may outlive its end."""
    loop = asyncio.get_running_loop()
    with stopped_clock() as clock:
        stage = Stage(clock, camera, eager=eager)
        loop.set_exception_handler(lambda _, context: stage.failures.append(context))
        with (
            patch.object(loop, "create_connection", camera.async_connect),
            patch.object(loop, "create_server", stage.async_listen),
        ):
            await stage.relay.async_start()
            yield stage
            stage.relay.close()
            await async_settle()
        stage.assert_idle()
        assert stage.server.closed
        assert stage.failures == []
        assert asyncio.all_tasks() == {asyncio.current_task()}


def _times(reader: FakeRtspReader) -> list[int]:
    """Return the time of each picture a player got, in ticks from the first one."""
    return [picture.time - START for picture in reader.pictures()]


def _steps(numbers: list[int], span: int) -> set[int]:
    """Return the steps between numbers that wrap around."""
    return {(after - before) % span for before, after in pairwise(numbers)}


def _lead(reader: FakeRtspReader) -> list[float]:
    """Return the dates of the first pictures, by those of the lead-in.

    The last one is the picture the copies are made from.
    """
    pictures = reader.pictures()[: len(LEAD_IN)]
    return [
        round(LEAD_IN[-1] - (pictures[-1].time - picture.time) / VIDEO_RATE, 3)
        for picture in pictures
    ]


def _raw(message: FakeMessage) -> tuple[str, tuple[tuple[str, str], ...], bytes]:
    """Return all there is in an answer."""
    return message.start, tuple(message.fields.items()), message.body


async def test_addresses(stage: Stage, camera: FakeRtspCamera) -> None:
    """Test that an address leads to this machine and names no account."""
    addresses = [
        stage.relay.address(stream, outlet)
        for stream in (HD, TapoKasaStream.SECOND_SD)
        for outlet in TapoKasaRelayOutlet
    ]
    assert (
        key := re.fullmatch(
            rf"rtsp://127\.0\.0\.1:{PORT}/live/stream1\?auth=([\w-]{{32}})",
            addresses[0],
        )
    )
    assert addresses == [
        f"rtsp://127.0.0.1:{PORT}/{place}?auth={key[1]}"
        for place in (
            "live/stream1",
            "segments/stream1",
            "live/stream7",
            "segments/stream7",
        )
    ]
    assert stage.relay.address(HD, LIVE) == addresses[0]
    other = Stage(stage.clock, camera)
    await other.relay.async_start()
    assert key[1] not in other.relay.address(HD, LIVE)
    other.relay.close()

    # Neither the start nor an address calls the camera.
    await stage.clock.async_pass(60)
    assert (camera.dials, stage.tasks, stage.relay.states()) == ([], [], {})


async def test_one_session_for_all(stage: Stage, camera: FakeRtspCamera) -> None:
    """Test that both addresses are served out of one session with the camera."""
    camera.limit = 1
    live, segments = await stage.async_open(LIVE), await stage.async_open(SEGMENTS)
    await stage.async_send(15)

    assert [(track.kind, track.codec) for track in live.tracks] == [
        ("video", "H264"),
        ("audio", "PCMA"),
    ]
    assert [(track.kind, track.codec) for track in segments.tracks] == [
        ("video", "H264")
    ]
    assert len(live.pictures()) == len(segments.pictures()) == 15
    assert {channel for channel, _ in live.packets} == {PICTURES, REPORTS, SOUND}
    assert {channel for channel, _ in segments.packets} == {PICTURES}
    for reader, channel in ((live, PICTURES), (live, SOUND), (segments, PICTURES)):
        assert _steps(reader.numbers(channel), 2**16) == {1}

    assert camera.dials == [(HOST, 554)]
    assert (camera.connections, stage.methods) == (1, OPEN)
    assert {request.url.partition("/stream")[2][:1] for request in camera.requests} == {
        "1"
    }
    assert stage.relay.states() == {
        HD: TapoKasaRelayState(
            readers=2, sessions=1, codecs=("H264", "PCMA"), trouble=None
        )
    }


async def test_streams_are_apart(stage: Stage, camera: FakeRtspCamera) -> None:
    """Test that each stream has its own session, state and end."""
    readers = [await stage.async_open(stream=stream) for stream in (HD, SD)]
    await stage.async_send(3)
    assert {
        urlsplit(request.url).path.split("/")[1] for request in camera.requests
    } == {
        "stream1",
        "stream2",
    }
    assert [len(reader.pictures()) for reader in readers] == [3, 3]
    assert [*stage.relay.states()] == [HD, SD]

    stage.relay.hang_up(SD)
    await async_settle()
    await stage.async_send(3)
    assert [reader.ended.is_set() for reader in readers] == [False, True]
    assert [len(reader.pictures()) for reader in readers] == [6, 3]


@pytest.mark.parametrize("codec", ["H264", "H265"])
async def test_live_player_begins_with_the_present(
    stage: Stage, camera: FakeRtspCamera, codec: str
) -> None:
    """Test that a live player runs through the group kept, then goes on.

    The pictures it begins with are a hundred times closer to the latest one,
    which has its true time like all that follow.
    """
    camera.codec = codec
    first = await stage.async_open()
    await stage.async_send(8)
    second = await stage.async_open()
    assert _times(second) == [
        7 * STEP - (7 - place) * STEP // 100 for place in range(8)
    ]
    assert [picture.key for picture in second.pictures()] == [True, *[False] * 7]
    assert not second.times(SOUND)

    await stage.async_send(4)
    assert _times(second)[7:] == [place * STEP for place in range(7, 12)]
    assert _times(first)[1:] == [place * STEP for place in range(1, 12)]
    assert _steps(second.numbers(), 2**16) == {1}
    # The sound goes on from there, and none is missing.
    assert second.packets[-1][0] == SOUND
    assert second.numbers(SOUND) == first.numbers(SOUND)[-len(second.numbers(SOUND)) :]
    assert len(second.numbers(SOUND)) == 4 * 2


@pytest.mark.parametrize("outlet", TapoKasaRelayOutlet)
async def test_player_waits_for_a_whole_key_picture(
    stage: Stage, outlet: TapoKasaRelayOutlet
) -> None:
    """Test that a player that comes first gets nothing before the key picture.

    It is whole once the next picture begins. No sound comes before it, since a
    player counts the time of each track from its first packet.
    """
    reader = await stage.async_open(outlet)
    await stage.async_send()
    assert {channel for channel, _ in reader.packets} <= {REPORTS}
    await stage.async_send()
    assert len(reader.pictures()) == 2
    assert not reader.times(SOUND)
    await stage.async_send()
    assert _times(reader)[1:] == [STEP, 2 * STEP]


async def test_live_player_catches_up_in_pieces(
    stage: Stage, camera: FakeRtspCamera
) -> None:
    """Test that the pictures a live player begins with are not sent at once.

    What comes meanwhile waits behind them, except for the sound.
    """
    camera.key_size = 140_000
    await stage.async_open()
    await stage.async_send(3)
    reader = await stage.async_open()

    def _size() -> int:
        """Return the bytes of the pictures the player got so far."""
        return sum(
            len(packet) + 4 for channel, packet in reader.packets if channel == PICTURES
        )

    assert 50_000 <= _size() < 51_500
    await stage.async_send()
    assert 50_000 <= _size() < 51_500
    assert len(reader.times(SOUND)) == 2
    await stage.clock.async_pass(0.009)
    assert _size() < 51_500
    await stage.clock.async_pass(0.001)
    assert 100_000 <= _size() < 103_000
    await stage.clock.async_pass(0.01)
    assert _size() > 140_000

    # The group ends with its latest picture as the player came: the one that
    # waited behind has its true time.
    assert _times(reader) == [2 * STEP - 72, 2 * STEP - 36, 2 * STEP, 3 * STEP]
    await stage.async_send()
    assert _times(reader)[-1] == 4 * STEP
    assert _steps(reader.numbers(), 2**16) == {1}

    # The reports, the first of which came at once, go on from there.
    await stage.clock.async_pass(REPORT_PAUSE - 0.1)
    assert len(reader.times(REPORTS)) == 1
    await stage.clock.async_pass(0.1)
    assert len(reader.times(REPORTS)) == 2


@pytest.mark.parametrize("key_size", [3_000, 140_000])
async def test_picture_that_comes_in_two_reads(
    stage: Stage, camera: FakeRtspCamera, key_size: int
) -> None:
    """Test that a live player that comes amid a picture gets one time for it.

    The rest of the picture comes while the player still catches up, or later.
    """
    camera.key_size, camera.picture_size = key_size, 4_000
    await stage.async_open()
    await stage.async_send(3)
    (connection,) = camera.opened
    assert connection.viewer is not None
    picture = connection.viewer.picture()
    connection.transport.write(picture[: (first := 4 + int.from_bytes(picture[2:4]))])
    await async_settle()
    reader = await stage.async_open()
    connection.transport.write(picture[first:])
    await stage.clock.async_pass(1)

    assert reader.times()[-3:] == [START + 3 * STEP] * 3
    assert set(reader.times()[:-3]) == {
        START + 3 * STEP - place * STEP // 100 for place in (1, 2, 3)
    }


async def test_reports_hold_a_live_player(stage: Stage) -> None:
    """Test that a live player is told now and then that the stream goes on.

    The first report comes at once, and the next ones two seconds apart,
    whether the camera sends pictures or not.
    """
    live, segments = await stage.async_open(LIVE), await stage.async_open(SEGMENTS)
    for count in (1, 2, 3):
        assert live.packets == [(REPORTS, EMPTY_REPORT)] * count
        await stage.clock.async_pass(REPORT_PAUSE - 0.1)
        assert len(live.packets) == count
        await stage.clock.async_pass(0.1)

    await stage.async_send(2)
    live.packets.clear()
    await stage.async_play(REPORT_PAUSE - 1)
    assert not live.times(REPORTS)
    await stage.async_play(1 + 2 * REPORT_PAUSE)
    assert [packet for channel, packet in live.packets if channel == REPORTS] == [
        EMPTY_REPORT
    ] * 3
    assert not segments.times(REPORTS)


async def test_player_of_the_sound_alone(stage: Stage) -> None:
    """Test that a player may take the sound alone, whose reports go with it."""
    address = stage.relay.address(HD, LIVE)
    await (reader := stage.reader()).async_connect(address)
    await reader.async_request("DESCRIBE", address)
    answer = await reader.async_request("SETUP", f"{address}/1", Transport=TCP)
    # The channel is the one of the track, whichever was asked for.
    assert answer.fields["transport"] == "RTP/AVP/TCP;unicast;interleaved=2-3"
    assert (await reader.async_request("PLAY", address)).status == 200
    await async_settle()
    await stage.async_send(2)
    await stage.async_send(3)
    assert {channel for channel, _ in reader.packets} == {SOUND, SOUND + 1}
    assert len(reader.times(SOUND)) == 3 * 2
    assert _steps(reader.times(SOUND), 2**32) == {SOUND_RATE // 50}


async def test_segments_have_no_hole(stage: Stage, camera: FakeRtspCamera) -> None:
    """Test that the key pictures are dated early for the segments alone."""
    camera.rate = 10
    live, segments = await stage.async_open(LIVE), await stage.async_open(SEGMENTS)
    await stage.async_send(25)
    for reader, step in ((live, 9_000), (segments, 900)):
        assert {
            after.time - before.time
            for before, after in islice(pairwise(reader.pictures()), 1, None)
            if after.key
        } == {step}


@pytest.mark.parametrize("codec", ["H264", "H265"])
@pytest.mark.parametrize("sent", [0, 4])
async def test_lead_in(
    stage: Stage, camera: FakeRtspCamera, codec: str, sent: int
) -> None:
    """Test that a player of segments gets a whole segment with its first picture.

    So does one that comes before any picture. Everything arrives at once.
    """
    camera.codec = codec
    wait = Mock(return_value=SEGMENT)
    address = stage.relay.address(HD, SEGMENTS, wait=wait)
    await stage.async_open(LIVE)
    await stage.async_send(sent)
    assert await (reader := stage.reader()).async_open(address) == 200
    await async_settle()
    assert wait.call_count == bool(sent)
    await stage.async_send(2)
    wait.assert_called_once_with()

    pictures = reader.pictures()
    assert _lead(reader) == LEAD_IN
    assert len(pictures) == len(LEAD_IN) - 1 + sent + 2
    assert len({picture.units for picture in pictures[: len(LEAD_IN)]}) == 1
    assert _times(reader)[len(LEAD_IN) - 1 :] == [
        place * STEP for place in range(sent + 2)
    ]
    assert _steps(reader.numbers(), 2**16) == {1}


@pytest.mark.parametrize("outlet", TapoKasaRelayOutlet)
async def test_key_pictures_alone(
    stage: Stage, camera: FakeRtspCamera, outlet: TapoKasaRelayOutlet
) -> None:
    """Test that a camera that films key pictures alone is played as any other."""
    camera.group = 1
    reader = await stage.async_open(outlet)
    await stage.async_send(5)
    assert len(pictures := reader.pictures()) == 5
    assert all(picture.key for picture in pictures)
    assert _steps(reader.numbers(), 2**16) == {1}


async def test_no_lead_in(stage: Stage) -> None:
    """Test that a player of segments begins with the group when no copy is due."""
    await stage.async_open(LIVE)
    await stage.async_send(3)
    assert len((await stage.async_open(SEGMENTS)).pictures()) == 3
    # A recording asks for no copy, which its file would begin with.
    stage.relay.address(HD, SEGMENTS, wait=lambda: 0)
    reader = await stage.async_open(SEGMENTS)
    assert _times(reader) == [0, STEP, 2 * STEP]


async def test_latest_wait_stands(stage: Stage) -> None:
    """Test whose shortest segment counts: the latest given, until a hang up."""
    first, second = Mock(return_value=9.9), Mock(return_value=SEGMENT)
    stage.relay.address(HD, SEGMENTS, wait=first)
    stage.relay.address(HD, SEGMENTS, wait=second)
    stage.relay.address(SD, SEGMENTS, wait=first)
    # Other addresses of the stream leave it as it is, those of players that
    # are at work included.
    stage.relay.address(HD, LIVE)
    await stage.async_open(LIVE)
    await stage.async_send(2)
    assert _lead(await stage.async_open(SEGMENTS)) == LEAD_IN
    assert (first.call_count, second.call_count) == (0, 1)

    # It is asked again for each player.
    second.return_value = 0
    assert len((await stage.async_open(SEGMENTS)).pictures()) == 2

    second.return_value = SEGMENT
    stage.relay.hang_up(HD)
    await async_settle()
    await stage.async_open(LIVE)
    await stage.async_send(2)
    assert len((await stage.async_open(SEGMENTS)).pictures()) == 2
    assert second.call_count == 2


def _wrong(address: str) -> Iterator[str]:
    """Yield addresses that are close to a good one of the first stream."""
    place, _, key = address.partition("?auth=")
    root = place.removesuffix("/live/stream1")
    yield from (
        place,
        f"{place}?auth=",
        f"{address[:-1]}",
        f"{address}A",
        f"{address}/0",
        f"{place}?auth={key.swapcase()}",
        f"{place}?auth=\xe9{key[1:]}",
        f"{place}?key={key}",
        f"{root}/live/stream2?auth={key}",
        f"{root}/live/stream9?auth={key}",
        f"{root}/other/stream1?auth={key}",
        f"{root}/stream1?auth={key}",
        f"{place}/?auth={key}",
        f"stream1?auth={key}",
        f"?auth={key}",
        "rtsp://[::1/live/stream1?auth=",
        "*",
        "",
    )


async def test_wrong_address(stage: Stage, camera: FakeRtspCamera) -> None:
    """Test that a wrong address learns nothing, and calls nobody.

    The answer is the same whatever is wrong, a stream nobody asked for with
    the right key included, and ends the connection.
    """
    answers = set()
    for address in _wrong(stage.relay.address(HD, LIVE)):
        await (reader := stage.reader()).async_connect(address)
        answers.add(_raw(await reader.async_request("DESCRIBE", address)))
        await async_settle()
        assert reader.ended.is_set(), address
    assert answers == {("RTSP/1.0 404 Not Found", (("cseq", "1"),), b"")}
    assert (camera.dials, stage.tasks, stage.clock.timers) == ([], [], [])


async def test_requests_out_of_place(stage: Stage) -> None:
    """Test the answers to requests that come too soon, twice or for nothing."""
    address = stage.relay.address(HD, LIVE)
    await (reader := stage.reader()).async_connect(address)

    async def ask(method: str, url: str = address, **fields: str) -> FakeMessage:
        """Send a request over the same connection."""
        return await reader.async_request(method, url, **fields)

    methods = "OPTIONS, DESCRIBE, SETUP, PLAY, GET_PARAMETER, TEARDOWN"
    for method in ("OPTIONS", "GET_PARAMETER"):
        assert _raw(await ask(method, "*"))[0] == "RTSP/1.0 200 OK"
    assert (await ask("OPTIONS")).fields["public"] == methods
    not_valid = "RTSP/1.0 455 Method Not Valid in This State"
    assert (await ask("SETUP", f"{address}/0", Transport=TCP)).start == not_valid
    assert (await ask("PLAY")).start == not_valid
    for method in ("RECORD", "play", "RTSP/1.0"):
        assert (await ask(method)).start == "RTSP/1.0 501 Not Implemented"

    assert (await ask("DESCRIBE")).fields["content-type"] == "application/sdp"
    assert (await ask("DESCRIBE")).start == not_valid
    assert (await ask("PLAY")).start == not_valid
    session = (await ask("SETUP", f"{address}/0", Transport=TCP)).fields["session"]
    assert re.fullmatch(r"[0-9a-f]{16}", session)
    assert (await ask("PLAY")).fields["session"] == session
    await stage.async_send(3)
    # An order to play what plays already changes nothing.
    assert (await ask("PLAY")).status == 200
    await stage.async_send()
    assert _times(reader)[1:] == [STEP, 2 * STEP, 3 * STEP]
    assert len(reader.times(REPORTS)) == 1


@pytest.mark.parametrize(
    ("outlet", "place", "status"),
    [
        (LIVE, "{address}/0", 200),
        (LIVE, "{address}/1", 200),
        (LIVE, "{path}/0?{query}", 200),
        (LIVE, "{address}/2", 404),
        (LIVE, "{address}/00", 404),
        (LIVE, "{address}/\xb2", 404),
        (LIVE, "{address}", 404),
        (LIVE, "", 404),
        (SEGMENTS, "{address}/0", 200),
        (SEGMENTS, "{address}/1", 404),
    ],
)
async def test_tracks_of_an_address(
    stage: Stage, outlet: TapoKasaRelayOutlet, place: str, status: int
) -> None:
    """Test where the name of a track stands, and which ones an address has."""
    address = stage.relay.address(HD, outlet)
    path, _, query = address.partition("?")
    await (reader := stage.reader()).async_connect(address)
    await reader.async_request("DESCRIBE", address)
    answer = await reader.async_request(
        "SETUP",
        place.format(address=address, path=path, query=query),
        Transport=TCP,
    )
    assert answer.status == status
    # A track that was refused is none to play.
    played = await reader.async_request("PLAY", address)
    assert played.status == (200 if status == 200 else 455)


async def test_other_transports(stage: Stage, camera: FakeRtspCamera) -> None:
    """Test that a player that asks for UDP first goes on over its connection."""
    address = stage.relay.address(HD, LIVE)
    reader = stage.reader()
    assert await reader.async_open(address, transport="UDP") == 461
    answer = await reader.async_request("SETUP", f"{address}/0")
    assert answer.start == "RTSP/1.0 461 Unsupported Transport"
    assert not reader.ended.is_set()
    assert await reader.async_open(address) == 200
    await stage.async_send(3)
    assert len(reader.pictures()) == 3
    assert (len(stage.server.protocols), camera.connections) == (1, 1)


async def test_packets_of_a_player_are_dropped(stage: Stage) -> None:
    """Test that the reports a player sends disturb nothing."""
    reader = await stage.async_open()
    assert reader.transport is not None
    reader.transport.write(b"$\x01\x00\x08" + EMPTY_REPORT)
    await stage.async_send(3)
    assert len(reader.pictures()) == 3


@pytest.mark.parametrize("outlet", TapoKasaRelayOutlet)
async def test_player_that_takes_leave(
    stage: Stage, outlet: TapoKasaRelayOutlet
) -> None:
    """Test that a player leaves with a word, and the session a while later."""
    reader = await stage.async_open(outlet)
    await stage.async_send(3)
    answer = await reader.async_request("TEARDOWN", "*")
    assert answer.start == "RTSP/1.0 200 OK"
    await async_settle()
    assert reader.ended.is_set()
    assert stage.readers == 0
    await stage.async_play(LINGER - 1)
    await stage.clock.async_pass(0.9)
    assert TEARDOWN not in stage.methods
    await stage.clock.async_pass(0.1)
    assert stage.methods[-1] == TEARDOWN
    stage.assert_idle()


@pytest.mark.parametrize("back", [True, False])
async def test_player_that_takes_leave_without_reading(
    stage: Stage, back: bool
) -> None:
    """Test that a player has a while to read what it was sent before it left."""
    reader = await stage.async_open()
    await stage.async_send(3)
    assert reader.transport is not None
    reader.transport.pause_reading()
    await stage.async_send(3)
    leaving = asyncio.create_task(reader.async_request("TEARDOWN", "*"))
    await async_settle()
    assert stage.readers == 0
    # The camera goes on, and the player gets nothing more.
    unread = stage.server.protocols[0].transport.get_write_buffer_size()
    await stage.async_send(3)
    assert stage.server.protocols[0].transport.get_write_buffer_size() == unread

    await stage.clock.async_pass(PATIENCE - 0.1 if back else PATIENCE)
    reader.transport.resume_reading()
    await async_settle()
    assert reader.ended.is_set()
    assert len(reader.pictures()) == (6 if back else 3)
    if back:
        assert (await leaving).status == 200
    else:
        with pytest.raises(ConnectionResetError):
            await leaving


async def test_player_that_vanishes(stage: Stage) -> None:
    """Test that a connection cut without a word leaves nothing behind."""
    readers = [await stage.async_open(outlet) for outlet in TapoKasaRelayOutlet]
    await stage.async_send(3)
    for reader in readers:
        reader.close()
    await async_settle()
    assert stage.readers == 0
    await stage.clock.async_pass(LINGER)
    stage.assert_idle()


async def test_program_that_says_nothing(stage: Stage, camera: FakeRtspCamera) -> None:
    """Test that a connection has a limited time to begin to play.

    A player that has its description keeps the camera busy until then, and
    one that plays is not concerned.
    """
    silent, described = await stage.async_connect(), await stage.async_connect()
    player = await stage.async_open()
    address = stage.relay.address(HD, LIVE)
    await described.async_request("DESCRIBE", address)
    await described.async_request("SETUP", f"{address}/0", Transport=TCP)
    await stage.async_play(PATIENCE - 1)
    await stage.clock.async_pass(0.9)
    assert stage.server.open == [True, True, True]
    assert stage.readers == 2

    await stage.clock.async_pass(0.1)
    assert stage.server.open == [False, False, True]
    assert silent.ended.is_set()
    assert described.ended.is_set()
    assert stage.readers == 1
    await stage.async_play(2 * PATIENCE)
    assert not player.ended.is_set()
    assert camera.connections == 1


async def test_many_strangers(stage: Stage) -> None:
    """Test that the oldest connection without the key gives way to a new one."""
    player = await stage.async_open()
    strangers = [await stage.async_connect() for _ in range(STRANGERS)]
    assert all(stage.server.open)
    assert len(stage.relay.strangers) == STRANGERS

    # Several may come at once, and one that left makes room.
    for _ in range(3):
        await stage.reader().async_connect("")
    await async_settle()
    assert stage.server.open == [True, *[False] * 3, *[True] * STRANGERS]
    assert [stranger.ended.is_set() for stranger in strangers[:4]] == [
        *[True] * 3,
        False,
    ]
    strangers[-1].close()
    await async_settle()
    await stage.async_connect()
    assert not strangers[3].ended.is_set()
    assert len(stage.relay.strangers) == STRANGERS

    # A player that shows the key is no stranger, however many come after it.
    other = await stage.async_open()
    for _ in range(STRANGERS):
        await stage.async_connect()
    await stage.async_send(3)
    for reader in (player, other):
        assert len(reader.pictures()) == 3
    assert strangers[-2].ended.is_set()


@pytest.mark.parametrize("pieces", [1, 4])
async def test_stranger_that_says_too_much(stage: Stage, pieces: int) -> None:
    """Test that little is read of a program before it shows the key.

    The read that brings one byte too many is left alone as a whole. A player
    may say as much as it likes, even without reading the answers.
    """
    request = b"OPTIONS * RTSP/1.0\r\nCSeq: 1\r\n\r\n"
    words = (request * (MAX_SAID // len(request))).ljust(MAX_SAID)
    player, stranger = await stage.async_open(), stage.program()
    assert player.transport is not None
    player.transport.pause_reading()
    for transport in (player.transport, stranger.transport):
        for place in range(pieces):
            transport.write(words[place * MAX_SAID // pieces :][: MAX_SAID // pieces])
    await async_settle()
    assert stage.server.open == [True, True]
    assert len(stranger.answers) == MAX_SAID // len(request)

    for transport in (player.transport, stranger.transport):
        transport.write(b"\r\n\r\n")
    await async_settle()
    assert stage.server.open == [True, False]
    assert len(stranger.answers) == MAX_SAID // len(request)


async def test_player_that_is_too_slow(
    stage: Stage, camera: FakeRtspCamera, caplog: pytest.LogCaptureFixture
) -> None:
    """Test that a player far behind is hung up on, and the others go on.

    It comes back with the present. The line of the log names nobody.
    """
    caplog.set_level(logging.DEBUG, rtsp_player.__name__)
    camera.group, camera.key_size, camera.picture_size = 2, 3 * 2**20, 3 * 2**20
    slow, other = await stage.async_open(SEGMENTS), await stage.async_open(SEGMENTS)
    await stage.async_send(2)
    assert slow.transport is not None
    slow.transport.pause_reading()
    # Ten pictures are a little below the limit, and the next one crosses it.
    for _ in range(10):
        await stage.async_send()
    assert stage.server.open == [True, True]
    unread = stage.server.protocols[0].transport.get_write_buffer_size()
    assert UNREAD_LIMIT - camera.key_size < unread < UNREAD_LIMIT
    assert not caplog.records

    await stage.async_send(2)
    assert stage.server.open == [False, True]
    assert stage.readers == 1
    assert len(other.pictures()) == 14
    assert [record.getMessage() for record in caplog.records] == [
        "Live video cut for a program that leaves too much unread"
    ]


async def test_camera_faster_than_a_live_player(
    stage: Stage, camera: FakeRtspCamera, caplog: pytest.LogCaptureFixture
) -> None:
    """Test that what waits behind the first pictures of a live player is limited.

    The player reads all it is sent: what it is not sent yet is held back by
    the relay, which cuts it as if it had left that much unread.
    """
    caplog.set_level(logging.DEBUG, rtsp_player.__name__)
    camera.key_size = camera.picture_size = 2 * 2**20
    camera.group = 100
    live, other = await stage.async_open(LIVE), await stage.async_open(SEGMENTS)
    for _ in range(14):
        await stage.async_send()
        await stage.clock.async_pass(0.01)
    assert stage.server.open == [True, True]
    assert not caplog.records

    # The pictures alone are not 32 MB yet: what holds them counts as well.
    await stage.async_send()
    assert stage.server.open == [False, True]
    assert live.ended.is_set()
    assert len(other.pictures()) == 15
    assert {record.getMessage() for record in caplog.records} == {
        "Live video cut for a program that leaves too much unread"
    }


async def test_live_player_that_catches_up_slowly(
    stage: Stage, camera: FakeRtspCamera
) -> None:
    """Test that pictures count as held back until they are sent, and no longer."""
    camera.key_size, camera.picture_size, camera.group = 200_000, 50_000, 100
    with patch.object(rtsp_player, "_UNREAD_LIMIT", 400_000):
        reader = await stage.async_open()
        for _ in range(40):
            await stage.async_send()
            await stage.clock.async_pass(0.01)
        assert stage.server.open == [True]
    # Some wait to the end, so that all of them were held back in turn.
    assert len(reader.pictures()) < 40
    await stage.clock.async_pass(1)
    assert len(reader.pictures()) == 40


def test_unread_limits() -> None:
    """Test the very byte from which a connection is cut rather than written to."""
    for limits, limit in (((), UNREAD_LIMIT), ((5,), 5)):
        transport = Mock(spec=asyncio.Transport)
        transport.get_write_buffer_size.return_value = limit
        send(transport, b"pictures", *limits)
        transport.write.assert_called_once_with(b"pictures")
        transport.abort.assert_not_called()

        transport.get_write_buffer_size.return_value = limit + 1
        send(transport, b"pictures", *limits)
        transport.write.assert_called_once_with(b"pictures")
        transport.abort.assert_called_once_with()


async def test_camera_that_cannot_be_reached(
    stage: Stage, camera: FakeRtspCamera
) -> None:
    """Test that a player learns at once that the stream is not there."""
    camera.unreachable = ConnectionRefusedError()
    reader = stage.reader()
    assert await reader.async_open(stage.relay.address(HD, LIVE)) == 503
    await async_settle()
    assert reader.ended.is_set()
    assert isinstance(stage.relay.trouble(HD), TapoKasaRefusedError)
    assert stage.relay.trouble(SD) is None
    assert stage.relay.states() == {
        HD: TapoKasaRelayState(
            readers=0, sessions=1, codecs=(), trouble=stage.relay.trouble(HD)
        )
    }
    assert stage.troubles == []


async def test_slow_description(stage: Stage, camera: FakeRtspCamera) -> None:
    """Test that a description is waited for a few seconds only."""
    camera.slow = 3
    reader = stage.reader()
    opening = asyncio.create_task(reader.async_open(stage.relay.address(HD, LIVE)))
    await stage.clock.async_pass(DESCRIPTION - 0.1)
    assert not opening.done()
    await stage.clock.async_pass(0.1)
    assert await opening == 503
    await async_settle()
    assert reader.ended.is_set()


@pytest.mark.parametrize("connected", [True, False])
async def test_device_that_never_answers(
    stage: Stage, camera: FakeRtspCamera, connected: bool
) -> None:
    """Test that a silent device is told although each player gives up early.

    The players come back as those of the stream integration do, each time
    later, so that no session has one for long.
    """
    camera.slow = 1000

    async def _async_connect(*args: Any) -> Any:
        """Connect to the camera, or wait for a connection that never opens."""
        if connected:
            return await camera.async_connect(*args)
        return await asyncio.get_running_loop().create_future()

    with patch.object(asyncio.get_running_loop(), "create_connection", _async_connect):
        for pause, told in ((10, []), (20, [(HD, TapoKasaTimeoutError)])):
            opening = asyncio.create_task(
                stage.reader().async_open(stage.relay.address(HD, SEGMENTS))
            )
            await stage.clock.async_pass(DESCRIPTION)
            assert await opening == 503
            await stage.clock.async_pass(pause)
            assert isinstance(stage.relay.trouble(HD), TapoKasaTimeoutError)
            assert [
                (stream, type(trouble)) for stream, trouble in stage.troubles
            ] == told
    assert stage.relay.states()[HD].sessions == 2


async def test_requests_during_the_description(
    stage: Stage, camera: FakeRtspCamera
) -> None:
    """Test that the other requests do not wait for the description.

    They come too early all the same, a second description included.
    """
    camera.slow = 1
    address = stage.relay.address(HD, LIVE)
    program = stage.program()
    program.ask(
        f"DESCRIBE {address}",
        "OPTIONS *",
        f"SETUP {address}/0",
        f"DESCRIBE {address}",
        "PLAY *",
    )
    await async_settle()
    early = [(2, 200), (3, 455), (4, 455), (5, 455)]
    assert program.answers == early
    await stage.clock.async_pass(2)
    assert program.answers == [*early, (1, 200)]
    assert stage.readers == 1


async def test_requests_after_the_last_answer(stage: Stage) -> None:
    """Test that a connection being closed answers nothing more."""
    address = stage.relay.address(HD, LIVE)
    for last, status in (("DESCRIBE *", 404), (f"TEARDOWN {address}", 200)):
        program = stage.program()
        program.ask("OPTIONS *", last, *["OPTIONS *", f"DESCRIBE {address}"] * 5)
        await async_settle()
        assert program.answers == [(1, 200), (2, status)]
    assert not stage.tasks


async def test_refused_account(stage: Stage, camera: FakeRtspCamera) -> None:
    """Test that a refused account is told as such, without another login."""
    camera.password = "another password"
    for _ in range(2):
        reader = stage.reader()
        assert await reader.async_open(stage.relay.address(HD, LIVE)) == 401
        await async_settle()
        assert reader.ended.is_set()
    assert stage.methods == ["DESCRIBE", "DESCRIBE"]
    assert isinstance(stage.relay.trouble(HD), TapoKasaAuthError)
    assert [(stream, type(trouble)) for stream, trouble in stage.troubles] == [
        (HD, TapoKasaAuthError)
    ]


async def test_locked_camera(stage: Stage, camera: FakeRtspCamera) -> None:
    """Test that a locked camera is left alone until the owner ends the pauses.

    The lock one stream meets is told to whoever asks for another one.
    """
    camera.locked = True
    for stream in (HD, HD, SD, SD):
        reader = stage.reader()
        assert await reader.async_open(stage.relay.address(stream, LIVE)) == 503
        await async_settle()
        assert reader.ended.is_set()
        assert isinstance(stage.relay.trouble(stream), TapoKasaStreamLockedError)
    assert camera.connections == 1
    assert [(stream, type(trouble)) for stream, trouble in stage.troubles] == [
        (HD, TapoKasaStreamLockedError)
    ]

    camera.locked = False
    stage.relay.end_pauses()
    for stream in (HD, SD):
        reader = stage.reader()
        assert await reader.async_open(stage.relay.address(stream, LIVE)) == 200
    assert camera.connections == 3
    await stage.async_send()
    assert (stage.relay.trouble(HD), stage.relay.trouble(SD)) == (None, None)


async def test_streams_take_turns_with_a_locked_camera(
    stage: Stage, camera: FakeRtspCamera
) -> None:
    """Test that two streams asked for all the time share the pauses of a lock.

    Two series of calls, each with its own pauses, would leave the camera alone
    for less than either of them does.
    """
    camera.locked = True
    calls = [0]
    for streams in [(HD,)] * 12 + [(SD, HD)] * 108:
        for stream in streams:
            reader = stage.reader()
            assert await reader.async_open(stage.relay.address(stream, LIVE)) == 503
        calls.append(camera.connections)
        await stage.clock.async_pass(60)
    assert [
        minute
        for minute, (before, after) in enumerate(pairwise(calls))
        if after > before
    ] == [0, 5, 15, 20, 30, 50, 90]


async def test_lock_met_while_another_stream_plays(
    stage: Stage, camera: FakeRtspCamera
) -> None:
    """Test that a stream that plays takes readers whatever another one meets."""
    await stage.async_open(stream=SD)
    camera.locked = True
    reader = stage.reader()
    assert await reader.async_open(stage.relay.address(HD, LIVE)) == 503

    await stage.async_open(stream=SD)
    await stage.async_send()
    assert stage.relay.states()[SD].readers == 2
    assert stage.relay.trouble(SD) is None
    assert camera.connections == 2


async def test_refused_account_of_each_stream(
    stage: Stage, camera: FakeRtspCamera
) -> None:
    """Test that each stream has its own pause after a refusal, which the owner ends."""
    password, camera.password = camera.password, "another password"
    for stream in (HD, SD):
        reader = stage.reader()
        assert await reader.async_open(stage.relay.address(stream, LIVE)) == 401
    assert camera.connections == 2

    camera.password = password
    stage.relay.end_pauses()
    for stream in (HD, SD):
        reader = stage.reader()
        assert await reader.async_open(stage.relay.address(stream, LIVE)) == 200


@pytest.mark.parametrize("outlet", TapoKasaRelayOutlet)
async def test_player_held_by_a_full_camera(
    stage: Stage, camera: FakeRtspCamera, outlet: TapoKasaRelayOutlet
) -> None:
    """Test that a player waits for a place, without another call of its own."""
    camera.limit = 0
    stage.relay.address(HD, SEGMENTS, wait=lambda: SEGMENT)
    reader = await stage.async_open(outlet)
    await stage.clock.async_pass(17)
    assert isinstance(stage.relay.trouble(HD), TapoKasaStreamBusyError)
    # The sessions follow each other after 1, 2, 4, 5 and 5 seconds.
    assert camera.connections == stage.relay.states()[HD].sessions == 6
    assert not reader.ended.is_set()

    camera.limit = 1
    await stage.clock.async_pass(5)
    await stage.async_send(3)
    assert len(reader.pictures()) == (3 if outlet is LIVE else len(LEAD_IN) + 2)
    assert stage.relay.trouble(HD) is None
    assert [(stream, type(trouble)) for stream, trouble in stage.troubles] == [
        *([(HD, TapoKasaStreamBusyError)] * 5),
        (HD, type(None)),
    ]


async def test_player_held_through_a_cut(stage: Stage, camera: FakeRtspCamera) -> None:
    """Test that a player sees a pause, and not another stream, after a cut."""
    readers = [await stage.async_open(outlet) for outlet in TapoKasaRelayOutlet]
    await stage.async_send(3)
    camera.cut()
    await stage.clock.async_pass(1)
    await stage.async_send(3)
    for reader in readers:
        assert len(reader.pictures()) == 6
        assert _steps(reader.numbers(), 2**16) == {1}
        assert _times(reader) == sorted(_times(reader))


async def test_other_description(stage: Stage, camera: FakeRtspCamera) -> None:
    """Test that a player is hung up on when the camera changes its stream."""
    reader = await stage.async_open()
    await stage.async_send(3)
    camera.codec = "H265"
    camera.cut()
    await stage.clock.async_pass(1)
    assert reader.ended.is_set()
    assert (await stage.async_open()).tracks[0].codec == "H265"
    assert stage.relay.states()[HD].codecs == ("H265", "PCMA")


async def test_program_that_gives_up(stage: Stage, camera: FakeRtspCamera) -> None:
    """Test that a program that leaves before its description is forgotten."""
    camera.slow = 1
    reader = stage.reader()
    opening = asyncio.create_task(reader.async_open(stage.relay.address(HD, LIVE)))
    await async_settle()
    assert {*stage.running} == {
        "live video stream1",
        "description of live video stream1",
    }
    reader.close()
    await async_settle()
    assert await opening == 0
    assert stage.running == ["live video stream1"]
    await stage.clock.async_pass(LINGER)
    assert stage.readers == 0
    await stage.clock.async_pass(1)
    stage.assert_idle()


async def test_failure_nobody_foresaw(stage: Stage) -> None:
    """Test that a description that breaks down is logged, and its program cut."""
    with patch.object(
        TapoKasaRtspFeed, "async_tracks", side_effect=RuntimeError("Broken")
    ):
        opening = asyncio.create_task(
            stage.reader().async_open(stage.relay.address(HD, LIVE))
        )
        await async_settle()
    await stage.clock.async_pass(PATIENCE)
    assert await opening == 0
    # The loop is told of the failure once nothing holds the task any more.
    stage.tasks.clear()
    stage.server.protocols.clear()
    gc.collect()
    assert [str(failure["exception"]) for failure in stage.failures] == ["Broken"]
    stage.failures.clear()


async def test_hang_up(stage: Stage, camera: FakeRtspCamera) -> None:
    """Test that a stream that is hung up on stays so until it is asked for again."""
    addresses = [stage.relay.address(HD, outlet) for outlet in TapoKasaRelayOutlet]
    readers = [await stage.async_open(outlet) for outlet in TapoKasaRelayOutlet]
    await stage.async_send(3)
    stage.relay.hang_up(HD)
    await async_settle()
    assert all(reader.ended.is_set() for reader in readers)
    assert stage.methods[-1] == TEARDOWN
    stage.assert_idle()
    for address in addresses:
        assert await stage.reader().async_open(address) == 404
    assert camera.connections == 1

    # The address is the same one, and makes the other one good as well.
    assert stage.relay.address(HD, LIVE) == addresses[0]
    for address in addresses:
        assert await stage.reader().async_open(address) == 200
    assert camera.connections == 2


async def test_hang_up_before_the_description(
    stage: Stage, camera: FakeRtspCamera
) -> None:
    """Test that a program that waits for a stream learns that it is over."""
    camera.slow = 1
    reader = stage.reader()
    opening = asyncio.create_task(reader.async_open(stage.relay.address(HD, LIVE)))
    await stage.clock.async_pass(0.5)
    stage.relay.hang_up(HD)
    assert await opening == 503


@pytest.mark.parametrize("twice", [False, True])
async def test_close(stage: Stage, camera: FakeRtspCamera, twice: bool) -> None:
    """Test that nothing goes on once the relay is closed, whatever was under way."""
    readers = [
        await stage.async_open(outlet, stream)
        for outlet in TapoKasaRelayOutlet
        for stream in (HD, SD)
    ]
    readers.append(await stage.async_connect())
    camera.slow = 1
    readers.append(waiting := stage.reader())
    opening = asyncio.create_task(
        waiting.async_open(stage.relay.address(TapoKasaStream.SECOND_HD, LIVE))
    )
    await stage.async_send(3)
    stage.relay.close()
    if twice:
        stage.relay.close()
    await async_settle()
    assert all(reader.ended.is_set() for reader in readers)
    assert await opening in (0, 503)
    assert stage.server.closed
    stage.assert_idle()


async def test_close_before_the_start(camera: FakeRtspCamera) -> None:
    """Test that a relay that never listened can be closed."""
    with stopped_clock() as clock:
        stage = Stage(clock, camera)
        stage.relay.close()
        assert (clock.timers, stage.tasks) == ([], [])


async def test_start_without_a_port(camera: FakeRtspCamera) -> None:
    """Test that a system that gives no port is told as it is."""
    with (
        stopped_clock() as clock,
        patch.object(
            asyncio.get_running_loop(),
            "create_server",
            side_effect=OSError(98, "Address already in use"),
        ),
        pytest.raises(OSError, match="Address already in use"),
    ):
        await Stage(clock, camera).relay.async_start()


# What programs do, by their number, and what happens around them.
_ASKED: Final = st.builds(
    "{} {}{}".format,
    st.sampled_from(
        ["OPTIONS", "DESCRIBE", "SETUP", "SETUP", "PLAY", "PLAY", "TEARDOWN", "PAUSE"]
    ),
    st.sampled_from(["live", "segments", "wrong", "*"]),
    st.sampled_from(["", "/0", "/1", "/2"]),
)
_OPENED: Final = st.sampled_from(["live", "segments"]).map(
    lambda place: [f"DESCRIBE {place}", f"SETUP {place}/0", f"PLAY {place}"]
)
_EVENTS: Final = st.lists(
    st.tuples(
        st.integers(0, 3),
        _OPENED
        | st.lists(_ASKED, min_size=1, max_size=4)
        | st.binary(min_size=1, max_size=40)
        | st.sampled_from(["leave", "pause", "resume"]),
    )
    | st.sampled_from(["pictures", "pictures", "address", "hang up", "cut", "full"])
    | st.sampled_from([0.01, 1, 5, 20]),
    max_size=30,
)


# Requests a program has to make, in this order, before it is sent a packet.
_STEPS: Final = ("DESCRIBE (live|segments)", "SETUP .*", "PLAY .*")


@given(events=_EVENTS, eager=st.booleans())
def test_any_programs(events: list[Any], eager: bool) -> None:
    """Test what holds whatever the programs of the machine send.

    None of them makes the relay fail, and none is sent a packet that did not
    ask for it, with the right key first. Nothing is left of any once the relay
    is closed.
    """
    camera = FakeRtspCamera(key_size=60_000)

    async def _async_live() -> None:
        """Play the events, then close the relay."""
        loop = asyncio.get_running_loop()
        with stopped_clock() as clock:
            stage = Stage(clock, camera, eager=eager)
            loop.set_exception_handler(
                lambda _, context: stage.failures.append(context)
            )
            with (
                patch.object(loop, "create_connection", camera.async_connect),
                patch.object(loop, "create_server", stage.async_listen),
            ):
                await stage.relay.async_start()
                places = {
                    outlet.value: stage.relay.address(HD, outlet, wait=lambda: SEGMENT)
                    for outlet in TapoKasaRelayOutlet
                } | {"wrong": f"rtsp://127.0.0.1:{PORT}/live/stream1?auth=wrong"}
                programs = [stage.program() for _ in range(4)]
                # Steps each program made, by its number.
                steps = [0] * len(programs)
                for event in events:
                    match event:
                        case (number, [*requests]):
                            # Each request arrives before the next one.
                            for request in requests:
                                steps[number] += any(
                                    re.fullmatch(step, request)
                                    for step in _STEPS[steps[number] :][:1]
                                )
                                programs[number].ask(
                                    re.sub(
                                        "live|segments|wrong",
                                        lambda found: places[found[0]],
                                        request,
                                    )
                                )
                                await async_settle()
                        case (number, bytes(junk)):
                            programs[number].transport.write(junk)
                        case (number, "leave"):
                            programs[number].transport.abort()
                            programs[number] = stage.program()
                            steps[number] = 0
                        case (number, "pause"):
                            programs[number].transport.pause_reading()
                        case (number, "resume"):
                            programs[number].transport.resume_reading()
                        case "pictures":
                            camera.send(3)
                        case "address":
                            stage.relay.address(HD, LIVE)
                        case "hang up":
                            stage.relay.hang_up(HD)
                        case "cut":
                            camera.cut()
                        case "full":
                            camera.limit = 2 - camera.limit
                        case _:
                            await clock.async_pass(event)
                    await async_settle()
                    for made, program in zip(steps, programs, strict=True):
                        assert made == len(_STEPS) or b"$" not in program.received
                    assert camera.playing <= 1

                stage.relay.close()
                await async_settle()
                stage.assert_idle()
                assert stage.failures == []
                assert asyncio.all_tasks() == {asyncio.current_task()}

    asyncio.run(_async_live())


# Pictures of the films, and those of a group.
FILM: Final = 30
FILM_GROUP: Final = 10


@pytest.fixture(name="film_camera", params=["H264", "H265"])
async def film_camera_fixture(
    request: pytest.FixtureRequest, socket_enabled: None
) -> AsyncGenerator[FakeRtspCamera]:
    """Return a camera that plays a film to one viewer, with all the defects."""
    camera = FakeRtspCamera(
        codec=request.param,
        film=encode_film(
            request.param,
            [np.full((64, 64, 3), place * 8, np.uint8) for place in range(FILM)],
            group=FILM_GROUP,
        ),
        limit=1,
        rate=17,
        false_reports=True,
        notes="after",
        equal_first=True,
    )
    await camera.async_serve()
    yield camera
    camera.close()


@pytest.fixture(name="film_relay")
async def film_relay_fixture(
    film_camera: FakeRtspCamera,
) -> AsyncGenerator[TapoKasaRelay]:
    """Return a relay of that camera that listens on a real port."""
    tasks: set[asyncio.Task[None]] = set()

    def spawn(work: Coroutine[Any, Any, None], name: str) -> asyncio.Task[None]:
        """Run a task of the relay."""
        tasks.add(task := asyncio.create_task(work, name=name))
        task.add_done_callback(tasks.discard)
        return task

    relay = TapoKasaRelay(
        "127.0.0.1",
        ACCOUNT,
        spawn=spawn,
        on_trouble=Mock(side_effect=AssertionError),
        port=urlsplit(film_camera.address()).port or 0,
    )
    await relay.async_start()
    yield relay
    relay.close()
    await async_until(lambda: not tasks and not film_camera.opened)


async def _async_stream(hass: HomeAssistant, address: str) -> Stream:
    """Return the stream the stream integration makes of an address."""
    assert await async_setup_component(hass, "stream", {})
    return create_stream(
        hass,
        address,
        options={CONF_RTSP_TRANSPORT: "tcp"},
        dynamic_stream_settings=DynamicStreamSettings(),
    )


def _read(
    address: str, options: dict[str, str], count: int
) -> tuple[list[str], list[tuple[int | None, bool]], int]:
    """Return what FFmpeg reads at an address.

    That is the codecs, the time of each picture with whether it is a key
    picture, and how many of them were decoded.
    """
    with av.open(address, options=options, timeout=10) as container:
        packets = [*islice(container.demux(video=0), count)]
        return (
            [stream.codec_context.name for stream in container.streams],
            [(packet.dts, packet.is_keyframe) for packet in packets],
            sum(len(packet.decode()) for packet in packets),
        )


async def test_ffmpeg_reads_both_addresses(
    hass: HomeAssistant, film_camera: FakeRtspCamera, film_relay: TapoKasaRelay
) -> None:
    """Test that FFmpeg reads both addresses at once, out of one place.

    It is opened as the stream integration opens it. No picture has the time of
    another one, whatever the camera does.
    """
    live, segments = (
        film_relay.address(HD, outlet, wait=lambda: SEGMENT)
        for outlet in TapoKasaRelayOutlet
    )
    options = (await _async_stream(hass, segments)).pyav_options
    # The integration gives this option the name of the FFmpeg that runs.
    options["timeout"] = options.pop("stimeout")
    assert options["rtsp_flags"] == "prefer_tcp"
    reading = asyncio.gather(
        *(
            asyncio.to_thread(_read, address, {**options}, count)
            for address, count in ((live, 40), (segments, 40 + len(LEAD_IN)))
        )
    )
    while not reading.done():
        film_camera.send()
        await asyncio.sleep(0.005)

    video = {"H264": "h264", "H265": "hevc"}[film_camera.codec]
    (live_codecs, *_), (segments_codecs, *_) = read = await reading
    assert (live_codecs, segments_codecs) == ([video, "pcm_alaw"], [video])
    for _, pictures, decoded in read:
        times = [time for time, _ in pictures if time is not None]
        assert len(times) >= len(pictures) - 1
        assert all(before < after for before, after in pairwise(times))
        assert pictures[0][1]
        assert decoded >= len(pictures) - 1
    assert [key for _, key in read[1][1][: len(LEAD_IN)]] == [True] * len(LEAD_IN)
    assert film_camera.connections == 1


async def test_stream_integration_shows_the_first_picture(
    hass: HomeAssistant, film_camera: FakeRtspCamera, film_relay: TapoKasaRelay
) -> None:
    """Test that the stream integration has a video to show without a wait.

    It answers a player once it holds a whole segment and a part of the next
    one, for which the pictures of the camera would take longer than allowed
    here.
    """
    stream = await _async_stream(
        hass, film_relay.address(HD, SEGMENTS, wait=lambda: shortest)
    )
    output = stream.add_provider(HLS_PROVIDER)
    shortest = output.stream_settings.min_segment_duration
    assert shortest == SEGMENT
    await stream.start()
    await async_until(lambda: film_camera.playing)
    playing = asyncio.create_task(film_camera.async_run())
    async with asyncio.timeout(SEGMENT - 1):
        await async_until(
            lambda: len(output.sequences) == 2 and output.get_segments()[1].parts
        )
    first = output.get_segments()[0]
    assert first.complete
    assert first.duration == pytest.approx(SEGMENT, abs=0.1)
    assert film_camera.connections == 1

    await stream.remove_provider(output)
    await stream.stop()
    playing.cancel()
    await async_until(lambda: not film_relay.states()[HD].readers)
