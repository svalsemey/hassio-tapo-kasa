"""Tests of the simulated camera and of the reader of the live video tests.

A test of the relay that passes against a camera without any defect proves
nothing. Each option of FakeRtspCamera is therefore shown to produce what it
names, next to a camera that lacks it, for both codecs. The defects of the
pictures are shown a second time as FFmpeg reads them from a real port, since
it is what plays the video in Home Assistant: its times go back or repeat
because of these defects, and grow evenly without them.

The transport in memory is held to the one of a socket: the same scenarios
run over both, and end alike.
"""

import asyncio
from base64 import b64encode
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterator
from functools import cache
import hashlib
from io import BytesIO
from itertools import islice, pairwise
import struct
from typing import Any, Final, Literal, override
from unittest.mock import patch

import av
import numpy as np
import pytest

from .wire_rtsp import (
    READ_SIZE,
    REALM,
    SILENCE,
    FakeRtspCamera,
    FakeRtspReader,
    async_settle,
    async_until,
    connect_in_memory,
    encode_film,
    split_film,
)

# Address of the first stream of a camera reached in memory.
HOST: Final = "192.0.2.40"
ADDRESS: Final = f"rtsp://{HOST}:554/stream1"

# Codecs of the pictures, and the kinds of the units of a made-up key picture,
# of any other one, and of a note.
CODECS: Final = ("H264", "H265")
KEY_UNITS: Final = {"H264": (7, 8, 5), "H265": (32, 33, 34, 19)}
OTHER_UNITS: Final = {"H264": (1,), "H265": (1,)}
NOTE: Final = {"H264": 6, "H265": 39}

# Ticks from one picture to the next at the 25 pictures per second of the
# camera, and ticks of a second.
STEP: Final = 3_600
SECOND: Final = 90_000

# Paths of the streams of a camera, those of a second lens included.
STREAMS: Final = ("stream1", "stream2", "stream6", "stream7")

# What a camera answers to a client that opens a stream without a mistake.
DIALOGUE: Final = f"""\
RTSP/1.0 200 OK
CSeq: 1
Public: OPTIONS, DESCRIBE, SETUP, PLAY, GET_PARAMETER, SET_PARAMETER, TEARDOWN

RTSP/1.0 200 OK
CSeq: 2
Content-Type: application/sdp
Content-Base: {ADDRESS}/
Content-Length: 384

v=0
o=- 14665860 31787219 1 IN IP4 127.0.0.1
s=Session streamed by "TP-LINK RTSP Server"
t=0 0
m=video 0 RTP/AVP 96
c=IN IP4 0.0.0.0
b=AS:4096
a=range:npt=0-
a=framerate:25
a=control:track1
a=rtpmap:96 H264/90000
a=fmtp:96 packetization-mode=1;profile-level-id=64001F;\
sprop-parameter-sets=Z2QAH6zZQA==,aOvjyw==
m=audio 0 RTP/AVP 8
a=rtpmap:8 PCMA/8000
a=control:track2
RTSP/1.0 200 OK
CSeq: 2
Transport: RTP/AVP/TCP;unicast;interleaved=4-5;ssrc=10000002
Session: A0B0C001;timeout=15

RTSP/1.0 200 OK
CSeq: 2
Transport: RTP/AVP/TCP;unicast;interleaved=2-3;ssrc=10000003
Session: A0B0C001;timeout=15

RTSP/1.0 200 OK
CSeq: 2
Session: A0B0C001
Range: npt=0.000-

"""

# Pictures of a film, and from one of its key pictures to the next.
FILM: Final = 20
FILM_GROUP: Final = 10

# More than the buffers of a connection of the system hold.
LOAD: Final = 32 * 2**20


@pytest.fixture(name="codec", params=CODECS)
def codec_fixture(request: pytest.FixtureRequest) -> str:
    """Return each codec in turn."""
    return str(request.param)


async def _watch(camera: FakeRtspCamera, address: str = ADDRESS) -> FakeRtspReader:
    """Return a reader that plays a stream of a camera without a login."""
    reader = FakeRtspReader(camera.accept)
    assert await reader.async_open(address) == 200
    return reader


async def _pictures(
    codec: str, count: int = 25, **options: Any
) -> tuple[FakeRtspCamera, FakeRtspReader]:
    """Return a camera with options, and a reader that got its first pictures."""
    camera = FakeRtspCamera(codec=codec, digests=(), **options)
    reader = await _watch(camera)
    camera.send(count)
    await async_settle()
    return camera, reader


def _steps(times: list[int]) -> list[int]:
    """Return the ticks from each time to the next one, below 0 when it goes back."""
    return [
        (later - sooner + 2**31) % 2**32 - 2**31 for sooner, later in pairwise(times)
    ]


def _marked(reader: FakeRtspReader) -> list[bool]:
    """Tell which packets of the pictures have the marker."""
    return [bool(packet[1] & 0x80) for channel, packet in reader.packets if not channel]


def _kind(unit: bytes, codec: str) -> int:
    """Return the kind of a unit."""
    return unit[0] & 0x1F if codec == "H264" else unit[0] >> 1


def _units(reader: FakeRtspReader, codec: str) -> Iterator[bytes]:
    """Yield the units of the pictures, put together again from their packets."""
    header = 1 if codec == "H264" else 2
    unit = b""
    for payload in (packet[12:] for channel, packet in reader.packets if not channel):
        if codec == "H264" and payload[0] & 0x1F == 28:
            head = bytes([payload[0] & 0xE0 | payload[1] & 0x1F])
        elif codec == "H265" and payload[0] >> 1 == 49:
            head = bytes([payload[0] & 0x81 | (payload[2] & 0x3F) << 1, payload[1]])
        else:
            assert not unit
            yield payload
            continue
        place, body = payload[header], payload[header + 1 :]
        # A unit that needs one packet alone is never sent as a fragment.
        assert place & 0xC0 != 0xC0
        assert bool(place & 0x80) is not bool(unit)
        unit = unit + body if unit else head + body
        if place & 0x40:
            yield unit
            unit = b""
    assert not unit


def _sent(reader: FakeRtspReader, codec: str) -> list[tuple[int, int, bool]]:
    """Return the kind of each unit of the pictures, its time and its marker."""
    fragment, place = (28, 1) if codec == "H264" else (49, 2)
    return [
        (kind, time, marked)
        for kind, (time, marked) in zip(
            (_kind(unit, codec) for unit in _units(reader, codec)),
            (
                (int.from_bytes(packet[4:8]), bool(packet[1] & 0x80))
                for channel, packet in reader.packets
                if not channel
                and (_kind(packet[12:], codec) != fragment or packet[12 + place] & 0x40)
            ),
            strict=True,
        )
    ]


