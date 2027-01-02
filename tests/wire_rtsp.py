"""Both ends of the live video for the tests of the Tapo / Kasa client.

FakeRtspCamera serves the streams of a camera over RTSP, and FakeRtspReader
plays an address as a player does. The messages, the login and the packets
are written and read here a second time, apart from the client, so that a
mistake in one of them cannot hide in the other.

The camera has no clock of its own: a test tells what is sent and when.
send() gives the next pictures, with the sound due by then, to every viewer
that plays, and send_group() what is left of a group: a key picture and all
that follow it, then nothing more. Each viewer gets the video from its
beginning, at times and under numbers that belong to its connection, so
that a second session goes on from nowhere near the first one, as after a
restart of the camera. async_run() is the exception: it sends at the pace of
the pictures, which a player that watches the clock needs.

Without a film, the pictures are made-up units: they carry the kinds, the
headers and the fragments of real ones, and their position in the video, but
no decoder can read them. A film is an Annex B stream in the codec of the
camera, as encode_film() makes one: without B pictures, since its pictures
are sent in the order in which it holds them. It is repeated without end, and
another one given on the way begins at its first picture.

The options of the camera are the defects and the limits of the real ones:

- announced_rate above rate: the description, or the parameter sets of a
  film the test encodes that way, promise more pictures than are sent;
- false_reports: twice a second, each track gets a sender report whose wall
  clock jumps back and forth by some tenths of a second;
- notes: a note, or SEI unit, goes with every third picture, before its
  slices as the codecs want it, or alone in a packet after the picture has
  ended;
- equal_first: the second picture of a session has the time of the first;
- marked_parameters: the packets of the parameter sets have the marker that
  tells the end of a picture;
- limit and refusal: the viewers that play at once, on all streams together,
  and whether the next one is hung up on or answered a status when it asks
  to play;
- mute_from: from that session on, counted from 1, the sound comes without
  the pictures;
- slow: seconds before each answer;
- digests: the algorithms of the login, each with a challenge of its own;
- locked: every request is refused, whatever its login, by an answer that
  tells so in its first line and does not repeat the number of the request, as
  after too many wrong logins;
- session_timeout: seconds without any request after which send() hangs up on
  a viewer.

Others stand for models and moments that differ: join is the picture of the
video a session begins with, key_size and picture_size are the bytes of the
slice of a made-up picture, channel_shift moves the channels a client asks
for, full_controls names the tracks by full addresses, description replaces
the one of the camera, statuses gives the status a method is answered once
the login is right, 0 to hang up without an answer, and unreachable is the
error new connections in memory end with. Every option can change at any
time and applies from then on.

The camera wants the login on every request but OPTIONS, with the challenge
of the connection, and the name of the session as soon as there is one. It
ends the connection after a TEARDOWN, and leaves it open after a status that
refuses, so that it is for the client to end it.

async_connect() stands for the create_connection of the event loop, in
memory; async_serve() listens on a real port. MemoryTransport behaves as the
transport of a socket for what the client relies on: what is written arrives
at a later turn of the event loop, in pieces no longer than a read; what the
other end does not read stays in the write buffer, which close() waits for
and abort() drops; each end learns the end of the other in its turn; and a
protocol that fails on what it receives loses its connection, the failure
going to the exception handler of the event loop. It never asks a protocol to
pause its writing, and no other error ends a connection.

FakeRtspReader takes the factory of a protocol to reach it in memory, or
none to open real connections. async_open() goes through the requests of a
player and returns the status that ended them, async_request() sends any
other one, and packets keeps what comes. times() and numbers() read the
packets of a channel one by one. pictures() groups them as FFmpeg does: a
picture begins with the first unit that follows the slices of the one before
it, and has the time of that unit.
"""

import asyncio
from base64 import b64encode
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from fractions import Fraction
from functools import cache
import hashlib
from io import BytesIO
import re
import struct
from typing import Final, Literal, NamedTuple, override
from urllib.parse import quote, urlsplit

import av
import numpy as np

# Realm of the login, and the hash of each algorithm it can name.
REALM: Final = "TP-Link IP-Camera"
HASHES: Final = {"MD5": "md5", "SHA-256": "sha256"}

# Paths of the streams, two for each lens.
STREAMS: Final = frozenset({"stream1", "stream2", "stream6", "stream7"})

# Names of the tracks in the description, the pictures first.
CONTROLS: Final = ("track1", "track2")

# Ticks per second of the times of each track.
VIDEO_RATE: Final = 90_000
SOUND_RATE: Final = 8_000

