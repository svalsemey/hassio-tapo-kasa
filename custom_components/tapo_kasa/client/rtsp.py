"""Messages of RTSP, how a connection carries them, and session descriptions.

RTSP looks like HTTP: a request or an answer is a head of text lines, ended
by an empty one, and a body whose length the head gives. A connection also
carries the pictures and the sound between two messages, as RTP packets
each behind four bytes: a dollar sign, the number of a channel and a length
of 16 bits. The client speaks it on both sides, to the cameras whose video
it plays and to the local players it serves, so everything both sides share
is here: TapoKasaRtspMessage is a message in either direction, and
TapoKasaRtspWire splits what a connection brings and hands each message and
each packet to its peer, the object that knows what they are for.

Neither side is trusted. A head, a body and a packet have a longest size,
beyond which the connection is aborted, so that a connection never holds
more than one of them and what a single read adds to it. A message whose
body comes in pieces has its head read once, whatever the number of pieces.
Nothing else a connection brings is an error here: a line that is no field
is left out, and a message that makes no sense is for the peer to judge.

A session description tells the tracks of a stream, each with its codec and
the parameters its decoder needs. parse_description() keeps the tracks of
pictures and of sound a player can use, and write_description() writes the
one the local players get. It is made anew from those tracks: of what the
camera wrote, only the lines about the format of a track go through, never
its name, its address nor anything else it says of itself.

Nothing is logged here: messages carry logins and the keys of the local
addresses.
"""

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, field
import re
from typing import Final, Protocol, cast, override

from .errors import TapoKasaResponseError

# Longest head and longest body of a message, in bytes, far above those of a
# camera or of a player.
_HEAD_LIMIT: Final = 16 * 1024
_BODY_LIMIT: Final = 64 * 1024

# Digits of a content length the longest body still fits in.
_MAX_DIGITS: Final = 5

# End of the head of a message.
_HEAD_END: Final = b"\r\n\r\n"

# First byte of a packet, and the size of what precedes its content: that
# byte, the channel and the length.
PACKET_MARK: Final = 0x24
_PACKET_HEADER: Final = 4

# Ticks a second of the times of the pictures, the only rate the formats of
# H.264 and H.265 allow, and of the sound whose description leaves its rate
# out, as it may for G.711.
PICTURE_RATE: Final = 90_000
_SOUND_RATE: Final = 8_000

# Codecs whose pictures the client can tell apart in the packets.
PICTURE_CODECS: Final = frozenset({"H264", "H265"})

# Most tracks of a stream, far above the pictures and the sound a camera
# describes. The number of a track is then a single digit, and its channel
# always fits in a byte.
_MAX_TRACKS: Final = 8

# Start of a section of a description that opens a track of pictures or of
# sound: its kind, its port, its protocol and the first of its payload types,
# a number of 7 bits.
_TRACK: Final = re.compile(
    r"(video|audio)\s+\S+\s+\S+\s+(\d{1,2}|1[01]\d|12[0-7])(?!\S)"
)

# Codec and rate of a payload type.
_FORMAT: Final = re.compile(r"a=rtpmap:\d+\s+([^\s/]{1,32})/([1-9]\d{0,5})(?!\d)")

# Start of the line that gives the address of a track.
_CONTROL: Final = "a=control:"


@dataclass(frozen=True, slots=True, kw_only=True)
class TapoKasaRtspMessage:
    """Request or answer.

    The start is the first line. The names of the fields are in lower case
    in a message received, and as they were given in one to send. Text is
    written as UTF-8, which only a user name needs, and read as Latin-1,
    which takes any byte.
    """

    start: str
    # Left out of the representation, which the event loop may log in debug
    # mode: the fields carry logins and session numbers.
    fields: tuple[tuple[str, str], ...] = field(default=(), repr=False)
    body: bytes = field(default=b"", repr=False)

    def values(self, name: str) -> list[str]:
        """Return the values of a field received, by its name in lower case."""
        return [value for key, value in self.fields if key == name]

    def value(self, name: str) -> str:
        """Return the first value of a field received, empty without one."""
        return next(iter(self.values(name)), "")

    @property
    def status(self) -> int:
        """Return the status of an answer, 0 for a request or any other text."""
        match self.start.split(maxsplit=2):
            case [version, code, *_] if (
                version.startswith("RTSP/") and len(code) == 3 and code.isdecimal()
            ):
                return int(code)
        return 0

    def encode(self) -> bytes:
        """Return the message as it travels, the length of its body included."""
        length = (("Content-Length", str(len(self.body))),) if self.body else ()
        return (
            "".join(
                (
                    f"{self.start}\r\n",
                    *(f"{name}: {value}\r\n" for name, value in self.fields + length),
                    "\r\n",
                )
            ).encode()
            + self.body
        )


class TapoKasaRtspPeer(Protocol):
    """What a connection reports to, in the order things come."""

    def message_received(self, message: TapoKasaRtspMessage) -> None:
        """Take a message."""

    def packet_received(self, channel: int, packet: bytearray) -> None:
        """Take the content of a packet, which the peer may change."""

    def read_ended(self) -> None:
        """Learn that everything whole a read brought was handed over."""

    def connection_lost(self) -> None:
        """Learn that the connection is over, whichever side ended it."""


