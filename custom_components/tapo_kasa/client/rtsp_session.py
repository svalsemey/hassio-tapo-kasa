"""One RTSP session with a device, from its connection to its end.

A device plays a stream to a client that asks for it in four steps, on one
connection: the description of the stream, the preparation of each of its
tracks, the order to play, and a sign of life now and then. The packets of
the pictures and of the sound come over the same connection. A session goes
through these steps once and hands what it receives to its sink: the tracks as
soon as they are described, then each packet with the place of its track. It is
made for one use, and tries nothing again: async_play() lasts as long as the
session does, and only ends by an error or a cancellation.

The login is a digest, asked for by the first request. The session keeps the
challenge and answers it in every request that follows, and takes a new one
once per request: a second refusal is one of the account, since a device
counts the wrong logins before it suspends them all.

The requests go one at a time, and one left without an answer ends the session.
An error is therefore about the request under way, whatever number it repeats:
some devices number their errors wrongly, or not at all. Any other answer needs
the number of its request.

The error tells why the stream is not received. A device serves a few viewers
at once and only turns the next one down after it has described the stream: a
connection it closes or a request it refuses from there on means that it is
full, whatever the status, once it has taken the login for the description. One
that counted too many wrong logins refuses every request instead, and answers
that it is locked, which no other error is taken for. A session that is open
and brings no picture for a few seconds is over as well, even when the sound
goes on.

A device keeps the place of a viewer that vanishes until it notices, and
another viewer is turned down meanwhile. Whatever ends a session, the
cancellation of its task included, the device is therefore told, unless it
left first or had no session open yet, and the connection is closed.

The addresses in the answers of the device only complete the requests that
follow on the same connection: nothing it writes makes the client connect
elsewhere. The reports the device sends next to each track have a channel of
their own and are dropped, since their clock is wrong.
"""

import asyncio
from http import HTTPStatus
import re
import secrets
from typing import Any, Final, Protocol

