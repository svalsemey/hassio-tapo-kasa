"""Tests for the RTSP messages and descriptions of the Tapo / Kasa client.

A connection is fed by hand, in pieces of any size, and a peer notes what it
is handed and in which order. What comes from the other side is not trusted:
the properties check that any bytes are split alike however they are cut, and
that a connection is aborted, never broken by an error, once it goes beyond
what a camera or a player sends.
"""

import asyncio
from collections.abc import Iterable
import time
from typing import Final
from unittest.mock import MagicMock

from custom_components.tapo_kasa.client.errors import TapoKasaResponseError
from custom_components.tapo_kasa.client.rtsp import (
    PICTURE_CODECS,
    PICTURE_RATE,
    TapoKasaRtspMessage,
    TapoKasaRtspTrack,
    TapoKasaRtspWire,
    parse_description,
    write_description,
)
from hypothesis import given, strategies as st
import pytest

# Longest head and longest body of a message, and most tracks of a stream.
HEAD_LIMIT: Final = 16_384
BODY_LIMIT: Final = 65_536
MAX_TRACKS: Final = 8

# What the peer notes at the end of a read, and once the connection is over.
READ: Final = "read"
LOST: Final = "lost"

# Answer of a camera, as it travels and as it is read.
ANSWER: Final = (
    b"RTSP/1.0 200 OK\r\nCSeq: 2\r\nContent-Type:application/sdp\r\n"
    b"Content-Length: 5\r\n\r\nhello"
)
READ_ANSWER: Final = TapoKasaRtspMessage(
    start="RTSP/1.0 200 OK",
    fields=(
        ("cseq", "2"),
        ("content-type", "application/sdp"),
        ("content-length", "5"),
    ),
    body=b"hello",
)

# Request of a player.
REQUEST: Final = b"PLAY rtsp://127.0.0.1/live RTSP/1.0\r\nCSeq: 3\r\n\r\n"
READ_REQUEST: Final = TapoKasaRtspMessage(
    start="PLAY rtsp://127.0.0.1/live RTSP/1.0", fields=(("cseq", "3"),)
)

# Description of a camera, with a track that is neither pictures nor sound.
DESCRIPTION: Final = """\
v=0
o=- 14665860 31787219 1 IN IP4 192.0.2.10
s=Session of the camera
t=0 0
a=control:*
m=video 0 RTP/AVP 96
c=IN IP4 0.0.0.0
b=AS:4096
a=range:npt=0-
a=control:track1
a=rtpmap:96 H264/90000
a=fmtp:96 packetization-mode=1; sprop-parameter-sets=Z2QAKA==,aO48gA==
m=audio 0 RTP/AVP 8
a=rtpmap:8 PCMA/8000
a=control:track2
m=application/OTHER 0 RTP/AVP smart/1/90000
a=rtpmap:95 OTHER/90000
a=control:track3
"""
PICTURES: Final = TapoKasaRtspTrack(
    kind="video",
    payload="96",
    codec="H264",
    formats=(
        "a=rtpmap:96 H264/90000",
        "a=fmtp:96 packetization-mode=1; sprop-parameter-sets=Z2QAKA==,aO48gA==",
    ),
    control="track1",
)
SOUND: Final = TapoKasaRtspTrack(
    kind="audio",
    payload="8",
    codec="PCMA",
    rate=8000,
    formats=("a=rtpmap:8 PCMA/8000",),
    control="track2",
)

# Texts of the start and of the fields of a message, in ASCII as devices and
# players write them, without the spaces around that a reader leaves out.
TOKENS: Final = st.text(
    st.characters(min_codepoint=0x21, max_codepoint=0x7E, exclude_characters=":$"),
    min_size=1,
    max_size=8,
)

