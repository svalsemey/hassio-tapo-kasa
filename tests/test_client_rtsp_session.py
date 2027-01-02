"""Tests for the RTSP session of the Tapo / Kasa client with a device.

The session plays the simulated camera of wire_rtsp, in memory, and answers
written by hand stand for the devices this camera does not imitate. The clock
of the event loop is stopped, so that each limit is checked at the second it
falls on. Whatever ends a session, the tests look at what it leaves: what the
device was told, the connection, the timers and the tasks.
"""

import asyncio
from collections import deque
from collections.abc import AsyncGenerator, Awaitable, Callable
import re
from typing import Any, Final, override
from unittest.mock import patch

from custom_components.tapo_kasa.client.errors import (
    TapoKasaAuthError,
    TapoKasaConnectionError,
    TapoKasaError,
    TapoKasaNoPictureError,
    TapoKasaRefusedError,
    TapoKasaResponseError,
    TapoKasaStreamBusyError,
    TapoKasaStreamLockedError,
    TapoKasaTimeoutError,
)
from custom_components.tapo_kasa.client.models import TapoKasaCredentials
from custom_components.tapo_kasa.client.rtsp import TapoKasaRtspTrack
from custom_components.tapo_kasa.client.rtsp_session import TapoKasaRtspSession
import pytest

from .loop_clock import LoopClock, stopped_clock
from .wire_rtsp import FakeRtspCamera, async_settle, connect_in_memory

HOST: Final = "192.0.2.40"
PORT: Final = 554
URL: Final = f"rtsp://{HOST}:{PORT}/stream1"

# Account of the simulated camera.
ACCOUNT: Final = TapoKasaCredentials(
    username="camera-viewer", password="synthetic@camera-password"
)

# Limits of a session, in seconds: its opening, an answer once it plays, a
# picture, and the signs of life for the 15 seconds of the simulated camera.
OPENING: Final = 8
ANSWER: Final = 5
PICTURE: Final = 5
PACE: Final = 6.5

# Requests of an opening that nothing disturbs, and those that end it.
OPEN: Final = ("DESCRIBE", "DESCRIBE", "SETUP", "SETUP", "PLAY")
TEARDOWN: Final = "TEARDOWN"

# Description of a stream without sound, written by hand.
DESCRIPTION: Final = (
    "v=0\r\nm=video 0 RTP/AVP 96\r\na=rtpmap:96 H264/90000\r\na=control:pictures\r\n"
)


class Sink:
    """What a session handed over."""

    def __init__(self) -> None:
        """Begin without anything."""
        self.tracks: tuple[TapoKasaRtspTrack, ...] = ()
        # Place of the track and content of each packet, and packets there were
        # at the end of each read that brought some.
        self.media: list[tuple[int, bytes]] = []
        self.reads: list[int] = []

    def tracks_received(self, tracks: tuple[TapoKasaRtspTrack, ...]) -> None:
        """Keep the tracks, which come once and first."""
        assert not self.tracks
        assert not self.media
        self.tracks = tracks

    def media_received(self, index: int, packet: bytearray) -> None:
        """Keep a packet."""
        self.media.append((index, bytes(packet)))

    def media_ended(self) -> None:
        """Note how many packets there are."""
        if len(self.media) > (self.reads[-1] if self.reads else 0):
            self.reads.append(len(self.media))


class Script(asyncio.Protocol):
    """Device that gives answers written by hand, one text for each request.

    The number of the request takes the place of its mark in the text. A
    request beyond the script gets no answer.
    """

    transport: asyncio.Transport

    def __init__(self, *answers: str) -> None:
        """Keep the answers to give."""
        self._answers = deque(answers)
        self.requests: list[str] = []

    @override
    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        """Keep the transport."""
        assert isinstance(transport, asyncio.Transport)
        self.transport = transport

    @override
    def data_received(self, data: bytes) -> None:
        """Keep a request, which comes in one piece, and answer it."""
        self.requests.append(request := data.decode())
        if self._answers:
            number = re.findall(r"CSeq: (\d+)\r\n", request)[0]
            self.transport.write(self._answers.popleft().replace("#", number).encode())

    @property
    def methods(self) -> list[str]:
        """Return the methods of the requests."""
        return [request.partition(" ")[0] for request in self.requests]

    async def async_connect[P: asyncio.Protocol](
        self, factory: Callable[[], P], host: str, port: int
    ) -> tuple[asyncio.Transport, P]:
        """Connect the session in memory."""
        protocol = factory()
        return connect_in_memory(protocol, self), protocol