from .challenge import digest_answer, strongest_challenge
from .errors import (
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
from .models import TapoKasaCredentials
from .rtsp import (
    TapoKasaRtspMessage,
    TapoKasaRtspTrack,
    TapoKasaRtspWire,
    parse_description,
)
from .stream import RTSP_PORT, rtsp_url

# Seconds a session has to begin to play, from its connection on: far above the
# half a second a device takes, and below the ten the feed keeps a session
# without any reader. The players leave sooner than that, so that a device that
# never answers would otherwise be left each time before the session fails.
_OPEN_TIMEOUT: Final = 8

# Seconds a device has to answer a sign of life, far above what one takes
# while it plays.
_ANSWER_TIMEOUT: Final = 5

# Seconds without any picture after which a session is given up. A device sends
# several a second, and holds them back for about half a second at worst.
_PICTURE_TIMEOUT: Final = 5

# Seconds after which a device ends the session of a client that says nothing,
# when its answers do not tell: the shortest time a device is known to give.
_SESSION_TIMEOUT: Final = 15

# Least seconds between two signs of life, whatever the device tells.
_MIN_PACE: Final = 1.0

# Name the client gives itself.
_USER_AGENT: Final = "Home Assistant"

# Statuses that refuse a login.
_REFUSED: Final = frozenset({HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN})

# Word of the first line of an error that tells a locked device, which answers
# "400 Server is locked". The status alone tells nothing, since a device answers
# the same one to a request it does not understand.
_LOCKED: Final = re.compile(r"\blocked\b", re.IGNORECASE)

# Channel of the packets of a track in the answer that prepares it, and the
# time after which a silent client loses its session.
_CHANNEL: Final = re.compile(r"interleaved=(\d{1,3})")
_TIMEOUT: Final = re.compile(r"timeout=(\d{1,5})")


class TapoKasaRtspSink(Protocol):
    """What a session hands its stream to."""

    def tracks_received(self, tracks: tuple[TapoKasaRtspTrack, ...]) -> None:
        """Take the tracks of the stream, before any of their packets."""

    def media_received(self, index: int, packet: bytearray) -> None:
        """Take a packet, which the sink may change, of the track at a place."""

    def media_ended(self) -> None:
        """Learn that every packet a read brought was handed over."""


class TapoKasaRtspSession:
    """Session that plays one stream of a device, over a connection of its own."""

    def __init__(
        self,
        host: str,
        path: str,
        account: TapoKasaCredentials,
        sink: TapoKasaRtspSink,
        *,
        port: int = RTSP_PORT,
    ) -> None:
        """Prepare a session under the camera account; nothing is opened yet."""
        self._host, self._port = host, port
        self._account = account
        self._sink = sink
        self._loop = asyncio.get_running_loop()
        self._wire = TapoKasaRtspWire(self)
        self._url = rtsp_url(host, None, path, port)
        # Address the requests about the whole stream go to.
        self._base = self._url
        # Number of the last request, and the answer it waits for.
        self._sequence = 0
        self._answer: asyncio.Future[TapoKasaRtspMessage] = self._loop.create_future()
        self._challenge: dict[str, str] | None = None
        # Name of the session at the device, empty before it has one, and the
        # seconds between two signs of life.
        self._session = ""
        self._pace = _SESSION_TIMEOUT / 2 - 1
        # Place of the track of each channel, and whether it holds the pictures.
        self._channels: dict[int, tuple[int, bool]] = {}
        # When the last picture came, and the timer that watches over it.
        self._seen = 0.0
        self._watch: asyncio.TimerHandle | None = None
        # Error that tells why the session is over, once it is.
        self._over: asyncio.Future[Any] = self._loop.create_future()

    async def async_play(self) -> None:
        """Open the session and keep it up until it fails, which raises.

        Raises TapoKasaAuthError for a refused account, TapoKasaStreamBusyError
        for a device that takes no more viewers, TapoKasaStreamLockedError for
        one that refuses them all for a while, TapoKasaNoPictureError for one
        that sends no picture, TapoKasaResponseError for an answer that makes
        no sense, and another TapoKasaConnectionError for a connection that is
        refused, cut or too slow.
        """
        try:
            async with asyncio.timeout(_OPEN_TIMEOUT) as opening:
                await self._loop.create_connection(
                    lambda: self._wire, self._host, self._port
                )
                try:
                    await self._async_open()
                    opening.reschedule(None)
                    await self._async_hold()
                finally:
                    self._close()
        except ConnectionRefusedError as err:
            raise TapoKasaRefusedError from err
        except TimeoutError as err:
            raise TapoKasaTimeoutError from err
        except OSError as err:
            raise TapoKasaConnectionError from err

    async def _async_open(self) -> None:
        """Go through the requests that make the device play."""
        reply = await self._async_request(
            "DESCRIBE", self._url, ("Accept", "application/sdp")
        )
        tracks = parse_description(reply.body)
        self._base = reply.value("content-base") or self._url
        # An account the device took for the description is a good one, so that
        # a refusal of the same login later on is about the place of a viewer.
        accepted = self._challenge is not None
        self._sink.tracks_received(tracks)
        try:
            for index, track in enumerate(tracks):
                await self._async_set_up(index, track)
            await self._async_request("PLAY", self._base, ("Range", "npt=0.000-"))
        except TapoKasaStreamLockedError:
            raise
        except TapoKasaError as err:
            if isinstance(err, TapoKasaAuthError) and not accepted:
                raise
            raise TapoKasaStreamBusyError from err

    async def _async_set_up(self, index: int, track: TapoKasaRtspTrack) -> None:
        """Have the device prepare a track, over this connection.

        The device has the last word on the channel of the packets.
        """
        channel = index * 2
        reply = await self._async_request(
            "SETUP",
            track.control
            if "://" in track.control
            else f"{self._base.rstrip('/')}/{track.control}",
            (
                "Transport",
                f"RTP/AVP/TCP;unicast;interleaved={channel}-{channel + 1}",
            ),
        )
        given = _CHANNEL.search(reply.value("transport"))
        self._channels[int(given[1]) if given else channel] = (index, track.video)
        session, _, rest = reply.value("session").partition(";")
        self._session = session or self._session
        if told := _TIMEOUT.search(rest):
            self._pace = max(_MIN_PACE, int(told[1]) / 2 - 1)

    async def _async_hold(self) -> None:
        """Keep the session up until it is over, then raise the reason."""
        self._seen = self._loop.time()
        self._check_pictures()
        while not (await asyncio.wait({self._over}, timeout=self._pace))[0]:
            async with asyncio.timeout(_ANSWER_TIMEOUT):
                await self._async_request("OPTIONS", self._base)
        raise self._over.result()

    def _check_pictures(self) -> None:
        """End the session when no picture came for a while, or check again later."""
        if self._loop.time() < (due := self._seen + _PICTURE_TIMEOUT):
            self._watch = self._loop.call_at(due, self._check_pictures)
        else:
            self._end(TapoKasaNoPictureError())

    async def _async_request(
        self, method: str, url: str, *fields: tuple[str, str], renewed: bool = False
    ) -> TapoKasaRtspMessage:
        """Send a request and return its answer, logging in when the device asks.

        The request is sent once more under the challenge of its refusal, and
        renewed tells that it was. Raises TapoKasaStreamLockedError when the
        device is locked, TapoKasaAuthError when it refuses the login of the
        request, TapoKasaResponseError for any other refusal, a login the client
        cannot answer included, and the reason of the end of the session when it
        comes first.
        """
        answered = self._challenge is not None
        self._answer = self._loop.create_future()
        self._send(method, url, *fields)
        await asyncio.wait(
            {self._answer, self._over}, return_when=asyncio.FIRST_COMPLETED
        )
        if not self._answer.done():
            raise self._over.result()
        reply = self._answer.result()
        if reply.status == HTTPStatus.OK:
            return reply
        if _LOCKED.search(reply.start):
            raise TapoKasaStreamLockedError
        if (
            not renewed
            and reply.status == HTTPStatus.UNAUTHORIZED
            and (challenge := strongest_challenge(reply.values("www-authenticate")))
        ):
            self._challenge = challenge
            return await self._async_request(method, url, *fields, renewed=True)
        if answered and reply.status in _REFUSED:
            raise TapoKasaAuthError(code=reply.status, method=method)
        raise TapoKasaResponseError

    def _send(self, method: str, url: str, *fields: tuple[str, str]) -> None:
        """Send a request, with the login and the name of the session if any."""
        self._sequence += 1
        if self._challenge:
            login = digest_answer(
                self._challenge,
                self._account.username,
                self._account.password,
                method,
                url,
                secrets.token_hex(8),
            )
            fields += (("Authorization", login),)
        if self._session:
            fields += (("Session", self._session),)
        self._wire.transport.write(
            TapoKasaRtspMessage(
                start=f"{method} {url} RTSP/1.0",
                fields=(
                    ("CSeq", str(self._sequence)),
                    ("User-Agent", _USER_AGENT),
                    *fields,
                ),
            ).encode()
        )

    def _close(self) -> None:
        """Take leave of the device, unless it left first, and close the connection."""
        if self._watch:
            self._watch.cancel()
        if self._session and not self._wire.transport.is_closing():
            self._send("TEARDOWN", self._base)
        self._wire.transport.close()

    def _end(self, reason: TapoKasaConnectionError) -> None:
        """Have the session end for a reason, unless it has one already."""
        if not self._over.done():
            self._over.set_result(reason)

    def message_received(self, message: TapoKasaRtspMessage) -> None:
        """Take the final answer to the last request; any other message is dropped.

        An error answers the request under way even when its number is another
        one or is missing.
        """
        if not self._answer.done() and (
            message.status >= HTTPStatus.BAD_REQUEST
            or (
                message.status >= HTTPStatus.OK
                and message.value("cseq") == str(self._sequence)
            )
        ):
            self._answer.set_result(message)

    def packet_received(self, channel: int, packet: bytearray) -> None:
        """Hand a packet of a track to the sink; the reports are dropped."""
        if track := self._channels.get(channel):
            index, video = track
            if video:
                self._seen = self._loop.time()
            self._sink.media_received(index, packet)

    def read_ended(self) -> None:
        """Tell the sink that a read is over."""
        self._sink.media_ended()

    def connection_lost(self) -> None:
        """End the session with its connection."""
        self._end(TapoKasaConnectionError())
