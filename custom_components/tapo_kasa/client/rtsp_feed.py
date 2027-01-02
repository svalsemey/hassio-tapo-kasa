"""One stream of a device, shared by all who read it over a single session.

A device serves a few viewers at once, while one page of Home Assistant reads
a stream several times. TapoKasaRtspFeed stands between the two: it holds one
session with the device whatever the number of its readers, puts the packets
right, hands them to every reader and keeps the latest group of pictures,
which the next reader begins with. The readers are the connections of the
local players, and the feed knows nothing of them but how to give them packets
and how to hang up on them.

A reader first asks for the tracks, which opens a session when none is there,
then joins, and leaves at its end. Whoever waits for the tracks counts as a
reader meanwhile. The feed is always in one of four states, and one timer at
most is set, by the only method that decides what comes next:

- idle: nobody reads, nothing is open and no timer is set;
- open: a task runs a session, and somebody reads;
- lingering: the task runs on for a while after the last reader left, so that
  a page opened again finds the stream playing;
- waiting: the last session failed and somebody reads, so another one is
  opened after a pause, which grows with the failures in a row. A reader that
  comes back sooner waits for the end of the pause like the others: a full
  device that is called without a pause disturbs the viewers it serves.

A session begins once the one before has closed its connection, so that the
device never sees two of them, even when a stream is dropped and asked for
again at once.

The readers do not see the sessions come and go. The description of the
stream is remembered from one to the next, and the numbers and the times of
the packets go on, so that a reader held through a failure sees a pause and
not another stream. It is hung up on when that cannot be: the device describes
its stream otherwise, refuses everybody, or the stream is dropped.

A device refuses everybody when the account is a wrong one, and when it has
locked its streams after too many wrong logins. Asking again makes both worse,
since it counts the logins, and may begin the time of a lock anew. It is
therefore left alone for minutes, more of them after each failure of the kind,
and whoever asks meanwhile gets the trouble at once. A lock is one of the whole
device: during the pause of the stream that met it, whoever asks for another
stream gets it at once as well. Only the owner ends such a pause early, as it
may once the device has restarted, which ends a lock. A corrected account comes
with another feed, which has no pause to wait for.

A failure is kept as the trouble of the stream as soon as it happens, for
whoever asks why there is no picture, and is over at the next key picture. It
is only told to the owner of the feed when the next session fails as well, or
at once when the device refuses everybody, which no other try repairs: a cut
the first try repairs is not worth a word. From then on every failure is told,
since what it is worth may change for the owner while the trouble lasts, until
the pictures are back, which is told in turn.
"""

import asyncio
from collections import Counter
from collections.abc import Callable, Coroutine, Sequence
import logging
from typing import Any, Final, Protocol

from .errors import (
    TapoKasaAuthError,
    TapoKasaConnectionError,
    TapoKasaError,
    TapoKasaStreamLockedError,
)
from .rtp import TapoKasaRtpClock, TapoKasaRtpGroup, TapoKasaRtpPacket, weight
from .rtsp import TapoKasaRtspTrack
from .rtsp_session import TapoKasaRtspSession, TapoKasaRtspSink

_LOGGER = logging.getLogger(__name__)

# Seconds a session goes on without any reader, more than it has to open: why a
# stream never comes is known even when nobody waits for it that long.
_LINGER: Final = 10

# Seconds from the end of a session that failed to the next one, by the number
# of failures since the last pictures. The last pause stands for all that follow.
_PAUSES: Final = (1, 2, 4, 5)

# The same after a failure by which the device refuses everybody. Ten wrong logins
# are told to lock a device: a stream gives it four in the first half hour of a
# refused account, and two in each one after it. The last pause of a lock is
# longer than the half hour most locks are told to last, in case each request
# begins that time anew.
_LONG_PAUSES: Final = {
    TapoKasaAuthError: (60, 300, 900),
    TapoKasaStreamLockedError: (300, 600, 1200, 2400),
}

# Most bytes of memory of the group kept, far above the few seconds of a 4K
# stream one holds: half of what a reader may have unsent.
_GROUP_LIMIT: Final = 16 * 1024 * 1024

# What runs a coroutine as a task under a name. The task may begin before it
# is returned.
type TapoKasaSpawn = Callable[[Coroutine[Any, Any, None], str], asyncio.Task[None]]


class TapoKasaFeedReader(Protocol):
    """What the feed gives the stream to."""

    def media_received(self, packets: Sequence[TapoKasaRtpPacket]) -> None:
        """Take the packets a read brought, which the group kept already holds."""

    def hang_up(self) -> None:
        """End: the feed has let the reader go and gives it nothing more."""