def _reply(*fields: str, status: str = "200 OK", body: str = "") -> str:
    """Return an answer of a script, with its fields."""
    return "\r\n".join(
        (
            f"RTSP/1.0 {status}",
            "CSeq: #",
            *fields,
            *((f"Content-Length: {len(body)}",) if body else ()),
            "",
            body,
        )
    )


def _challenge(nonce: str) -> str:
    """Return a refusal that asks for a login."""
    return _reply(
        f'WWW-Authenticate: Digest realm="camera", nonce="{nonce}"',
        status="401 Unauthorized",
    )


@pytest.fixture(name="clock")
async def clock_fixture() -> AsyncGenerator[LoopClock]:
    """Stop the clock of the event loop."""
    with stopped_clock() as clock:
        yield clock


def _start(
    connect: Callable[..., Awaitable[Any]],
    *,
    host: str = HOST,
    account: TapoKasaCredentials = ACCOUNT,
    **options: Any,
) -> tuple[asyncio.Task[None], Sink]:
    """Start a session with what stands for the network; return its task and sink."""
    loop = asyncio.get_running_loop()
    sink = Sink()

    async def _async_play() -> None:
        """Play over that network."""
        with patch.object(loop, "create_connection", connect):
            await TapoKasaRtspSession(
                host, "stream1", account, sink, **options
            ).async_play()

    return loop.create_task(_async_play()), sink


async def _async_play(
    camera: FakeRtspCamera, **options: Any
) -> tuple[asyncio.Task[None], Sink]:
    """Start a session with a camera, and return once it plays."""
    task, sink = _start(camera.async_connect, **options)
    await async_settle()
    assert camera.playing == 1
    return task, sink


async def _async_cancel(task: asyncio.Task[None]) -> None:
    """Cancel a session, which nothing holds back."""
    task.cancel()
    await async_settle()
    assert task.cancelled()


async def _async_error(task: asyncio.Task[None]) -> TapoKasaError:
    """Return the error a session has just ended by."""
    await async_settle()
    assert task.done()
    assert isinstance(error := task.exception(), TapoKasaError)
    assert HOST not in f"{error}{error!r}"
    return error


def _methods(camera: FakeRtspCamera) -> list[str]:
    """Return the methods of the requests a camera received."""
    return [request.method for request in camera.requests]


def _assert_nothing_left(clock: LoopClock, camera: FakeRtspCamera) -> None:
    """Check that no connection, no timer and no task outlives the sessions."""
    assert not camera.opened
    assert not clock.timers
    assert asyncio.all_tasks() == {asyncio.current_task()}


async def test_opening(clock: LoopClock) -> None:
    """Test the requests that open a session, field by field."""
    camera = FakeRtspCamera()
    task, sink = await _async_play(camera)

    assert camera.dials == [(HOST, PORT)]
    assert camera.connections == 1
    assert [
        (
            request.method,
            request.url,
            request.status,
            {
                name: value
                for name, value in request.fields.items()
                if name not in ("cseq", "user-agent", "authorization")
            },
        )
        for request in camera.requests
    ] == [
        ("DESCRIBE", URL, 401, {"accept": "application/sdp"}),
        ("DESCRIBE", URL, 200, {"accept": "application/sdp"}),
        (
            "SETUP",
            f"{URL}/track1",
            200,
            {"transport": "RTP/AVP/TCP;unicast;interleaved=0-1"},
        ),
        (
            "SETUP",
            f"{URL}/track2",
            200,
            {
                "transport": "RTP/AVP/TCP;unicast;interleaved=2-3",
                "session": "A0B0C001",
            },
        ),
        ("PLAY", f"{URL}/", 200, {"range": "npt=0.000-", "session": "A0B0C001"}),
    ]
    assert [request.fields["cseq"] for request in camera.requests] == [*"12345"]
    assert {request.fields["user-agent"] for request in camera.requests} == {
        "Home Assistant"
    }
    assert [(track.kind, track.codec) for track in sink.tracks] == [
        ("video", "H264"),
        ("audio", "PCMA"),
    ]

    await _async_cancel(task)
    assert _methods(camera) == [*OPEN, TEARDOWN]
    assert (camera.requests[-1].url, camera.requests[-1].status) == (f"{URL}/", 200)
    _assert_nothing_left(clock, camera)