# Messages without body, messages with one and packets, as they travel.
MESSAGES: Final = st.builds(
    TapoKasaRtspMessage,
    start=TOKENS,
    fields=st.lists(
        st.tuples(TOKENS.map(lambda text: f"x-{text.lower()}"), TOKENS), max_size=3
    ).map(tuple),
    body=st.binary(max_size=20),
)
PACKETS: Final = st.tuples(st.integers(0, 255), st.binary(max_size=20))

# Lines close to those of a description, for sections that nearly make sense.
LINES: Final = st.sampled_from(
    [
        *DESCRIPTION.splitlines(),
        "m=video 0 RTP/AVP 97",
        "m=video 0 RTP/AVP",
        "m=audio 0 RTP/AVP 0",
        "a=rtpmap:97 H265/90000",
        "a=rtpmap:97 H265/" + "9" * 5000,
        "a=rtpmap:96 H264",
        "a=control:",
    ]
) | st.text(max_size=12)


class Peer:
    """Peer that notes what a connection hands over, in order."""

    def __init__(self) -> None:
        """Begin with nothing noted, on a connection just made."""
        self.events: list[TapoKasaRtspMessage | tuple[int, bytearray] | str] = []
        self.transport = MagicMock(spec=asyncio.Transport)
        self.wire = TapoKasaRtspWire(self)
        self.wire.connection_made(self.transport)

    def message_received(self, message: TapoKasaRtspMessage) -> None:
        """Note a message."""
        self.events.append(message)

    def packet_received(self, channel: int, packet: bytearray) -> None:
        """Note a packet, of the type its peer can change."""
        assert type(packet) is bytearray
        self.events.append((channel, packet))

    def read_ended(self) -> None:
        """Note the end of a read."""
        self.events.append(READ)

    def connection_lost(self) -> None:
        """Note the end of the connection."""
        self.events.append(LOST)

    def feed(self, pieces: Iterable[bytes]) -> None:
        """Hand pieces to the connection, one read each."""
        for piece in pieces:
            self.wire.data_received(piece)

    @property
    def handed(self) -> list[TapoKasaRtspMessage | tuple[int, bytearray] | str]:
        """Return what was handed over, without the ends of the reads."""
        return [event for event in self.events if event != READ]

    @property
    def aborted(self) -> bool:
        """Return whether the connection was aborted, once and for all."""
        assert self.transport.abort.call_count <= 1
        return bool(self.transport.abort.called)


@pytest.fixture
def peer() -> Peer:
    """Return the peer of a connection just made."""
    return Peer()


def _framed(channel: int, content: bytes) -> bytes:
    """Return a packet as it travels between two messages."""
    return b"$" + bytes([channel]) + len(content).to_bytes(2) + content


@pytest.mark.parametrize(
    ("start", "status"),
    [
        ("RTSP/1.0 200 OK", 200),
        ("RTSP/1.0 401 Unauthorized", 401),
        ("RTSP/1.0 453", 453),
        ("RTSP/2.0  500  Internal Server Error", 500),
        ("PLAY rtsp://127.0.0.1/live RTSP/1.0", 0),
        ("HTTP/1.1 200 OK", 0),
        ("RTSP/1.0", 0),
        ("RTSP/1.0 OK", 0),
        ("RTSP/1.0 ok2", 0),
        ("RTSP/1.0 20", 0),
        ("RTSP/1.0 2000", 0),
        ("RTSP/1.0 " + "2" * 5000, 0),
        ("RTSP/1.0 20\xb2", 0),
        ("", 0),
    ],
    ids=[
        "accepted",
        "refused",
        "no_reason",
        "more_spaces",
        "request",
        "other_protocol",
        "no_status",
        "reason_alone",
        "letters",
        "too_short",
        "too_long",
        "far_too_long",
        "no_digit",
        "empty",
    ],
)
def test_status(start: str, status: int) -> None:
    """Test the status of an answer, 0 for a request and any other text."""
    assert TapoKasaRtspMessage(start=start).status == status


