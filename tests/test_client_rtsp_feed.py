"""Tests for the stream of a device that several readers of the client share.

The feed runs the real session against the simulated camera of wire_rtsp, in
memory, under a clock of the event loop that only moves by hand: each pause
and each limit is checked at the second it falls on. A stage holds the
camera, the feed, what the feed tells its owner and the tasks it runs.

The life of a stream is what matters most here: who opens a session, who ends
it, and what is left behind. The last test plays any order of the events of a
stream and checks what always holds, whatever happened before.
"""

import asyncio
from collections.abc import AsyncGenerator, Coroutine, Sequence
from contextlib import suppress
from functools import partial
import gc
from itertools import pairwise
import logging
from typing import Any, Final
from unittest.mock import patch

from custom_components.tapo_kasa.client import rtsp_feed
from custom_components.tapo_kasa.client.errors import (
    TapoKasaAuthError,
    TapoKasaConnectionError,
    TapoKasaError,
    TapoKasaNoPictureError,
    TapoKasaRefusedError,
    TapoKasaStreamBusyError,
    TapoKasaStreamLockedError,
    TapoKasaTimeoutError,
)
from custom_components.tapo_kasa.client.models import TapoKasaCredentials
from custom_components.tapo_kasa.client.rtp import TapoKasaRtpPacket
from custom_components.tapo_kasa.client.rtsp_feed import TapoKasaRtspFeed
from custom_components.tapo_kasa.client.rtsp_session import TapoKasaRtspSession
from hypothesis import given, strategies as st
import pytest

from .loop_clock import LoopClock, stopped_clock
from .wire_rtsp import TIME_STEP, VIDEO_RATE, FakeRtspCamera, async_settle

# Account of the simulated camera.
ACCOUNT: Final = TapoKasaCredentials(
    username="camera-viewer", password="synthetic@camera-password"
)

# Seconds a session outlives its last reader, pauses after one failure, two
# and so on, the last one for all that follow, and those after a refused account
# and after a lock of the camera.
LINGER: Final = 10
PAUSES: Final = (1, 2, 4, 5)
REFUSAL_PAUSES: Final = (60, 300, 900)
LOCK_PAUSES: Final = (300, 600, 1200, 2400)

# Least seconds the camera is left alone after each of these failures.
LEAST_PAUSES: Final = {
    TapoKasaAuthError: REFUSAL_PAUSES[0],
    TapoKasaStreamLockedError: LOCK_PAUSES[0],
}

# What makes the camera refuse every viewer, the trouble it gives and the pauses
# that follow.
BARRED: Final = pytest.mark.parametrize(
    ("defect", "trouble", "pauses"),
    [
        pytest.param(
            {"password": "another password"},
            TapoKasaAuthError,
            REFUSAL_PAUSES,
            id="account",
        ),
        pytest.param(
            {"locked": True}, TapoKasaStreamLockedError, LOCK_PAUSES, id="locked"
        ),
    ],
)

# Seconds without picture after which a session fails.
PICTURE: Final = 5

# Packets of a key picture of the camera, and of a whole group of ten.
KEY: Final = 5
GROUP: Final = KEY + 9

# Most bytes of memory of the group kept, and those of a packet beside its
# content.
GROUP_LIMIT: Final = 16 * 2**20
PACKET_COST: Final = 200

# Requests of an opening that nothing disturbs, and the one that ends it.
OPEN: Final = ["DESCRIBE", "DESCRIBE", "SETUP", "SETUP", "PLAY"]
TEARDOWN: Final = "TEARDOWN"


class Reader:
    """Player that keeps what the feed gives it."""

    def __init__(self) -> None:
        """Begin without anything."""
        self.packets: list[TapoKasaRtpPacket] = []
        self.reads = 0
        self.hung_up = 0

    def media_received(self, packets: Sequence[TapoKasaRtpPacket]) -> None:
        """Keep the packets of a read."""
        assert packets
        self.packets += packets
        self.reads += 1

    def hang_up(self) -> None:
        """Count how often the feed hung up."""
        self.hung_up += 1

    def numbers(self, channel: int = 0) -> list[int]:
        """Return the number of each packet of a channel."""
        return [
            int.from_bytes(packet.live[6:8])
            for packet in self.packets
            if packet.live[1] == channel
        ]

    @property
    def times(self) -> list[int]:
        """Return the time of each picture, once."""
        return [
            *dict.fromkeys(_time(packet) for packet in self.packets if packet.video)
        ]


class Stage:
    """Stream of a camera, and all that its feed does with it."""

    def __init__(
        self, clock: LoopClock, camera: FakeRtspCamera, *, eager: bool = True
    ) -> None:
        """Prepare the feed of the first stream of a camera."""
        self.clock = clock
        self.camera = camera
        self._eager = eager
        self.troubles: list[TapoKasaError | None] = []
        self.tasks: list[asyncio.Task[None]] = []
        self.feed = TapoKasaRtspFeed(
            "stream1",
            partial(TapoKasaRtspSession, "192.0.2.40", "stream1", ACCOUNT),
            spawn=self._spawn,
            on_trouble=self.troubles.append,
            lock=lambda: None,
        )
        # Seconds at which the camera was called, those of the calls that came
        # before the end of a pause, and whether the next one may.
        self.calls: list[float] = []
        self.early: list[float] = []
        self._free = False

    def _spawn(self, work: Coroutine[Any, Any, None], name: str) -> asyncio.Task[None]:
        """Run a task of the feed, which may begin before it is returned."""
        self.tasks.append(
            task := asyncio.Task(
                work,
                loop=asyncio.get_running_loop(),
                name=name,
                eager_start=self._eager,
            )
        )
        return task

    async def async_connect(self, *args: Any) -> Any:
        """Connect to the camera and note when."""
        now = self.clock.now
        if (
            (trouble := self.feed.trouble)
            and not self._free
            and now < self.calls[-1] + LEAST_PAUSES.get(type(trouble), PAUSES[0])
        ):
            self.early.append(now)
        self._free = False
        self.calls.append(now)
        return await self.camera.async_connect(*args)

    def end_pause(self) -> None:
        """End the pause under way, as the owner of the feed does."""
        self._free = True
        self.feed.end_pause()

    def have(self, defect: dict[str, Any]) -> None:
        """Give the camera a defect."""
        for name, value in defect.items():
            setattr(self.camera, name, value)

    def heal(self) -> None:
        """Take its defects from the camera."""
        self.camera.password, self.camera.locked = ACCOUNT.password, False
        self.camera.unreachable = None

    @property
    def running(self) -> list[asyncio.Task[None]]:
        """Return the tasks that are not over."""
        return [task for task in self.tasks if not task.done()]

    @property
    def methods(self) -> list[str]:
        """Return the methods of the requests the camera received."""
        return [request.method for request in self.camera.requests]

    async def async_join(self) -> Reader:
        """Return a reader that asked for the tracks, then joined at once."""
        assert await self.feed.async_tracks() == self.feed.tracks
        self.feed.join(reader := Reader())
        await async_settle()
        return reader

    async def async_send(self, pictures: int = 1) -> None:
        """Have the camera send pictures and let them arrive."""
        self.camera.send(pictures)
        await async_settle()

    async def async_play(self, seconds: float) -> None:
        """Let time pass while the camera sends a picture every second."""
        for _ in range(int(seconds)):
            await self.clock.async_pass(1)
            await self.async_send()
        await self.clock.async_pass(seconds % 1)

    def assert_idle(self) -> None:
        """Check that nothing is open, running nor planned."""
        assert not self.camera.opened
        assert not self.clock.timers
        assert not self.running


