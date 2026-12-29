"""Tests for the numbers and dates of the packets of the Tapo / Kasa client.

The packets are written here by hand, for both codecs: whole units, units cut
into fragments and units gathered in one packet, under the headers a sender
may put before them. What the clock hands over is read back by a reader of
its own, which knows the layout from the standards and not from the client.

Each defect of the cameras has its test, with the times a player gets on
both forms of the packets. The properties then check, on packets of any
bytes, that the times of a track never go back and that its numbers follow
each other.
"""

from collections.abc import Iterable
from itertools import pairwise
from types import SimpleNamespace
from typing import Final, NamedTuple

from custom_components.tapo_kasa.client import rtp
from custom_components.tapo_kasa.client.rtp import (
    TapoKasaRtpClock,
    TapoKasaRtpGroup,
    TapoKasaRtpPacket,
    lead_in,
    squeezed,
)
from custom_components.tapo_kasa.client.rtsp import PICTURE_CODECS, TapoKasaRtspTrack
from hypothesis import example, given, strategies as st
import pytest

# Ticks a second of the pictures, between two pictures at 24 a second, and the
# hundredth of a second the client keeps between two of them at least.
RATE: Final = 90_000
FRAME: Final = 3_780
STEP: Final = 900

# Time of the first picture of a camera, and the span of the times.
START: Final = 1_000_000
SPAN: Final = 2**32

# Number before the first one of a clock, and source of its packets.
NUMBER: Final = 0xFFFD
SSRC: Final = 0x0A0B0C0D

# Longest leap of a camera that is trusted, and the most a key picture is dated
# early by, in seconds.
GAP: Final = 5
EARLY: Final = 10