@cache
def _film(codec: str, seed: int = 0, slices: int = 1) -> bytes:
    """Return a film of noise, whose units are too long for one packet."""
    noise = np.random.default_rng(seed)
    return encode_film(
        codec,
        (noise.integers(0, 255, (128, 128, 3), np.uint8) for _ in range(FILM)),
        group=FILM_GROUP,
        slices=slices,
    )


def _nonce(probe: _Probe) -> str:
    """Return the challenge a camera sent."""
    return bytes(probe.received).decode().partition('nonce="')[2].partition('"')[0]


def _login(
    camera: FakeRtspCamera,
    nonce: str,
    name: str,
    *,
    username: str | None = None,
    password: str | None = None,
    method: str = "DESCRIBE",
    url: str = ADDRESS,
    quality: bool | None = None,
) -> str:
    """Return the login of a request, right unless a part of it is given.

    The quality is the one the challenge of the algorithm offers unless told.
    """
    user = camera.username if username is None else username

    def hashed(*parts: str) -> str:
        """Return the hash of a text made of parts."""
        text = ":".join(parts).encode()
        return (hashlib.md5 if name == "MD5" else hashlib.sha256)(text).hexdigest()

    qualified = name == "SHA-256" if quality is None else quality
    response = hashed(
        hashed(user, REALM, camera.password if password is None else password),
        nonce,
        *(("00000001", "c1", "auth") if qualified else ()),
        hashed(method, url),
    )
    escaped = user.replace("\\", "\\\\").replace('"', '\\"')
    return (
        f'Digest username="{escaped}", realm="{REALM}", nonce="{nonce}", '
        f'uri="{url}", response="{response}"'
        + ("" if name == "MD5" else f", algorithm={name}")
        + (', qop=auth, nc=00000001, cnonce="c1"' if qualified else "")
    )


class _Probe(asyncio.Protocol):
    """Protocol that keeps what its transport tells it."""

    transport: asyncio.Transport

    def __init__(self) -> None:
        """Begin without anything received."""
        self.received = bytearray()
        self.events: list[str] = []
        self.longest = 0
        # Whether the connection stays open when the other end has gone.
        self.stays = False
        # What it fails with instead of keeping what arrives.
        self.failure: Exception | None = None

    def ask(self, method: str, url: str, **fields: str) -> None:
        """Send a request."""
        self.transport.write(
            "".join(
                f"{line}\r\n"
                for line in (
                    f"{method} {url} RTSP/1.0",
                    "CSeq: 1" if method == "OPTIONS" else "CSeq: 2",
                    *(f"{name}: {value}" for name, value in fields.items()),
                    "",
                )
            ).encode()
        )

    @override
    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        """Keep the transport."""
        assert isinstance(transport, asyncio.Transport)
        self.transport = transport
        self.events.append("made")

    @override
    def data_received(self, data: bytes) -> None:
        """Keep what arrives, and the length of the longest piece."""
        if self.failure is not None:
            raise self.failure
        self.received += data
        self.longest = max(self.longest, len(data))

    @override
    def eof_received(self) -> bool:
        """Keep that the other end has gone."""
        self.events.append("eof")
        return self.stays

    @override
    def connection_lost(self, exc: Exception | None) -> None:
        """Keep that the connection is over."""
        self.events.append(f"lost {exc}")


type Pair = Callable[[], Awaitable[tuple[_Probe, _Probe]]]


@pytest.fixture(name="pair", params=["memory", "socket"])
async def pair_fixture(
    request: pytest.FixtureRequest, socket_enabled: None
) -> AsyncGenerator[Pair]:
    """Return what connects two protocols, in memory and over a socket in turn."""
    servers: list[asyncio.Server] = []

    async def pair() -> tuple[_Probe, _Probe]:
        """Connect two protocols."""
        near, far = _Probe(), _Probe()
        if request.param == "memory":
            connect_in_memory(near, far)
        else:
            loop = asyncio.get_running_loop()
            servers.append(
                server := await loop.create_server(lambda: far, "127.0.0.1", 0)
            )
            await loop.create_connection(
                lambda: near, *server.sockets[0].getsockname()[:2]
            )
            await async_until(lambda: far.events)
        return near, far

    yield pair
    for server in servers:
        server.close()


async def test_dialogue() -> None:
    """Test the very words of a camera to a client that opens a stream."""
    camera = FakeRtspCamera(digests=())
    connect_in_memory(probe := _Probe(), camera.accept())
    probe.ask("OPTIONS", ADDRESS)
    probe.ask("DESCRIBE", ADDRESS)
    channels = "RTP/AVP/TCP;unicast;interleaved=4-5"
    probe.ask("SETUP", f"{ADDRESS}/track1", Transport=channels)
    # The camera chooses the channels a client does not ask for.
    session = {"Session": "A0B0C001"}
    probe.ask("SETUP", f"{ADDRESS}/track2", Transport="RTP/AVP/TCP", **session)
    probe.ask("PLAY", ADDRESS, **session)
    await async_settle()

    assert bytes(probe.received).decode() == DIALOGUE.replace("\n", "\r\n")


def test_description_of_h265() -> None:
    """Test that the description of H.265 pictures names each parameter set."""
    assert (
        b"\r\na=rtpmap:96 H265/90000\r\n"
        b"a=fmtp:96 sprop-vps=QAEMAf//;sprop-sps=QgEBAWA=;sprop-pps=RAHBcrQ=\r\n"
    ) in FakeRtspCamera(codec="H265").describe(ADDRESS)


async def test_streams() -> None:
    """Test that a camera serves every stream of its lenses, each to its viewer."""
    camera = FakeRtspCamera(digests=(), limit=4)
    for stream in STREAMS:
        await _watch(camera, f"rtsp://{HOST}/{stream}")
    assert camera.playing == 4