def _memory(packets: Sequence[TapoKasaRtpPacket]) -> int:
    """Return the memory packets of the pictures are counted for."""
    return sum(len(packet.live) + PACKET_COST for packet in packets if packet.video)


def _time(packet: TapoKasaRtpPacket) -> int:
    """Return the time of a packet."""
    return int.from_bytes(packet.live[8:12])


@pytest.fixture(name="camera")
def camera_fixture() -> FakeRtspCamera:
    """Return a camera without any defect, whose options a test changes."""
    return FakeRtspCamera()


@pytest.fixture(name="clock")
async def clock_fixture() -> AsyncGenerator[LoopClock]:
    """Stop the clock of the event loop."""
    with stopped_clock() as clock:
        yield clock


@pytest.fixture(name="eager", params=[True, False], ids=["eager", "lazy"])
def eager_fixture(request: pytest.FixtureRequest) -> bool:
    """Tell whether a task begins before it is returned: the owner decides."""
    return bool(request.param)


@pytest.fixture(name="stage")
async def stage_fixture(
    clock: LoopClock, camera: FakeRtspCamera, eager: bool
) -> AsyncGenerator[Stage]:
    """Return the stream of the camera; nothing of it may outlive its end."""
    stage = Stage(clock, camera, eager=eager)
    with patch.object(
        asyncio.get_running_loop(), "create_connection", stage.async_connect
    ):
        yield stage
        stage.feed.hang_up()
        await async_settle()
    stage.assert_idle()
    assert not stage.early
    assert asyncio.all_tasks() == {asyncio.current_task()}


async def test_one_session_for_all(stage: Stage, camera: FakeRtspCamera) -> None:
    """Test that every reader gets the same packets out of one session."""
    readers = [await stage.async_join()]
    assert [(track.kind, track.codec) for track in stage.feed.tracks] == [
        ("video", "H264"),
        ("audio", "PCMA"),
    ]
    await stage.async_send(2)
    readers += [await stage.async_join() for _ in range(2)]
    await stage.async_send(10)

    first, second, third = readers
    assert len(first.packets) > len(second.packets) == len(third.packets) > 10
    assert first.packets[-len(second.packets) :] == second.packets == third.packets
    assert stage.feed.readers == {*readers}
    assert (camera.connections, stage.feed.sessions, stage.methods) == (1, 1, OPEN)
    assert [task.get_name() for task in stage.tasks] == ["live video stream1"]
    assert (stage.feed.trouble, stage.troubles) == (None, [])

    # A reader that leaves gets nothing more, and the others go on.
    stage.feed.leave(second)
    await stage.async_send()
    assert len(third.packets) > len(second.packets)
    assert not any(reader.hung_up for reader in readers)


async def test_nothing_is_opened_before_a_reader(stage: Stage) -> None:
    """Test that a feed nobody asks anything from calls no device."""
    await stage.clock.async_pass(60)
    assert (stage.calls, stage.feed.tracks, stage.feed.kept()) == ([], (), None)
    stage.assert_idle()


@pytest.mark.parametrize("codec", ["H264", "H265"])
async def test_reports_of_the_camera_are_dropped(
    stage: Stage, camera: FakeRtspCamera, codec: str
) -> None:
    """Test that the readers get the packets of the tracks and no report."""
    camera.codec, camera.false_reports = codec, True
    reader = await stage.async_join()
    await stage.async_send(50)

    assert {packet.live[1] for packet in reader.packets} == {0, 2}
    # A report has a type of its own in place of the payload type.
    assert {packet.live[5] & 0x7F for packet in reader.packets} == {96, 8}
    for channel in (0, 2):
        assert {
            (after - before) % 2**16
            for before, after in pairwise(reader.numbers(channel))
        } == {1}
    assert len(reader.times) == 50


async def test_packets_left_out(stage: Stage, camera: FakeRtspCamera) -> None:
    """Test that a packet the players do better without leaves no trace."""
    camera.notes = "after"
    reader = await stage.async_join()
    await stage.async_send(9)
    assert len(reader.numbers()) == KEY + 8
    assert {
        (after - before) % 2**16 for before, after in pairwise(reader.numbers())
    } == {1}
    assert (group := stage.feed.kept()) is not None
    assert len(group.packets) == KEY + 8


async def test_each_read_is_handed_over_once(stage: Stage) -> None:
    """Test that a read that brings nothing for the readers is not handed over."""
    reader = await stage.async_join()
    assert reader.reads == 0
    await stage.async_send(3)
    assert reader.reads == 3
    # The answer to a sign of life is a read as well.
    await stage.clock.async_pass(3)
    await stage.async_send()
    await stage.clock.async_pass(4)
    assert "OPTIONS" in stage.methods
    assert reader.reads == 4


