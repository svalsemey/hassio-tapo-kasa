"""Local server that gives the video streams of a device to any number of players.

A device plays its streams to a few viewers at once, and wants the camera
account from each of them. TapoKasaRelay stands in for it: it listens on a port
of this machine alone and serves every stream again, out of one session with
the device per stream, which a feed holds. Opening the port calls nobody: the
device is called when somebody asks for a stream.

A stream has two addresses, one for each kind of player. The program that
connects is not asked what it is: the name it gives itself would not tell what
it needs, while whoever hands it an address knows. An address holds a random
key, drawn for each relay, in place of the camera account. It is good once it
was asked for, and until the stream is hung up on: a program that remembers an
address does not bring back a stream its owner ended.

The connection of a program holds a short version of the dialogue the relay
has with the device. Nothing it sends is trusted. Without the right key it
learns that the address is wrong and not which part of it is, whatever it asks.
It has a limited time to begin to play. Few connections at once can be without
the key, the oldest one giving way to the next, and each is cut once it sent
more than a player does before it shows the key: a program without it takes
little of the machine, whatever it sends. Many connections in a row can still
delay a player.

A description is waited for a few seconds, below what the players wait
themselves. After it, no error is ever sent: a player is held while the feed
tries again, and hung up on when it cannot be. Why a stream is not received is
told by its feed, to the owner of the relay.
"""

import asyncio
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from functools import partial
from hmac import compare_digest
import secrets
from typing import Final, override

from .errors import TapoKasaAuthError, TapoKasaError, TapoKasaStreamLockedError
from .models import TapoKasaCredentials
from .rtsp import TapoKasaRtspMessage, TapoKasaRtspWire
from .rtsp_feed import TapoKasaRtspFeed, TapoKasaSpawn
from .rtsp_player import (
    TapoKasaLivePlayer,
    TapoKasaRtspPlayer,
    TapoKasaSegmentsPlayer,
    send,
)
from .rtsp_session import TapoKasaRtspSession
from .stream import RTSP_PORT, TapoKasaStream

# Address the relay listens on, which only programs of this machine reach.
_HOST: Final = "127.0.0.1"

# What precedes the key in an address, and the random bytes of the key. Home
# Assistant hides the value of a query of this name in its log.
_KEY_QUERY: Final = "?auth="
_KEY_SIZE: Final = 24

# Seconds a connection has to begin to play, and to read the last answer once
# it is over. A player that starts another program before it plays, such as a
# converter of the sound, takes several of them on a small machine.
_PATIENCE: Final = 20

# Most connections at once that have not shown the key, which a player does as
# soon as it is connected, and most bytes one may send until then, far above the
# two requests of a player. This also bounds the answers one leaves unread.
_MAX_STRANGERS: Final = 32
_MAX_SAID: Final = 8 * 1024

# Seconds the description of a stream is waited for, a little less than the
# five the players wait for an answer.
_DESCRIPTION_TIMEOUT: Final = 4

# Requests the relay answers.
_METHODS: Final = "OPTIONS, DESCRIBE, SETUP, PLAY, GET_PARAMETER, TEARDOWN"


class TapoKasaRelayOutlet(StrEnum):
    """Address of a stream, valued by its first part.

    The live one is for whatever plays the stream as it is, the other one for
    a program that cuts the video into segments.
    """

    LIVE = "live"
    SEGMENTS = "segments"


@dataclass(frozen=True, slots=True, kw_only=True)
class TapoKasaRelayState:
    """What becomes of a stream.

    The readers are the players of now, the sessions those opened with the
    device so far, the codecs those of its tracks, and the trouble tells why it
    is not received, None while it is.
    """

    readers: int
    sessions: int
    codecs: tuple[str, ...]
    trouble: TapoKasaError | None


class _Status(StrEnum):
    """Status of an answer, as it stands in the first line."""

    OK = "200 OK"
    UNAUTHORIZED = "401 Unauthorized"
    NOT_FOUND = "404 Not Found"
    NOT_VALID = "455 Method Not Valid in This State"
    UNSUPPORTED = "461 Unsupported Transport"
    NOT_IMPLEMENTED = "501 Not Implemented"
    UNAVAILABLE = "503 Service Unavailable"