def test_values() -> None:
    """Test the values of the fields, one or several under a name."""
    message = TapoKasaRtspMessage(
        start="", fields=(("a", "1"), ("b", "2"), ("a", "3"), ("c", ""))
    )

    assert message.values("a") == ["1", "3"]
    assert message.values("d") == []
    assert [message.value(name) for name in "abcd"] == ["1", "2", "", ""]


def test_encode() -> None:
    """Test a message as it travels, with and without a body."""
    message = TapoKasaRtspMessage(
        start="DESCRIBE rtsp://192.0.2.10/stream1 RTSP/1.0",
        fields=(("CSeq", "1"), ("Authorization", 'Digest username="é"')),
    )

    assert message.encode() == (
        b"DESCRIBE rtsp://192.0.2.10/stream1 RTSP/1.0\r\nCSeq: 1\r\n"
        b'Authorization: Digest username="\xc3\xa9"\r\n\r\n'
    )
    assert TapoKasaRtspMessage(
        start="RTSP/1.0 200 OK", fields=(("CSeq", "1"),), body=b"\x00\xff"
    ).encode() == (b"RTSP/1.0 200 OK\r\nCSeq: 1\r\nContent-Length: 2\r\n\r\n\x00\xff")


def test_representation_holds_no_secret() -> None:
    """Test that the logins and the body of a message stay out of its representation.

    The debug mode of the event loop logs the result a slow step waited for.
    """
    assert (
        repr(
            TapoKasaRtspMessage(
                start="RTSP/1.0 200 OK",
                fields=(("session", "0A1B2C3D"),),
                body=b"secret",
            )
        )
        == "TapoKasaRtspMessage(start='RTSP/1.0 200 OK')"
    )


@pytest.mark.parametrize(
    ("data", "handed"),
    [
        (ANSWER, [READ_ANSWER]),
        (REQUEST, [READ_REQUEST]),
        (_framed(2, b"content"), [(2, bytearray(b"content"))]),
        (_framed(255, b""), [(255, bytearray())]),
        (
            ANSWER + _framed(0, b"$\r\n\r\n") + b"\r\n" + REQUEST + _framed(1, b"a"),
            [READ_ANSWER, (0, bytearray(b"$\r\n\r\n")), READ_REQUEST, (1, b"a")],
        ),
        (b"\r\n\n" + REQUEST, [READ_REQUEST]),
        (b"X * Y\r\n\r\n", [TapoKasaRtspMessage(start="X * Y")]),
        (_framed(3, bytes(0x1234)), [(3, bytearray(0x1234))]),
        (_framed(4, bytes(0xFFFF)), [(4, bytearray(0xFFFF))]),
        (b"", []),
    ],
    ids=[
        "answer",
        "request",
        "packet",
        "empty_packet",
        "mixed",
        "empty_lines",
        "unknown_method",
        "large_packet",
        "largest_packet",
        "nothing",
    ],
)
def test_connection_is_split(
    peer: Peer,
    data: bytes,
    handed: list[TapoKasaRtspMessage | tuple[int, bytearray]],
) -> None:
    """Test what a connection hands over, in one read and byte by byte.

    The end of a read comes after all it brought.
    """
    peer.feed([data])
    assert peer.events == [*handed, READ]

    slow = Peer()
    slow.feed(bytes([byte]) for byte in data)
    assert slow.handed == handed
    assert not (peer.aborted or slow.aborted)