async def test_reader_that_leaves_during_a_read(stage: Stage) -> None:
    """Test that a reader may leave while it is given packets."""

    class Leaver(Reader):
        """Reader that leaves with its first packets."""

        def media_received(self, packets: Sequence[TapoKasaRtpPacket]) -> None:
            """Leave."""
            super().media_received(packets)
            stage.feed.leave(self)

    other = await stage.async_join()
    leavers = [Leaver() for _ in range(3)]
    for leaver in leavers:
        stage.feed.join(leaver)
    await stage.async_send(2)
    assert [leaver.reads for leaver in leavers] == [1] * 3
    assert other.reads == 2
    assert stage.feed.readers == {other}


async def test_kept_group(stage: Stage, camera: FakeRtspCamera) -> None:
    """Test that the latest group is kept from the end of its key picture on."""
    reader = await stage.async_join()
    await stage.async_send()
    assert len([packet for packet in reader.packets if packet.video]) == KEY
    assert stage.feed.kept() is None

    await stage.async_send()
    assert (group := stage.feed.kept()) is not None
    assert (group.key, len(group.packets)) == (KEY, KEY + 1)
    await stage.async_send(8)
    assert stage.feed.kept() is group
    assert (group.key, len(group.packets)) == (KEY, GROUP)
    # The sound is no part of it.
    assert group.packets == [packet for packet in reader.packets if packet.video]
    assert group.packets[0].opens

    # The next key picture takes the place of the group at once.
    await stage.async_send()
    assert stage.feed.kept() is None
    await stage.async_send()
    assert (later := stage.feed.kept()) is not None
    assert (later.key, len(later.packets)) == (KEY, KEY + 1)
    assert (
        later.packets == [packet for packet in reader.packets if packet.video][GROUP:]
    )


async def test_group_of_key_pictures_alone(
    stage: Stage, camera: FakeRtspCamera
) -> None:
    """Test that a stream whose pictures are all key ones is kept as well.

    A key picture is only whole once the next picture begins, which is another
    key picture here: it does not take the place of the one it completes.
    """
    camera.group = 1
    reader = await stage.async_join()
    for _ in range(2):
        await stage.async_send()
        assert stage.feed.kept() is None
        await stage.async_send()
        assert (group := stage.feed.kept()) is not None
        assert (group.key, len(group.packets)) == (KEY, 2 * KEY)
        pictures = [packet for packet in reader.packets if packet.video]
        assert group.packets == pictures[-2 * KEY :]


async def test_group_holds_the_packets_being_handed_over(stage: Stage) -> None:
    """Test that a reader that begins with the group must not add what it is given."""
    found = []

    class Beginner(Reader):
        """Reader that looks at the group each time it gets packets."""

        def media_received(self, packets: Sequence[TapoKasaRtpPacket]) -> None:
            """Note the end of the group."""
            pictures = [packet for packet in packets if packet.video]
            if group := stage.feed.kept():
                found.append(group.packets[-len(pictures) :] == pictures)

    await stage.async_join()
    stage.feed.join(Beginner())
    await stage.async_send(4)
    assert found == [True] * 3


async def test_stream_that_begins_between_two_key_pictures(
    stage: Stage, camera: FakeRtspCamera
) -> None:
    """Test that pictures without their key picture are handed over but not kept."""
    camera.join = 5
    reader = await stage.async_join()
    await stage.async_send(5)
    assert len(reader.times) == 5
    assert stage.feed.kept() is None
    await stage.async_send(2)
    assert (group := stage.feed.kept()) is not None
    assert len(group.packets) == KEY + 1


async def test_long_group_is_forgotten(stage: Stage, camera: FakeRtspCamera) -> None:
    """Test that a group beyond 16 MB is dropped, and the next one kept again."""
    camera.key_size, camera.picture_size = 6 * 2**20, 3 * 2**20
    reader = await stage.async_join()
    await stage.async_send(3)
    assert (group := stage.feed.kept()) is not None
    assert 13 * 2**20 < _memory(group.packets) < GROUP_LIMIT

    await stage.async_send()
    assert stage.feed.kept() is None
    camera.picture_size = 200
    await stage.async_send(6)
    assert stage.feed.kept() is None
    assert len(reader.times) == 10

    camera.key_size = 3_000
    await stage.async_send(2)
    assert (group := stage.feed.kept()) is not None
    assert len(group.packets) == KEY + 1


async def test_limit_of_the_group(stage: Stage) -> None:
    """Test the limit to the byte, and that each group has the whole of it.

    The memory of a packet counts beside its content, so that a camera that
    sends tiny ones is not worth far more than the limit.
    """
    reader = await stage.async_join()
    await stage.async_send(10)
    size = _memory(reader.packets)
    with patch.object(rtsp_feed, "_GROUP_LIMIT", size):
        await stage.async_send(10)
        assert (group := stage.feed.kept()) is not None
        assert len(group.packets) == GROUP
    with patch.object(rtsp_feed, "_GROUP_LIMIT", size - 1):
        await stage.async_send(9)
        assert stage.feed.kept() is not None
        await stage.async_send()
        assert stage.feed.kept() is None


async def test_end_after_the_last_reader(stage: Stage) -> None:
    """Test that a session outlives its last reader by ten seconds."""
    first, second = await stage.async_join(), await stage.async_join()
    stage.feed.leave(first)
    await stage.async_play(2 * LINGER)
    stage.feed.leave(second)
    await stage.async_play(LINGER - 0.5)
    assert TEARDOWN not in stage.methods
    assert len(stage.running) == 1

    await stage.clock.async_pass(0.5)
    assert stage.methods[-1] == TEARDOWN
    stage.assert_idle()
    assert stage.feed.kept() is None
    assert stage.troubles == []

    # The description is known: a reader has it at once, and a session begins.
    task = asyncio.create_task(stage.feed.async_tracks())
    await asyncio.sleep(0)
    assert task.done()
    await async_settle()
    assert stage.feed.sessions == 2