class Codec(NamedTuple):
    """Units of a codec, as short as real ones can be, and its packets.

    The parameters are the units a key picture begins with, the last one of
    them the shortest a camera sends. The notes are the units a decoder does
    without, delimiters and filler among them.
    """

    name: str
    header: int
    parameters: tuple[bytes, ...]
    key: bytes
    picture: bytes
    notes: tuple[bytes, ...]

    def fragments(self, unit: bytes, count: int = 3) -> list[bytes]:
        """Return a unit cut into fragments, the header of the unit left out."""
        head, body = unit[: self.header], unit[self.header :].ljust(count, b"\x55")
        if self.name == "H264":
            kind, head = head[0] & 0x1F, bytes([head[0] & 0xE0 | 28])
        else:
            kind, head = head[0] >> 1, bytes([49 << 1]) + head[1:]
        size = -(-len(body) // count)
        return [
            head
            + bytes([kind | (0x80 if part == 0 else 0x40 if part == count - 1 else 0)])
            + body[part * size : (part + 1) * size]
            for part in range(count)
        ]

    def group(self, *units: bytes) -> bytes:
        """Return a payload that gathers units, each behind its size."""
        return (b"\x78" if self.name == "H264" else b"\x60\x01") + b"".join(
            len(unit).to_bytes(2) + unit for unit in units
        )


H264: Final = Codec(
    name="H264",
    header=1,
    parameters=(b"\x67\x64\x00\x28\xac", b"\x68\xee\x3c\x80"),
    key=b"\x65\x88\x80\x40",
    picture=b"\x41\x9a\x20\x40",
    notes=(b"\x06\x05\x01\x00\x80", b"\x09\xf0", b"\x0c\xff\x80"),
)
H265: Final = Codec(
    name="H265",
    header=2,
    parameters=(b"\x40\x01\x0c", b"\x42\x01\x01", b"\x44\x01"),
    key=b"\x26\x01\xaf\x40",
    picture=b"\x02\x01\xd0\x40",
    notes=(
        b"\x4e\x01\x05\x01\x00\x80",
        b"\x50\x01\x84\x80",
        b"\x46\x01\x50",
        b"\x4c\x01\xff\x80",
    ),
)
CODECS: Final = {codec.name: codec for codec in (H264, H265)}

SOUND: Final = TapoKasaRtspTrack(kind="audio", payload="8", codec="PCMA", rate=8000)


class Framed(NamedTuple):
    """What a player reads in a framed packet."""

    channel: int
    flags: bytes
    number: int
    time: int
    ssrc: int
    rest: bytes


def _read(framed: bytes) -> Framed:
    """Read a framed packet, whose length counts what follows the frame."""
    assert framed[0] == 0x24
    assert int.from_bytes(framed[2:4]) == len(framed) - 4
    return Framed(
        channel=framed[1],
        flags=framed[4:6],
        number=int.from_bytes(framed[6:8]),
        time=int.from_bytes(framed[8:12]),
        ssrc=int.from_bytes(framed[12:16]),
        rest=framed[16:],
    )


def _packet(
    payload: bytes, time: int = START, *, last: bool = False, header: bytes = b"\x80"
) -> bytearray:
    """Return a packet of a camera at a time, the last one of its picture or not.

    The header is its first byte, followed by what stands before the payload
    and after the fixed part.
    """
    return bytearray(
        header[:1]
        + bytes([0x60 | (0x80 if last else 0)])
        + b"\x12\x34"
        + (time % SPAN).to_bytes(4)
        + b"\x99\x98\x97\x96"
        + header[1:]
        + payload
    )


@pytest.fixture(autouse=True)
def drawn(monkeypatch: pytest.MonkeyPatch) -> None:
    """Draw the known number and source for every clock."""
    monkeypatch.setattr(
        rtp, "secrets", SimpleNamespace(randbits={16: NUMBER, 32: SSRC}.__getitem__)
    )


class Player:
    """Clock of a track of pictures, with what it hands over so far."""

    def __init__(self, codec: Codec) -> None:
        """Begin with a new clock."""
        self.codec = codec
        self.clock = TapoKasaRtpClock(
            TapoKasaRtspTrack(kind="video", payload="96", codec=codec.name), 0
        )
        self.packets: list[TapoKasaRtpPacket] = []

    def take(
        self, payload: bytes, time: int, *, last: bool = False, now: float = 0
    ) -> TapoKasaRtpPacket | None:
        """Hand a packet to the clock, and keep what it gives."""
        if taken := self.clock.take(_packet(payload, time, last=last), now):
            self.packets.append(taken)
        return taken

    def picture(self, time: int, *, now: float = 0) -> None:
        """Hand a picture to the clock, in one packet."""
        assert self.take(self.codec.picture, time, last=True, now=now)

    def key(self, time: int, *, now: float = 0) -> None:
        """Hand a key picture to the clock: its parameters, then its fragments."""
        for unit in self.codec.parameters:
            assert self.take(unit, time, now=now)
        *others, last = self.codec.fragments(self.codec.key)
        for part in others:
            assert self.take(part, time, now=now)
        assert self.take(last, time, last=True, now=now)

    @property
    def live(self) -> list[int]:
        """Return the times of the live form, without those that repeat in a row."""
        return _steps(packet.live for packet in self.packets)

    @property
    def segments(self) -> list[int]:
        """Return the times of the segments form, as those of the live one."""
        return _steps(packet.segments for packet in self.packets)

    @property
    def opens(self) -> list[int]:
        """Return the places of the packets a key picture begins with."""
        return [place for place, packet in enumerate(self.packets) if packet.opens]


def _steps(framed: Iterable[bytes]) -> list[int]:
    """Return the times of framed packets, each written once while it lasts."""
    times: list[int] = []
    for packet in framed:
        if not times or times[-1] != _read(packet).time:
            times.append(_read(packet).time)
    return times


@pytest.fixture(params=sorted(CODECS))
def player(request: pytest.FixtureRequest) -> Player:
    """Return the player of a track, once for each codec."""
    return Player(CODECS[request.param])


def test_codecs() -> None:
    """Test that the clock knows every codec a description may name."""
    assert set(rtp._CODECS) == PICTURE_CODECS == set(CODECS)


def test_packet_handed_over(player: Player) -> None:
    """Test all a packet holds once put right, framed for its channel."""
    clock = TapoKasaRtpClock(
        TapoKasaRtspTrack(kind="video", payload="96", codec=player.codec.name), 6
    )
    first = clock.take(_packet(player.codec.picture, last=True), 0)
    second = clock.take(_packet(player.codec.picture, START + FRAME), 0)

    assert first is not None
    assert second is not None
    assert _read(first.live) == Framed(
        channel=6,
        flags=b"\x80\xe0",
        number=NUMBER + 1,
        time=START,
        ssrc=SSRC,
        rest=player.codec.picture,
    )
    assert _read(second.live) == Framed(
        channel=6,
        flags=b"\x80\x60",
        number=NUMBER + 2,
        time=START + FRAME,
        ssrc=SSRC,
        rest=player.codec.picture,
    )
    assert (first.video, first.opens, second.opens) == (True, False, False)
    assert (first.segments is first.live, second.segments is second.live) == (
        True,
        True,
    )


def test_numbers_follow(player: Player) -> None:
    """Test that the numbers wrap, and have no hole where a packet was left out."""
    for place in range(4):
        player.picture(START + place * FRAME)
        player.take(player.codec.notes[0], START + place * FRAME, last=True)
        player.clock.take(bytearray(), 0)

    assert [_read(packet.live).number for packet in player.packets] == [
        0xFFFE,
        0xFFFF,
        0,
        1,
    ]


@pytest.mark.parametrize("last", [True, False], ids=["marked", "not_marked"])
@pytest.mark.parametrize("late", [0, FRAME], ids=["after", "before"])
def test_notes(player: Player, late: int, last: bool) -> None:
    """Test that a note between two pictures is left out and moves none of them.

    It has the time of the picture it follows, or the one of the picture it
    comes before, which is a key picture. Every unit a decoder does without is
    treated alike, whole, cut into fragments or gathered with others.
    """
    codec = player.codec
    player.key(START)
    count = len(player.packets)
    for payload in (
        *codec.notes,
        *codec.fragments(codec.notes[0]),
        codec.group(*codec.notes),
    ):
        assert player.take(payload, START + late, last=last) is None
    player.key(START + FRAME)
    player.picture(START + 2 * FRAME)

    assert player.live == [START, START + FRAME, START + 2 * FRAME]
    assert player.segments == [START, START + STEP, START + 2 * FRAME]
    assert player.opens == [0, count]


def test_note_inside_a_picture(player: Player) -> None:
    """Test that a note between the packets of a picture stays, at its time.

    It does not finish the picture either, even when it is marked as the last
    packet.
    """
    note = player.codec.notes[0]
    player.picture(START)
    for unit in player.codec.parameters:
        player.take(unit, START + FRAME)
    assert (taken := player.take(note, START + FRAME, last=True))
    player.take(player.codec.key, START + FRAME, last=True)

    assert _read(taken.live).rest == note
    assert player.live == [START, START + FRAME]
    assert player.segments == [START, START + STEP]
    assert player.opens == [1]


def test_note_of_a_session_that_begins(player: Player) -> None:
    """Test that a note is left out before any picture, and after a restart."""
    note = player.codec.notes[0]

    assert player.take(note, START) is None
    player.take(player.codec.fragments(player.codec.picture)[0], START)
    assert player.take(note, START) is not None
    player.clock.restart()
    assert player.take(note, START) is None


@pytest.mark.parametrize("gathered", [False, True], ids=["apart", "gathered"])
def test_marked_parameters(player: Player, gathered: bool) -> None:
    """Test that parameters marked as the last packet do not finish a picture.

    The key picture that follows them would else be taken for another one,
    and moved.
    """
    codec = player.codec
    player.picture(START)
    for payload in (codec.group(*codec.parameters),) if gathered else codec.parameters:
        assert player.take(payload, START + FRAME, last=True)
    assert player.take(codec.key, START + FRAME, last=True)
    player.picture(START + 2 * FRAME)

    assert player.live == [START, START + FRAME, START + 2 * FRAME]
    assert player.segments == [START, START + STEP, START + 2 * FRAME]
    assert player.opens == [1]


def test_equal_times(player: Player) -> None:
    """Test a second picture with the time of the first one.

    It is moved by a hundredth of a second, with all its packets, and the
    next picture has its true time.
    """
    player.key(START)
    for part in player.codec.fragments(player.codec.picture):
        player.take(part, START)
    player.picture(START + FRAME)

    assert player.live == [START, START + STEP, START + FRAME]
    assert player.segments == player.live


@pytest.mark.parametrize(
    ("moved", "given"), [(STEP - 1, STEP), (STEP, STEP), (STEP + 1, STEP + 1)]
)
def test_least_step(player: Player, moved: int, given: int) -> None:
    """Test the least time between two pictures, a hundredth of a second."""
    player.picture(START)
    player.picture(START + moved)

    assert player.live == [START, START + given]


def test_marker_of_any_payload_type(player: Player) -> None:
    """Test that the marker finishes a picture whatever the number it goes with."""
    packets = [_packet(player.codec.picture) for _ in range(2)]
    for packet in packets:
        packet[1] = 0x80
    times = _steps(
        taken.live for packet in packets if (taken := player.clock.take(packet, 0))
    )

    assert times == [START, START + STEP]


def test_packets_of_a_picture_keep_its_time(player: Player) -> None:
    """Test that only a finished picture makes the next packet another one."""
    for _ in range(3):
        player.take(player.codec.picture, START)

    assert player.live == [START]


def test_key_pictures_dated_early(player: Player) -> None:
    """Test the key pictures of a camera slower than it announces.

    In the segments form, every packet of a key picture has the time of the
    picture before it and a hundredth of a second, and the next picture its
    true time. The live form has true times only.
    """
    player.key(START)
    for place in range(1, 7):
        (player.key if place % 3 == 0 else player.picture)(START + place * FRAME)

    assert player.live == [START + place * FRAME for place in range(7)]
    assert player.segments == [
        START,
        START + FRAME,
        START + 2 * FRAME,
        START + 2 * FRAME + STEP,
        START + 4 * FRAME,
        START + 5 * FRAME,
        START + 5 * FRAME + STEP,
    ]
    for packet in player.packets:
        live, segments = _read(packet.live), _read(packet.segments)
        assert live._replace(time=segments.time) == segments
    size = len(player.codec.parameters) + 3
    assert player.opens == [0, size + 2, 2 * size + 4]


def test_key_pictures_in_a_row(player: Player) -> None:
    """Test that a video of key pictures only goes on, each dated from the last.

    A key picture closer than a hundredth of a second to the one before it, as
    the segments form dates that one, is never dated after its true time.
    """
    for place in range(4):
        player.key(START + place * FRAME)
    player.key(START + 3 * FRAME + STEP - 1)
    player.picture(START + 5 * FRAME)
    player.key(START + 5 * FRAME + STEP - 1)

    assert player.live == [
        *(START + place * FRAME for place in range(4)),
        START + 3 * FRAME + STEP,
        START + 5 * FRAME,
        START + 5 * FRAME + STEP,
    ]
    assert player.segments == [
        *(START + place * STEP for place in range(5)),
        START + 5 * FRAME,
        START + 5 * FRAME + STEP,
    ]


@pytest.mark.parametrize(
    ("late", "early"),
    [
        (EARLY * RATE + STEP - 1, EARLY * RATE - 1),
        (EARLY * RATE + STEP, EARLY * RATE),
        (EARLY * RATE + STEP + 1, EARLY * RATE),
    ],
    ids=["below", "at", "above"],
)
def test_most_a_key_picture_is_dated_early(
    player: Player, late: int, early: int
) -> None:
    """Test a key picture that comes long after the picture before it.

    It is dated early by ten seconds at most, and so is the one that follows
    it, instead of falling further behind.
    """
    player.picture(START)
    player.clock.restart()
    player.key(0, now=late / RATE + 1e-7)
    player.key(FRAME)

    assert player.live == [START, START + late, START + late + FRAME]
    assert player.segments == [
        START,
        START + late - early,
        START + late + FRAME - EARLY * RATE,
    ]


def test_key_picture_without_finished_picture(player: Player) -> None:
    """Test a key picture that follows packets of its own time.

    It cannot be dated before them, nor is it a new picture.
    """
    player.picture(START)
    player.take(player.codec.picture, START + FRAME)
    player.key(START + FRAME)

    assert player.live == player.segments == [START, START + FRAME]
    assert player.opens == [2]


@pytest.mark.parametrize(
    ("first", "kinds"),
    [
        (H264, {5: True, 7: True, 8: True, 1: False, 2: False, 11: False, 23: False}),
        (
            H265,
            {
                **dict.fromkeys(range(16, 24), True),
                **dict.fromkeys((32, 33, 34), True),
                **dict.fromkeys((0, 1, 15, 24, 31, 36, 47), False),
            },
        ),
    ],
    ids=["H264", "H265"],
)
def test_units_that_open(first: Codec, kinds: dict[int, bool]) -> None:
    """Test the units a key picture begins with, by the kind in their header.

    The other bits of the header do not count.
    """
    for kind, opens in kinds.items():
        for header in (
            (kind, kind | 0xE0) if first is H264 else (kind << 1, kind << 1 | 0x81)
        ):
            player = Player(first)
            assert (taken := player.take(bytes([header, 1, 2, 3]), START))
            assert taken.opens is opens


@pytest.mark.parametrize(
    ("codec", "finishing", "others"),
    [
        (H264, range(1, 6), (0, 7, 8, 10, 11, 13, 23)),
        (H265, range(32), (32, 33, 34, 36, 37, 41, 47)),
    ],
    ids=["H264", "H265"],
)
def test_units_that_finish(
    codec: Codec, finishing: range, others: tuple[int, ...]
) -> None:
    """Test the units whose marker finishes a picture: those that hold one.

    The packet after a finished picture is moved when it has the same time.
    """
    for kind in (*finishing, *others):
        player = Player(codec)
        header = kind if codec is H264 else kind << 1
        assert player.take(bytes([header, 1, 2, 3]), START, last=True)
        player.take(codec.picture, START)

        assert player.live == (
            [START, START + STEP] if kind in finishing else [START]
        ), kind


def test_fragments(player: Player) -> None:
    """Test that only the first fragment of a key picture opens it.

    A session that begins in the middle of one waits for the next one.
    """
    first, *others = player.codec.fragments(player.codec.key)
    for part in others:
        assert (taken := player.take(part, START))
        assert not taken.opens
    player.take(player.codec.picture, START, last=True)
    assert (opening := player.take(first, START + FRAME))
    assert (following := player.take(first, START + FRAME))

    assert (opening.opens, following.opens) == (True, False)


def test_groups(player: Player) -> None:
    """Test packets that gather units: one key picture opens and finishes one."""
    codec = player.codec
    player.picture(START)
    whole = codec.group(*codec.parameters, codec.notes[0], codec.key)

    assert (taken := player.take(whole, START + FRAME, last=True))
    assert taken.opens
    assert not (other := player.take(codec.group(codec.picture), START + FRAME)) or (
        not other.opens
    )

    assert player.live == [START, START + FRAME, START + FRAME + STEP]
    assert player.segments == [START, START + STEP, START + FRAME + STEP]


def test_group_with_a_key_picture_last(player: Player) -> None:
    """Test the most units read in a packet that gathers several."""
    codec = player.codec
    for before, opens in ((15, True), (16, False)):
        assert (
            taken := Player(codec).take(
                codec.group(*[codec.picture] * before, codec.key), START
            )
        )
        assert taken.opens is opens


@pytest.mark.parametrize(
    "header",
    [
        b"\x80",
        b"\xa0",
        b"\x81" + bytes(4),
        b"\x8f" + bytes(60),
        b"\x90\xbe\xde\x00\x00",
        b"\x90\xbe\xde\x00\x02" + b"\x28" * 8,
        b"\x92" + bytes(8) + b"\xbe\xde\x00\x01" + b"\x28" * 4,
        b"\x90\xbe\xde\x01\x01" + bytes(4 * 257),
    ],
    ids=[
        "plain",
        "padded",
        "one_source",
        "fifteen_sources",
        "empty_extension",
        "extension",
        "sources_and_extension",
        "long_extension",
    ],
)
def test_headers(player: Player, header: bytes) -> None:
    """Test that a unit is found behind any header, which stays as it is."""
    packet = _packet(player.codec.key, last=True, header=header)

    assert (taken := player.clock.take(packet, 0))
    assert taken.opens
    read = _read(taken.live)
    assert read.flags == header[:1] + b"\xe0"
    assert read.rest == header[1:] + player.codec.key


@pytest.mark.parametrize(
    "packet",
    [
        b"",
        b"\x80",
        _packet(b"")[:11],
        _packet(b""),
        _packet(b"", header=b"\x81" + bytes(4)),
        _packet(b"\x65", header=b"\x82" + bytes(6)),
        _packet(b"", header=b"\x90"),
        _packet(b"", header=b"\x90\xbe\xde\x00"),
        _packet(b"", header=b"\x90\xbe\xde\x00\x00"),
        _packet(b"\x65" * 100, header=b"\x90\xbe\xde\xff\xff"),
        _packet(b"\x65\x88", header=b"\x00"),
        _packet(b"\x65\x88", header=b"\x40"),
        _packet(b"\x65\x88", header=b"\xc0"),
    ],
    ids=[
        "empty",
        "one_byte",
        "header_cut_short",
        "no_payload",
        "sources_without_payload",
        "sources_cut_short",
        "no_extension",
        "extension_cut_short",
        "extension_without_payload",
        "extension_too_long",
        "version_0",
        "version_1",
        "version_3",
    ],
)
def test_what_is_no_packet(packet: bytes) -> None:
    """Test that what holds no payload is left out, of pictures and of sound."""
    for clock in (Player(H264).clock, Player(H265).clock, TapoKasaRtpClock(SOUND, 2)):
        assert clock.take(bytearray(packet), 0) is None


def test_payloads_cut_short(player: Player) -> None:
    """Test fragments and groups that hold no unit, in and out of a picture."""
    codec = player.codec
    fragment, group = codec.fragments(codec.key)[0], codec.group(codec.key)
    for inside in (False, True):
        for payload in (
            *(fragment[:size] for size in range(1, codec.header + 1)),
            *(group[:size] for size in range(1, codec.header + 3)),
        ):
            assert player.take(payload, START) is None, (inside, payload)
        player.take(codec.fragments(codec.picture)[0], START)

    assert (taken := player.take(fragment[: codec.header + 1], START + FRAME))
    assert taken.opens
    assert player.take(group[: codec.header + 3], START + FRAME)


def test_sound(player: Player) -> None:
    """Test that sound goes through as it is, its true time in both forms.

    Its bytes tell nothing of units, its packets may share a time, and none
    of them opens anything.
    """
    clock = TapoKasaRtpClock(SOUND, 2)
    contents = [b"\xd5", *player.codec.notes, player.codec.key, player.codec.picture]
    taken = [
        clock.take(_packet(content, START + place // 2 * 160, last=True), 0)
        for place, content in enumerate(contents)
    ]

    for place, packet in enumerate(taken):
        assert packet is not None
        assert (packet.video, packet.opens) == (False, False)
        assert packet.segments is packet.live
        assert _read(packet.live) == Framed(
            channel=2,
            flags=b"\x80\xe0",
            number=(NUMBER + 1 + place) % 2**16,
            time=START + place // 2 * 160,
            ssrc=SSRC,
            rest=contents[place],
        )


@pytest.mark.parametrize(
    ("leap", "passed", "given"),
    [
        (GAP * RATE, 1, GAP * RATE),
        (GAP * RATE + 1, 1, RATE),
        (GAP * RATE + 1, 0, STEP),
        (GAP * RATE + 1, 0.0099, STEP),
        (GAP * RATE + 1, 0.02, 1800),
        (-1, 0.5, RATE // 2),
        (-3600 * RATE, 0.25, RATE // 4),
        (SPAN // 2, 0.25, RATE // 4),
        (SPAN // 2 - 1, 0.25, RATE // 4),
    ],
    ids=[
        "longest_trusted",
        "too_long",
        "at_once",
        "nearly_at_once",
        "short",
        "back",
        "far_back",
        "half_the_span",
        "nearly_half_the_span",
    ],
)
def test_clock_jumps(player: Player, leap: int, passed: float, given: int) -> None:
    """Test a clock that leaps: the times go on by the time that passed here.

    The pictures after the leap keep their distance to the first one.
    """
    player.picture(START, now=100)
    player.picture(START + FRAME, now=200)
    player.picture(START + FRAME + leap, now=200 + passed)
    player.picture(START + 2 * FRAME + leap, now=300)

    assert player.live == [
        START,
        START + FRAME,
        START + FRAME + given,
        START + 2 * FRAME + given,
    ]


def test_clock_jumps_of_the_sound() -> None:
    """Test that a leap of the sound is counted in its own ticks."""
    clock = TapoKasaRtpClock(SOUND, 2)
    times = []
    for source, now in (
        (START, 0),
        (START + GAP * 8000, 1),
        (START + GAP * 16000 + 1, 1.5),
        (START, 1.5),
        (START + 160, 9),
    ):
        assert (taken := clock.take(_packet(b"\xd5", source), now))
        times.append(_read(taken.live).time - START)

    assert times == [0, 40_000, 44_000, 44_080, 44_240]


def test_times_wrap(player: Player) -> None:
    """Test times that go beyond 32 bits, in every way they can be reckoned."""
    begin = SPAN - 2 * FRAME
    player.key(begin)
    player.picture(begin + FRAME)
    player.picture(begin + FRAME)
    player.key(begin + 2 * FRAME)
    player.picture(begin + 3 * FRAME)

    assert player.live == [begin, SPAN - FRAME, SPAN - FRAME + STEP, 0, FRAME]
    assert player.segments == [
        begin,
        SPAN - FRAME,
        SPAN - FRAME + STEP,
        SPAN - FRAME + 2 * STEP,
        FRAME,
    ]

    player.clock.restart()
    player.key(SPAN - 1)
    player.picture(FRAME - 1)
    assert player.live[-2:] == [FRAME + STEP, 2 * FRAME + STEP]


@pytest.mark.parametrize("source", [0, START, START + FRAME, SPAN - 1])
def test_new_session_goes_on(player: Player, source: int) -> None:
    """Test that a new session goes on from the last time, whatever its clock.

    The key picture it begins with is dated early as any other one, and the
    numbers and the source of the packets go on.
    """
    player.key(START, now=10)
    player.picture(START + FRAME, now=10.1)
    count = len(player.packets)

    player.clock.restart()
    player.key(source, now=12.1)
    player.picture(source + FRAME, now=20)

    assert player.live == [
        START,
        START + FRAME,
        START + FRAME + 2 * RATE,
        START + 2 * FRAME + 2 * RATE,
    ]
    assert player.segments == [
        START,
        START + FRAME,
        START + FRAME + STEP,
        START + 2 * FRAME + 2 * RATE,
    ]
    assert player.opens == [0, count]
    assert [_read(packet.live).number for packet in player.packets] == [
        (NUMBER + 1 + place) % 2**16 for place in range(len(player.packets))
    ]


def test_session_cut_inside_a_picture(player: Player) -> None:
    """Test that a new session begins another picture than the one cut short."""
    player.take(player.codec.fragments(player.codec.picture)[0], START, now=1)
    player.clock.restart()
    player.key(START, now=1)
    player.clock.restart()
    player.clock.restart()
    player.picture(START, now=1)

    assert player.live == [START, START + STEP, START + 2 * STEP]


@pytest.mark.parametrize("hours", [3, 8, 14, 100])
def test_long_absence(player: Player, hours: int) -> None:
    """Test a session that begins hours after the last one.

    The times move by a quarter of their span at most: a player, and the
    clock itself, would read a longer step as one back, and the pictures would
    then follow each other by the least step for hours.
    """
    player.key(START, now=0)
    player.clock.restart()
    player.key(START, now=hours * 3600)
    player.picture(START + FRAME, now=hours * 3600)
    moved = min(hours * 3600 * RATE, SPAN // 4)

    assert player.live == [START, START + moved, START + moved + FRAME]
    assert player.segments == [
        START,
        START + moved - EARLY * RATE,
        START + moved + FRAME,
    ]


# Payloads close to those of a camera, for both codecs, and any other one.
PAYLOADS: Final = st.sampled_from(
    [
        payload
        for codec in CODECS.values()
        for payload in (
            *codec.parameters,
            codec.key,
            codec.picture,
            *codec.notes,
            *codec.fragments(codec.key),
            *codec.fragments(codec.notes[0]),
            codec.group(*codec.parameters, codec.key),
            codec.group(b"", codec.notes[0]),
        )
    ]
) | st.binary(max_size=12)

# Packets of a camera whose clock does as it likes, with the seconds since
# the packet before, and any other bytes.
PACKETS: Final = st.tuples(
    st.builds(
        _packet,
        PAYLOADS,
        st.sampled_from([START + place * FRAME for place in range(6)])
        | st.integers(0, SPAN - 1),
        last=st.booleans(),
        header=st.sampled_from([b"\x80", b"\x81" + bytes(4), b"\x90\xbe\xde\x00\x00"]),
    )
    | st.binary(max_size=40).map(bytearray),
    st.sampled_from([0, 0.04, 1, 40_000]) | st.floats(0, 1e6),
)


@given(st.sampled_from([*sorted(CODECS), None]), st.lists(st.none() | PACKETS))
def test_times_never_go_back(
    codec: str | None, packets: list[tuple[bytearray, float] | None]
) -> None:
    """Test that whatever a camera sends, a player gets a video that goes on.

    None in place of a packet stands for a new session. The segments form is
    never dated after the live one, both only go forward, a key picture comes
    within a hundredth of a second there unless it is as early as it can be,
    and the numbers have no hole.
    """
    clock = TapoKasaRtpClock(
        TapoKasaRtspTrack(kind="video", payload="96", codec=codec) if codec else SOUND,
        4,
    )
    now, taken = 0.0, list[TapoKasaRtpPacket]()
    for item in packets:
        if item is None:
            clock.restart()
            continue
        now += item[1]
        size = len(item[0])
        if packet := clock.take(item[0], now):
            assert len(packet.live) == len(packet.segments) == size + 4
            assert packet.live[1] == 4
            taken.append(packet)

    for before, after in pairwise(taken):
        for one, other in (
            (before.live, after.live),
            (before.segments, after.segments),
            (after.segments, after.live),
        ):
            assert (_read(other).time - _read(one).time) % SPAN < SPAN // 2
        assert (_read(before.live).number + 1) % 2**16 == _read(after.live).number
        if after.opens:
            assert codec
            early = (_read(after.live).time - _read(after.segments).time) % SPAN
            assert (
                early == EARLY * RATE
                or (_read(after.segments).time - _read(before.segments).time) % SPAN
                <= STEP
            )


@pytest.mark.parametrize(
    ("times", "moved"), [(1, FRAME * 5), (10, FRAME // 2), (100, 189), (100_000, 0)]
)
def test_squeezed(times: int, moved: int) -> None:
    """Test a packet brought closer to the latest one, before and after a wrap."""
    for end in (START, 5):
        frames = [_framed_at((end - back) % SPAN) for back in (FRAME * 5, 0)]
        first, last = (squeezed(framed, frames[1], times) for framed in frames)

        assert _read(first) == _read(frames[0])._replace(time=(end - moved) % SPAN)
        assert last == frames[1]


def _framed_at(time: int) -> bytes:
    """Return the live form of a picture at a time."""
    player = Player(H264)
    player.picture(time)
    return player.packets[0].live


def _key(codec: Codec, time: int = START) -> list[TapoKasaRtpPacket]:
    """Return the packets of a key picture, dated early in the segments form."""
    player = Player(codec)
    player.picture(time - FRAME)
    player.key(time)
    return player.packets[1:]


@pytest.mark.parametrize(
    ("wait", "seconds"),
    [
        (
            5.9,
            [
                *(-0.04, 0, 0.95, 1.9, 2.85, 3.8, 4.75, 5.7),
                *(5.8, 5.82, 5.84, 5.86, 5.88, 5.9, 6.85, 7.8, 8.75),
            ],
        ),
        (
            9.9,
            [
                *(-0.04, 0, 0.95, 1.9, 2.85, 3.8, 4.75, 5.7, 6.65, 7.6, 8.55, 9.5),
                *(9.8, 9.82, 9.84, 9.86, 9.88, 9.9, 10.85, 11.8, 12.75),
            ],
        ),
        (
            3.9,
            [
                *(-0.04, 0, 0.95, 1.9, 2.85),
                *(3.8, 3.82, 3.84, 3.86, 3.88, 3.9, 4.85, 5.8, 6.75),
            ],
        ),
        (
            3,
            [
                *(-0.04, 0, 0.95, 1.9, 2.85),
                *(2.9, 2.92, 2.94, 2.96, 2.98, 3, 3.95, 4.9, 5.85),
            ],
        ),
    ],
)
def test_lead_in(player: Player, wait: float, seconds: list[float]) -> None:
    """Test the dates of the copies, which lead to the key picture itself.

    Each copy is the whole key picture in the segments form, and only the
    numbers and the times differ.
    """
    key = _key(player.codec)
    copies = [_read(framed) for framed in lead_in(key, wait)]
    own = [_read(packet.segments) for packet in key]
    whole = [*copies, *own]

    assert own[0].time == START - FRAME + STEP
    assert len(copies) == len(key) * (len(seconds) - 1)
    assert [read.time for read in whole] == [
        (own[0].time + round((second - seconds[-1]) * RATE)) % SPAN
        for second in seconds
        for _ in key
    ]
    assert [read.number for read in whole] == [
        (own[0].number + place) % 2**16 for place in range(-len(copies), len(key))
    ]
    for place, read in enumerate(copies):
        assert own[place % len(key)] == read._replace(
            number=own[place % len(key)].number, time=own[0].time
        )


def test_lead_in_across_the_ends() -> None:
    """Test copies whose times and numbers wrap before the key picture."""
    key = _key(H265, time=5 * RATE)
    own = _read(key[0].segments)
    copies = [_read(framed) for framed in lead_in(key, 5.9)]

    assert own.number == NUMBER + 2
    assert copies[0].time == SPAN + own.time - round(8.79 * RATE)
    assert copies[-1].time == own.time - round(0.95 * RATE)
    assert copies[-1].number == own.number - 1

    late = [
        TapoKasaRtpPacket(
            live=packet.live,
            segments=packet.segments[:6] + place.to_bytes(2) + packet.segments[8:],
            video=True,
            opens=False,
        )
        for place, packet in enumerate(key, 1)
    ]
    assert [_read(framed).number for framed in lead_in(late, 5.9)] == [
        (1 + place) % 2**16 for place in range(-len(copies), 0)
    ]


@given(st.floats(3, 10))
@example(3.9)
@example(3.901)
def test_lead_in_has_no_hole(wait: float) -> None:
    """Test the steps between the pictures of a lead-in, for any wait.

    None lasts more than a part of a segment, none in the tenth of a second in
    which the player cuts lasts more than a picture, and none is empty.
    """
    key = _key(H264, time=20 * RATE)
    times = _steps([*lead_in(key, wait), *(packet.segments for packet in key)])
    begin = times[1]
    cut = begin + round(wait * RATE)

    assert begin - times[0] == round(0.04 * RATE)
    assert all(0 < after - before <= 0.95 * RATE for before, after in pairwise(times))
    assert {
        after - before for before, after in pairwise(times) if cut - 9000 < after <= cut
    } == {1800}
    assert cut in times
    assert times[-1] - cut == round(2.85 * RATE)


@pytest.mark.parametrize("wait", [2.999, 2.9, 0, -1])
def test_no_lead_in_for_short_segments(wait: float) -> None:
    """Test that segments under three seconds get no copy."""
    assert lead_in(_key(H264), wait) == []


def test_no_lead_in_without_key_picture() -> None:
    """Test that there is no copy of a key picture that is not complete."""
    group = TapoKasaRtpGroup()

    assert (group.packets, group.key) == ([], 0)
    assert group.packets is not TapoKasaRtpGroup().packets
    assert lead_in(group.packets[: group.key], 5.9) == []


@pytest.mark.parametrize(("spare", "copies"), [(0, 16), (1, 0)])
def test_heaviest_lead_in(spare: int, copies: int) -> None:
    """Test the heaviest lead-in, 16 MB for the sixteen copies, and one above."""
    player = Player(H264)
    size = 2**20 // 16 - 16
    for place in range(16):
        player.take(
            H264.key.ljust(size + (spare if place == 15 else 0), b"\x55"), START
        )
    assert sum(len(packet.segments) for packet in player.packets) == 2**20 + spare

    assert len(lead_in(player.packets, 5.9)) == copies * 16