@pytest.mark.parametrize(
    ("digests", "chosen"),
    [
        (("MD5",), "MD5"),
        (("SHA-256",), "SHA-256"),
        (("MD5", "SHA-256"), "SHA-256"),
        ((), ""),
    ],
)
async def test_login(clock: LoopClock, digests: tuple[str, ...], chosen: str) -> None:
    """Test that every request after the challenge answers it, under one account."""
    account = TapoKasaCredentials(username='view"er\\1', password="pâss:word@")
    camera = FakeRtspCamera(
        digests=digests, username=account.username, password=account.password
    )
    task, _ = await _async_play(camera, account=account)
    await _async_cancel(task)

    played = camera.requests[bool(digests) :]
    assert [request.status for request in played] == [200] * 5
    assert {request.digest for request in played} == {chosen}
    logins = [request.fields.get("authorization") for request in played]
    assert len(set(logins)) == (5 if digests else 1)
    if chosen == "SHA-256":
        # The client draws a number for each request.
        assert (
            len({re.findall(r'cnonce="(\w{16})"', login or "")[0] for login in logins})
            == 5
        )
    assert account.password not in str(camera.requests)


async def test_ipv6_host_and_port(clock: LoopClock) -> None:
    """Test that an IPv6 host stands between brackets in the addresses alone."""
    camera = FakeRtspCamera()
    task, _ = await _async_play(camera, host="2001:db8::40", port=8554)
    await _async_cancel(task)

    assert camera.dials == [("2001:db8::40", 8554)]
    base = "rtsp://[2001:db8::40]:8554/stream1"
    assert [request.url for request in camera.requests] == [
        base,
        base,
        f"{base}/track1",
        f"{base}/track2",
        f"{base}/",
        f"{base}/",
    ]


async def test_tracks_named_by_full_addresses(clock: LoopClock) -> None:
    """Test that the full address of a track is asked for as it is."""
    camera = FakeRtspCamera(full_controls=True)
    task, _ = await _async_play(camera)
    await _async_cancel(task)

    assert [
        request.url for request in camera.requests if request.method == "SETUP"
    ] == [f"{URL}/track1", f"{URL}/track2"]


@pytest.mark.parametrize("shift", [0, 4])
async def test_media(clock: LoopClock, shift: int) -> None:
    """Test that the packets go to their track, whatever channel the device takes.

    The reports, on the channels between those of the packets, are dropped,
    and the sink learns the end of each read.
    """
    camera = FakeRtspCamera(channel_shift=shift, false_reports=True)
    task, sink = await _async_play(camera)
    for _ in range(3):
        camera.send()
        await async_settle()
    assert len(sink.reads) == 3
    assert {
        (index, packet[1] & 0x7F, len(packet) > 12) for index, packet in sink.media
    } == {(0, 96, True), (1, 8, True)}
    numbers = [
        [int.from_bytes(packet[2:4]) for place, packet in sink.media if place == index]
        for index in (0, 1)
    ]
    assert numbers == [
        [*range(numbers[index][0], numbers[index][0] + len(numbers[index]))]
        for index in (0, 1)
    ]

    await _async_cancel(task)
    received = len(sink.media)
    camera.send()
    await async_settle()
    assert len(sink.media) == received


@pytest.mark.parametrize(
    ("timeout", "pace"), [(15, PACE), (60, 29), (6, 2), (3, 1), (1, 1)]
)
async def test_signs_of_life(clock: LoopClock, timeout: int, pace: float) -> None:
    """Test that a session is kept up at half the time the device announces."""
    camera = FakeRtspCamera(session_timeout=timeout)
    task, _ = await _async_play(camera)
    camera.requests.clear()
    began = clock.now
    asked = []
    while clock.now < began + 5 * pace:
        await clock.async_pass(0.25)
        camera.send()
        await async_settle()
        asked += [clock.now - began] * len(camera.requests)
        assert {(request.method, request.url) for request in camera.requests} <= {
            ("OPTIONS", f"{URL}/")
        }
        camera.requests.clear()

    assert asked == [pace * turn for turn in range(1, 6)]
    assert camera.playing == 1
    await _async_cancel(task)
    _assert_nothing_left(clock, camera)


