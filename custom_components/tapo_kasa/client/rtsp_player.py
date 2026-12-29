"""What a local player of a stream is given, and in which form.

The feed of a stream hands the same packets to all who read it. A player stands
between the feed and the connection of a program that plays the stream: it is
one of the readers of the feed, from the description on, so that the session
with the device lasts as long as the connection. It gives the packets of the
tracks the program asked for, once the program asks to play. There are two
kinds of them, for programs whose needs differ:

- the live one is for whatever plays the stream as it is. It gives the pictures
  and the sound at their true times. It is sent an empty report now and then,
  without which some programs take a device that falls silent for a lost one.
- the segments one is for a program that cuts the video into segments and shows
  nothing before it has a whole one. It gives the pictures alone, in the form
  that leaves no hole between two segments. Nothing tells the program to wait
  while the device is silent: it gives up by itself.

Both begin with the latest group of pictures, as soon as its key picture is
whole, since a program can decode nothing before a key picture. A live program
is to show the present: the pictures of the group are brought close together,
so that they pass in an instant, and are sent in pieces. A program that cuts
segments gets copies of the key picture first, which make a segment at once,
then the group at its own times.

The sound begins with the pictures, since a program counts the time of each
track from its first packet, but is not held back by those still to be sent.

A program that leaves too much unread is cut rather than given a video with
holes: it comes back and begins with the present. The pictures still to be sent
to a live program count as well: behind those it begins with, a device that
sends too fast would have them pile up without end.
"""

from abc import ABC, abstractmethod
import asyncio
from collections import deque
from collections.abc import Callable, Iterable, Sequence
import logging
from typing import ClassVar, Final, override

from .rtp import TapoKasaRtpGroup, TapoKasaRtpPacket, lead_in, squeezed, weight
from .rtsp import PACKET_MARK, write_description
from .rtsp_feed import TapoKasaRtspFeed

_LOGGER = logging.getLogger(__name__)

# Most bytes a program may leave unread: the copies of a key picture and the
# group that follows them, each at its largest.
_UNREAD_LIMIT: Final = 32 * 1024 * 1024

# Times the pictures a live program begins with are brought closer together.
_SQUEEZE: Final = 100

# Bytes of these pictures sent at once, and seconds from one piece to the next:
# far faster than any stream, without the burst of which a program that sends
# them on over a network would lose a part.
_PIECE: Final = 50_000
_PIECE_PAUSE: Final = 0.01

# Seconds between two empty reports, well below the five after which a program
# takes a silent connection for a lost one.
_REPORT_PAUSE: Final = 2

# Report of a receiver that receives nothing, which changes nothing for the
# program that gets it.
_EMPTY_REPORT: Final = b"\x80\xc9\x00\x01\x00\x00\x00\x00"


def send(
    transport: asyncio.Transport, data: bytes | bytearray, limit: int = _UNREAD_LIMIT
) -> None:
    """Send bytes, or cut a connection whose other end leaves too many unread."""
    if transport.get_write_buffer_size() > limit:
        _LOGGER.debug("Live video cut for a program that leaves too much unread")
        transport.abort()
    else:
        transport.write(data)


class TapoKasaRtspPlayer(ABC):
    """Reader of a feed that gives the stream to a connection.

    The description is the one of the tracks the program can ask for, and
    those it took are known by their channels.
    """

    # Whether the program gets the sound.
    _sound: ClassVar[bool]

    def __init__(self, feed: TapoKasaRtspFeed, transport: asyncio.Transport) -> None:
        """Join the readers of a feed whose tracks are known."""
        self.description = write_description(feed.tracks, sound=self._sound)
        self.taken: set[int] = set()
        self._feed = feed
        self._transport = transport
        # Channel of each track described, by the name the description gives it.
        self._channels = {
            str(index): index * 2
            for index, track in enumerate(feed.tracks)
            if track.video or self._sound
        }
        # Whether the program asked to play, and whether it was given a picture.
        self._playing = self._begun = False
        feed.join(self)

    def take(self, track: str) -> int | None:
        """Give a track from now on; return its channel, None for an unknown one."""
        if (channel := self._channels.get(track)) is not None:
            self.taken.add(channel)
        return channel

    def play(self) -> None:
        """Begin to give the stream; one that is given already goes on."""
        if not self._playing:
            self._playing = True
            self._begin()

    def leave(self) -> None:
        """Give nothing more."""
        self._feed.leave(self)

    def hang_up(self) -> None:
        """Cut the connection: the stream cannot go on."""
        self._transport.abort()

    def media_received(self, packets: Sequence[TapoKasaRtpPacket]) -> None:
        """Give what a read brought, or begin with the group, which holds it."""
        if self._begun:
            self._give(self._wanted(packets))
        elif self._playing:
            self._begin()

    def _wanted(self, packets: Iterable[TapoKasaRtpPacket]) -> list[TapoKasaRtpPacket]:
        """Return the packets of the tracks the program took."""
        return [packet for packet in packets if packet.channel in self.taken]

    def _begin(self) -> None:
        """Give the latest group, unless its key picture is not whole yet."""
        if group := self._feed.kept():
            self._begun = True
            self._give_group(group)

    @abstractmethod
    def _give_group(self, group: TapoKasaRtpGroup) -> None:
        """Give the pictures the program begins with."""

    @abstractmethod
    def _give(self, packets: list[TapoKasaRtpPacket]) -> None:
        """Give packets that follow those given before."""