async def test_reader_back_during_the_last_seconds(stage: Stage) -> None:
    """Test that a reader that comes back finds the session, which starts over."""
    reader = await stage.async_join()
    stage.feed.leave(reader)
    await stage.async_play(LINGER - 1)
    reader = await stage.async_join()
    assert stage.feed.kept() is not None
    await stage.async_play(3 * LINGER)
    assert stage.camera.playing == 1

    stage.feed.leave(reader)
    await stage.async_play(LINGER - 0.5)
    assert stage.camera.playing == 1
    await stage.clock.async_pass(0.5)
    stage.assert_idle()
    assert (stage.feed.sessions, stage.methods.count(TEARDOWN)) == (1, 1)


async def test_tracks_without_a_reader(stage: Stage) -> None:
    """Test that a session nobody joins ends by itself, tracks known or not."""
    for sessions in (1, 2):
        assert await stage.feed.async_tracks()
        await stage.async_play(LINGER - 0.5)
        assert stage.camera.playing == 1
        await stage.clock.async_pass(0.5)
        stage.assert_idle()
        assert stage.feed.sessions == sessions


async def test_caller_that_gives_up(stage: Stage, camera: FakeRtspCamera) -> None:
    """Test that whoever waits for the tracks counts as a reader, and may give up."""
    camera.slow = 3
    waiting = [asyncio.create_task(stage.feed.async_tracks()) for _ in range(2)]
    await stage.clock.async_pass(1)
    waiting[0].cancel()
    await stage.clock.async_pass(4)
    assert waiting[0].cancelled()
    assert not waiting[1].done()

    # The last seconds are counted from the end of the other one.
    waiting[1].cancel()
    camera.slow = 0
    await stage.async_play(LINGER - 0.5)
    assert camera.playing == 1
    await stage.clock.async_pass(0.5)
    stage.assert_idle()


async def test_silent_device_that_nobody_waits_for(
    stage: Stage, camera: FakeRtspCamera
) -> None:
    """Test that a session that never opens fails before it is given up."""
    camera.slow = 1000
    asked = asyncio.create_task(stage.feed.async_tracks())
    await async_settle()
    asked.cancel()
    await stage.clock.async_pass(LINGER)
    assert type(stage.feed.trouble) is TapoKasaTimeoutError
    stage.assert_idle()


async def test_caller_that_gives_up_as_the_stream_is_dropped(stage: Stage) -> None:
    """Test that a caller being cancelled is no hindrance to the others."""
    asked = [asyncio.create_task(stage.feed.async_tracks()) for _ in range(3)]
    await asyncio.sleep(0)
    asked[1].cancel()
    stage.feed.hang_up()
    await async_settle()
    assert asked[1].cancelled()
    assert {type(asked[place].exception()) for place in (0, 2)} == {
        TapoKasaConnectionError
    }
    stage.assert_idle()


async def test_full_camera(stage: Stage, camera: FakeRtspCamera) -> None:
    """Test the pauses of a full camera, whose readers are held and told nothing."""
    camera.limit = 0
    reader = await stage.async_join()
    began = stage.calls[0]
    await stage.clock.async_pass(30)
    assert [call - began for call in stage.calls] == [0, 1, 3, 7, 12, 17, 22, 27]
    assert type(stage.feed.trouble) is TapoKasaStreamBusyError
    assert [type(trouble) for trouble in stage.troubles] == (
        [TapoKasaStreamBusyError] * (len(stage.calls) - 1)
    )
    assert stage.feed.readers == {reader}

    camera.limit = 1
    await stage.clock.async_pass(2)
    # A session without picture is no recovery yet.
    assert camera.playing == 1
    assert stage.feed.trouble is not None
    assert None not in stage.troubles
    told = len(stage.troubles)
    await stage.async_send(3)
    assert stage.feed.trouble is None
    assert stage.troubles[told:] == [None]
    assert len(reader.times) == 3
    assert not reader.hung_up


async def test_trouble_is_told_from_the_second_failure(
    stage: Stage, camera: FakeRtspCamera
) -> None:
    """Test that a trouble is kept at once, and that each failure is told if it lasts."""
    camera.limit = 0
    await stage.async_join()
    assert type(stage.feed.trouble) is TapoKasaStreamBusyError
    assert stage.troubles == []
    await stage.clock.async_pass(PAUSES[0])
    assert stage.troubles == [stage.feed.trouble]

    camera.unreachable = ConnectionRefusedError()
    await stage.clock.async_pass(PAUSES[1] + PAUSES[2])
    assert [type(trouble) for trouble in stage.troubles] == [
        TapoKasaStreamBusyError,
        TapoKasaRefusedError,
        TapoKasaRefusedError,
    ]
    assert stage.troubles[2] is stage.feed.trouble

    camera.unreachable, camera.limit = None, 1
    await stage.clock.async_pass(PAUSES[-1])
    await stage.async_send(20)
    assert stage.troubles[3:] == [None]

    # A single failure is not told, nor is its end; one that lasts is told anew.
    camera.cut()
    await stage.clock.async_pass(PAUSES[0])
    await stage.async_send()
    assert stage.feed.trouble is None
    assert len(stage.troubles) == 4
    camera.unreachable = ConnectionRefusedError()
    camera.cut()
    await stage.clock.async_pass(PAUSES[0])
    assert [type(trouble) for trouble in stage.troubles[4:]] == [TapoKasaRefusedError]


async def test_cut_that_the_next_session_repairs(
    stage: Stage, camera: FakeRtspCamera
) -> None:
    """Test that a reader sees a pause, and that nobody hears of a single failure."""
    reader = await stage.async_join()
    await stage.async_send(12)
    for turn in range(1, 5):
        await stage.clock.async_pass(1)
        await stage.async_send()
        camera.cut()
        await async_settle()
        assert type(stage.feed.trouble) is TapoKasaConnectionError
        assert stage.feed.kept() is None
        # Each time the pause is the shortest one: the pictures came between.
        await stage.clock.async_pass(PAUSES[0] - 0.25)
        assert camera.connections == turn
        await stage.clock.async_pass(0.25)
        assert camera.connections == turn + 1
        await stage.async_send(2)
        assert stage.feed.trouble is None

    assert stage.troubles == []
    assert (stage.feed.sessions, reader.hung_up) == (5, 0)
    # The numbers and the times go on over the sessions, whose own ones differ.
    assert {
        (after - before) % 2**16 for before, after in pairwise(reader.numbers())
    } == {1}
    steps = [(after - before) % 2**32 for before, after in pairwise(reader.times)]
    assert len(steps) == 12 + 4 * 3 - 1
    assert all(0 < step <= 2 * 90_000 for step in steps)
    assert stage.feed.kept() is not None