async def test_pictures_are_waited_for(clock: LoopClock) -> None:
    """Test that a session ends five seconds after its last picture, not sooner."""
    camera = FakeRtspCamera()
    task, _ = await _async_play(camera)
    await clock.async_pass(PICTURE - 0.25)
    camera.send()
    await clock.async_pass(PICTURE - 0.25)
    assert not task.done()

    await clock.async_pass(0.25)
    error = await _async_error(task)
    assert type(error) is TapoKasaNoPictureError
    assert _methods(camera) == [*OPEN, "OPTIONS", TEARDOWN]
    _assert_nothing_left(clock, camera)


async def test_sound_is_no_picture(clock: LoopClock) -> None:
    """Test that a session that only brings sound ends after five seconds."""
    camera = FakeRtspCamera(mute_from=1)
    task, sink = await _async_play(camera)
    for _ in range(PICTURE * 4 - 1):
        camera.send(6)
        await clock.async_pass(0.25)
    assert not task.done()

    await clock.async_pass(0.25)
    assert type(await _async_error(task)) is TapoKasaNoPictureError
    assert {index for index, _ in sink.media} == {1}
    assert _methods(camera) == [*OPEN, TEARDOWN]
    _assert_nothing_left(clock, camera)


async def test_pictures_are_watched_during_a_sign_of_life(clock: LoopClock) -> None:
    """Test that a late answer does not delay the end of a session without picture."""
    camera = FakeRtspCamera()
    task, _ = await _async_play(camera)
    await clock.async_pass(PACE - 3)
    camera.send()
    camera.slow = ANSWER - 1
    await clock.async_pass(PICTURE - 0.25)
    assert not task.done()

    await clock.async_pass(0.25)
    assert type(await _async_error(task)) is TapoKasaNoPictureError
    # The answer to the sign of life would come two seconds later.
    assert _methods(camera) == [*OPEN]
    _assert_nothing_left(clock, camera)


async def test_sign_of_life_without_an_answer(clock: LoopClock) -> None:
    """Test that a device that answers no more is left, though its pictures come."""
    camera = FakeRtspCamera()
    task, _ = await _async_play(camera)
    camera.slow = ANSWER + 1
    began = clock.now
    while not task.done():
        camera.send()
        await clock.async_pass(0.25)

    assert clock.now - began == PACE + ANSWER
    error = await _async_error(task)
    assert type(error) is TapoKasaTimeoutError
    assert isinstance(error.__cause__, TimeoutError)
    _assert_nothing_left(clock, camera)


async def test_slow_opening(clock: LoopClock) -> None:
    """Test that an opening may take eight seconds, which do not count later on."""
    camera = FakeRtspCamera(slow=OPENING / 5 - 0.25)
    task, _ = _start(camera.async_connect)
    await clock.async_pass(5 * camera.slow)
    assert camera.playing == 1

    camera.slow = 0
    for _ in range(OPENING):
        camera.send()
        await clock.async_pass(1)
    assert camera.playing == 1
    await _async_cancel(task)


@pytest.mark.parametrize(
    ("slow", "left"), [(OPENING / 2 + 1, []), (OPENING / 4 + 0.25, [TEARDOWN])]
)
async def test_opening_too_slow(clock: LoopClock, slow: float, left: list[str]) -> None:
    """Test that an opening is given up after eight seconds.

    The device is told when it has a session open by then.
    """
    camera = FakeRtspCamera(slow=slow)
    task, _ = _start(camera.async_connect)
    await clock.async_pass(OPENING - 0.25)
    assert not task.done()

    asked = _methods(camera)
    camera.slow = 0
    await clock.async_pass(0.25)
    error = await _async_error(task)
    assert type(error) is TapoKasaTimeoutError
    assert isinstance(error.__cause__, TimeoutError)
    assert _methods(camera) == [*asked, *left]
    _assert_nothing_left(clock, camera)


async def test_connection_that_never_opens(clock: LoopClock) -> None:
    """Test that a device that takes no connection is given up as well."""

    async def _async_connect(*_: object) -> None:
        """Wait for a device that is not there."""
        await asyncio.get_running_loop().create_future()

    task, _ = _start(_async_connect)
    await clock.async_pass(OPENING - 0.25)
    assert not task.done()
    await clock.async_pass(0.25)
    assert type(await _async_error(task)) is TapoKasaTimeoutError
    assert not clock.timers