async def test_pictures(codec: str) -> None:
    """Test the pictures of a camera without defect: kinds, times and numbers."""
    camera, reader = await _pictures(codec)
    pictures = reader.pictures()

    assert [picture.key for picture in pictures] == [
        place % camera.group == 0 for place in range(25)
    ]
    assert {picture.units for picture in pictures if picture.key} == {KEY_UNITS[codec]}
    assert {picture.units for picture in pictures if not picture.key} == {
        OTHER_UNITS[codec]
    }
    assert set(_steps([picture.time for picture in pictures])) == {STEP}
    assert set(_steps(reader.numbers())) == {1}
    assert sum(_marked(reader)) == 25
    # The last packet of each picture is the one that has the marker.
    assert [
        time
        for time, marked in zip(reader.times(), _marked(reader), strict=True)
        if marked
    ] == [picture.time for picture in pictures]
    assert {channel for channel, _ in reader.packets} == {0, 2}


async def test_fragments(codec: str) -> None:
    """Test that a long unit is cut into packets, which hold all of it."""
    _, reader = await _pictures(codec, 2)
    *sets, key, other = _units(reader, codec)
    header = 1 if codec == "H264" else 2

    assert len(sets) == len(KEY_UNITS[codec]) - 1
    # The end of the made-up slices tells the place of their picture.
    assert (key[header:], other[header:]) == (b"\x80" * 3_000, b"\x81" * 200)
    assert len(reader.times()) == len(sets) + 3 + 1
    assert max(len(packet) for _, packet in reader.packets) == 12 + 1_400


async def test_sizes_of_the_pictures(codec: str) -> None:
    """Test that a test chooses how heavy the made-up pictures are."""
    _, reader = await _pictures(codec, 2, key_size=100_000, picture_size=50_000)
    *_, key, other = _units(reader, codec)
    header = 1 if codec == "H264" else 2

    assert (len(key), len(other)) == (header + 100_000, header + 50_000)

    # A unit is sent whole as long as it fits in a packet, and the last of its
    # fragments can be full.
    for size, packets in (
        (1_400 - header, 1),
        (1_401 - header, 2),
        (2 * (1_399 - header), 2),
        (2 * (1_399 - header) + 1, 3),
    ):
        _, reader = await _pictures(codec, 2, picture_size=size)
        assert len(list(_units(reader, codec))[-1]) == header + size
        assert reader.times().count(reader.times()[-1]) == packets


async def test_sound() -> None:
    """Test that the sound goes with the pictures, 20 ms in each packet."""
    camera, reader = await _pictures("H264", 26)

    assert set(_steps(reader.times(2))) == {160}
    assert set(_steps(reader.numbers(2))) == {1}
    # The 26th picture comes a second after the first one.
    assert len(reader.times(2)) == 51
    assert {packet[12:] for channel, packet in reader.packets if channel == 2} == {
        SILENCE
    }
    assert [track.codec for track in reader.tracks] == ["H264", "PCMA"]

    camera.sound = False
    silent = await _watch(camera)
    camera.send(5)
    await async_settle()
    assert [track.kind for track in silent.tracks] == ["video"]
    assert not silent.times(2)
    assert len(silent.pictures()) == 5
    assert (
        await silent.async_request(
            "SETUP", f"{ADDRESS}/track2", Transport="RTP/AVP/TCP"
        )
    ).status == 404