async def test_camera_whose_clock_went_on(stage: Stage, camera: FakeRtspCamera) -> None:
    """Test that the time without pictures is seen whatever the camera counts."""
    reader = await stage.async_join()
    await stage.async_send(3)
    camera.cut()
    await stage.clock.async_pass(PAUSES[0] + 2)
    # The new session begins half a second after the first one by its own clock.
    camera.jump(0.5 - TIME_STEP / VIDEO_RATE)
    await stage.async_send(2)
    assert reader.times[3] - reader.times[2] == (PAUSES[0] + 2) * VIDEO_RATE


async def test_read_cut_short(stage: Stage, camera: FakeRtspCamera) -> None:
    """Test that what a broken read brought is not given out with the next session."""
    reader = await stage.async_join()
    await stage.async_send()
    [connection] = camera.opened
    write = connection.transport.write
    with patch.object(
        connection.transport,
        "write",
        lambda data: write(data + b"RTSP/1.0 200 OK\r\nContent-Length: ?\r\n\r\n"),
    ):
        await stage.async_send()
    assert type(stage.feed.trouble) is TapoKasaConnectionError
    await stage.clock.async_pass(PAUSES[0])
    await stage.async_send()
    assert len(reader.numbers()) == 2 * KEY


async def test_session_without_pictures(stage: Stage, camera: FakeRtspCamera) -> None:
    """Test a camera that plays the sound alone, session after session."""
    camera.mute_from = 1
    reader = await stage.async_join()
    began = stage.calls[0]
    for _ in range(4 * (2 * PICTURE + PAUSES[0])):
        await stage.async_send(6)
        await stage.clock.async_pass(0.25)
    assert [type(trouble) for trouble in stage.troubles] == [TapoKasaNoPictureError]
    assert [call - began for call in stage.calls] == [0, PICTURE + PAUSES[0]]
    assert reader.numbers(2)
    assert (reader.numbers(), reader.hung_up) == ([], 0)
    assert stage.feed.kept() is None
    assert stage.methods == [*OPEN, TEARDOWN] * 2


async def test_leave_during_a_pause(stage: Stage, camera: FakeRtspCamera) -> None:
    """Test that no other session is tried once nobody reads."""
    camera.limit = 0
    first, second = await stage.async_join(), await stage.async_join()
    await stage.clock.async_pass(3.5)
    assert len(stage.calls) == 3
    stage.feed.leave(first)
    assert stage.clock.timers

    stage.feed.leave(second)
    stage.assert_idle()
    await stage.clock.async_pass(60)
    assert len(stage.calls) == 3


async def test_reader_back_during_a_pause(stage: Stage, camera: FakeRtspCamera) -> None:
    """Test that a reader that comes back does not shorten the pause."""
    camera.unreachable = ConnectionRefusedError()
    with pytest.raises(TapoKasaRefusedError):
        await stage.feed.async_tracks()
    stage.assert_idle()

    # Whoever asks now waits for the next session, then for its own failure.
    for pause in PAUSES[:2]:
        asked = [asyncio.create_task(stage.feed.async_tracks()) for _ in range(3)]
        await stage.clock.async_pass(pause - 0.25)
        assert not any(task.done() for task in asked)
        calls = len(stage.calls)
        await stage.clock.async_pass(0.25)
        assert len(stage.calls) == calls + 1
        assert {type(task.exception()) for task in asked} == {TapoKasaRefusedError}
        stage.assert_idle()

    camera.unreachable = None
    asked = [asyncio.create_task(stage.feed.async_tracks())]
    await stage.clock.async_pass(PAUSES[2] - 0.25)
    assert not asked[0].done()
    await stage.clock.async_pass(0.25)
    assert asked[0].result() == stage.feed.tracks != ()


async def test_failure_after_the_last_reader(
    stage: Stage, camera: FakeRtspCamera
) -> None:
    """Test that a session cut while nobody reads is not opened again."""
    stage.feed.leave(await stage.async_join())
    await stage.async_send(2)
    camera.cut()
    await async_settle()
    stage.assert_idle()
    assert type(stage.feed.trouble) is TapoKasaConnectionError
    await stage.clock.async_pass(60)
    assert len(stage.calls) == 1


@BARRED
async def test_camera_that_refuses_everybody(
    stage: Stage,
    defect: dict[str, Any],
    trouble: type[TapoKasaError],
    pauses: tuple[int, ...],
) -> None:
    """Test that such a camera is called ever less often, whoever asks.

    A login refused or a request made to a locked camera may make it worse.
    """
    stage.have(defect)
    asked = [asyncio.create_task(stage.feed.async_tracks()) for _ in range(4)]
    await async_settle()
    assert {type(task.exception()) for task in asked} == {trouble}
    assert stage.troubles == [stage.feed.trouble]
    stage.assert_idle()

    for calls, pause in enumerate((*pauses, pauses[-1]), 1):
        for part in (pause / 2, pause / 2 - 0.25):
            await stage.clock.async_pass(part)
            with pytest.raises(trouble):
                await stage.feed.async_tracks()
            stage.assert_idle()
        assert len(stage.calls) == calls
        await stage.clock.async_pass(0.25)
        with pytest.raises(trouble):
            await stage.feed.async_tracks()
        assert len(stage.calls) == calls + 1
    assert [type(told) for told in stage.troubles] == [trouble] * len(stage.calls)

    stage.heal()
    told = len(stage.troubles)
    await stage.clock.async_pass(pauses[-1])
    await stage.async_join()
    await stage.async_send()
    assert stage.troubles[told:] == [None]

    # The pictures came: the next refusal is the first one again.
    stage.have(defect)
    stage.camera.cut()
    await stage.clock.async_pass(PAUSES[0])
    assert type(stage.feed.trouble) is trouble
    calls = len(stage.calls)
    await stage.clock.async_pass(pauses[0])
    with pytest.raises(trouble):
        await stage.feed.async_tracks()
    assert len(stage.calls) == calls + 1