class TapoKasaRtspFeed:
    """Pictures and sound of a stream, from the device to the readers.

    The tracks are those of the last description, empty before the first one
    and once the stream is dropped. The trouble is what the last session
    failed with, or the lock another stream met when this one was asked for
    since, None once a key picture came. The sessions are counted from the
    start.
    """

    def __init__(
        self,
        name: str,
        session: Callable[[TapoKasaRtspSink], TapoKasaRtspSession],
        *,
        spawn: TapoKasaSpawn,
        on_trouble: Callable[[TapoKasaError | None], None],
        lock: Callable[[], TapoKasaError | None],
    ) -> None:
        """Prepare the feed of a stream; nothing is opened before somebody reads.

        The name of the stream stands in the name of its tasks and in the log.
        The session is made for each connection, spawn runs it as a task of
        the owner, and on_trouble takes each failure of a trouble that lasts,
        then None once it is over. lock returns the lock any stream of the
        device met, None once its pause is over.
        """
        self.tracks: tuple[TapoKasaRtspTrack, ...] = ()
        self.trouble: TapoKasaError | None = None
        self.sessions = 0
        self.readers: set[TapoKasaFeedReader] = set()
        self._name = name
        self._session = session
        self._spawn = spawn
        self._on_trouble = on_trouble
        self._lock = lock
        self._loop = asyncio.get_running_loop()
        # Task of the session, None without one that is to go on.
        self._task: asyncio.Task[None] | None = None
        # Held by a session until its connection is closed.
        self._turn = asyncio.Lock()
        # Timer that ends the session or opens the next one.
        self._timer: asyncio.TimerHandle | None = None
        # Those who wait for the tracks, or for the failure to get them.
        self._waiting: set[asyncio.Future[None]] = set()
        # Failures since the last key picture, counted by the pauses they call
        # for, time before which no session is opened, and whether the trouble
        # was told, until it is over.
        self._failures: Counter[tuple[int, ...]] = Counter()
        self._next = 0.0
        self._told = False
        # Clock of each track, and packets put right since the read began.
        self._clocks: list[TapoKasaRtpClock] = []
        self._batch: list[TapoKasaRtpPacket] = []
        # Latest group, None before a key picture and after a group that grew
        # too long, and the memory it takes in bytes.
        self._group: TapoKasaRtpGroup | None = None
        self._size = 0

    @property
    def refusal(self) -> TapoKasaError | None:
        """Return the trouble of a device that refuses everybody, during its pause."""
        return (
            self.trouble
            if type(self.trouble) in _LONG_PAUSES and self._loop.time() < self._next
            else None
        )

    async def async_tracks(self) -> tuple[TapoKasaRtspTrack, ...]:
        """Return the tracks of the stream, opening a session when none runs.

        The caller joins as soon as it has them, or the session ends in a
        while. Tracks that are not known yet are waited for until the session
        brings them or fails, which raises the trouble; so does a device that
        refused everybody lately, without another call. The wait may last as
        long as a pause and an opening: the caller sets its own limit.
        """
        if self._task is None and (refusal := self.refusal or self._lock()):
            self.trouble = refusal
            raise refusal.with_traceback(None)
        self._waiting.add(told := self._loop.create_future())
        self._plan()
        try:
            if not self.tracks:
                await told
        finally:
            self._waiting.discard(told)
            self._plan()
        if not self.tracks:
            # One error serves many callers: it starts without the traceback
            # of the ones before, which would make it grow.
            raise (self.trouble or TapoKasaConnectionError()).with_traceback(None)
        return self.tracks

    def kept(self) -> TapoKasaRtpGroup | None:
        """Return the latest key picture and what followed it, for a new reader.

        The result is None until the key picture is complete, which the first
        packet of the next picture tells. The group goes on growing: a reader
        takes what it needs from it at once.
        """
        return self._group if self._group and self._group.key else None

    def join(self, reader: TapoKasaFeedReader) -> None:
        """Give the stream to a reader until it leaves or is hung up on."""
        self.readers.add(reader)
        self._plan()

    def leave(self, reader: TapoKasaFeedReader) -> None:
        """Let a reader go, one that was hung up on included."""
        self.readers.discard(reader)
        self._plan()

    def hang_up(self) -> None:
        """End the session, forget the description and hang up on every reader.

        Those who wait for the tracks get an error. The stream can be asked
        for again at any time.
        """
        self._stop()
        self._forget()
        self._tell()
        self._plan()

    def end_pause(self) -> None:
        """End the pause under way, for a device that may do better from now on.

        The failures still count: one more is followed by the next pause.
        """
        self._next = 0.0
        self._plan()

    def _plan(self) -> None:
        """Set the timer the state of the feed calls for, or open a session."""
        if self._timer:
            self._timer.cancel()
            self._timer = None
        wanted = bool(self.readers or self._waiting)
        if self._task and not wanted:
            self._timer = self._loop.call_later(_LINGER, self._stop)
        elif wanted and not self._task:
            if self._loop.time() < self._next:
                self._timer = self._loop.call_at(self._next, self._open)
            else:
                self._open()

    def _open(self) -> None:
        """Open a session."""
        self._task = self._spawn(self._async_run(), f"live video {self._name}")
        self._task.add_done_callback(self._check_end)

    def _stop(self) -> None:
        """End the session, if any; its task takes leave of the device by itself."""
        if self._task:
            self._task.cancel()
            self._task = None

    def _check_end(self, task: asyncio.Task[None]) -> None:
        """Hang up when a session ended without having been stopped nor having failed.

        Its owner cancelled it, or it broke down in a way nobody foresaw, which
        the event loop logs: nothing would ever open another one.
        """
        if task is self._task:
            # Cancelling a task that is over would keep its failure from the log.
            self._task = None
            self.hang_up()

    def _forget(self) -> None:
        """Forget the description and hang up on the readers it was given to."""
        self.tracks = ()
        readers = [*self.readers]
        self.readers.clear()
        for reader in readers:
            reader.hang_up()

    def _tell(self) -> None:
        """Let those who wait for the tracks look at what came."""
        for told in self._waiting:
            if not told.done():
                told.set_result(None)
        self._waiting.clear()

    async def _async_run(self) -> None:
        """Run one session, from its turn to its end."""
        # The task may begin before the feed knows it, and what follows may
        # already end it.
        await asyncio.sleep(0)
        async with self._turn:
            self.sessions += 1
            try:
                await self._session(self).async_play()
            except TapoKasaError as err:
                self._fail(err)
            finally:
                self._group = None
                self._batch.clear()

    def _fail(self, error: TapoKasaError) -> None:
        """Keep what a session failed with, and prepare the next one."""
        barred = (pauses := _LONG_PAUSES.get(type(error), _PAUSES)) is not _PAUSES
        self.trouble = error
        self._failures[pauses] += 1
        pause = pauses[min(self._failures[pauses], len(pauses)) - 1]
        self._next = self._loop.time() + pause
        _LOGGER.debug(
            "Live video %s failed and is not asked for again within %s s: %s",
            self._name,
            pause,
            error,
        )
        if barred or self._failures.total() > 1:
            self._told = True
            self._on_trouble(error)
        if barred:
            self._forget()
        self._task = None
        self._tell()
        self._plan()

    def _recover(self) -> None:
        """Forget the trouble, now that pictures come."""
        self.trouble = None
        self._failures.clear()
        if self._told:
            self._told = False
            self._on_trouble(None)

    def tracks_received(self, tracks: tuple[TapoKasaRtspTrack, ...]) -> None:
        """Begin a session, on the clocks of the one before if nothing changed."""
        if tracks != self.tracks:
            if self.readers:
                self._forget()
                self._plan()
            self.tracks = tracks
            self._clocks = [
                TapoKasaRtpClock(track, index * 2) for index, track in enumerate(tracks)
            ]
        for clock in self._clocks:
            clock.restart()
        self._tell()

    def media_received(self, index: int, packet: bytearray) -> None:
        """Put a packet right, for the group and for the end of the read."""
        if taken := self._clocks[index].take(packet, self._loop.time()):
            self._batch.append(taken)
            if taken.video:
                self._keep(taken)

    def _keep(self, packet: TapoKasaRtpPacket) -> None:
        """Add a packet of the pictures to the latest group, or begin another.

        A key picture that comes right after another one stays in the group of
        that one: a stream of key pictures alone would otherwise never have a
        whole one to begin with.
        """
        if packet.opens:
            if self._group is None or self._group.key:
                self._group, self._size = TapoKasaRtpGroup(), 0
            if self.trouble:
                self._recover()
        if (group := self._group) is None:
            return
        if not group.key and group.packets and group.packets[0].time != packet.time:
            group.key = len(group.packets)
        group.packets.append(packet)
        self._size += weight(packet.live)
        if self._size > _GROUP_LIMIT:
            self._group = None

    def media_ended(self) -> None:
        """Hand what the read brought to every reader."""
        if self._batch:
            batch, self._batch = self._batch, []
            for reader in [*self.readers]:
                reader.media_received(batch)