@pytest.mark.parametrize(
    ("options", "expected", "cause", "asked"),
    [
        pytest.param(
            {"unreachable": ConnectionRefusedError()},
            TapoKasaRefusedError,
            ConnectionRefusedError,
            [],
            id="connection-refused",
        ),
        pytest.param(
            {"unreachable": OSError(113, "No route to host")},
            TapoKasaConnectionError,
            OSError,
            [],
            id="no-route",
        ),
        pytest.param(
            {"unreachable": TimeoutError()},
            TapoKasaTimeoutError,
            TimeoutError,
            [],
            id="no-answer-to-the-connection",
        ),
        pytest.param(
            {"statuses": {"DESCRIBE": 0}},
            TapoKasaConnectionError,
            None,
            OPEN[:2],
            id="cut-at-describe",
        ),
        pytest.param(
            {"statuses": {"DESCRIBE": 500}},
            TapoKasaResponseError,
            None,
            OPEN[:2],
            id="refused-at-describe",
        ),
        pytest.param(
            {"description": b"v=0\r\n"},
            TapoKasaResponseError,
            None,
            OPEN[:2],
            id="no-track",
        ),
        pytest.param(
            {"password": "another password"},
            TapoKasaAuthError,
            None,
            OPEN[:2],
            id="wrong-account",
        ),
        pytest.param(
            {"statuses": {"DESCRIBE": 403}},
            TapoKasaAuthError,
            None,
            OPEN[:2],
            id="forbidden-account",
        ),
        pytest.param(
            {"locked": True},
            TapoKasaStreamLockedError,
            None,
            OPEN[:1],
            id="locked",
        ),
        pytest.param(
            {"statuses": {"SETUP": 0}},
            TapoKasaStreamBusyError,
            TapoKasaConnectionError,
            OPEN[:3],
            id="cut-at-setup",
        ),
        pytest.param(
            {"statuses": {"SETUP": 500}},
            TapoKasaStreamBusyError,
            TapoKasaResponseError,
            OPEN[:3],
            id="refused-at-setup",
        ),
        pytest.param(
            {"statuses": {"SETUP": 401}},
            TapoKasaStreamBusyError,
            TapoKasaAuthError,
            [*OPEN[:3], "SETUP"],
            id="unauthorized-at-setup",
        ),
        pytest.param(
            {"limit": 0},
            TapoKasaStreamBusyError,
            TapoKasaConnectionError,
            OPEN,
            id="cut-at-play",
        ),
        pytest.param(
            {"limit": 0, "refusal": "status"},
            TapoKasaStreamBusyError,
            TapoKasaResponseError,
            [*OPEN, TEARDOWN],
            id="refused-at-play",
        ),
        pytest.param(
            {"statuses": {"PLAY": 403}},
            TapoKasaStreamBusyError,
            TapoKasaAuthError,
            [*OPEN, TEARDOWN],
            id="forbidden-at-play",
        ),
    ],
)
async def test_failed_opening(
    clock: LoopClock,
    options: dict[str, Any],
    expected: type[TapoKasaError],
    cause: type[Exception] | None,
    asked: list[str],
) -> None:
    """Test the error of each failure, and that the device is told when it stays."""
    camera = FakeRtspCamera(**options)
    task, _ = _start(camera.async_connect)
    error = await _async_error(task)

    assert type(error) is expected
    assert type(error.__cause__) is (cause or type(None))
    assert _methods(camera) == [*asked]
    if isinstance(error, TapoKasaAuthError):
        assert (error.code, error.method) == (camera.requests[-1].status, "DESCRIBE")
    _assert_nothing_left(clock, camera)


async def test_cut_session(clock: LoopClock) -> None:
    """Test that a session the device ends tells nothing to it any more."""
    camera = FakeRtspCamera()
    task, _ = await _async_play(camera)
    camera.send()
    camera.cut()
    error = await _async_error(task)

    assert type(error) is TapoKasaConnectionError
    assert _methods(camera) == [*OPEN]
    _assert_nothing_left(clock, camera)


async def test_refused_sign_of_life(clock: LoopClock) -> None:
    """Test that a session the device no longer knows is ended."""
    camera = FakeRtspCamera(statuses={"OPTIONS": 454})
    task, _ = await _async_play(camera)
    camera.send()
    await clock.async_pass(PACE - 2)
    camera.send()
    await clock.async_pass(2)

    assert type(await _async_error(task)) is TapoKasaResponseError
    assert _methods(camera) == [*OPEN, "OPTIONS", TEARDOWN]
    _assert_nothing_left(clock, camera)