async def _async_pause(stage: Stage, trouble: type[TapoKasaError]) -> float:
    """Ask for the tracks until the next call, which gives the trouble.

    Return the seconds since the call before.
    """
    calls = len(stage.calls)
    while len(stage.calls) == calls:
        asked = asyncio.create_task(stage.feed.async_tracks())
        await stage.clock.async_pass(1)
        asked.cancel()
        await asyncio.gather(asked, return_exceptions=True)
    assert type(stage.feed.trouble) is trouble
    return stage.calls[-1] - stage.calls[-2]


async def test_failures_of_each_kind_are_counted_apart(stage: Stage) -> None:
    """Test that a pause grows with the failures that call for it, and no other.

    A camera that was out of reach for a night begins with the first pause when
    it then refuses the account, and one that locked itself in between goes on
    with the next one.
    """
    stage.camera.unreachable = ConnectionRefusedError()
    with pytest.raises(TapoKasaRefusedError):
        await stage.feed.async_tracks()
    for _ in range(10):
        await _async_pause(stage, TapoKasaRefusedError)

    stage.heal()
    stage.camera.password = "another password"
    await _async_pause(stage, TapoKasaAuthError)
    stage.camera.locked = True
    assert await _async_pause(stage, TapoKasaStreamLockedError) == REFUSAL_PAUSES[0]
    stage.camera.locked = False
    assert await _async_pause(stage, TapoKasaAuthError) == LOCK_PAUSES[0]
    stage.camera.locked = True
    assert await _async_pause(stage, TapoKasaStreamLockedError) == REFUSAL_PAUSES[1]
    stage.heal()
    stage.camera.unreachable = ConnectionRefusedError()
    assert await _async_pause(stage, TapoKasaRefusedError) == LOCK_PAUSES[1]


@BARRED
async def test_refusal_while_somebody_reads(
    stage: Stage,
    defect: dict[str, Any],
    trouble: type[TapoKasaError],
    pauses: tuple[int, ...],
) -> None:
    """Test that a camera that refuses everybody hangs up on the readers held."""
    readers = [await stage.async_join() for _ in range(2)]
    await stage.async_send(2)
    stage.have(defect)
    stage.camera.cut()
    await stage.clock.async_pass(PAUSES[0])

    assert [reader.hung_up for reader in readers] == [1, 1]
    assert (stage.feed.readers, stage.feed.tracks) == (set(), ())
    assert [type(told) for told in stage.troubles] == [trouble]
    stage.assert_idle()
    # The connections of the readers end later on, which changes nothing.
    for reader in readers:
        stage.feed.leave(reader)
    stage.assert_idle()
    await stage.clock.async_pass(2 * pauses[-1])
    assert len(stage.calls) == 2


@BARRED
async def test_end_of_a_long_pause(
    stage: Stage,
    defect: dict[str, Any],
    trouble: type[TapoKasaError],
    pauses: tuple[int, ...],
) -> None:
    """Test that a pause ended early gives one call, and the next one still grows."""
    stage.have(defect)
    with pytest.raises(trouble):
        await stage.feed.async_tracks()
    await async_settle()
    stage.end_pause()
    stage.assert_idle()
    assert len(stage.calls) == 1

    with pytest.raises(trouble):
        await stage.feed.async_tracks()
    assert len(stage.calls) == 2
    await stage.clock.async_pass(pauses[1] - 0.25)
    with pytest.raises(trouble):
        await stage.feed.async_tracks()
    assert len(stage.calls) == 2

    stage.heal()
    stage.end_pause()
    await stage.async_join()
    await stage.async_send()
    assert stage.feed.trouble is None


async def test_end_of_a_short_pause(stage: Stage) -> None:
    """Test that a reader that waits gets the next session at once."""
    reader = await stage.async_join()
    await stage.async_send()
    stage.camera.cut()
    await async_settle()
    assert len(stage.calls) == 1
    stage.end_pause()
    await async_settle()
    assert len(stage.calls) == 2
    await stage.async_send()
    assert (stage.feed.trouble, reader.hung_up) == (None, 0)

    # There is nothing to end while it plays, nor once nobody reads.
    stage.end_pause()
    stage.feed.leave(reader)
    await stage.clock.async_pass(LINGER)
    stage.end_pause()
    await async_settle()
    stage.assert_idle()
    assert len(stage.calls) == 2


async def test_error_that_serves_many_callers(
    stage: Stage, camera: FakeRtspCamera
) -> None:
    """Test that an error raised again and again does not grow."""
    camera.password = "another password"
    depths = []
    for _ in range(3):
        with pytest.raises(TapoKasaAuthError) as caught:
            await stage.feed.async_tracks()
        depths.append(len(caught.traceback))
        assert caught.value is stage.feed.trouble
    assert depths == [2] * 3


async def test_other_description(stage: Stage, camera: FakeRtspCamera) -> None:
    """Test that the readers of another description are hung up on, and come back."""
    reader = await stage.async_join()
    await stage.async_send(2)
    before = stage.feed.tracks
    camera.codec, camera.sound = "H265", False
    camera.cut()
    await stage.clock.async_pass(PAUSES[0])

    assert reader.hung_up == 1
    assert stage.feed.readers == set()
    assert [track.codec for track in stage.feed.tracks] == ["H265"] != before
    # The session is the one the reader finds when it comes back.
    assert camera.playing == 1
    reader = await stage.async_join()
    await stage.async_send(3)
    assert len(reader.times) == 3
    assert (group := stage.feed.kept()) is not None
    assert group.key == KEY + 1
    assert stage.feed.sessions == 2


async def test_other_description_that_nobody_comes_back_for(
    stage: Stage, camera: FakeRtspCamera
) -> None:
    """Test that a session whose readers were hung up on ends in a while."""
    await stage.async_join()
    camera.codec = "H265"
    camera.cut()
    await stage.clock.async_pass(PAUSES[0])
    await stage.async_play(LINGER - 0.5)
    assert camera.playing == 1
    await stage.clock.async_pass(0.5)
    stage.assert_idle()