@pytest.mark.parametrize("rate", [10, 17, 24])
async def test_rate_below_the_announced_one(codec: str, rate: int) -> None:
    """Test that the pictures come at their own rate, whatever is announced."""
    camera, reader = await _pictures(codec, rate + 1, rate=rate, announced_rate=30)
    times = [picture.time for picture in reader.pictures()]

    assert b"a=framerate:30\r\n" in camera.describe(ADDRESS)
    assert sum(_steps(times)) == SECOND
    assert set(_steps(times)) <= {SECOND // rate, SECOND // rate + 1}


async def test_false_reports(codec: str) -> None:
    """Test that the wall clock of the reports jumps, for each track.

    The clock would follow the times of the packets otherwise.
    """
    _, clean = await _pictures(codec, 100)
    assert not {channel for channel, _ in clean.packets} & {1, 3}

    _, reader = await _pictures(codec, 100, false_reports=True)
    for channel, rate in ((1, SECOND), (3, 8_000)):
        reports = [
            struct.unpack(">BBHIIIIII", packet)
            for given, packet in reader.packets
            if given == channel
        ]
        assert len(reports) == 9
        assert {report[:3] for report in reports} == {(0x80, 200, 6)}
        assert {report[3] for report in reports} == {
            int.from_bytes(packet[8:12])
            for given, packet in reader.packets
            if given == channel - 1
        }
        assert set(_steps([report[6] for report in reports])) == {rate * 12 // 25}
        drifts = [
            report[4] + report[5] / 2**32 - report[6] / rate for report in reports
        ]
        jumps = [later - sooner for sooner, later in pairwise(drifts)]
        assert all(0.39 < abs(jump) < 0.71 for jump in jumps)
        assert min(jumps) < 0 < max(jumps)
        # Each report counts the packets sent before it, and their payloads.
        before = [
            [packet for given, packet in reader.packets[:at] if given == channel - 1]
            for at, (given, _) in enumerate(reader.packets)
            if given == channel
        ]
        assert [report[7:] for report in reports] == [
            (len(packets), sum(len(packet) - 12 for packet in packets))
            for packets in before
        ]
    assert [picture.time for picture in reader.pictures()] == [
        picture.time for picture in clean.pictures()
    ]

    # At one picture per second, a report goes with each of them.
    _, sparse = await _pictures(codec, 3, rate=1, false_reports=True)
    assert [channel for channel, _ in sparse.packets].count(1) == 3


async def test_notes_after(codec: str) -> None:
    """Test that a note alone in its packet follows a picture that has ended.

    It has the time of that picture, which the next one so gets as well.
    """
    _, reader = await _pictures(codec, notes="after")
    sent = _sent(reader, codec)
    first = reader.times()[0]

    # Each note stands between the slice of its picture and the next picture.
    assert [
        (time, marked, previous)
        for previous, (kind, time, marked) in pairwise(sent)
        if kind == NOTE[codec]
    ] == [
        (
            first + STEP * place,
            True,
            (
                (OTHER_UNITS if place % 10 else KEY_UNITS)[codec][-1],
                first + STEP * place,
                True,
            ),
        )
        for place in range(1, 25, 3)
    ]
    assert set(_steps(reader.numbers())) == {1}
    pictures = reader.pictures()
    assert _steps([picture.time for picture in pictures]) == [
        (STEP, 0, 2 * STEP)[place % 3] for place in range(24)
    ]
    # A key picture is among those that get a wrong time.
    assert pictures[20].key
    assert pictures[20].time == pictures[19].time


async def test_notes_before(codec: str) -> None:
    """Test that a note before the slices belongs to its picture."""
    _, reader = await _pictures(codec, notes="before")
    pictures = reader.pictures()

    assert set(_steps([picture.time for picture in pictures])) == {STEP}
    *sets, key = KEY_UNITS[codec]
    assert [picture.units for picture in pictures[9:12]] == [
        OTHER_UNITS[codec],
        (*sets, NOTE[codec], key),
        OTHER_UNITS[codec],
    ]
    assert [NOTE[codec] in picture.units for picture in pictures] == [
        place % 3 == 1 for place in range(25)
    ]
    assert sum(_marked(reader)) == 25


async def test_equal_first(codec: str) -> None:
    """Test that the second picture has the time of the first one, once."""
    camera, reader = await _pictures(codec, 12, equal_first=True)
    assert _steps([picture.time for picture in reader.pictures()]) == [
        0,
        2 * STEP,
        *[STEP] * 9,
    ]

    again = await _watch(camera)
    camera.send(3)
    await async_settle()
    assert _steps([picture.time for picture in again.pictures()]) == [0, 2 * STEP]


async def test_marked_parameters(codec: str) -> None:
    """Test that the parameter sets have the marker, as the end of a picture."""
    _, clean = await _pictures(codec, 2)
    _, reader = await _pictures(codec, 2, marked_parameters=True)
    sets = len(KEY_UNITS[codec]) - 1

    assert _marked(clean) == [*[False] * sets, False, False, True, True]
    assert _marked(reader) == [*[True] * sets, False, False, True, True]
    assert clean.pictures() == reader.pictures()


@pytest.mark.parametrize(("refusal", "status"), [("close", 0), ("status", 453)])
async def test_limit(refusal: Literal["close", "status"], status: int) -> None:
    """Test that a viewer too many is refused when it asks to play, until one leaves."""
    camera = FakeRtspCamera(digests=(), refusal=refusal)
    first = await _watch(camera)
    await _watch(camera, f"rtsp://{HOST}:554/stream2")
    third = FakeRtspReader(camera.accept)

    assert await third.async_open(ADDRESS) == status
    await async_settle()
    assert third.ended.is_set() is (refusal == "close")
    assert [(request.method, request.status) for request in camera.requests[-4:]] == [
        ("DESCRIBE", 200),
        ("SETUP", 200),
        ("SETUP", 200),
        ("PLAY", status),
    ]
    assert (camera.playing, camera.connections) == (2, 3)
    camera.send()
    await async_settle()
    assert len(first.pictures()) == 1
    assert not third.packets

    # Asking to play again takes no other place.
    assert (await first.async_request("PLAY", ADDRESS)).status == 200
    assert camera.playing == 2
    first.close()
    await async_settle()
    assert camera.playing == 1
    await _watch(camera)
    assert (camera.playing, camera.connections) == (2, 4)


async def test_mute_from(codec: str) -> None:
    """Test that the sessions from a given one on have sound but no picture."""
    camera = FakeRtspCamera(codec=codec, digests=(), mute_from=2, notes="after")
    first = await _watch(camera)
    # Asking to play again begins no other session.
    await first.async_request("PLAY", ADDRESS)
    second = await _watch(camera)
    camera.send(25)
    await async_settle()

    assert len(first.pictures()) == 25
    assert not second.times(0)
    assert len(second.times(2)) == len(first.times(2)) == 49


async def test_slow() -> None:
    """Test that each answer takes its time, and that nobody gets one it left."""
    camera = FakeRtspCamera(digests=(), slow=0.02)
    loop = asyncio.get_running_loop()
    began = loop.time()
    reader = await _watch(camera)
    assert loop.time() - began >= 4 * 0.019

    # No delay of the machine reaches an answer due in a minute, which would
    # still be waiting at the end of the test if the end did not cancel it.
    camera.requests.clear()
    camera.slow = 60
    asked = asyncio.create_task(reader.async_request("OPTIONS", ADDRESS))
    await async_settle()
    assert not asked.done()
    reader.close()
    with pytest.raises(ConnectionResetError):
        await asked
    assert not camera.requests

    # The answer to a request given up is not taken for the one to the next.
    camera.slow = 0.02
    reader = FakeRtspReader(camera.accept)
    await reader.async_connect(ADDRESS)
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.001):
            await reader.async_request("OPTIONS", ADDRESS)
    assert (await reader.async_request("PLAY", ADDRESS)).status == 455
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.001):
            await reader.async_request("OPTIONS", ADDRESS)
    reader.close()
    await reader.ended.wait()


@pytest.mark.parametrize("digests", [("MD5",), ("SHA-256",), ("SHA-256", "MD5")])
async def test_login(digests: tuple[str, ...]) -> None:
    """Test that a request needs a login with an algorithm the camera offers."""
    camera = FakeRtspCamera(digests=digests, username='view"er\\1')
    probe = _Probe()
    connect_in_memory(probe, camera.accept())
    probe.ask("OPTIONS", ADDRESS)
    probe.ask("DESCRIBE", ADDRESS)
    await async_settle()
    challenge = f'Digest realm="{REALM}", nonce="{(nonce := _nonce(probe))}"'
    offers = {
        "MD5": f"WWW-Authenticate: {challenge}\r\n",
        "SHA-256": f'WWW-Authenticate: {challenge}, algorithm=SHA-256, qop="auth"\r\n',
    }
    assert (
        bytes(probe.received)
        .decode()
        .endswith(
            "\r\n\r\nRTSP/1.0 401 Unauthorized\r\nCSeq: 2\r\n"
            f"{''.join(offers[name] for name in digests)}\r\n"
        )
    )

    logins = {name: _login(camera, nonce, name) for name in ("MD5", "SHA-256")}
    for login in (
        *logins.values(),
        _login(camera, nonce, digests[0], password="another password"),
        _login(camera, nonce, digests[0], username="another account"),
        _login(camera, nonce, digests[0], method="SETUP"),
        _login(camera, nonce, digests[0], url=f"{ADDRESS}/"),
        _login(camera, "of another connection", digests[0]),
        logins[digests[0]].replace("Digest", "Basic"),
        logins[digests[0]].replace(REALM, "another realm"),
    ):
        probe.ask("DESCRIBE", ADDRESS, Authorization=login)
    await async_settle()
    assert [(request.status, request.digest) for request in camera.requests] == [
        (200, ""),
        (401, ""),
        *((200, name) if name in digests else (401, "") for name in ("MD5", "SHA-256")),
        *[(401, "")] * 7,
    ]
    # Only a refused login brings the challenges again.
    assert [
        answer.count("WWW-Authenticate")
        for answer in bytes(probe.received).decode().split("RTSP/1.0 ")[1:]
    ] == [len(digests) if request.status == 401 else 0 for request in camera.requests]