@pytest.mark.parametrize("step", range(len(OPEN) + 1))
async def test_cancelled_opening(clock: LoopClock, step: int) -> None:
    """Test that an opening can be cancelled at each of its steps.

    The first step is the connection, and each of the others the wait for an
    answer. The device is told as soon as it has a session open.
    """
    camera = FakeRtspCamera(slow=1)
    task, sink = _start(camera.async_connect)
    if step:
        await clock.async_pass(step - 0.5)
        assert len(camera.opened) == 1
    else:
        await asyncio.sleep(0)
        assert len(camera.dials) == 1
    assert _methods(camera) == [*OPEN[: max(step - 1, 0)]]

    camera.slow = 0
    await _async_cancel(task)
    assert _methods(camera) == [
        *OPEN[: max(step - 1, 0)],
        *((TEARDOWN,) if step > OPEN.index("SETUP") + 1 else ()),
    ]
    assert bool(sink.tracks) is (step > OPEN.index("SETUP"))
    assert not camera.playing
    _assert_nothing_left(clock, camera)


async def test_cancelled_sign_of_life(clock: LoopClock) -> None:
    """Test that a session is cancelled while the device owes it an answer."""
    camera = FakeRtspCamera()
    task, _ = await _async_play(camera)
    await clock.async_pass(PACE - 2)
    camera.send()
    camera.slow = 1
    await clock.async_pass(2.5)

    camera.slow = 0
    await _async_cancel(task)
    assert _methods(camera) == [*OPEN, TEARDOWN]
    _assert_nothing_left(clock, camera)


async def test_answers_with_little_in_them(clock: LoopClock) -> None:
    """Test a device that leaves out all it can.

    The requests go to the address of the stream, the packets keep the channel
    asked for, the name of the session outlasts an answer without it, and the
    signs of life are those of the shortest session known.
    """
    device = Script(
        _reply(body=DESCRIPTION + DESCRIPTION.removeprefix("v=0\r\n")),
        _reply("Session: 77"),
        _reply(),
        _reply(),
        _reply(),
    )
    task, sink = _start(device.async_connect)
    await async_settle()
    device.transport.write(b"$\x02\x00\x0dpacket of 13b")
    await async_settle()
    assert sink.media == [(1, b"packet of 13b")]

    await clock.async_pass(PICTURE - 0.25)
    device.transport.write(b"$\x00\x00\x0dpacket of 13b")
    await clock.async_pass(PACE - PICTURE)
    assert device.methods == ["DESCRIBE", "SETUP", "SETUP", "PLAY"]
    await clock.async_pass(0.25)
    assert device.requests[4:] == [
        f"OPTIONS {URL} RTSP/1.0\r\nCSeq: 5\r\nUser-Agent: Home Assistant\r\n"
        "Session: 77\r\n\r\n"
    ]
    assert [request.split(" ")[1] for request in device.requests] == [
        URL,
        f"{URL}/pictures",
        f"{URL}/pictures",
        URL,
        URL,
    ]

    await _async_cancel(task)
    assert device.methods[5:] == [TEARDOWN]


async def test_other_messages_are_dropped(clock: LoopClock) -> None:
    """Test that only the final answer to the last request counts, and once.

    An answer that grants something has the number of its request, and an error
    that comes while nothing is asked is about nothing.
    """
    late = _reply("Session: 11", body="v=0\r\n").replace("#", "0")
    asked = "OPTIONS * RTSP/1.0\r\nCSeq: #\r\n\r\n"
    device = Script(
        late
        + asked
        + _reply(status="100 Continue")
        + _reply(status="302 Found").replace("#", "0")
        + _reply(body=DESCRIPTION)
        + _reply(status="500 Again"),
        late + _reply("Session: 77"),
        _reply(status="500 Really"),
    )
    task, sink = _start(device.async_connect)

    assert type(await _async_error(task)) is TapoKasaStreamBusyError
    assert len(sink.tracks) == 1
    assert device.methods == ["DESCRIBE", "SETUP", "PLAY", TEARDOWN]
    assert "Session: 77\r\n" in device.requests[-1]