@pytest.mark.parametrize(
    ("head", "fields"),
    [
        (b"A: 1\r\nb:2\r\nC :  3 ", (("a", "1"), ("b", "2"), ("c", "3"))),
        (b"A: 1\nB: 2\rC: 3", (("a", "1"), ("b", "2"), ("c", "3"))),
        (b"A: 1:2", (("a", "1:2"),)),
        (b"A:", (("a", ""),)),
        (b"no field\r\nA: 1", (("a", "1"),)),
        (b"A: \xe9\x85\x0b1", (("a", "\xe9\x85\x0b1"),)),
        (b"A: 1\r\nA: 2", (("a", "1"), ("a", "2"))),
    ],
    ids=[
        "spaces",
        "any_line_break",
        "colon_in_a_value",
        "empty_value",
        "no_colon",
        "any_byte",
        "twice",
    ],
)
def test_fields_of_a_head(
    peer: Peer, head: bytes, fields: tuple[tuple[str, str], ...]
) -> None:
    """Test the fields read in a head, whose values never hold a line break."""
    peer.feed([b"OPTIONS * RTSP/1.0\r\n" + head + b"\r\n\r\n"])

    assert peer.handed == [
        TapoKasaRtspMessage(start="OPTIONS * RTSP/1.0", fields=fields)
    ]


def test_several_reads(peer: Peer) -> None:
    """Test that each read hands over what it completes, and nothing twice."""
    data = _framed(0, b"abc") + ANSWER + _framed(1, b"def")

    peer.feed([data[:5], data[5:9], data[9:-4], data[-4:]])

    assert peer.events == [
        READ,
        (0, bytearray(b"abc")),
        READ,
        READ_ANSWER,
        READ,
        (1, bytearray(b"def")),
        READ,
    ]


def test_body_in_two_reads_behind_a_packet(peer: Peer) -> None:
    """Test that a message is handed over as soon as its body is whole.

    What came before it in the read that brought its head does not count.
    """
    peer.feed([_framed(0, bytes(50)) + ANSWER[:-2], ANSWER[-2:-1], ANSWER[-1:]])

    assert peer.events == [(0, bytearray(50)), READ, READ_ANSWER, READ]


def test_packets_are_apart(peer: Peer) -> None:
    """Test that a peer can change a packet without changing the next one."""
    peer.feed([_framed(0, b"abc") + _framed(0, b"def")])
    first, second, _ = peer.events
    assert isinstance(first, tuple)

    first[1][:] = b"longer than before"
    peer.feed([_framed(0, b"ghi")])

    assert second == (0, bytearray(b"def"))
    assert peer.events[-2:] == [(0, bytearray(b"ghi")), READ]


def test_connection_lost(peer: Peer) -> None:
    """Test that the peer learns the end of the connection, for any reason."""
    assert peer.wire.transport is peer.transport

    peer.wire.connection_lost(None)
    peer.wire.connection_lost(ConnectionResetError())

    assert peer.events == [LOST, LOST]


@pytest.mark.parametrize(("spare", "aborted"), [(0, False), (1, True)])
def test_longest_head(peer: Peer, spare: int, aborted: bool) -> None:
    """Test a head as long as one can be, its end included, and one byte longer."""
    head = b"OPTIONS * RTSP/1.0\r\nX: "
    value = b"a" * (HEAD_LIMIT + spare - len(head) - 4)

    peer.feed([_framed(0, b"abc"), head + value + b"\r\n\r\n" + REQUEST])

    assert peer.aborted is aborted
    assert peer.handed[1:] == (
        []
        if aborted
        else [
            TapoKasaRtspMessage(
                start="OPTIONS * RTSP/1.0", fields=(("x", value.decode()),)
            ),
            READ_REQUEST,
        ]
    )


def test_head_without_end(peer: Peer) -> None:
    """Test that a head that never ends is kept up to the longest one only."""
    peer.feed([_framed(0, b"abc") + b"a" * (HEAD_LIMIT - 1)])
    assert not peer.aborted
    assert peer.events == [(0, bytearray(b"abc")), READ]

    peer.feed([b"a"])
    assert peer.aborted
    assert peer.events == [(0, bytearray(b"abc")), READ]
    assert not peer.wire._kept