async def test_quality_of_the_login() -> None:
    """Test that the answer to a challenge names the quality it offers, or none."""
    camera = FakeRtspCamera(digests=("MD5", "SHA-256"))
    probe = _Probe()
    connect_in_memory(probe, camera.accept())
    probe.ask("DESCRIBE", ADDRESS)
    await async_settle()
    nonce = _nonce(probe)
    for name in camera.digests:
        login = _login(camera, nonce, name, quality=name == "MD5")
        probe.ask("DESCRIBE", ADDRESS, Authorization=login)
    await async_settle()
    assert [request.status for request in camera.requests] == [401] * 3


async def test_session_timeout() -> None:
    """Test that a viewer that asks nothing for too long is hung up on."""
    camera = FakeRtspCamera(digests=(), session_timeout=15)
    kept, silent = await _watch(camera), await _watch(camera)
    assert (
        (
            await silent.async_request(
                "SETUP", f"{ADDRESS}/track1", Transport="RTP/AVP/TCP"
            )
        )
        .fields["session"]
        .endswith(";timeout=15")
    )

    loop = asyncio.get_running_loop()
    real = loop.time
    with patch.object(loop, "time", lambda: real() + 10):
        camera.send()
        await kept.async_request("OPTIONS", ADDRESS)
    with patch.object(loop, "time", lambda: real() + 16):
        camera.send()
        await async_settle()
        assert (kept.ended.is_set(), silent.ended.is_set()) == (False, True)
        assert camera.playing == 1
    assert (len(kept.pictures()), len(silent.pictures())) == (2, 1)


async def test_group() -> None:
    """Test that one group is sent and nothing more, whole or what is left of it."""
    camera = FakeRtspCamera(digests=(), group=5)
    first = await _watch(camera)
    camera.send_group()
    await async_settle()
    assert [picture.key for picture in first.pictures()] == [True, *[False] * 4]

    camera.send(2)
    second = await _watch(camera)
    camera.send_group()
    await async_settle()
    keys = [picture.key for picture in first.pictures()]
    assert keys == [True, *[False] * 4] * 2
    assert len(second.pictures()) == 5


async def test_join() -> None:
    """Test that a session can begin between two key pictures."""
    _, reader = await _pictures("H264", 10, group=5, join=3)
    assert [picture.key for picture in reader.pictures()] == [
        place in (2, 7) for place in range(10)
    ]


async def test_sessions_have_their_own_times() -> None:
    """Test that each session begins the video again, at other times and numbers."""
    camera, first = await _pictures("H264", 3)
    second = await _watch(camera)
    camera.send(2)
    await async_settle()

    assert (len(first.pictures()), len(second.pictures())) == (5, 2)
    assert second.pictures()[0].key
    assert abs(_steps([first.times()[0], second.times()[0]])[0]) > 60 * SECOND
    assert first.numbers()[0] != second.numbers()[0]
    assert first.packets[0][1][8:12] != second.packets[0][1][8:12]


@pytest.mark.parametrize("seconds", [7.5, -40])
async def test_jump(seconds: float) -> None:
    """Test that both tracks jump together, once."""
    camera, reader = await _pictures("H264", 5)
    camera.jump(seconds)
    camera.send(5)
    await async_settle()

    jump = round(seconds * SECOND)
    assert _steps([picture.time for picture in reader.pictures()]) == [
        *[STEP] * 4,
        STEP + jump,
        *[STEP] * 4,
    ]
    steps = _steps(reader.times(2))
    assert sorted({*steps}) == sorted({160, 160 + round(seconds * 8_000)})
    assert steps.count(160) == len(steps) - 1


async def test_times_wrap() -> None:
    """Test that the times go through 2^32, the numbers through 2^16."""
    camera, reader = await _pictures("H264", 1)
    camera.jump((2**32 - 2 * STEP - reader.times()[0]) / SECOND)
    camera.send(40)
    camera.picture_size = 1_400 * 2_000
    camera.send(40)
    await async_settle()
    times, numbers = [picture.time for picture in reader.pictures()], reader.numbers()

    assert min(times) < STEP * 100 < 2**32 - STEP * 100 < max(times)
    assert set(_steps(times)[1:]) == {STEP}
    assert (min(numbers), max(numbers)) == (0, 2**16 - 1)
    assert {(later - sooner) % 2**16 for sooner, later in pairwise(numbers)} == {1}


async def test_cut_and_close() -> None:
    """Test that a cut ends the connections, and that a closed camera takes none."""
    camera = FakeRtspCamera(digests=())
    readers = [await _watch(camera) for _ in range(2)]
    camera.cut()
    await async_settle()
    assert all(reader.ended.is_set() for reader in readers)
    assert (camera.playing, len(camera.opened)) == (0, 0)

    transport, probe = await camera.async_connect(_Probe, HOST, 554, ssl=None)
    assert probe.transport is transport
    camera.close()
    await async_settle()
    assert probe.events == ["made", "eof", "lost None"]
    with pytest.raises(ConnectionRefusedError):
        await camera.async_connect(_Probe, HOST, 554)
    camera.unreachable = OSError("No route to host")
    with pytest.raises(OSError, match="No route"):
        await camera.async_connect(_Probe, "2001:db8::40", 554)
    camera.unreachable = None
    await camera.async_connect(_Probe, HOST, port=10_554)

    assert camera.dials == [
        (HOST, 554),
        (HOST, 554),
        ("2001:db8::40", 554),
        (HOST, 10_554),
    ]
    assert camera.connections == 4