class TapoKasaRtspWire(asyncio.Protocol):
    """Connection split into messages and packets, for its peer.

    The transport is there from the time the connection is made.
    """

    transport: asyncio.Transport

    def __init__(self, peer: TapoKasaRtspPeer) -> None:
        """Bind the connection to the peer it reports to."""
        self._peer = peer
        # What was received and is not whole yet.
        self._kept = bytearray()
        # Size of the message kept whose head was read, 0 without one: there
        # is nothing to look at before the whole of it is there.
        self._awaited = 0

    @override
    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        """Keep the transport, through which the peer writes."""
        self.transport = cast(asyncio.Transport, transport)

    @override
    def connection_lost(self, exc: Exception | None) -> None:
        """Tell the peer, for which the reason makes no difference."""
        self._peer.connection_lost()

    @override
    def data_received(self, data: bytes) -> None:
        """Hand over what is whole, and keep the rest for the next read.

        A message no camera nor player would send aborts the connection.
        """
        self._kept += data
        if len(self._kept) < self._awaited:
            return
        self._awaited = at = 0
        try:
            while at < len(self._kept) and (end := self._take(at)):
                at = end
        except TapoKasaResponseError:
            self._kept.clear()
            self.transport.abort()
            return
        del self._kept[:at]
        self._peer.read_ended()

    def _take(self, at: int) -> int:
        """Hand over what begins at an offset; return its end, 0 until it is whole."""
        kept = self._kept
        if kept[at] == PACKET_MARK:
            begin = at + _PACKET_HEADER
            end = begin + int.from_bytes(kept[at + 2 : begin])
            if len(kept) < max(begin, end):
                return 0
            self._peer.packet_received(kept[at + 1], kept[begin:end])
            return end
        # Empty lines may separate two messages.
        if kept[at] in b"\r\n":
            return at + 1
        return self._take_message(at)

    def _take_message(self, at: int) -> int:
        """Hand over the message that begins at an offset, as _take() does.

        Raises TapoKasaResponseError for a head or a body that is too long,
        and for a length that is not a number.
        """
        kept = self._kept
        if (stop := kept.find(_HEAD_END, at, at + _HEAD_LIMIT)) < 0:
            if len(kept) - at >= _HEAD_LIMIT:
                raise TapoKasaResponseError
            return 0
        # Any line break ends a line, so that no value ever holds one.
        start, *lines = [line.decode("latin-1") for line in kept[at:stop].splitlines()]
        fields = tuple(
            (name.strip().lower(), value.strip())
            for name, separator, value in (line.partition(":") for line in lines)
            if separator
        )
        length = next(
            (value for name, value in fields if name == "content-length"), "0"
        )
        if (
            not length.isdecimal()
            or len(length) > _MAX_DIGITS
            or int(length) > _BODY_LIMIT
        ):
            raise TapoKasaResponseError
        begin = stop + len(_HEAD_END)
        if len(kept) < (end := begin + int(length)):
            self._awaited = end - at
            return 0
        self._peer.message_received(
            TapoKasaRtspMessage(start=start, fields=fields, body=bytes(kept[begin:end]))
        )
        return end


@dataclass(frozen=True, slots=True, kw_only=True)
class TapoKasaRtspTrack:
    """Pictures or sound of a stream, as its description tells them.

    The payload is the number that marks the packets of the track, the codec
    a name in upper case, empty when the description gives none, the rate
    the ticks a second of its times, the formats the lines a decoder needs,
    and the control the address of the track, whole or relative.
    """

    kind: str
    payload: str
    codec: str = ""
    rate: int = PICTURE_RATE
    formats: tuple[str, ...] = ()
    control: str = ""

    @property
    def video(self) -> bool:
        """Return whether the track holds the pictures."""
        return self.kind == "video"


def _parse_track(section: str) -> TapoKasaRtspTrack | None:
    """Return the track of a section of a description, None for one of no use.

    That is a section of neither pictures nor sound, and pictures of a codec
    the client cannot follow.
    """
    if not (track := _TRACK.match(section)):
        return None
    kind, payload = track.groups()
    lines = section.split("\n")
    formats = tuple(
        line
        for line in lines
        if line.startswith((f"a=rtpmap:{payload} ", f"a=fmtp:{payload} "))
    )
    named = next(filter(None, map(_FORMAT.match, formats)), None)
    codec = named[1].upper() if named else ""
    if kind == "video" and codec not in PICTURE_CODECS:
        return None
    return TapoKasaRtspTrack(
        kind=kind,
        payload=payload,
        codec=codec,
        rate=int(named[2]) if named else _SOUND_RATE,
        formats=formats,
        control=next(
            (
                line.removeprefix(_CONTROL).strip()
                for line in lines
                if line.startswith(_CONTROL)
            ),
            "",
        ),
    )


def parse_description(body: bytes) -> tuple[TapoKasaRtspTrack, ...]:
    """Return the tracks of a session description, in its order.

    A description without pictures the client can follow, or with more tracks
    than any camera has, raises TapoKasaResponseError.
    """
    _, *sections = f"\n{body.decode('latin-1')}".replace("\r", "\n").split("\nm=")
    tracks = tuple(filter(None, map(_parse_track, sections)))
    if len(tracks) > _MAX_TRACKS or not any(track.video for track in tracks):
        raise TapoKasaResponseError
    return tracks


def write_description(tracks: Sequence[TapoKasaRtspTrack], *, sound: bool) -> bytes:
    """Return the description of the tracks for a local player.

    Without sound it only holds the pictures. Either way the address of a
    track is its place among all of them.
    """
    return "".join(
        f"{line}\r\n"
        for line in (
            "v=0",
            "o=- 0 0 IN IP4 127.0.0.1",
            "s=-",
            "c=IN IP4 127.0.0.1",
            "t=0 0",
            *(
                line
                for index, track in enumerate(tracks)
                if track.video or sound
                for line in (
                    f"m={track.kind} 0 RTP/AVP {track.payload}",
                    *track.formats,
                    f"{_CONTROL}{index}",
                )
            ),
        )
    ).encode("latin-1")