# What stands for the number of a request in an error a device numbers wrongly.
WRONG_NUMBERS: Final = pytest.mark.parametrize(
    ("number", "instead"),
    [
        pytest.param("CSeq: #\r\n", "", id="no-number"),
        pytest.param("#", "1", id="number-of-another-request"),
        pytest.param("#", "", id="empty-number"),
    ],
)


@WRONG_NUMBERS
@pytest.mark.parametrize(
    ("played", "expected"),
    [
        pytest.param([], TapoKasaResponseError, id="describe"),
        pytest.param(
            [_reply(body=DESCRIPTION)],
            TapoKasaStreamBusyError,
            id="setup",
        ),
        pytest.param(
            [_reply(body=DESCRIPTION), _reply("Session: 77")],
            TapoKasaStreamBusyError,
            id="play",
        ),
    ],
)
async def test_error_with_a_wrong_number(
    clock: LoopClock,
    played: list[str],
    expected: type[TapoKasaError],
    number: str,
    instead: str,
) -> None:
    """Test that an error is taken at once whatever request it says it is about.

    The requests before it were numbered so that none of them has the number
    the error gives.
    """
    refusal = _reply(status="400 Bad Request").replace(number, instead)
    device = Script(_challenge("first"), *played, refusal)
    task, _ = _start(device.async_connect)

    assert type(await _async_error(task)) is expected
    assert len(device.requests) - device.methods.count(TEARDOWN) == len(played) + 2


@WRONG_NUMBERS
async def test_refused_sign_of_life_with_a_wrong_number(
    clock: LoopClock, number: str, instead: str
) -> None:
    """Test that a session ends with the refusal of its sign of life, not later."""
    device = Script(
        _reply(body=DESCRIPTION),
        _reply("Session: 77;timeout=6"),
        _reply(),
        _reply(status="454 Session Not Found").replace(number, instead),
    )
    task, _ = _start(device.async_connect)
    await clock.async_pass(2)

    assert type(await _async_error(task)) is TapoKasaResponseError
    assert device.methods == ["DESCRIBE", "SETUP", "PLAY", "OPTIONS", TEARDOWN]


async def test_login_asked_for_with_a_wrong_number(clock: LoopClock) -> None:
    """Test that a login is answered whatever the number of its challenge."""
    device = Script(
        _challenge("first").replace("CSeq: #\r\n", ""),
        _reply(body=DESCRIPTION),
        _challenge("second").replace("#", "1"),
    )
    task, sink = _start(device.async_connect)
    await async_settle()

    assert len(sink.tracks) == 1
    assert [re.findall(r'nonce="(\w+)"', request) for request in device.requests] == [
        [],
        ["first"],
        ["first"],
        ["second"],
    ]
    await _async_cancel(task)


@pytest.mark.parametrize(
    "reason",
    ["Server is locked", "server is LOCKED", "Locked", "Service locked (retry later)"],
)
@pytest.mark.parametrize(
    "played",
    [
        pytest.param([], id="describe"),
        pytest.param([_challenge("first")], id="login"),
        pytest.param([_challenge("first"), _reply(body=DESCRIPTION)], id="setup"),
        pytest.param([_reply(body=DESCRIPTION), _reply("Session: 77")], id="play"),
    ],
)
async def test_locked_device(clock: LoopClock, played: list[str], reason: str) -> None:
    """Test that a lock is told by its words at each step, and never as a full device."""
    device = Script(*played, _reply(status=f"400 {reason}").replace("CSeq: #\r\n", ""))
    task, _ = _start(device.async_connect)

    error = await _async_error(task)
    assert type(error) is TapoKasaStreamLockedError
    assert error.__cause__ is None
    assert len(device.requests) - device.methods.count(TEARDOWN) == len(played) + 1


async def test_device_locked_while_it_plays(clock: LoopClock) -> None:
    """Test that a session whose sign of life meets a lock ends with it."""
    camera = FakeRtspCamera()
    task, _ = await _async_play(camera)
    camera.locked = True
    await clock.async_pass(PACE - 2)
    camera.send()
    await clock.async_pass(2)

    assert type(await _async_error(task)) is TapoKasaStreamLockedError
    assert _methods(camera) == [*OPEN, "OPTIONS", TEARDOWN]
    _assert_nothing_left(clock, camera)