@pytest.mark.parametrize("step", range(len(OPEN) + 1))
async def test_hang_up_during_an_opening(
    stage: Stage, camera: FakeRtspCamera, step: int
) -> None:
    """Test that a stream dropped at any step of an opening leaves nothing."""
    camera.slow = 1
    asked = asyncio.create_task(stage.feed.async_tracks())
    await asyncio.sleep(0)
    if step:
        await stage.clock.async_pass(step - 0.5)
    reader = Reader()
    if described := asked.done():
        stage.feed.join(reader)
    assert described is (step > OPEN.index("SETUP"))

    camera.slow = 0
    stage.feed.hang_up()
    assert not stage.clock.timers or camera.opened
    await async_settle()
    stage.assert_idle()
    assert reader.hung_up == described
    if not described:
        assert type(asked.exception()) is TapoKasaConnectionError
    assert (stage.feed.tracks, stage.feed.trouble, stage.troubles) == ((), None, [])
    assert (stage.methods[-1:] == [TEARDOWN]) is (step > OPEN.index("SETUP") + 1)
    await stage.clock.async_pass(60)
    assert len(stage.calls) <= 1


async def test_hang_up_while_it_plays(stage: Stage, camera: FakeRtspCamera) -> None:
    """Test that a stream that is dropped can be asked for again at once.

    The device sees the end of the first session before the second one, for
    which it has no place until then.
    """
    camera.limit = 1
    readers = [await stage.async_join() for _ in range(2)]
    await stage.async_send(3)
    stage.feed.hang_up()
    assert [reader.hung_up for reader in readers] == [1, 1]
    assert stage.feed.readers == set()

    asked = asyncio.create_task(stage.feed.async_tracks())
    await async_settle()
    assert asked.result() == stage.feed.tracks != ()
    assert [
        (request.method, request.connection)
        for request in camera.requests
        if request.method in ("DESCRIBE", TEARDOWN)
    ] == [("DESCRIBE", 1)] * 2 + [(TEARDOWN, 1)] + [("DESCRIBE", 2)] * 2
    assert (camera.playing, stage.feed.sessions) == (1, 2)
    assert (stage.feed.trouble, stage.troubles) == (None, [])
    assert stage.feed.kept() is None
    assert [reader.hung_up for reader in readers] == [1, 1]


@pytest.mark.parametrize(
    ("defect", "refused"),
    [({}, False), ({"password": "another password"}, True), ({"locked": True}, True)],
    ids=["full", "account", "locked"],
)
async def test_hang_up_during_a_pause(
    stage: Stage, camera: FakeRtspCamera, defect: dict[str, Any], refused: bool
) -> None:
    """Test that a dropped stream keeps the pause for the next one who asks."""
    camera.limit = 0
    reader = await stage.async_join()
    if refused:
        stage.have(defect)
        await stage.clock.async_pass(PAUSES[0])
    stage.feed.hang_up()
    assert reader.hung_up == 1
    stage.assert_idle()

    calls = len(stage.calls)
    asked = asyncio.create_task(stage.feed.async_tracks())
    await stage.clock.async_pass(PAUSES[0] - 0.25)
    assert asked.done() is refused
    assert len(stage.calls) == calls
    await stage.clock.async_pass(0.25)
    assert len(stage.calls) == calls + (not refused)
    with suppress(TapoKasaAuthError, TapoKasaStreamLockedError):
        await asked


async def test_hang_up_twice_and_ask_twice(
    stage: Stage, camera: FakeRtspCamera
) -> None:
    """Test that the sessions never meet, however fast a stream is dropped."""
    camera.limit = 1
    asked = []
    for _ in range(5):
        asked.append(asyncio.create_task(stage.feed.async_tracks()))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        stage.feed.hang_up()
        stage.feed.hang_up()
    asked.append(asyncio.create_task(stage.feed.async_tracks()))
    await async_settle()
    assert [bool(task.exception()) for task in asked] == [True] * 5 + [False]
    assert len(camera.opened) == camera.playing == len(stage.running) == 1
    assert stage.feed.trouble is None


async def test_session_that_is_slow_to_end(stage: Stage) -> None:
    """Test that a session waits for the end of the one before, however late."""
    steps: list[str] = []

    async def _async_play(_: TapoKasaRtspSession) -> None:
        """Play until cancelled, then take some turns of the event loop to end."""
        steps.append("begin")
        try:
            await asyncio.Event().wait()
        finally:
            for _ in range(10):
                await asyncio.sleep(0)
            steps.append("end")

    with patch.object(TapoKasaRtspSession, "async_play", _async_play):
        # The first one plays, the second one is dropped before its turn comes.
        for turns in (5, 1, 50):
            asked = asyncio.create_task(stage.feed.async_tracks())
            for _ in range(turns):
                await asyncio.sleep(0)
            stage.feed.hang_up()
            with pytest.raises(TapoKasaConnectionError):
                await asked
        await async_settle()
    assert steps == ["begin", "end"] * 2
    assert stage.feed.sessions == 2


@pytest.mark.parametrize("described", [False, True])
async def test_task_cancelled_by_its_owner(
    stage: Stage, camera: FakeRtspCamera, described: bool
) -> None:
    """Test that a stream whose task is cancelled from outside is dropped.

    Home Assistant cancels the tasks when it stops: nobody waits for ever for
    a session that nothing opens again.
    """
    if not described:
        camera.slow = 1
    asked = asyncio.create_task(stage.async_join())
    await async_settle()
    stage.running[0].cancel()
    await async_settle()
    if described:
        assert asked.result().hung_up == 1
        assert stage.methods[-1] == TEARDOWN
    else:
        assert type(asked.exception()) is TapoKasaConnectionError
    stage.assert_idle()
    assert stage.troubles == []
    await stage.clock.async_pass(60)
    assert len(stage.calls) == 1