async def test_statuses_and_descriptions() -> None:
    """Test the answers a test puts in place of those of the camera."""
    camera = FakeRtspCamera(digests=(), statuses={"DESCRIBE": 403})
    assert await FakeRtspReader(camera.accept).async_open(ADDRESS) == 403

    # A camera that hangs up says nothing at all.
    camera.statuses = {"OPTIONS": 0}
    connect_in_memory(probe := _Probe(), camera.accept())
    probe.ask("OPTIONS", ADDRESS)
    await async_settle()
    assert not probe.received
    assert probe.events == ["made", "eof", "lost None"]

    camera.statuses = {"SETUP": 0}
    reader = FakeRtspReader(camera.accept)
    assert await reader.async_open(ADDRESS) == 0
    assert camera.requests[-1].status == 0
    with pytest.raises(ConnectionResetError):
        await reader.async_request("OPTIONS", ADDRESS)

    camera.statuses = {"PLAY": 418}
    reader = FakeRtspReader(camera.accept)
    assert await reader.async_open(ADDRESS) == 418
    assert not reader.ended.is_set()

    camera.statuses, camera.description = {}, b"v=0\r\n"
    answer = await reader.async_request("DESCRIBE", ADDRESS)
    assert (answer.status, answer.body, reader.tracks) == (200, b"v=0\r\n", [])

    # The answers of a test still ask for the login first.
    camera = FakeRtspCamera(statuses={"DESCRIBE": 403})
    assert await FakeRtspReader(camera.accept).async_open(ADDRESS) == 401


async def test_controls_and_channels() -> None:
    """Test the tracks named by full addresses, and the channels of the camera."""
    camera = FakeRtspCamera(digests=(), full_controls=True, channel_shift=6)
    reader = await _watch(camera)
    camera.send(3)
    await async_settle()

    assert [track.control for track in reader.tracks] == [
        f"{ADDRESS}/track1",
        f"{ADDRESS}/track2",
    ]
    assert {channel for channel, _ in reader.packets} == {6, 8}
    assert len(reader.pictures(6)) == 3
    assert [request.url for request in camera.requests] == [
        ADDRESS,
        f"{ADDRESS}/track1",
        f"{ADDRESS}/track2",
        ADDRESS,
    ]


async def test_requests_out_of_place() -> None:
    """Test what the camera answers to a client that is wrong."""
    camera = FakeRtspCamera(digests=())
    reader = FakeRtspReader(camera.accept)
    await reader.async_connect(ADDRESS)

    async def answer(method: str, url: str = ADDRESS, **fields: str) -> str:
        """Return the status of the answer to a request, with its reason."""
        reply = await reader.async_request(method, url, **fields)
        return reply.start.removeprefix("RTSP/1.0 ")

    track = f"{ADDRESS}/track1"
    assert await answer("PLAY") == "455 Method Not Valid in This State"
    for url in (f"rtsp://{HOST}/stream3", track, f"rtsp://{HOST}/"):
        assert await answer("DESCRIBE", url) == "404 Not Found"
    for url in (f"{ADDRESS}/track3", f"rtsp://{HOST}/stream3/track1", ADDRESS):
        assert await answer("SETUP", url) == "404 Not Found"
    assert (
        await answer("SETUP", track, Transport="RTP/AVP/UDP;client_port=0-1")
        == "461 Unsupported Transport"
    )
    assert await answer("RECORD") == "501 Not Implemented"
    assert await answer("SETUP", track, Transport="RTP/AVP/TCP") == "200 OK"
    for method in ("SETUP", "PLAY", "GET_PARAMETER", "SET_PARAMETER", "TEARDOWN"):
        assert (
            await answer(method, track, Session="another", Transport="RTP/AVP/TCP")
            == "454 Session Not Found"
        )
    camera.limit = 0
    camera.refusal = "status"
    assert await answer("PLAY") == "453 Not Enough Bandwidth"
    camera.limit = 1
    for method in ("PLAY", "OPTIONS", "GET_PARAMETER", "SET_PARAMETER"):
        assert await answer(method) == "200 OK"
    camera.statuses = {"OPTIONS": 403, "PLAY": 418}
    assert await answer("OPTIONS") == "403 Forbidden"
    assert await answer("PLAY") == "418 Refused"
    assert not reader.ended.is_set()
    assert await answer("TEARDOWN") == "200 OK"
    await async_settle()
    assert reader.ended.is_set()
    assert not camera.playing
    camera.statuses = {}


async def test_requests_in_pieces() -> None:
    """Test that requests are read however they come, packets left aside."""
    camera = FakeRtspCamera(digests=())
    probe = _Probe()
    near = connect_in_memory(probe, camera.accept())
    near.write(b"$\x01\x00\x02ab" + b"OPTIONS * RTSP/1.0\r\nCont")
    near.write(b"ent-Length: 3\r\n\r\nab")
    await async_settle()
    assert not probe.received
    near.write(b"cOPTIONS * RTSP/1.0\r\nCSeq: 7\r\n\r\n")
    await async_settle()
    assert bytes(probe.received).startswith(
        b"RTSP/1.0 400 Bad Request\r\nCSeq: 0\r\n\r\nRTSP/1.0 200 OK\r\nCSeq: 7\r\n"
    )
    # What follows the end of the session gets no answer.
    camera.requests.clear()
    near.write(
        b"TEARDOWN * RTSP/1.0\r\nCSeq: 8\r\n\r\nOPTIONS * RTSP/1.0\r\nCSeq: 9\r\n\r\n"
    )
    await async_settle()
    assert [request.method for request in camera.requests] == ["TEARDOWN"]
    assert probe.events == ["made", "eof", "lost None"]


@pytest.mark.parametrize(
    ("options", "rate", "group", "slices"),
    [({}, 25, 10, 1), ({"rate": 15, "group": 4, "slices": 2}, 15, 4, 2)],
)
def test_film_of_pictures(
    codec: str, options: dict[str, int], rate: int, group: int, slices: int
) -> None:
    """Test that a film shows the pictures it is made of, in their order."""
    colours = [(240, 20, 20), (20, 240, 20), (20, 20, 240)] * 4
    film = encode_film(
        codec,
        (np.full((64, 96, 3), colour, np.uint8) for colour in colours),
        **options,
    )

    name = "h264" if codec == "H264" else "hevc"
    with av.open(BytesIO(film), "r", format=name) as shown:
        assert shown.streams.video[0].codec_context.framerate == rate
        pictures = [
            picture.to_ndarray(format="bgr24") for picture in shown.decode(video=0)
        ]
    assert {picture.shape for picture in pictures} == {(64, 96, 3)}
    assert [picture.mean((0, 1)).argmax() for picture in pictures] == [0, 1, 2] * 4
    key = 5 if codec == "H264" else 20
    assert [
        [kind for unit in units if (kind := _kind(unit, codec)) in (key, 1)]
        for units in split_film(film, codec)
    ] == [[1 if place % group else key] * slices for place in range(12)]


