"""Numbers and dates of the packets of a live stream.

A camera sends its pictures and its sound as RTP packets, each with a number
that grows by one and a time in ticks of the clock of its track. Players cut,
store and show a video by those times, and cameras get them wrong in ways
that freeze a player. TapoKasaRtpClock puts them right, packet by packet,
for one track of a stream:

- a unit that is no picture, such as a note about one (SEI), often comes
  after a finished picture in a packet of its own, with the time of that
  picture. A player takes it for the start of the next picture, which so gets
  the time of the one before. Such a packet is left out, whatever its time,
  since it would also hide that a key picture begins behind it. A note inside
  a picture stays, and the numbers of the packets that remain follow each
  other without a hole.
- two pictures in a row may have the same time. The times handed over always
  grow, by a hundredth of a second at least, and the delay this takes is
  given back at the next picture.
- the clock of a camera may leap, and starts anywhere in a new session. Its
  times are trusted otherwise, since they tell when a picture was taken, while
  the arrival of the packets of a heavy picture tells little. After a leap or
  in a new session the times go on from the last one handed over, by the
  time that passed here meanwhile.

The local addresses serve two kinds of players, so a packet has two forms.
The live form has the true time of its picture. The segments form is for a
player that cuts the video at key pictures, the ones that need no other
picture to be decoded, and that takes the announced duration of a picture for
the real one. A camera that films slower than it announces, as at night,
leaves such a player with a hole at the end of each segment. There a key
picture is dated a hundredth of a second after the picture before it, below
the duration of a picture at any rate: no segment ends after its last
picture does. The two forms are one object for every other picture.

A picture is read from its first bytes only: the kind of the units a packet
holds, whole, cut into fragments or gathered, for H.264 and H.265. The units
that tell the size and the profile of the video come before a key picture
and belong to it, and never finish a picture, even when a camera marks them
as the last packet of one.

lead_in() makes a start for a player of segments out of a single key
picture, and squeezed() brings the pictures kept close to the latest one, for
a live player that begins with them. Everything here is pure computation on
bytes. The packets come from a device that is not trusted: one that is no
packet, or holds nothing, is left out, whatever its bytes say.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from itertools import product
import secrets
from struct import Struct
from typing import Final

from .rtsp import PACKET_MARK, PICTURE_RATE, TapoKasaRtspTrack

# Seconds two pictures are apart at least, and a key picture from the one
# before it in the segments form.
_PICTURE_STEP: Final = 0.01

# Seconds the clock of a camera may move by between two packets, beyond which
# it leapt.
_CLOCK_GAP: Final = 5

# Most seconds a key picture is dated early by, as long as a player of segments
# waits for a camera that fell silent. Key pictures that follow each other
# without another one between them would else fall behind without end.
_MAX_EARLY: Final = 10

# Times and numbers count 32 and 16 bits, and wrap around.
_TIME_SPAN: Final = 1 << 32
_NUMBER_MASK: Final = 0xFFFF

# Most ticks the times move by at once. A player reads a time as the closest
# to the one before, so a step of half the span or more would send it back.
_MAX_STEP: Final = _TIME_SPAN // 4

# Size of the fixed part of the header of a packet, version of the protocol
# in its first two bits, and flag of an extension in its first byte.
_HEADER_SIZE: Final = 12
_VERSION: Final = 2
_EXTENDED: Final = 0x10

# Flag of the last packet of a picture in the second byte of a packet, and
# of the first fragment of a unit in the byte that follows its header.
_MARKER: Final = 0x80
_FIRST_FRAGMENT: Final = 0x80

# Most units read in a packet that gathers several, far above the few a
# camera puts together.
_MAX_UNITS: Final = 16

# What precedes a packet on a connection: the mark, the channel and the
# length. In a packet so framed, the channel is at the first of these offsets,
# the number begins at the second, and the time stands between the two others.
_FRAME: Final = Struct(">BBH")
_CHANNEL_AT: Final = 1
_NUMBER_AT: Final = 6
_TIME_AT: Final = 8
_TIME_END: Final = 12

# Number, time and source of a packet, from this offset of its header on.
_IDENTITY: Final = Struct(">HII")
_IDENTITY_AT: Final = 2

# Number and time alone.
_DATED: Final = Struct(">HI")

# Shortest segment, in seconds, a lead-in is made for. With a shorter one, the
# end of a segment would fall in the last seconds, where the player begins.
_MIN_LEAD: Final = 3

# Ticks between two copies of a lead-in: under a second, the longest part of a
# segment a player waits for.
_LEAD_STEP: Final = PICTURE_RATE * 95 // 100

# Ticks from the first copy to the second one. The player dates the first one
# again, from the second and the announced duration of a picture, so this only
# has to be a duration a picture may have.
_FIRST_STEP: Final = PICTURE_RATE // 25

# Ticks before the shortest segment is over from which the copies are closer,
# and the ticks between those. The segment is counted from the first copy as
# the player dates it, so it is cut somewhere in that tenth of a second, and
# the copy before the cut must be closer to it than a picture lasts.
_CUT_SPAN: Final = PICTURE_RATE // 10
_CUT_STEP: Final = PICTURE_RATE // 50

# Steps from the end of the shortest segment to the key picture itself, which
# keep that end away from the seconds the player begins with.
_LAST_STEPS: Final = 3

# Bytes of memory a packet takes beside its content, about. The smallest packets
# hold less than a tenth of that.
_PACKET_COST: Final = 200

# Most bytes of a lead-in. Beyond the largest key picture of a 4K camera by
# far, and below what a player may be late by before it is given up.
_MAX_LEAD: Final = 16 * 1024 * 1024


@dataclass(frozen=True, slots=True, kw_only=True)
class _Codec:
    """Kinds of the units of a video codec, and where a packet tells them.

    The header is the size of the one each unit begins with, whose first
    byte holds the kind above the shift, under the mask. The fragment and
    the group are the kinds of the packets that hold a part of a unit and
    several units.
    """

    header: int
    shift: int
    mask: int
    fragment: int
    group: int
    # Units that hold a picture or a part of one.
    pictures: frozenset[int]
    # Units a key picture begins with: its parameters, then its own.
    keys: frozenset[int]
    # Units a decoder does without: notes, delimiters and filler.
    notes: frozenset[int]

    def units(self, packet: bytearray, start: int) -> tuple[list[int], bool]:
        """Return the kinds of the units of a packet, and whether it begins them.

        A fragment tells the kind of the unit it is a part of, and begins it
        when it is the first one. The kinds are empty for a fragment or a
        group that is cut short.
        """
        kind = packet[start] >> self.shift & self.mask
        at = start + self.header
        if kind == self.fragment:
            return (
                ([packet[at] & self.mask], packet[at] >= _FIRST_FRAGMENT)
                if at < len(packet)
                else ([], False)
            )
        if kind != self.group:
            return [kind], True
        kinds: list[int] = []
        # Each unit of a group comes behind its size, in two bytes.
        while at + 2 < len(packet) and len(kinds) < _MAX_UNITS:
            kinds.append(packet[at + 2] >> self.shift & self.mask)
            at += 2 + int.from_bytes(packet[at : at + 2])
        return kinds, True


# Units of each codec of PICTURE_CODECS.
_CODECS: Final = {
    "H264": _Codec(
        header=1,
        shift=0,
        mask=0x1F,
        fragment=28,
        group=24,
        pictures=frozenset(range(1, 6)),
        keys=frozenset({5, 7, 8}),
        notes=frozenset({6, 9, 12}),
    ),
    "H265": _Codec(
        header=2,
        shift=1,
        mask=0x3F,
        fragment=49,
        group=48,
        pictures=frozenset(range(32)),
        keys=frozenset({*range(16, 24), 32, 33, 34}),
        notes=frozenset({35, 38, 39, 40}),
    ),
}


@dataclass(frozen=True, slots=True, kw_only=True)
class TapoKasaRtpPacket:
    """Packet put right, framed for the channel of its track.

    The live form has its true time, the segments form the time by which
    segments have no hole. A packet opens when a key picture begins with it.
    """

    live: bytes
    segments: bytes
    video: bool
    opens: bool

    @property
    def channel(self) -> int:
        """Return the channel of the track."""
        return self.live[_CHANNEL_AT]

    @property
    def time(self) -> bytes:
        """Return the true time, the same for all the packets of a picture."""
        return self.live[_TIME_AT:_TIME_END]


@dataclass(slots=True, kw_only=True)
class TapoKasaRtpGroup:
    """Key picture and the pictures that follow it.

    The key is the number of packets of the key picture, 0 while it is not
    complete.
    """

    packets: list[TapoKasaRtpPacket] = field(default_factory=list)
    key: int = 0


def _moved(later: int, sooner: int) -> int:
    """Return how far a time is after another one, below 0 when it is before."""
    return (later - sooner + _TIME_SPAN // 2) % _TIME_SPAN - _TIME_SPAN // 2


def _payload(packet: bytearray) -> int:
    """Return where the payload of a packet begins, its size or more without one."""
    if len(packet) < _HEADER_SIZE or packet[0] >> 6 != _VERSION:
        return len(packet)
    start = _HEADER_SIZE + 4 * (packet[0] & 0x0F)
    if packet[0] & _EXTENDED:
        start += 4 + 4 * int.from_bytes(packet[start + 2 : start + 4])
    return start


class TapoKasaRtpClock:
    """Numbers and times of one track, which go on across the sessions."""

    def __init__(self, track: TapoKasaRtspTrack, channel: int) -> None:
        """Prepare the clock of a track whose packets go to a channel.

        The pictures of the track are in one of PICTURE_CODECS.
        """
        self._video = track.video
        self._codec = _CODECS[track.codec] if track.video else None
        self._channel = channel
        self._rate = track.rate
        self._step = int(_PICTURE_STEP * track.rate)
        self._number = secrets.randbits(16)
        self._ssrc = secrets.randbits(32)
        # Last time of the camera, None before a session gave one, and what
        # to add to it.
        self._source: int | None = None
        self._shift = 0
        # Last time handed over, None before the first one, when that was, and
        # that time in the segments form.
        self._time: int | None = None
        self._at = 0.0
        self._dated = 0
        # Time of the last key picture, and that time in the segments form.
        self._key: int | None = None
        self._early = 0
        # Whether the last picture is finished, so that a packet begins another.
        self._finished = True

    def restart(self) -> None:
        """Begin a session: the clock of the camera starts anew.

        A picture the session before left unfinished stays so for good.
        """
        self._source = None
        self._finished = True

    def take(self, packet: bytearray, now: float) -> TapoKasaRtpPacket | None:
        """Return a packet put right, None for one the players do better without.

        The packet is changed in place, and the time is the one of the event
        loop, in seconds. Only a leap of the clock of the camera and a new
        session make use of it.
        """
        if (start := _payload(packet)) >= len(packet):
            return None
        begins_key = finishes = False
        if codec := self._codec:
            kinds, begins = codec.units(packet, start)
            if not kinds or (self._finished and codec.notes.issuperset(kinds)):
                return None
            begins_key = begins and not codec.keys.isdisjoint(kinds)
            finishes = packet[1] >= _MARKER and not codec.pictures.isdisjoint(kinds)
        time = self._date(int.from_bytes(packet[4:8]), now)
        if opens := begins_key and time != self._key:
            ahead = 0 if self._time is None else _moved(time, self._dated) - self._step
            self._early = (
                time - min(max(ahead, 0), _MAX_EARLY * self._rate)
            ) % _TIME_SPAN
            self._key = time
        self._time, self._at = time, now
        self._dated = self._early if time == self._key else time
        self._finished = finishes
        self._number = (self._number + 1) & _NUMBER_MASK
        _IDENTITY.pack_into(packet, _IDENTITY_AT, self._number, time, self._ssrc)
        live = _FRAME.pack(PACKET_MARK, self._channel, len(packet)) + packet
        return TapoKasaRtpPacket(
            live=live,
            segments=live if self._dated == time else _redated(live, self._dated),
            video=self._video,
            opens=opens,
        )

    def _date(self, source: int, now: float) -> int:
        """Return the time to hand over for a time of the camera."""
        last, self._source = self._source, source
        if self._time is None:
            return source
        if last is None or not 0 <= _moved(source, last) <= _CLOCK_GAP * self._rate:
            passed = max(self._step, int((now - self._at) * self._rate))
            self._shift = self._time + min(passed, _MAX_STEP) - source
        return (
            self._time
            + max(
                _moved(source + self._shift, self._time),
                self._step if self._finished else 0,
            )
        ) % _TIME_SPAN


def weight(framed: bytes) -> int:
    """Return the memory a framed packet takes while it is kept, in bytes, about.

    What is kept is limited by this rather than by the size of the packets,
    since a device chooses how small it makes them.
    """
    return len(framed) + _PACKET_COST


def _redated(framed: bytes, time: int) -> bytes:
    """Return a framed packet with another time."""
    return framed[:_TIME_AT] + time.to_bytes(4) + framed[_TIME_END:]


def squeezed(framed: bytes, latest: bytes, times: int) -> bytes:
    """Return a framed packet that many times closer to the time of the latest one.

    A live player that begins with the pictures kept then shows them in an
    instant, and does not stay late by the time they cover.
    """
    end = int.from_bytes(latest[_TIME_AT:_TIME_END])
    return _redated(
        framed,
        (end - _moved(end, int.from_bytes(framed[_TIME_AT:_TIME_END])) // times)
        % _TIME_SPAN,
    )


def lead_in(key: Sequence[TapoKasaRtpPacket], wait: float) -> list[bytes]:
    """Return the copies of a key picture a player of segments begins with.

    Such a player shows nothing before it has a whole segment and the start
    of the next one, for which a camera takes seconds. The copies are the
    packets of the key picture, in the segments form, dated in the seconds
    before it, with the numbers that lead to its own: the player has a
    segment at once, shows the picture, then the live video that follows.

    The wait is the shortest segment of the player, in seconds. One under
    three seconds gives no copy, nor does a key picture so heavy that its
    copies would exceed what a player may be sent at once: the player then
    waits for the camera.
    """
    end = round(wait * PICTURE_RATE)
    dates = (
        -_FIRST_STEP,
        *range(0, end - _CUT_SPAN, _LEAD_STEP),
        *range(end - _CUT_SPAN, end + 1, _CUT_STEP),
        *(end + _LEAD_STEP * step for step in range(1, _LAST_STEPS)),
    )
    if (
        not key
        or wait < _MIN_LEAD
        or len(dates) * sum(len(packet.segments) for packet in key) > _MAX_LEAD
    ):
        return []
    number, time = _DATED.unpack_from(key[0].segments, _NUMBER_AT)
    begin = time - end - _LEAD_STEP * _LAST_STEPS
    return [
        packet.segments[:_NUMBER_AT]
        + _DATED.pack(place & _NUMBER_MASK, (begin + date) % _TIME_SPAN)
        + packet.segments[_TIME_END:]
        for place, (date, packet) in enumerate(
            product(dates, key), number - len(dates) * len(key)
        )
    ]