@pytest.mark.parametrize("length", ["0", "00001", "65536"])
def test_length_of_a_body(peer: Peer, length: str) -> None:
    """Test the lengths a body may have, up to the longest one."""
    peer.feed(
        [
            f"A\r\nContent-Length: {length}\r\n\r\n".encode()
            + bytes(int(length))
            + REQUEST
        ]
    )

    assert not peer.aborted
    assert peer.handed == [
        TapoKasaRtspMessage(
            start="A", fields=(("content-length", length),), body=bytes(int(length))
        ),
        READ_REQUEST,
    ]


@pytest.mark.parametrize(
    "length",
    ["65537", "99999", "000001", "9" * 5000, "-1", "+1", "1 1", "\xb2", ""],
    ids=[
        "too_long",
        "much_too_long",
        "too_many_digits",
        "far_too_many_digits",
        "negative",
        "signed",
        "two_numbers",
        "no_digit",
        "empty",
    ],
)
def test_wrong_length_of_a_body(peer: Peer, length: str) -> None:
    """Test that a length no message can have aborts the connection at once.

    Nothing that follows is handed over, and what came before was.
    """
    peer.feed(
        [
            _framed(0, b"abc")
            + f"A\r\nContent-Length: {length}\r\n\r\n".encode("latin-1")
            + REQUEST
        ]
    )

    assert peer.aborted
    assert peer.events == [(0, bytearray(b"abc"))]
    assert not peer.wire._kept


def test_first_length_stands(peer: Peer) -> None:
    """Test a message with two lengths, of which only the first one counts."""
    peer.feed([b"A\r\nContent-Length: 1\r\nContent-Length: 2\r\n\r\nx" + REQUEST])

    first, second = peer.handed
    assert isinstance(first, TapoKasaRtspMessage)
    assert first.body == b"x"
    assert second == READ_REQUEST


def test_head_is_read_once(peer: Peer) -> None:
    """Test that a body that comes byte by byte does not cost its head each time.

    A head of thousands of fields read again for every byte of the longest
    body would keep the event loop busy for a minute.
    """
    head = b"A\r\nContent-Length: 65536\r\n" + b"b:c\r\n" * 3000 + b"\r\n"
    start = time.monotonic()

    peer.feed([head, *[b"d"] * (BODY_LIMIT - 1)])
    assert peer.handed == []
    peer.feed([b"d" + REQUEST])

    assert time.monotonic() - start < 5
    first, second = peer.handed
    assert isinstance(first, TapoKasaRtspMessage)
    assert first.body == b"d" * BODY_LIMIT
    assert second == READ_REQUEST


@given(
    st.lists(MESSAGES | PACKETS, max_size=5),
    st.lists(st.integers(1, 40), max_size=20),
)
def test_any_cut_gives_the_same(
    sent: list[TapoKasaRtspMessage | tuple[int, bytes]], sizes: list[int]
) -> None:
    """Test that messages and packets come out as they went in, however cut."""
    data = b"".join(
        _framed(*item) if isinstance(item, tuple) else item.encode() for item in sent
    )
    pieces = []
    for size in sizes:
        pieces.append(data[:size])
        data = data[size:]
    peer = Peer()

    peer.feed([*pieces, data])

    assert not peer.aborted
    assert peer.handed == [
        (item[0], bytearray(item[1]))
        if isinstance(item, tuple)
        else TapoKasaRtspMessage(
            start=item.start,
            fields=item.fields
            + ((("content-length", str(len(item.body))),) if item.body else ()),
            body=item.body,
        )
        for item in sent
    ]


@given(
    st.lists(
        st.binary(max_size=60)
        | st.sampled_from([b"\r\n\r\n", b"$", b"Content-Length: ", b"5\r\n", ANSWER]),
        max_size=12,
    )
)
def test_any_bytes_are_split_or_refused(pieces: list[bytes]) -> None:
    """Test that no bytes raise an error, and that cuts change nothing."""
    peer, whole = Peer(), Peer()

    for piece in pieces:
        if not peer.aborted:
            peer.feed([piece])
    whole.feed([b"".join(pieces)])

    assert peer.handed == whole.handed
    assert peer.aborted is whole.aborted