class _Connection(TapoKasaRtspWire):
    """Connection of a program of this machine, which is its own peer."""

    # Timer that cuts the connection, from its start on.
    _limit: asyncio.TimerHandle

    def __init__(self, relay: TapoKasaRelay) -> None:
        """Prepare a connection to a relay."""
        super().__init__(self)
        self._relay = relay
        self._session = secrets.token_hex(8)
        # Bytes received before the key.
        self._said = 0
        # Task that gets the description, None before one was asked for.
        self._task: asyncio.Task[None] | None = None
        # What gives the stream, None before the description.
        self._player: TapoKasaRtspPlayer | None = None

    @override
    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        """Begin as a stranger, in place of the oldest one when they are many."""
        super().connection_made(transport)
        self._cut_later()
        strangers = self._relay.strangers
        if len(strangers) == _MAX_STRANGERS:
            strangers.popitem(last=False)[0].transport.abort()
        strangers[self] = None

    @override
    def connection_lost(self, exc: Exception | None = None) -> None:
        """Forget the program, and end what was done for it."""
        self._limit.cancel()
        self._relay.strangers.pop(self, None)
        # Cancelling a task that is over would keep its failure from the log.
        if self._task and not self._task.done():
            self._task.cancel()
        if self._player:
            self._player.leave()

    @override
    def data_received(self, data: bytes) -> None:
        """Read what the program sends, unless a stranger sends too much."""
        if self in self._relay.strangers:
            self._said += len(data)
            if self._said > _MAX_SAID:
                self.transport.abort()
                return
        super().data_received(data)

    def _cut_later(self) -> None:
        """Give the program some time, after which the connection is cut."""
        self._limit = asyncio.get_running_loop().call_later(
            _PATIENCE, self.transport.abort
        )

    def _close(self) -> None:
        """Close the connection once the program has read the last answer."""
        if self._player:
            self._player.leave()
        self._limit.cancel()
        self._cut_later()
        self.transport.close()

    def packet_received(self, channel: int, packet: bytearray) -> None:
        """Drop the reports of a player."""

    def read_ended(self) -> None:
        """Do nothing: each request is answered as it comes."""

    def message_received(self, message: TapoKasaRtspMessage) -> None:
        """Answer a request, unless the connection is being closed."""
        if self.transport.is_closing():
            return
        method, _, rest = message.start.partition(" ")
        url = rest.partition(" ")[0]
        player = self._player
        match method:
            case "OPTIONS" | "GET_PARAMETER":
                self._answer(message, _Status.OK, ("Public", _METHODS))
            case "DESCRIBE" if self._task is None:
                self._describe(message, url)
            case "SETUP" if player:
                self._set_up(message, url, player)
            case "PLAY" if player and player.taken:
                self._limit.cancel()
                self._answer(message, _Status.OK, ("Session", self._session))
                player.play()
            case "TEARDOWN":
                self._answer(message, _Status.OK)
                self._close()
            case "DESCRIBE" | "SETUP" | "PLAY":
                self._answer(message, _Status.NOT_VALID)
            case _:
                self._answer(message, _Status.NOT_IMPLEMENTED)

    def _answer(
        self,
        request: TapoKasaRtspMessage,
        status: _Status,
        *fields: tuple[str, str],
        body: bytes = b"",
    ) -> None:
        """Answer a request."""
        send(
            self.transport,
            TapoKasaRtspMessage(
                start=f"RTSP/1.0 {status}",
                fields=(("CSeq", request.value("cseq")), *fields),
                body=body,
            ).encode(),
        )

    def _refuse(self, request: TapoKasaRtspMessage, status: _Status) -> None:
        """Refuse a description, and close the connection."""
        self._answer(request, status)
        self._close()

    def _describe(self, request: TapoKasaRtspMessage, url: str) -> None:
        """Have a stream described, if the address is a good one."""
        if (found := self._relay.find(url)) is None:
            self._refuse(request, _Status.NOT_FOUND)
            return
        self._relay.strangers.pop(self, None)
        self._task = self._relay.spawn(
            self._async_describe(request, *found),
            f"description of live video {found[0]}",
        )

    async def _async_describe(
        self,
        request: TapoKasaRtspMessage,
        stream: TapoKasaStream,
        outlet: TapoKasaRelayOutlet,
    ) -> None:
        """Describe a stream once its tracks are known, or tell that they are not."""
        feed = self._relay.feeds[stream]
        try:
            async with asyncio.timeout(_DESCRIPTION_TIMEOUT):
                await feed.async_tracks()
        except TapoKasaAuthError:
            self._refuse(request, _Status.UNAUTHORIZED)
        except TapoKasaError, TimeoutError:
            self._refuse(request, _Status.UNAVAILABLE)
        else:
            self._player = (
                TapoKasaLivePlayer(feed, self.transport)
                if outlet is TapoKasaRelayOutlet.LIVE
                else TapoKasaSegmentsPlayer(
                    feed, self.transport, partial(self._relay.shortest_segment, stream)
                )
            )
            self._answer(
                request,
                _Status.OK,
                ("Content-Type", "application/sdp"),
                body=self._player.description,
            )

    def _set_up(
        self, request: TapoKasaRtspMessage, url: str, player: TapoKasaRtspPlayer
    ) -> None:
        """Prepare a track, over this connection alone.

        Its name follows the last slash of the address: most programs put it at
        the very end, behind the key, and others before the query.
        """
        if "/TCP" not in request.value("transport").upper():
            self._answer(request, _Status.UNSUPPORTED)
            return
        track = url.rpartition("/")[2].partition("?")[0]
        if (channel := player.take(track)) is None:
            self._answer(request, _Status.NOT_FOUND)
            return
        self._answer(
            request,
            _Status.OK,
            ("Transport", f"RTP/AVP/TCP;unicast;interleaved={channel}-{channel + 1}"),
            ("Session", self._session),
        )