@pytest.mark.parametrize("reason", ["Bad Request", "Blocked", ""])
async def test_refusal_that_is_no_lock(clock: LoopClock, reason: str) -> None:
    """Test that an error of the same status without the word is no lock."""
    device = Script(_reply(status=f"400 {reason}"))
    task, _ = _start(device.async_connect)
    assert type(await _async_error(task)) is TapoKasaResponseError


async def test_renewed_challenge(clock: LoopClock) -> None:
    """Test that a device may change its challenge, once for each request."""
    device = Script(
        _challenge("first"),
        _reply(body=DESCRIPTION),
        _challenge("second"),
        _reply("Session: 77"),
        _challenge("third"),
        _challenge("fourth"),
    )
    task, _ = _start(device.async_connect)

    error = await _async_error(task)
    assert type(error) is TapoKasaStreamBusyError
    assert isinstance(error.__cause__, TapoKasaAuthError)
    assert device.methods == [
        "DESCRIBE",
        "DESCRIBE",
        "SETUP",
        "SETUP",
        "PLAY",
        "PLAY",
        TEARDOWN,
    ]
    assert [re.findall(r'nonce="(\w+)"', request) for request in device.requests] == [
        [],
        ["first"],
        ["first"],
        ["second"],
        ["second"],
        ["third"],
        ["third"],
    ]


async def test_login_asked_for_late(clock: LoopClock) -> None:
    """Test that an account refused without having been accepted is a wrong one."""
    device = Script(_reply(body=DESCRIPTION), _challenge("first"), _challenge("second"))
    task, _ = _start(device.async_connect)

    error = await _async_error(task)
    assert type(error) is TapoKasaAuthError
    assert (error.code, error.method) == (401, "SETUP")
    assert device.methods == ["DESCRIBE", "SETUP", "SETUP"]


@pytest.mark.parametrize(
    "refusal",
    [
        pytest.param(_reply(status="403 Forbidden"), id="forbidden"),
        pytest.param(_reply(status="401 Unauthorized"), id="no-challenge"),
        pytest.param(
            _reply('WWW-Authenticate: Basic realm="x"', status="401 Unauthorized"),
            id="another-scheme",
        ),
        pytest.param(
            _reply(
                f'WWW-Authenticate: Digest realm="{"x" * 2048}", nonce="y"',
                status="401 Unauthorized",
            ),
            id="endless-challenge",
        ),
        pytest.param(
            _challenge("y").replace("401 Unauthorized", "407 Elsewhere"),
            id="another-status",
        ),
    ],
)
async def test_refusal_without_a_login(clock: LoopClock, refusal: str) -> None:
    """Test that an account the device did not see is not told to be wrong."""
    device = Script(refusal, _reply(body=DESCRIPTION))
    task, _ = _start(device.async_connect)

    assert type(await _async_error(task)) is TapoKasaResponseError
    assert device.methods == ["DESCRIBE"]
    assert device.transport.is_closing()


async def test_device_that_leaves_after_an_answer(clock: LoopClock) -> None:
    """Test that an answer counts even when the device closes behind it."""

    class Leaver(Script):
        """Device that closes the connection behind its first answer."""

        @override
        def data_received(self, data: bytes) -> None:
            """Answer, then leave."""
            super().data_received(data)
            self.transport.close()

    device = Leaver(_reply(body=DESCRIPTION))
    task, sink = _start(device.async_connect)

    error = await _async_error(task)
    assert type(error) is TapoKasaStreamBusyError
    assert type(error.__cause__) is TapoKasaConnectionError
    assert len(sink.tracks) == 1
    assert device.methods == ["DESCRIBE"]


@pytest.mark.usefixtures("socket_enabled")
async def test_real_connection() -> None:
    """Test a whole session over a socket, cancellation included."""
    camera = FakeRtspCamera()
    port = await camera.async_serve()
    sink = Sink()
    task = asyncio.create_task(
        TapoKasaRtspSession(
            "127.0.0.1", "stream2", ACCOUNT, sink, port=port
        ).async_play()
    )
    async with asyncio.timeout(10):
        while not camera.playing:
            await asyncio.sleep(0.002)
        camera.send(10)
        while len([index for index, _ in sink.media if not index]) < 14:
            await asyncio.sleep(0.002)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        while camera.opened:
            await asyncio.sleep(0.002)
    assert _methods(camera) == [*OPEN, TEARDOWN]
    camera.close()