def test_description() -> None:
    """Test the tracks of a description, whatever its line breaks."""
    for text in (
        DESCRIPTION,
        DESCRIPTION.replace("\n", "\r\n"),
        DESCRIPTION.replace("\n", "\r"),
        DESCRIPTION.removesuffix("\n"),
        DESCRIPTION[DESCRIPTION.index("m=video") :],
    ):
        assert parse_description(text.encode()) == (PICTURES, SOUND)
    assert (PICTURES.video, SOUND.video) == (True, False)


@pytest.mark.parametrize(
    ("section", "track"),
    [
        (
            "m=video 0 RTP/AVP 97 96\na=rtpmap:96 H264/90000\na=rtpmap:97 h265/90000\n"
            "a=fmtp:96 a\na=fmtp:97 b\na=fmtp:9 c\na=control: rtsp://192.0.2.10/s/1 \n"
            "a=control:other",
            TapoKasaRtspTrack(
                kind="video",
                payload="97",
                codec="H265",
                formats=("a=rtpmap:97 h265/90000", "a=fmtp:97 b"),
                control="rtsp://192.0.2.10/s/1",
            ),
        ),
        (
            "m=audio 49170/2 RTP/AVP 0",
            TapoKasaRtspTrack(kind="audio", payload="0", rate=8000),
        ),
        (
            "m=audio 0 RTP/AVP 127\na=rtpmap:127  mpeg4-generic/48000/2",
            TapoKasaRtspTrack(
                kind="audio",
                payload="127",
                codec="MPEG4-GENERIC",
                rate=48000,
                formats=("a=rtpmap:127  mpeg4-generic/48000/2",),
            ),
        ),
        (
            f"m=audio 0 RTP/AVP 97\na=rtpmap:97 {'a' * 32}/999999",
            TapoKasaRtspTrack(
                kind="audio",
                payload="97",
                codec="A" * 32,
                rate=999_999,
                formats=(f"a=rtpmap:97 {'a' * 32}/999999",),
            ),
        ),
        *(
            (
                f"m=audio 0 RTP/AVP 97\na=rtpmap:97 {text}",
                TapoKasaRtspTrack(
                    kind="audio",
                    payload="97",
                    rate=8000,
                    formats=(f"a=rtpmap:97 {text}",),
                ),
            )
            for text in (
                "L16",
                "L16/0",
                "L16/1000000",
                f"L16/{'9' * 5000}",
                f"{'a' * 33}/8000",
            )
        ),
    ],
    ids=[
        "first_payload",
        "without_format",
        "channels",
        "longest_name_and_highest_rate",
        "no_rate",
        "rate_of_zero",
        "rate_too_high",
        "rate_too_long",
        "name_too_long",
    ],
)
def test_track(section: str, track: TapoKasaRtspTrack) -> None:
    """Test what a section tells of its track, next to the pictures of a camera."""
    assert parse_description(f"{DESCRIPTION}{section}".encode()) == (
        PICTURES,
        SOUND,
        track,
    )


@pytest.mark.parametrize(
    "section",
    [
        "m=text 0 RTP/AVP 98",
        "m=audio 0 RTP/AVP",
        "m=audio 0 RTP/AVP 128",
        "m=audio 0 RTP/AVP 200",
        "m=audio 0 RTP/AVP 8x",
        "m=audio 0 RTP/AVP " + "9" * 5000,
        "m=video 0 RTP/AVP 26",
        "m=video 0 RTP/AVP 97\na=rtpmap:97 VP8/90000",
        "m=video 0 RTP/AVP 97\na=rtpmap:96 H264/90000",
        "xm=audio 0 RTP/AVP 8",
    ],
    ids=[
        "other_kind",
        "no_payload",
        "payload_too_high",
        "payload_far_too_high",
        "payload_no_number",
        "payload_too_long",
        "pictures_without_format",
        "unknown_pictures",
        "format_of_another_payload",
        "other_line",
    ],
)
def test_section_of_no_use(section: str) -> None:
    """Test the sections left out: other kinds, wrong payloads, unknown pictures."""
    assert parse_description(f"{DESCRIPTION}{section}".encode()) == (PICTURES, SOUND)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "v=0",
        "m=audio 0 RTP/AVP 8\na=rtpmap:8 PCMA/8000",
        "m=video 0 RTP/AVP 97\na=rtpmap:97 JPEG/90000",
        "m=video",
    ],
    ids=["empty", "no_track", "sound_alone", "unknown_pictures", "cut_short"],
)
def test_description_without_pictures(text: str) -> None:
    """Test that a description without pictures to play is refused."""
    with pytest.raises(TapoKasaResponseError):
        parse_description(text.encode())