# Sound packets per second, and the silence each one holds.
SOUND_PACE: Final = 50
SILENCE: Final = bytes([0xD5]) * (SOUND_RATE // SOUND_PACE)

# Payload types of the tracks.
VIDEO_PAYLOAD: Final = 96
SOUND_PAYLOAD: Final = 8

# Longest payload of a packet: a longer unit is cut into fragments.
LONGEST_PAYLOAD: Final = 1_400

# One picture out of so many has a note, the second one of a session first.
NOTE_INTERVAL: Final = 3

# Reports per second of each track, the wall clock of the first one in seconds
# since 1900, and how far the clock of each one is off, over and over: it jumps
# by 0.4 to 0.7 s from one to the next.
REPORT_PACE: Final = 2
REPORT_CLOCK: Final = 4_007_000_000
REPORT_DRIFTS: Final = (0.0, 0.5, -0.2, 0.3, -0.4)

# First time and first number of the first session, and what each session adds
# to those of the one before it.
FIRST_TIME: Final = 1_000_000_000
TIME_STEP: Final = 123_456_789
FIRST_NUMBER: Final = 1_000
NUMBER_STEP: Final = 1_000

# Longest piece a transport hands over at once, as one read of a socket.
READ_SIZE: Final = 256 * 1024

# First byte of an interleaved packet, and the end of the head of a message.
_INTERLEAVED: Final = 0x24
_HEAD_END: Final = b"\r\n\r\n"

# Reasons of the statuses in use.
_REASONS: Final = {
    200: "OK",
    400: "Bad Request",
    401: "Unauthorized",
    403: "Forbidden",
    404: "Not Found",
    453: "Not Enough Bandwidth",
    454: "Session Not Found",
    455: "Method Not Valid in This State",
    461: "Unsupported Transport",
    501: "Not Implemented",
}

# Methods the camera knows, and those that name the session once there is one.
_METHODS: Final = (
    "OPTIONS, DESCRIBE, SETUP, PLAY, GET_PARAMETER, SET_PARAMETER, TEARDOWN"
)
_SESSION_METHODS: Final = frozenset(
    {"SETUP", "PLAY", "GET_PARAMETER", "SET_PARAMETER", "TEARDOWN"}
)

# Pairs of an Authorization header, whose quoted values can hold escapes.
_PAIR: Final = re.compile(r'(\w+)=(?:"((?:[^"\\]|\\.)*)"|([^\s,]*))')
_ESCAPE: Final = re.compile(r"\\(.)")

# Start of a unit in an Annex B stream.
_UNIT_START: Final = re.compile(rb"\x00\x00\x01")

# Status, header fields and body of an answer.
type _Outcome = tuple[int, tuple[tuple[str, str], ...], bytes]

# Turns of the event loop that everything under way in memory needs to arrive.
_SETTLING: Final = 50

# Longest wait for a condition, in seconds, and the pause between two looks.
_PATIENCE: Final = 10
_LOOK: Final = 0.002


@dataclass(frozen=True, slots=True, kw_only=True)
class _Codec:
    """Units of a video codec: their kinds, and the made-up ones."""

    # Length of the header of a unit, in bytes, and largest kind.
    header: int
    mask: int
    parameters: frozenset[int]
    slices: range
    keys: frozenset[int]
    fragment: int
    # Made-up parameter sets, headers of the slices, and note.
    sets: tuple[bytes, ...]
    key: bytes
    other: bytes
    note: bytes
    # Encoder of the films, name of its options, and format of what it makes.
    encoder: str
    options: str
    format: str

    def kind(self, unit: bytes) -> int:
        """Return the kind of a unit, or of the packet that begins as one."""
        return unit[0] >> self.header - 1 & self.mask

    def is_key(self, units: tuple[bytes, ...]) -> bool:
        """Tell whether the units are those of a key picture."""
        return any(self.kind(unit) in self.keys for unit in units)

    def payloads(self, unit: bytes) -> Iterator[bytes]:
        """Yield the payloads of a unit: itself, or its fragments."""
        if len(unit) <= LONGEST_PAYLOAD:
            yield unit
            return
        head = (
            bytes([unit[0] & 0xE0 | self.fragment])
            if self.header == 1
            else bytes([unit[0] & 0x81 | self.fragment << 1, unit[1]])
        )
        body = unit[self.header :]
        room = LONGEST_PAYLOAD - len(head) - 1
        for at in range(0, len(body), room):
            place = (not at) << 7 | (at + room >= len(body)) << 6
            yield head + bytes([place | self.kind(unit)]) + body[at : at + room]


_CODECS: Final = {
    "H264": _Codec(
        header=1,
        mask=0x1F,
        parameters=frozenset({7, 8}),
        slices=range(1, 6),
        keys=frozenset({5}),
        fragment=28,
        sets=(b"\x67\x64\x00\x1f\xac\xd9\x40", b"\x68\xeb\xe3\xcb"),
        key=b"\x65",
        other=b"\x41",
        note=b"\x06\x05\x04note\x80",
        encoder="libx264",
        options="x264-params",
        format="h264",
    ),
    "H265": _Codec(
        header=2,
        mask=0x3F,
        parameters=frozenset({32, 33, 34}),
        slices=range(32),
        keys=frozenset(range(16, 22)),
        fragment=49,
        sets=(
            b"\x40\x01\x0c\x01\xff\xff",
            b"\x42\x01\x01\x01\x60",
            b"\x44\x01\xc1\x72\xb4",
        ),
        key=b"\x26\x01",
        other=b"\x02\x01",
        note=b"\x4e\x01\x05\x04note\x80",
        encoder="libx265",
        options="x265-params",
        format="hevc",
    ),
}


class FakeMessage(NamedTuple):
    """Request or answer, its header fields by lower-case name."""

    start: str
    fields: dict[str, str]
    body: bytes

    @property
    def status(self) -> int:
        """Return the status of an answer."""
        return int(self.start.split(" ")[1])


class FakeRequest(NamedTuple):
    """Request a camera received.

    The connection is counted from 1. The status is the one answered, 0 when
    the camera hung up instead. The digest is the algorithm of the login the
    camera accepted, empty without one.
    """

    method: str
    url: str
    connection: int
    status: int
    digest: str
    fields: dict[str, str]


class FakeTrack(NamedTuple):
    """Track of a description a reader received."""

    kind: str
    payload: int
    codec: str
    control: str


class FakePicture(NamedTuple):
    """Picture a reader received: its time, and the kinds of its units."""

    time: int
    key: bool
    units: tuple[int, ...]


async def async_settle() -> None:
    """Let everything under way in memory arrive, and all that follows from it."""
    for _ in range(_SETTLING):
        await asyncio.sleep(0)


async def async_until(condition: Callable[[], object]) -> None:
    """Wait until a condition holds, which the network of a test may delay."""
    async with asyncio.timeout(_PATIENCE):
        while not condition():
            await asyncio.sleep(_LOOK)


def encode_film(
    codec: str,
    pictures: Iterable[np.ndarray],
    *,
    rate: int = 25,
    group: int = 10,
    slices: int = 1,
) -> bytes:
    """Return a film of pictures given as rows of blue, green and red points.

    The rate is the one its parameter sets announce. The sides of a picture
    are even, and of 32 points at least for H.265.
    """
    known = _CODECS[codec]
    frames = [av.VideoFrame.from_ndarray(each, format="bgr24") for each in pictures]
    with av.open(film := BytesIO(), "w", format=known.format) as container:
        video = container.add_stream(
            known.encoder,
            rate=rate,
            width=frames[0].width,
            height=frames[0].height,
            pix_fmt="yuv420p",
            options={
                "preset": "ultrafast",
                known.options: (
                    f"keyint={group}:min-keyint={group}:scenecut=0:open-gop=0"
                    f":bframes=0:slices={slices}:log-level=none"
                ),
            },
        )
        assert isinstance(video, av.VideoStream)
        for frame in (*frames, None):
            container.mux(video.encode(frame))
    return film.getvalue()


@cache
def split_film(film: bytes, codec: str) -> tuple[tuple[bytes, ...], ...]:
    """Return the units of each picture of an Annex B stream.

    What precedes the first slice of a picture belongs to it.
    """
    known = _CODECS[codec]
    starts = [found.end() for found in _UNIT_START.finditer(film)]
    pictures: list[list[bytes]] = []
    pending: list[bytes] = []
    for start, end in zip(
        starts, [*(at - 3 for at in starts[1:]), len(film)], strict=False
    ):
        pending.append(unit := film[start:end].rstrip(b"\x00"))
        if known.kind(unit) in known.slices:
            if not pictures or unit[known.header] & 0x80:
                pictures.append([])
            pictures[-1] += pending
            pending = []
    if not pictures or not known.is_key(tuple(pictures[0])):
        raise ValueError("A film begins with a key picture")
    return tuple(map(tuple, pictures))


def _encoded(start: str, *fields: tuple[str, str], body: bytes = b"") -> bytes:
    """Return a message as it travels."""
    if body:
        fields += (("Content-Length", str(len(body))),)
    return (
        "\r\n".join([start, *(f"{name}: {value}" for name, value in fields)]).encode()
        + _HEAD_END
        + body
    )


def _take(kept: bytearray) -> Iterator[FakeMessage | tuple[int, bytes]]:
    """Take the messages and the packets that are whole off the bytes received."""
    while len(kept) >= 4:
        if kept[0] == _INTERLEAVED:
            if len(kept) < (end := 4 + int.from_bytes(kept[2:4])):
                return
            taken: FakeMessage | tuple[int, bytes] = (kept[1], bytes(kept[4:end]))
        else:
            if (stop := kept.find(_HEAD_END)) < 0:
                return
            start, *lines = kept[:stop].decode().split("\r\n")
            fields = {
                name.strip().lower(): value.strip()
                for name, _, value in (line.partition(":") for line in lines)
            }
            end = stop + len(_HEAD_END) + int(fields.get("content-length", 0))
            if len(kept) < end:
                return
            taken = FakeMessage(start, fields, bytes(kept[stop + 4 : end]))
        del kept[:end]
        yield taken


class MemoryTransport(asyncio.Transport):
    """One end of a connection in memory."""

    _peer: MemoryTransport

    def __init__(self, protocol: asyncio.BaseProtocol) -> None:
        """Serve a protocol, which connect_in_memory joins to another one."""
        super().__init__()
        self._protocol = protocol
        # What arrived and was not handed over; an empty piece is the end.
        self._arrived: deque[bytes] = deque()
        self._paused = self._closing = self._lost = False
        # What the protocol failed with, which it is told at the end.
        self._failure: Exception | None = None

    def join(self, peer: MemoryTransport) -> None:
        """Send to the other end what is written here."""
        self._peer = peer

    @override
    def write(self, data: bytes | bytearray | memoryview) -> None:
        """Send bytes, which are copied at once."""
        if not self._lost:
            for at in range(0, len(data), READ_SIZE):
                self._peer.arrive(bytes(data[at : at + READ_SIZE]))

    @override
    def get_write_buffer_size(self) -> int:
        """Return how much the other end leaves unread."""
        return self._peer.unread

    @override
    def is_closing(self) -> bool:
        """Tell whether the connection ends or has ended."""
        return self._closing

    @override
    def pause_reading(self) -> None:
        """Leave what arrives to the other end."""
        self._paused = True

    @override
    def resume_reading(self) -> None:
        """Take what waits and what arrives."""
        self._paused = False
        for _ in self._arrived:
            asyncio.get_running_loop().call_soon(self._hand_over)

    @override
    def close(self) -> None:
        """Stop reading, and end once the other end has read everything."""
        self._closing = True
        self._arrived.clear()
        self._peer.drained()
        self.drained()

    @override
    def abort(self) -> None:
        """End at once: what the other end leaves unread is lost."""
        if not self._lost:
            self._peer.forget()
            self.close()

    @property
    def unread(self) -> int:
        """Return how much waits for the protocol to read again."""
        return sum(map(len, self._arrived)) if self._paused else 0

    def forget(self) -> None:
        """Drop what waits for the protocol to read again."""
        if self._paused:
            self._arrived.clear()

    def arrive(self, piece: bytes) -> None:
        """Take a piece the other end sent, unless nobody reads any more."""
        if not self._closing:
            self._arrived.append(piece)
            asyncio.get_running_loop().call_soon(self._hand_over)

    def drained(self) -> None:
        """End a connection being closed once nothing is left to send."""
        if self._closing and not self._lost and not self._peer.unread:
            self._lost = True
            asyncio.get_running_loop().call_soon(self._end)

    def _end(self) -> None:
        """Tell both ends, the other one after what it has yet to read."""
        self._protocol.connection_lost(self._failure)
        self._peer.arrive(b"")

    def _hand_over(self) -> None:
        """Give the oldest piece to the protocol, unless it does not read."""
        if self._paused or not self._arrived:
            return
        assert isinstance(self._protocol, asyncio.Protocol)
        if piece := self._arrived.popleft():
            try:
                self._protocol.data_received(piece)
            except Exception as err:  # noqa: BLE001
                self._failure = err
                asyncio.get_running_loop().call_exception_handler(
                    {"message": "A protocol failed on its data", "exception": err}
                )
                self.abort()
        elif not self._protocol.eof_received():
            self.close()
        self._peer.drained()


def connect_in_memory(
    client: asyncio.Protocol, server: asyncio.Protocol
) -> MemoryTransport:
    """Connect two protocols; return the transport of the first one."""
    near, far = MemoryTransport(client), MemoryTransport(server)
    near.join(far)
    far.join(near)
    server.connection_made(far)
    client.connection_made(near)
    return near


class _Viewer:
    """Session of a client: the tracks it asked for and where its video stands."""

    def __init__(self, camera: FakeRtspCamera, number: int) -> None:
        """Begin the session of a connection."""
        self._camera = camera
        self._number = number
        self.session = f"{0xA0B0C000 + number:08X}"
        # Channel of the packets of each track the client asked for.
        self.channels: dict[int, int] = {}
        self.mute = False
        # Packets, and their bytes, sent on each track so far.
        self._packets, self._bytes = [0, 0], [0, 0]
        # Pictures sent so far, the place in the video of the next one, and
        # the film this place is in.
        self._pictures, self._place = 0, camera.join
        self._film = camera.film
        # Seconds since the session began, by the pictures sent, and the time
        # of the last picture.
        self._elapsed = Fraction(0)
        self._time = 0

    def ssrc(self, track: int) -> int:
        """Return the source of the packets of a track."""
        return 0x10000000 + 2 * self._number + track

    @property
    def between_groups(self) -> bool:
        """Tell whether the next picture is a key picture."""
        return self._camera.codec_units.is_key(self._units())

    def _units(self) -> tuple[bytes, ...]:
        """Return the units of the next picture."""
        if self._camera.film is not self._film:
            self._film, self._place = self._camera.film, 0
        return self._camera.units(self._place)

    def _at(self, track: int, seconds: Fraction) -> int:
        """Return the time of a track that long after the session began."""
        rate = SOUND_RATE if track else VIDEO_RATE
        return (
            FIRST_TIME
            + self._number * TIME_STEP
            + round(seconds * rate)
            + round(self._camera.shift * rate)
        ) % 2**32

    def picture(self) -> bytes:
        """Return the next picture, with the sound and the reports due by then."""
        units = self._units()
        if not (self._camera.equal_first and self._pictures == 1):
            self._time = self._at(0, self._elapsed)
        sent = [] if self.mute else [*self._pictured(units)]
        while (played := Fraction(self._packets[1], SOUND_PACE)) <= self._elapsed:
            sent.append(self._packet(1, self._at(1, played), SILENCE, marker=False))
        turn, since = divmod(self._pictures, max(1, self._camera.rate // REPORT_PACE))
        if self._camera.false_reports and not since:
            sent += (self._report(track, turn) for track in (0, 1))
        self._pictures += 1
        self._place += 1
        self._elapsed += Fraction(1, self._camera.rate)
        return b"".join(sent)

    def _pictured(self, units: tuple[bytes, ...]) -> Iterator[bytes]:
        """Yield the packets of a picture, and of the note that goes with it."""
        camera, codec = self._camera, self._camera.codec_units
        noted = self._pictures % NOTE_INTERVAL == 1
        if noted and camera.notes == "before":
            first = next(
                at for at, unit in enumerate(units) if codec.kind(unit) in codec.slices
            )
            units = (*units[:first], codec.note, *units[first:])
        for unit in units:
            *others, last = codec.payloads(unit)
            for payload in others:
                yield self._packet(0, self._time, payload, marker=False)
            yield self._packet(
                0,
                self._time,
                last,
                marker=unit is units[-1]
                or (camera.marked_parameters and codec.kind(unit) in codec.parameters),
            )
        if noted and camera.notes == "after":
            yield self._packet(0, self._time, codec.note, marker=True)

    def _packet(self, track: int, time: int, payload: bytes, *, marker: bool) -> bytes:
        """Return the next packet of a track, nothing for one nobody asked for."""
        number = FIRST_NUMBER + self._number * NUMBER_STEP + self._packets[track]
        self._packets[track] += 1
        self._bytes[track] += len(payload)
        return self._framed(
            track,
            0,
            struct.pack(
                ">BBHII",
                0x80,
                marker << 7 | (SOUND_PAYLOAD if track else VIDEO_PAYLOAD),
                number % 2**16,
                time,
                self.ssrc(track),
            )
            + payload,
        )

    def _report(self, track: int, turn: int) -> bytes:
        """Return a sender report of a track, whose wall clock is off."""
        clock = (
            REPORT_CLOCK
            + float(self._elapsed)
            + REPORT_DRIFTS[turn % len(REPORT_DRIFTS)]
        )
        return self._framed(
            track,
            1,
            struct.pack(
                ">BBHIIIIII",
                0x80,
                200,
                6,
                self.ssrc(track),
                int(clock),
                int(clock % 1 * 2**32),
                self._at(track, self._elapsed),
                self._packets[track],
                self._bytes[track],
            ),
        )

    def _framed(self, track: int, offset: int, packet: bytes) -> bytes:
        """Return a packet for the channel of its track, nothing without one."""
        if (channel := self.channels.get(track)) is None:
            return b""
        return struct.pack(">BBH", _INTERLEAVED, channel + offset, len(packet)) + packet


class _Connection(asyncio.Protocol):
    """Connection of a client to the camera."""

    transport: asyncio.Transport

    def __init__(self, camera: FakeRtspCamera, number: int) -> None:
        """Serve the client of a connection."""
        self._camera = camera
        self._number = number
        self._received = bytearray()
        self._answers: set[asyncio.TimerHandle] = set()
        self.viewer: _Viewer | None = None
        self.playing = False
        # When the client last sent a request.
        self.asked = 0.0

    @property
    def nonce(self) -> str:
        """Return the challenge of the connection, which no other one takes."""
        return hashlib.md5(f"nonce {self._number}".encode()).hexdigest()

    @override
    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        """Keep the transport."""
        assert isinstance(transport, asyncio.Transport)
        self.transport = transport
        self._camera.opened.add(self)

    @override
    def connection_lost(self, exc: Exception | None) -> None:
        """Forget the viewer, and what was not answered yet."""
        self._camera.opened.discard(self)
        for answer in self._answers:
            answer.cancel()

    @override
    def data_received(self, data: bytes) -> None:
        """Answer the requests, at once or after a while; drop the packets."""
        self._received += data
        for taken in _take(self._received):
            if isinstance(taken, FakeMessage):
                loop = asyncio.get_running_loop()
                self.asked = loop.time()
                if self._camera.slow:
                    self._answers.add(
                        loop.call_later(self._camera.slow, self._answer, taken)
                    )
                else:
                    self._answer(taken)

    def _answer(self, request: FakeMessage) -> None:
        """Answer a request unless the client left, and keep it."""
        if self.transport.is_closing():
            return
        method, url, _ = request.start.split(" ")
        digest = self._login(method, url, request.fields)
        locked = self._camera.locked
        status, fields, body = (
            (400, (("Allow", _METHODS),), b"")
            if locked
            else self._outcome(method, url, request.fields, digest)
        )
        self._camera.requests.append(
            FakeRequest(
                method, url, self._number, status, digest or "", dict(request.fields)
            )
        )
        if status:
            reason = "Server is locked" if locked else _REASONS.get(status, "Refused")
            self.transport.write(
                _encoded(
                    f"RTSP/1.0 {status} {reason}",
                    *(() if locked else (("CSeq", request.fields.get("cseq", "0")),)),
                    *fields,
                    *(self._challenges() if status == 401 else ()),
                    body=body,
                )
            )
        if not status or (method, status) == ("TEARDOWN", 200):
            self.transport.close()

    def _challenges(self) -> Iterator[tuple[str, str]]:
        """Yield the header fields that ask for a login, one per algorithm.

        MD5 is the algorithm of a challenge that names none.
        """
        for name in self._camera.digests:
            yield (
                "WWW-Authenticate",
                f'Digest realm="{REALM}", nonce="{self.nonce}"'
                + ("" if name == "MD5" else f', algorithm={name}, qop="auth"'),
            )

    def _login(self, method: str, url: str, fields: dict[str, str]) -> str | None:
        """Return the algorithm of the login of a request, None when it is wrong.

        A camera without any algorithm accepts every request.
        """
        camera = self._camera
        if not camera.digests:
            return ""
        scheme, _, rest = fields.get("authorization", "").partition(" ")
        given = {
            found[1]: found[3] if found[2] is None else _ESCAPE.sub(r"\1", found[2])
            for found in _PAIR.finditer(rest)
        }
        name = given.get("algorithm", "MD5")
        if scheme != "Digest" or name not in camera.digests:
            return None

        def hashed(*parts: str) -> str:
            """Return the hash of a text made of parts."""
            return hashlib.new(HASHES[name], ":".join(parts).encode()).hexdigest()

        quality = (
            {}
            if name == "MD5"
            else {
                "nc": given.get("nc", ""),
                "cnonce": given.get("cnonce", ""),
                "qop": "auth",
            }
        )
        expected = {
            "username": camera.username,
            "realm": REALM,
            "nonce": self.nonce,
            "uri": url,
            "response": hashed(
                hashed(camera.username, REALM, camera.password),
                self.nonce,
                *quality.values(),
                hashed(method, url),
            ),
            **quality,
            **({"algorithm": name} if quality else {}),
        }
        return name if given == expected else None

    def _outcome(
        self, method: str, url: str, fields: dict[str, str], digest: str | None
    ) -> _Outcome:
        """Return the status, the header fields and the body of an answer."""
        camera, viewer = self._camera, self.viewer
        if "cseq" not in fields:
            return 400, (), b""
        if digest is None and method != "OPTIONS":
            return 401, (), b""
        if method in camera.statuses:
            return camera.statuses[method], (), b""
        if (
            viewer is not None
            and method in _SESSION_METHODS
            and fields.get("session") != viewer.session
        ):
            return 454, (), b""
        match method, urlsplit(url).path.strip("/").split("/"):
            case "OPTIONS", _:
                return 200, (("Public", _METHODS),), b""
            case "DESCRIBE", [stream] if stream in STREAMS:
                return (
                    200,
                    (("Content-Type", "application/sdp"), ("Content-Base", f"{url}/")),
                    camera.describe(url),
                )
            case "SETUP", [stream, control] if (
                stream in STREAMS and control in CONTROLS[: 1 + camera.sound]
            ):
                return self._set_up(
                    CONTROLS.index(control), fields.get("transport", "")
                )
            case (("DESCRIBE" | "SETUP"), _):
                return 404, (), b""
            case "PLAY", _ if viewer is None:
                return 455, (), b""
            case "PLAY", _ if not self.playing and camera.playing >= camera.limit:
                return 0 if camera.refusal == "close" else 453, (), b""
            case "PLAY", _:
                assert viewer is not None
                if not self.playing:
                    self.playing = True
                    viewer.mute = camera.count_session()
                return (
                    200,
                    (("Session", viewer.session), ("Range", "npt=0.000-")),
                    b"",
                )
            case (("GET_PARAMETER" | "SET_PARAMETER" | "TEARDOWN"), _):
                return 200, (), b""
        return 501, (), b""

    def _set_up(self, track: int, transport: str) -> _Outcome:
        """Prepare a track over the connection, the one way the camera takes."""
        if "/TCP" not in transport:
            return 461, (), b""
        if self.viewer is None:
            self.viewer = _Viewer(self._camera, self._number)
        asked = re.search(r"interleaved=(\d+)", transport)
        channel = (int(asked[1]) if asked else 2 * track) + self._camera.channel_shift
        self.viewer.channels[track] = channel
        return (
            200,
            (
                (
                    "Transport",
                    f"RTP/AVP/TCP;unicast;interleaved={channel}-{channel + 1}"
                    f";ssrc={self.viewer.ssrc(track):08X}",
                ),
                (
                    "Session",
                    f"{self.viewer.session};timeout={self._camera.session_timeout}",
                ),
            ),
            b"",
        )


@dataclass(kw_only=True)
class FakeRtspCamera:
    """Camera that serves its video over RTSP, as the module describes."""

    username: str = "camera-viewer"
    password: str = "synthetic@camera-password"
    codec: str = "H264"
    announced_rate: int = 25
    rate: int = 25
    group: int = 10
    sound: bool = True
    false_reports: bool = False
    notes: Literal["none", "before", "after"] = "none"
    equal_first: bool = False
    marked_parameters: bool = False
    limit: int = 2
    refusal: Literal["close", "status"] = "close"
    mute_from: int | None = None
    slow: float = 0
    digests: tuple[str, ...] = ("MD5",)
    locked: bool = False
    session_timeout: int = 15
    film: bytes | None = None
    key_size: int = 3_000
    picture_size: int = 200
    join: int = 0
    channel_shift: int = 0
    full_controls: bool = False
    description: bytes | None = None
    statuses: dict[str, int] = field(default_factory=dict)
    unreachable: OSError | None = None

    # Requests received, and addresses the client connected to in memory.
    requests: list[FakeRequest] = field(default_factory=list, init=False)
    dials: list[tuple[str, int]] = field(default_factory=list, init=False)
    # Connections open now, and how far the clock moved from where it began.
    opened: set[_Connection] = field(default_factory=set, init=False, repr=False)
    shift: float = field(default=0.0, init=False)
    _accepted: int = field(default=0, init=False)
    _sessions: int = field(default=0, init=False)
    _port: int = field(default=0, init=False)
    _server: asyncio.Server | None = field(default=None, init=False, repr=False)

    @property
    def connections(self) -> int:
        """Return how many connections the camera accepted so far."""
        return self._accepted

    @property
    def playing(self) -> int:
        """Return how many viewers play now."""
        return sum(connection.playing for connection in self.opened)

    @property
    def codec_units(self) -> _Codec:
        """Return the units of the codec of the pictures."""
        return _CODECS[self.codec]

    def address(self, stream: str = "stream1") -> str:
        """Return the address of a stream on the real port, with the account."""
        account = f"{quote(self.username, safe='')}:{quote(self.password, safe='')}@"
        return (
            f"rtsp://{account if self.digests else ''}127.0.0.1:{self._port}/{stream}"
        )

    def accept(self) -> asyncio.Protocol:
        """Return what serves the next connection."""
        self._accepted += 1
        return _Connection(self, self._accepted)

    async def async_connect[P: asyncio.Protocol](
        self, factory: Callable[[], P], host: str, port: int, **_: object
    ) -> tuple[asyncio.Transport, P]:
        """Connect a client in memory, as create_connection does over a socket."""
        self.dials.append((host, port))
        await asyncio.sleep(0)
        if self.unreachable is not None:
            raise self.unreachable
        protocol = factory()
        return connect_in_memory(protocol, self.accept()), protocol

    async def async_serve(self) -> int:
        """Listen on a real port of 127.0.0.1, always the same; return it."""
        self._server = await asyncio.get_running_loop().create_server(
            self.accept, "127.0.0.1", self._port
        )
        self._port = int(self._server.sockets[0].getsockname()[1])
        self.unreachable = None
        return self._port

    def count_session(self) -> bool:
        """Count a session that begins to play; tell whether it has no picture."""
        self._sessions += 1
        return self.mute_from is not None and self._sessions >= self.mute_from

    def units(self, place: int) -> tuple[bytes, ...]:
        """Return the units of the picture at a place of the video."""
        if self.film is not None:
            pictures = split_film(self.film, self.codec)
            return pictures[place % len(pictures)]
        codec = self.codec_units
        # The first bit of the slice tells that a picture begins, the others
        # hold its place.
        body = bytes([0x80 | place % 0x80])
        return (
            (codec.other + body * self.picture_size,)
            if place % self.group
            else (*codec.sets, codec.key + body * self.key_size)
        )

    def describe(self, url: str) -> bytes:
        """Return the description of a stream, given at its address."""
        if self.description is not None:
            return self.description
        codec = self.codec_units
        sets = [unit for unit in self.units(0) if codec.kind(unit) in codec.parameters]
        texts = [b64encode(unit).decode() for unit in sets]
        formats = (
            f"packetization-mode=1;profile-level-id={sets[0][1:4].hex().upper()}"
            f";sprop-parameter-sets={','.join(texts)}"
            if self.codec == "H264"
            else ";".join(
                f"sprop-{name}={text}"
                for name, text in zip(("vps", "sps", "pps"), texts, strict=True)
            )
        )
        controls = [
            f"{url}/{control}" if self.full_controls else control
            for control in CONTROLS
        ]
        return "\r\n".join(
            [
                "v=0",
                "o=- 14665860 31787219 1 IN IP4 127.0.0.1",
                's=Session streamed by "TP-LINK RTSP Server"',
                "t=0 0",
                f"m=video 0 RTP/AVP {VIDEO_PAYLOAD}",
                "c=IN IP4 0.0.0.0",
                "b=AS:4096",
                "a=range:npt=0-",
                f"a=framerate:{self.announced_rate}",
                f"a=control:{controls[0]}",
                f"a=rtpmap:{VIDEO_PAYLOAD} {self.codec}/{VIDEO_RATE}",
                f"a=fmtp:{VIDEO_PAYLOAD} {formats}",
                *(
                    (
                        f"m=audio 0 RTP/AVP {SOUND_PAYLOAD}",
                        f"a=rtpmap:{SOUND_PAYLOAD} PCMA/{SOUND_RATE}",
                        f"a=control:{controls[1]}",
                    )
                    if self.sound
                    else ()
                ),
                "",
            ]
        ).encode()

    def _viewers(self) -> Iterator[tuple[_Connection, _Viewer]]:
        """Yield who plays, and hang up on those that asked nothing for too long."""
        now = asyncio.get_running_loop().time()
        for connection in list(self.opened):
            if connection.playing and connection.viewer is not None:
                if now - connection.asked > self.session_timeout:
                    connection.transport.abort()
                else:
                    yield connection, connection.viewer

    def send(self, pictures: int = 1) -> None:
        """Send the next pictures to every viewer, each picture in one write."""
        for connection, viewer in self._viewers():
            for _ in range(pictures):
                connection.transport.write(viewer.picture())

    def send_group(self) -> None:
        """Send every viewer the pictures before its next key picture.

        A viewer whose last group is over gets a whole one.
        """
        for connection, viewer in self._viewers():
            connection.transport.write(viewer.picture())
            while not viewer.between_groups:
                connection.transport.write(viewer.picture())

    async def async_run(self) -> None:
        """Send the pictures at their pace, until cancelled."""
        while True:
            self.send()
            await asyncio.sleep(1 / self.rate)

    def jump(self, seconds: float) -> None:
        """Move the clock of the pictures and of the sound, back below 0."""
        self.shift += seconds

    def cut(self) -> None:
        """End every connection at once; the camera takes new ones."""
        for connection in list(self.opened):
            connection.transport.abort()

    def close(self) -> None:
        """End every connection and refuse new ones."""
        if self._server is not None:
            self._server.close()
            self._server = None
        self.unreachable = ConnectionRefusedError()
        self.cut()


class FakeRtspReader(asyncio.Protocol):
    """Player of an address, as the module describes."""

    def __init__(self, factory: Callable[[], asyncio.Protocol] | None = None) -> None:
        """Reach the protocol of a factory in memory, or real addresses without."""
        self._factory = factory
        self._received = bytearray()
        self._asked: deque[asyncio.Future[FakeMessage]] = deque()
        self._sequence = 0
        self.transport: asyncio.Transport | None = None
        self.session = ""
        self.tracks: list[FakeTrack] = []
        self.packets: list[tuple[int, bytes]] = []
        # Set once the connection is over, whoever ended it.
        self.ended = asyncio.Event()

    @override
    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        """Keep the transport."""
        assert isinstance(transport, asyncio.Transport)
        self.transport = transport

    @override
    def connection_lost(self, exc: Exception | None) -> None:
        """Tell that the connection is over, to the requests under way as well."""
        self.ended.set()
        for asked in self._asked:
            if not asked.done():
                asked.set_exception(ConnectionResetError("The connection is over"))

    @override
    def data_received(self, data: bytes) -> None:
        """Keep the packets, and give each answer to the oldest request."""
        self._received += data
        for taken in _take(self._received):
            if isinstance(taken, FakeMessage):
                if not (asked := self._asked.popleft()).done():
                    asked.set_result(taken)
            else:
                self.packets.append(taken)

    async def async_connect(self, address: str) -> None:
        """Connect to an address, whatever stands for the network of the client."""
        if self._factory is not None:
            connect_in_memory(self, self._factory())
            return
        loop, parts = asyncio.get_running_loop(), urlsplit(address)
        assert parts.hostname is not None
        assert parts.port is not None
        await type(loop).create_connection(
            loop, lambda: self, parts.hostname, parts.port
        )

    async def async_request(self, method: str, url: str, **fields: str) -> FakeMessage:
        """Send a request and return its answer, a description being kept.

        ConnectionResetError tells that the connection ended before.
        """
        assert self.transport is not None
        if self.ended.is_set():
            raise ConnectionResetError("The connection is over")
        self._sequence += 1
        asked: asyncio.Future[FakeMessage] = asyncio.get_running_loop().create_future()
        self._asked.append(asked)
        self.transport.write(
            _encoded(
                f"{method} {url} RTSP/1.0",
                *(
                    {"CSeq": str(self._sequence)}
                    | ({"Session": self.session} if self.session else {})
                    | fields
                ).items(),
            )
        )
        answer = await asked
        assert answer.fields["cseq"] == str(self._sequence)
        if answer.fields.get("content-type") == "application/sdp":
            self.tracks = [*_tracks(answer.body.decode())]
        if session := answer.fields.get("session"):
            self.session = session.partition(";")[0]
        return answer

    async def async_open(self, address: str, *, transport: str = "TCP") -> int:
        """Play an address; return the first status that is no success, or 200.

        The status is 0 when the connection ended without an answer. A reader
        that was refused its transport goes on over the same connection when
        it is opened again with another one.
        """
        if self.transport is None:
            await self.async_connect(address)
        try:
            if not self.tracks:
                answer = await self.async_request(
                    "DESCRIBE", address, Accept="application/sdp"
                )
                if answer.status != 200:
                    return answer.status
            for index, track in enumerate(self.tracks):
                channels = f"{2 * index}-{2 * index + 1}"
                answer = await self.async_request(
                    "SETUP",
                    track.control
                    if "://" in track.control
                    else f"{address}/{track.control}",
                    Transport=(
                        f"RTP/AVP/TCP;unicast;interleaved={channels}"
                        if transport == "TCP"
                        else f"RTP/AVP/{transport};unicast;client_port={channels}"
                    ),
                )
                if answer.status != 200:
                    return answer.status
            return (await self.async_request("PLAY", address)).status
        except ConnectionResetError:
            return 0

    def close(self) -> None:
        """Leave without a word, as a player that is killed."""
        assert self.transport is not None
        self.transport.abort()

    def _of(self, channel: int) -> Iterator[bytes]:
        """Yield the packets of a channel."""
        return (packet for given, packet in self.packets if given == channel)

    def times(self, channel: int = 0) -> list[int]:
        """Return the time of each packet of a channel, in the order they came."""
        return [int.from_bytes(packet[4:8]) for packet in self._of(channel)]

    def numbers(self, channel: int = 0) -> list[int]:
        """Return the number of each packet of a channel, in the order they came."""
        return [int.from_bytes(packet[2:4]) for packet in self._of(channel)]

    def pictures(self, channel: int = 0) -> list[FakePicture]:
        """Return the pictures of a channel, grouped and dated as FFmpeg does.

        Units that no slice follows make no picture.
        """
        codec = _CODECS[
            next(track.codec for track in self.tracks if track.kind == "video")
        ]
        pictures: list[tuple[int, list[int]]] = []
        for packet in self._of(channel):
            payload = packet[12:]
            if (kind := codec.kind(payload)) == codec.fragment:
                place = payload[codec.header]
                if not place & 0x80:
                    continue
                kind, first = place & codec.mask, payload[codec.header + 1] & 0x80
            else:
                first = payload[codec.header] & 0x80
            if not pictures or (
                pictures[-1][1][-1] in codec.slices
                and (kind not in codec.slices or first)
            ):
                pictures.append((int.from_bytes(packet[4:8]), []))
            pictures[-1][1].append(kind)
        return [
            FakePicture(time, not codec.keys.isdisjoint(units), tuple(units))
            for time, units in pictures
            if units[-1] in codec.slices
        ]


def _tracks(description: str) -> Iterator[FakeTrack]:
    """Yield the tracks of a description."""
    for section in description.split("\r\nm=")[1:]:
        media, *lines = section.split("\r\n")
        kind, _, _, payload = media.split(" ")
        attributes = dict(
            line.removeprefix("a=").split(":", 1) for line in lines if ":" in line
        )
        yield FakeTrack(
            kind,
            int(payload),
            attributes["rtpmap"].split(" ")[1].partition("/")[0],
            attributes["control"],
        )