@pytest.mark.parametrize("slices", [1, 2])
async def test_film(codec: str, slices: int) -> None:
    """Test that the pictures of a film are sent as they are, over and over."""
    film = _film(codec, slices=slices)
    camera, reader = await _pictures(codec, FILM, film=film)
    units = list(_units(reader, codec))
    pictures = reader.pictures()

    assert b"".join(b"\x00\x00\x01" + unit for unit in units) == film.replace(
        b"\x00\x00\x00\x01", b"\x00\x00\x01"
    )
    assert len(reader.times()) > len(units)
    assert [picture.key for picture in pictures] == [
        place % FILM_GROUP == 0 for place in range(FILM)
    ]
    assert set(_steps([picture.time for picture in pictures])) == {STEP}
    assert sum(_marked(reader)) == FILM
    sets = [unit for unit in units if _kind(unit, codec) in KEY_UNITS[codec][:-1]]
    description = camera.describe(ADDRESS)
    assert len(sets) == 2 * len({*sets})
    assert all(b64encode(unit) in description for unit in sets)

    camera.send_group()
    await async_settle()
    assert len(reader.pictures()) == FILM + FILM_GROUP
    assert reader.pictures()[FILM].units == pictures[0].units


async def test_film_of_small_slices(codec: str) -> None:
    """Test that the slices of a picture that fit in one packet make one picture."""
    grey = np.full((128, 128, 3), 128, np.uint8)
    film = encode_film(codec, [grey] * 4, slices=2)
    _, reader = await _pictures(codec, 8, film=film)

    assert [picture.key for picture in reader.pictures()] == [
        place % 4 == 0 for place in range(8)
    ]
    assert [picture.units for picture in reader.pictures()[1:4]] == [(1, 1)] * 3
    assert sum(_marked(reader)) == 8


async def test_another_film(codec: str) -> None:
    """Test that a film put in place on the way begins with a key picture."""
    camera, reader = await _pictures(codec, 3, film=_film(codec))
    camera.film = other = _film(codec, seed=1)
    camera.send()
    await async_settle()

    assert [picture.key for picture in reader.pictures()] == [True, False, False, True]
    # The parameter sets are those of the other film too, the slice is its own.
    assert list(_units(reader, codec))[-1] == split_film(other, codec)[0][-1]
    assert other != _film(codec)


@pytest.mark.parametrize(
    "film", [b"\0\0\1\x41\x80", b"\0\0\1\x41\x7f", b"\0\0\1\x67", b"no"]
)
def test_film_without_key_picture(film: bytes) -> None:
    """Test that a film no player could begin with is refused."""
    with pytest.raises(ValueError, match="key picture"):
        split_film(film, "H264")


@pytest.mark.usefixtures("socket_enabled")
async def test_real_port() -> None:
    """Test a camera on a real port: played, stopped, and back on the same port."""
    camera = FakeRtspCamera(digests=())
    port = await camera.async_serve()
    reader = FakeRtspReader()
    # The reader stays on the network when the client is kept off it.
    with patch.object(
        asyncio.get_running_loop(), "create_connection", camera.async_connect
    ):
        assert await reader.async_open(camera.address("stream2")) == 200
    assert not camera.dials
    assert camera.address("stream2") == f"rtsp://127.0.0.1:{port}/stream2"
    camera.send_group()
    await async_until(lambda: len(reader.pictures()) == 10)
    camera.close()
    await reader.ended.wait()
    with pytest.raises(ConnectionRefusedError):
        await FakeRtspReader().async_open(camera.address())

    assert await camera.async_serve() == port
    assert await (again := FakeRtspReader()).async_open(camera.address()) == 200
    again.close()
    await async_until(lambda: not camera.opened)
    camera.close()


async def test_run_at_the_pace_of_the_pictures() -> None:
    """Test that the pictures are sent at their rate until the end is asked for."""
    camera = FakeRtspCamera(digests=(), rate=100)
    reader = await _watch(camera)
    began = asyncio.get_running_loop().time()
    task = asyncio.create_task(camera.async_run())
    await async_until(lambda: len(reader.pictures()) > 5)
    assert asyncio.get_running_loop().time() - began >= 5 * 0.0099
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    await async_settle()
    sent = len(reader.pictures())
    await asyncio.sleep(0.03)
    assert len(reader.pictures()) == sent


async def test_until_gives_up() -> None:
    """Test that a condition that never holds fails the test that waits for it."""
    with (
        patch("tests.wire_rtsp._PATIENCE", 0.01),
        pytest.raises(TimeoutError),
    ):
        await async_until(lambda: False)


async def test_reader_goes_on_after_a_refused_transport() -> None:
    """Test that a reader refused its transport asks for another one at once."""
    camera = FakeRtspCamera(digests=())
    reader = FakeRtspReader(camera.accept)
    assert await reader.async_open(ADDRESS, transport="UDP") == 461
    # A connection that does not play gets nothing.
    camera.send()
    await async_settle()
    assert not reader.packets
    assert await reader.async_open(ADDRESS) == 200
    assert camera.connections == 1
    assert [request.method for request in camera.requests] == [
        "DESCRIBE",
        "SETUP",
        "SETUP",
        "SETUP",
        "PLAY",
    ]
    assert [request.fields for request in camera.requests[:3]] == [
        {"cseq": "1", "accept": "application/sdp"},
        {"cseq": "2", "transport": "RTP/AVP/UDP;unicast;client_port=0-1"},
        {"cseq": "3", "transport": "RTP/AVP/TCP;unicast;interleaved=0-1"},
    ]


def _read(address: str, count: int) -> list[tuple[int | None, bool]]:
    """Return the times and the key pictures FFmpeg reads at an address."""
    with av.open(address, options={"rtsp_transport": "tcp"}, timeout=10) as container:
        return [
            (packet.dts, packet.is_keyframe)
            for packet in islice(container.demux(video=0), count)
        ]