async def test_failure_nobody_foresaw(stage: Stage, camera: FakeRtspCamera) -> None:
    """Test that a session that breaks down is logged and leaves nobody waiting."""
    failures: list[dict[str, Any]] = []
    loop = asyncio.get_running_loop()
    loop.set_exception_handler(lambda _, context: failures.append(context))
    camera.unreachable = ValueError("Broken")  # type: ignore[assignment]
    with pytest.raises(TapoKasaConnectionError):
        await stage.feed.async_tracks()
    await async_settle()
    stage.assert_idle()
    assert (stage.feed.trouble, stage.troubles) == (None, [])

    # The event loop tells once nothing holds the task any more, which the frames
    # of the error do.
    camera.unreachable = None
    stage.tasks.clear()
    gc.collect()
    assert [str(context["exception"]) for context in failures] == ["Broken"]
    loop.set_exception_handler(None)
    assert await stage.feed.async_tracks()


async def test_log(
    stage: Stage, camera: FakeRtspCamera, caplog: pytest.LogCaptureFixture
) -> None:
    """Test that each failure leaves a line that names nobody."""
    caplog.set_level(logging.DEBUG, rtsp_feed.__name__)
    camera.limit = 0
    await stage.async_join()
    camera.password = "another password"
    await stage.clock.async_pass(PAUSES[0])
    assert [
        (record.levelno, record.getMessage())
        for record in caplog.records
        if record.name == rtsp_feed.__name__
    ] == [
        (
            logging.DEBUG,
            "Live video stream1 failed and is not asked for again within 1 s: "
            "The device serves no more viewers",
        ),
        (
            logging.DEBUG,
            "Live video stream1 failed and is not asked for again within 60 s: "
            "DESCRIBE failed with code 401",
        ),
    ]


# What may happen to a stream, and the most turns of the event loop before the
# next thing does: too few of them for a session to open or to end.
EVENTS: Final = st.lists(
    st.tuples(
        st.sampled_from(
            [
                "join",
                "join",
                "leave",
                "give up",
                "hang up",
                "cancel",
                "cut",
                "full",
                "away",
                "account",
                "locked",
                "restarted",
                "sound",
                "pictures",
                "pictures",
            ]
        )
        | st.sampled_from([0.5, 1, 4, 5, 6, 10, 60, 300]),
        st.integers(0, 12) | st.none(),
    ),
    max_size=40,
)

# Seconds the lives of a stream may take: hundreds of them come close to the
# time limit of a single test on a shared runner, and the nightly profile plays
# thousands.
LIVES_TIMEOUT: Final = 3600


async def _async_happen(
    stage: Stage, event: str | float, asked: list[asyncio.Task[Reader]]
) -> None:
    """Have something happen to a stream, and keep the readers that ask for it."""
    camera = stage.camera
    match event:
        case "join":
            asked.append(asyncio.create_task(stage.async_join()))
        case "leave":
            for reader in [*stage.feed.readers][:1]:
                stage.feed.leave(reader)
        case "give up":
            for task in asked[-1:]:
                task.cancel()
        case "hang up":
            stage.feed.hang_up()
        case "cancel":
            for task in stage.running[-1:]:
                task.cancel()
        case "cut":
            camera.cut()
        case "full":
            camera.limit = 1 - camera.limit
        case "away":
            camera.unreachable = (
                None if camera.unreachable else ConnectionRefusedError()
            )
        case "account":
            camera.password = (
                "another password"
                if camera.password == ACCOUNT.password
                else ACCOUNT.password
            )
        case "locked":
            camera.locked = not camera.locked
        case "restarted":
            camera.locked = False
            camera.cut()
            stage.end_pause()
        case "sound":
            camera.sound = not camera.sound
        case "pictures":
            camera.send(3)
        case float() | int():
            await stage.clock.async_pass(event)


@pytest.mark.timeout(LIVES_TIMEOUT)
@given(events=EVENTS, eager=st.booleans())
def test_any_life_of_a_stream(
    events: list[tuple[str | float, int | None]], eager: bool
) -> None:
    """Test what holds whatever happens to a stream, and in which order.

    Nobody is left waiting nor held for nothing: a reader is hung up on once
    at most, and then forgotten, those who read get the pictures once the
    camera is well, and nothing remains once they left. The camera sees one
    session at a time, and none before the pause after a failure is over, unless
    the owner ends it. The owner is told a trouble before its end, which it is
    told once.
    """
    camera = FakeRtspCamera(limit=1)
    readers: list[Reader] = []
    asked: list[asyncio.Task[Reader]] = []

    def _check(stage: Stage) -> None:
        """Check what holds at any time."""
        readers.extend(
            task.result()
            for task in asked
            if task.done() and not task.cancelled() and not task.exception()
        )
        asked[:] = [task for task in asked if not task.done()]
        for reader in readers:
            assert reader.hung_up <= 1
            assert not (reader.hung_up and reader in stage.feed.readers)
        assert camera.playing <= 1
        assert not stage.early
        assert all(
            before or after for before, after in pairwise([None, *stage.troubles])
        )

    async def _async_live() -> None:
        """Play the events, then heal the camera, then let everybody leave."""
        loop = asyncio.get_running_loop()
        with stopped_clock() as clock:
            stage = Stage(clock, camera, eager=eager)
            with patch.object(loop, "create_connection", stage.async_connect):
                for event, turns in events:
                    await _async_happen(stage, event, asked)
                    for _ in range(50 if turns is None else turns):
                        await asyncio.sleep(0)
                    _check(stage)

                stage.heal()
                camera.limit = 1
                stage.end_pause()
                asked.append(asyncio.create_task(stage.async_join()))
                for _ in range(3):
                    await stage.async_send()
                    await clock.async_pass(PAUSES[-1] - 0.5)
                _check(stage)
                assert not asked
                for reader in stage.feed.readers:
                    assert isinstance(reader, Reader)
                    reader.packets.clear()
                await stage.async_send()
                assert all(reader.times for reader in stage.feed.readers)
                assert not (stage.feed.readers and stage.feed.trouble)

                for reader in [*stage.feed.readers]:
                    stage.feed.leave(reader)
                await clock.async_pass(LINGER)
                stage.assert_idle()
                assert asyncio.all_tasks() == {asyncio.current_task()}

    asyncio.run(_async_live())