def test_description_with_too_many_tracks() -> None:
    """Test the most tracks a description can have, and one more."""
    sound = "m=audio 0 RTP/AVP 0\n"

    assert (
        len(parse_description(f"{DESCRIPTION}{sound * (MAX_TRACKS - 2)}".encode()))
        == MAX_TRACKS
    )
    with pytest.raises(TapoKasaResponseError):
        parse_description(f"{DESCRIPTION}{sound * (MAX_TRACKS - 1)}".encode())


def test_picture_tracks_have_one_rate() -> None:
    """Test the rate and the codecs of the pictures, which other modules share."""
    assert {"H264", "H265"} == PICTURE_CODECS
    assert TapoKasaRtspTrack(kind="video", payload="96").rate == PICTURE_RATE == 90_000


@pytest.mark.parametrize("sound", [True, False])
def test_write_description(sound: bool) -> None:
    """Test the description of a player to the letter, with and without sound.

    The pictures come second here, to show that a track keeps its number when
    the sound is left out.
    """
    assert write_description([SOUND, PICTURES], sound=sound).decode() == (
        "v=0\r\n"
        "o=- 0 0 IN IP4 127.0.0.1\r\n"
        "s=-\r\n"
        "c=IN IP4 127.0.0.1\r\n"
        "t=0 0\r\n"
        + (
            "m=audio 0 RTP/AVP 8\r\na=rtpmap:8 PCMA/8000\r\na=control:0\r\n"
            if sound
            else ""
        )
        + "m=video 0 RTP/AVP 96\r\n"
        "a=rtpmap:96 H264/90000\r\n"
        "a=fmtp:96 packetization-mode=1; sprop-parameter-sets=Z2QAKA==,aO48gA==\r\n"
        "a=control:1\r\n"
    )


@given(st.lists(LINES, max_size=30), st.booleans())
def test_descriptions_are_total(lines: list[str], whole: bool) -> None:
    """Test that any description gives tracks with pictures, or is refused.

    The description written for a player then holds the same tracks, under
    their numbers, and no other line of the camera than those of the formats.
    """
    text = "\n".join([DESCRIPTION, *lines] if whole else lines)
    try:
        tracks = parse_description(text.encode())
    except TapoKasaResponseError:
        return

    assert any(track.video for track in tracks)
    assert len(tracks) <= MAX_TRACKS
    assert all(track.codec in PICTURE_CODECS for track in tracks if track.video)
    assert parse_description(write_description(tracks, sound=True)) == tuple(
        TapoKasaRtspTrack(
            kind=track.kind,
            payload=track.payload,
            codec=track.codec,
            rate=track.rate,
            formats=track.formats,
            control=str(index),
        )
        for index, track in enumerate(tracks)
    )


@given(st.binary(max_size=200))
def test_descriptions_of_any_bytes(body: bytes) -> None:
    """Test that the bytes after the pictures of a camera never raise an error."""
    tracks = parse_description(DESCRIPTION.encode() + body)

    assert tracks[:2] == (PICTURES, SOUND)
    assert write_description(tracks, sound=True)