@pytest.mark.parametrize(
    ("options", "steps"),
    [
        ({}, {STEP}),
        ({"notes": "before"}, {STEP}),
        ({"marked_parameters": True}, {STEP}),
        ({"notes": "after"}, {0, STEP, 2 * STEP}),
        ({"equal_first": True}, {STEP, 2 * STEP}),
        (
            {"false_reports": True},
            {STEP, STEP + SECOND // 2, STEP - SECOND * 7 // 10},
        ),
        ({"rate": 10}, {9_000}),
    ],
)
@pytest.mark.usefixtures("socket_enabled")
async def test_ffmpeg_sees_the_defects(
    codec: str, options: dict[str, Any], steps: set[int]
) -> None:
    """Test the steps between the pictures FFmpeg reads, login included.

    FFmpeg gives no time to the very first picture. It moves the times by half
    a second forth, then by 0.7 s back, as the wall clock of the reports does.
    """
    camera = FakeRtspCamera(codec=codec, film=_film(codec), **options)
    await camera.async_serve()
    reading = asyncio.create_task(asyncio.to_thread(_read, camera.address(), 50))
    await async_until(lambda: camera.playing or reading.done())
    camera.send(100)
    pictures = await reading
    camera.close()

    assert pictures[0][0] is None
    times = [time for time, _ in pictures if time is not None]
    assert len(times) == 49
    assert set(_steps(times)) == steps
    assert [key for _, key in pictures] == [
        place % FILM_GROUP == 0 for place in range(50)
    ]
    assert {request.digest for request in camera.requests} == {"", "MD5"}


async def test_transport_gives_what_is_written(pair: Pair) -> None:
    """Test that bytes arrive later, in order, whatever becomes of their source."""
    near, far = await pair()
    source = bytearray(b"first")
    near.transport.write(source)
    source[:] = b"other"
    near.transport.write(memoryview(b"second"))
    near.transport.write(b"")
    assert not far.received
    await async_until(lambda: len(far.received) == 11)
    assert far.received == b"firstsecond"

    near.transport.write(bytes(4 * READ_SIZE))
    await async_until(lambda: len(far.received) == 11 + 4 * READ_SIZE)
    assert far.longest <= READ_SIZE
    assert near.transport.get_write_buffer_size() == 0


async def test_transport_of_a_reader_that_pauses(pair: Pair) -> None:
    """Test that what is not read waits with the one that wrote it, until it is."""
    near, far = await pair()
    far.transport.pause_reading()
    near.transport.write(bytes(LOAD))
    await asyncio.sleep(0.01)
    assert not far.received
    assert LOAD // 2 < near.transport.get_write_buffer_size() <= LOAD
    # The other way is not held back.
    far.transport.write(b"still there")
    await async_until(lambda: near.received)

    far.transport.resume_reading()
    await async_until(lambda: len(far.received) == LOAD)
    assert near.transport.get_write_buffer_size() == 0
    near.transport.write(b"next")
    await async_until(lambda: far.received.endswith(b"next"))


async def test_transport_closed(pair: Pair) -> None:
    """Test that closing waits until all is read, and that both ends learn it."""
    near, far = await pair()
    far.transport.pause_reading()
    near.transport.write(bytes(LOAD))
    near.transport.close()
    assert near.transport.is_closing()
    await asyncio.sleep(0.01)
    assert near.events == ["made"]
    near.transport.close()

    far.transport.resume_reading()
    await async_until(lambda: len(near.events) == 2 and len(far.events) == 3)
    assert len(far.received) == LOAD
    assert near.events == ["made", "lost None"]
    assert far.events == ["made", "eof", "lost None"]


@pytest.mark.parametrize("closing", [False, True])
async def test_transport_aborted(pair: Pair, closing: bool) -> None:
    """Test that aborting ends at once and loses what was not read.

    What is asked of the connection afterwards changes nothing.
    """
    near, far = await pair()
    far.transport.pause_reading()
    near.transport.write(bytes(LOAD))
    if closing:
        near.transport.close()
    near.transport.abort()
    assert near.events == ["made"]
    await async_until(lambda: len(near.events) == 2)
    assert near.events == ["made", "lost None"]
    assert far.events == ["made"]
    near.transport.write(b"too late")
    near.transport.abort()

    far.transport.resume_reading()
    await async_until(lambda: len(far.events) > 1)
    assert len(far.received) < LOAD
    assert not far.received.endswith(b"too late")
    assert near.events == ["made", "lost None"]


async def test_transport_aborted_after_a_word(pair: Pair) -> None:
    """Test that what the other end was reading still arrives."""
    near, far = await pair()
    near.transport.write(b"last word")
    near.transport.abort()
    await async_until(lambda: len(far.events) == 3)
    assert far.received == b"last word"
    assert far.events == ["made", "eof", "lost None"]


async def test_transport_aborted_after_its_end(pair: Pair) -> None:
    """Test that aborting a connection already closed changes nothing."""
    near, far = await pair()
    near.transport.write(b"last word")
    near.transport.close()
    near.transport.write(b"too late")
    far.transport.pause_reading()
    near.transport.abort()
    await async_until(lambda: len(near.events) == 2)
    far.transport.resume_reading()
    await async_until(lambda: len(far.events) == 3)
    assert far.received == b"last word"


async def test_transport_closed_by_both(pair: Pair) -> None:
    """Test that two ends that close at once both learn the end, once."""
    near, far = await pair()
    near.transport.write(b"nobody reads this")
    near.transport.close()
    near.transport.write(b"too late")
    far.transport.close()
    await async_until(lambda: len(near.events) > 1 and len(far.events) > 1)
    await asyncio.sleep(0.01)
    assert near.events == far.events == ["made", "lost None"]
    assert not far.received


async def test_transport_nobody_will_read(pair: Pair) -> None:
    """Test that a close waits no more once the other end closes unread."""
    near, far = await pair()
    far.transport.pause_reading()
    near.transport.write(bytes(LOAD))
    near.transport.close()
    await asyncio.sleep(0.01)
    assert near.events == ["made"]
    far.transport.close()
    # A socket tells an error here, which the transport in memory never does.
    await async_until(lambda: len(near.events) == 2)
    assert near.events[-1].startswith("lost")
    assert not far.received


async def test_transport_of_a_protocol_that_fails(pair: Pair) -> None:
    """Test that a failure on what arrives is told and ends the connection."""
    near, far = await pair()
    told: list[Any] = []
    asyncio.get_running_loop().set_exception_handler(
        lambda _, context: told.append(context["exception"])
    )
    far.failure = ValueError("what arrived is wrong")
    near.transport.write(b"wrong")
    await async_until(lambda: len(near.events) == 3 and len(far.events) == 2)
    assert told == [far.failure]
    assert far.events == ["made", "lost what arrived is wrong"]
    assert near.events == ["made", "eof", "lost None"]


async def test_transport_that_stays_open(pair: Pair) -> None:
    """Test that a protocol can wait before it closes in its turn."""
    near, far = await pair()
    far.stays = True
    near.transport.close()
    await async_until(lambda: len(far.events) == 2)
    await asyncio.sleep(0.01)
    assert far.events == ["made", "eof"]
    assert not far.transport.is_closing()
    far.transport.close()
    await async_until(lambda: len(far.events) == 3)