class TapoKasaRelay:
    """Local server of the streams of a device.

    The feeds, the strangers, which are the connections that have not shown the
    key, the oldest one first, find() and shortest_segment() are for the
    connections alone.
    """

    # Port the relay listens on, once it was started.
    _port: int

    def __init__(
        self,
        host: str,
        account: TapoKasaCredentials,
        *,
        spawn: TapoKasaSpawn,
        on_trouble: Callable[[TapoKasaStream, TapoKasaError | None], None],
        port: int = RTSP_PORT,
    ) -> None:
        """Prepare the relay of a device, by its host, its port and its account.

        Nothing is opened yet. Spawn runs a task of the owner, and on_trouble
        takes each failure of a stream once its trouble lasts, then None once
        it is over.
        """
        self.spawn = spawn
        self.feeds = {
            stream: TapoKasaRtspFeed(
                stream,
                partial(TapoKasaRtspSession, host, stream, account, port=port),
                spawn=spawn,
                on_trouble=partial(on_trouble, stream),
                lock=self._lock,
            )
            for stream in TapoKasaStream
        }
        self.strangers: OrderedDict[_Connection, None] = OrderedDict()
        # Streams whose addresses are good, each with what tells the shortest
        # segment of its player, None as long as nothing does.
        self._offered: dict[str, Callable[[], float] | None] = {}
        self._key = secrets.token_urlsafe(_KEY_SIZE)
        self._server: asyncio.Server | None = None

    async def async_start(self) -> None:
        """Listen on a free port, without a call to the device.

        Raises OSError when the system gives none.
        """
        self._server = await asyncio.get_running_loop().create_server(
            partial(_Connection, self), _HOST, 0
        )
        self._port = self._server.sockets[0].getsockname()[1]

    def address(
        self,
        stream: TapoKasaStream,
        outlet: TapoKasaRelayOutlet,
        *,
        wait: Callable[[], float] | None = None,
    ) -> str:
        """Return a local address of a stream, whose addresses are good from now on.

        The player of the segments address waits for a whole segment, which
        copies of a key picture give it at once. The wait is asked for the
        seconds of the shortest one as that player gets its first picture, and
        no copy is made for 0, nor when nothing was given to ask. The latest one
        given for a stream stands until the stream is hung up on.
        """
        self._offered[stream] = wait or self._offered.get(stream)
        return f"rtsp://{_HOST}:{self._port}/{outlet}/{stream}{_KEY_QUERY}{self._key}"

    def find(self, url: str) -> tuple[TapoKasaStream, TapoKasaRelayOutlet] | None:
        """Return what an address leads to, None for one that is not good.

        Nothing else is looked at without the right key.
        """
        place, _, key = url.partition(_KEY_QUERY)
        if not compare_digest(key.encode(), self._key.encode()):
            return None
        match place.split("/")[-2:]:
            case [outlet, stream] if (
                outlet in TapoKasaRelayOutlet and stream in self._offered
            ):
                return TapoKasaStream(stream), TapoKasaRelayOutlet(outlet)
        return None

    def shortest_segment(self, stream: TapoKasaStream) -> float:
        """Return the shortest segment made of a stream, in seconds, 0 if unknown."""
        return wait() if (wait := self._offered.get(stream)) else 0

    def trouble(self, stream: TapoKasaStream) -> TapoKasaError | None:
        """Return why a stream is not received, None when nothing is known of it."""
        return self.feeds[stream].trouble

    def states(self) -> dict[TapoKasaStream, TapoKasaRelayState]:
        """Return the state of each stream the device was asked for so far."""
        return {
            stream: TapoKasaRelayState(
                readers=len(feed.readers),
                sessions=feed.sessions,
                codecs=tuple(track.codec for track in feed.tracks),
                trouble=feed.trouble,
            )
            for stream, feed in self.feeds.items()
            if feed.sessions
        }

    def _lock(self) -> TapoKasaError | None:
        """Return the lock a stream met, while the device is left alone for it."""
        return next(
            (
                refusal
                for feed in self.feeds.values()
                if isinstance(refusal := feed.refusal, TapoKasaStreamLockedError)
            ),
            None,
        )

    def end_pauses(self) -> None:
        """Ask the device again at once for the streams that wait to do so."""
        for feed in self.feeds.values():
            feed.end_pause()

    def hang_up(self, stream: TapoKasaStream) -> None:
        """End a stream and its players, and refuse it until it is asked for again."""
        self._offered.pop(stream, None)
        self.feeds[stream].hang_up()

    def close(self) -> None:
        """End every stream and every connection, and listen no more."""
        for stream in self.feeds:
            self.hang_up(stream)
        if self._server:
            self._server.close()
            self._server.abort_clients()