class TapoKasaSegmentsPlayer(TapoKasaRtspPlayer):
    """Player for a program that cuts the video into segments."""

    _sound = False

    def __init__(
        self,
        feed: TapoKasaRtspFeed,
        transport: asyncio.Transport,
        shortest: Callable[[], float],
    ) -> None:
        """Join the readers of a feed.

        The shortest segment the program makes, in seconds, is asked for as the
        first picture is given: no copy of it is made for 0.
        """
        super().__init__(feed, transport)
        self._shortest = shortest

    @override
    def _give_group(self, group: TapoKasaRtpGroup) -> None:
        """Give what makes a segment at once, then the group."""
        copies = lead_in(self._wanted(group.packets[: group.key]), self._shortest())
        send(
            self._transport,
            b"".join(
                (*copies, *(packet.segments for packet in self._wanted(group.packets)))
            ),
        )

    @override
    def _give(self, packets: list[TapoKasaRtpPacket]) -> None:
        """Give the pictures as they come."""
        send(self._transport, b"".join(packet.segments for packet in packets))


class TapoKasaLivePlayer(TapoKasaRtspPlayer):
    """Player for a program that shows the stream as it comes."""

    _sound = True

    def __init__(self, feed: TapoKasaRtspFeed, transport: asyncio.Transport) -> None:
        """Join the readers of a feed."""
        super().__init__(feed, transport)
        # Pictures to send before the next ones, the memory they take in bytes,
        # and timer of the next piece of them or, without any, of the next report.
        self._behind: deque[bytes] = deque()
        self._held = 0
        self._timer: asyncio.TimerHandle | None = None

    @override
    def play(self) -> None:
        """Begin to give the stream, after a report that tells the program to wait."""
        if not self._playing:
            self._report()
        super().play()

    @override
    def leave(self) -> None:
        """Give nothing more, neither a picture nor a report."""
        if self._timer:
            self._timer.cancel()
        super().leave()

    @override
    def _give_group(self, group: TapoKasaRtpGroup) -> None:
        """Give the group in an instant, up to its latest picture.

        That picture keeps its true time, like all that follow: a part of its
        packets may still be to come, and a picture has a single time.
        """
        latest = group.packets[-1].live
        for packet in self._wanted(group.packets):
            self._hold(squeezed(packet.live, latest, _SQUEEZE))
        self._catch_up()

    @override
    def _give(self, packets: list[TapoKasaRtpPacket]) -> None:
        """Give the sound at once, and the pictures behind those still to be sent."""
        passed = bytearray()
        for packet in packets:
            if packet.video and self._behind:
                self._hold(packet.live)
            else:
                passed += packet.live
        send(self._transport, passed, _UNREAD_LIMIT - self._held)

    def _hold(self, packet: bytes) -> None:
        """Have a packet of the pictures wait behind those still to be sent."""
        self._behind.append(packet)
        self._held += weight(packet)

    def _catch_up(self) -> None:
        """Send some of the pictures that wait, and the others soon after."""
        piece = bytearray()
        while self._behind and len(piece) < _PIECE:
            piece += (packet := self._behind.popleft())
            self._held -= weight(packet)
        send(self._transport, piece)
        if self._behind:
            self._plan(_PIECE_PAUSE, self._catch_up)
        else:
            self._plan(_REPORT_PAUSE, self._report)

    def _report(self) -> None:
        """Send an empty report, on the channel of the reports of a track."""
        send(
            self._transport,
            bytes((PACKET_MARK, min(self.taken) + 1, 0, len(_EMPTY_REPORT)))
            + _EMPTY_REPORT,
        )
        self._plan(_REPORT_PAUSE, self._report)

    def _plan(self, delay: float, action: Callable[[], None]) -> None:
        """Have something done in a while, in place of what was planned."""
        if self._timer:
            self._timer.cancel()
        self._timer = asyncio.get_running_loop().call_later(delay, action)
