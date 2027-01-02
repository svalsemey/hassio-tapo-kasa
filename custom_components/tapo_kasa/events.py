"""ONVIF event manager of a Tapo / Kasa config entry.

A mains powered camera or doorbell sends its detections as ONVIF events, to
the camera account the user creates for the device in the Tapo app. An entry
with that account gets one manager, created by the entry setup, which holds a
pull-point subscription on the device through the ONVIF client and hands
each detection it pulls to the entities that listen for it.

The subscription is held while at least one detection sensor of the entry
listens, so that disabling every detection sensor of a device stops it. It
starts once the entry setup has added the entities, so that the state the
device sends when it subscribes reaches all of them, and stops when the
last listener goes. It runs as a background task of the config entry, so
that it also ends when the entry is unloaded or Home Assistant stops; the
subscription is then cancelled, the device having only a few of them to
offer. While it runs, the manager pulls the pending messages and renews the
subscription when half of its lifetime is spent, earlier when the device
grants less than asked. The next pull follows at once when a detection
started or ended, and after a short pause otherwise, since some devices
answer every pull at once for as long as a detection lasts.

No subscription is held while another device answers at the address of the
entry, as after the network gave the address of the camera to another one:
that device may take the same camera account, and what it detects would show
under the name of this one. The subscription given up then is not cancelled,
and a new one is created once the device answers again.

A pull the device closes without answering, which some firmware does to a pull
held for long, is sent again after a short pause: it is no failure, and it
does not tell that the events work. Closed pulls are reported, by a warning
and the repair issue of the failures, when a subscription lived for minutes
without any pull answered since the events last failed. The device is pulled
as before, since some only answer when they detect something.

A pull or a renewal that times out or loses its connection is followed, after
a pause, by a renewal, which tells whether the device still serves the
subscription. Such failures give the subscription up when they go on for more
than a minute, and so do many pulls the device leaves without an answer
although it renews the subscription. Any other failure does at once. A new
subscription is then created, with a client whose clock offset is read again,
after a delay that grows with each failure in a row, up to ten minutes, or as
soon as the device answers its coordinator again after an outage. The
subscription given up is not cancelled, since some cameras then cancel the
subscriptions of every client, the webhook of another integration included:
the device drops it once its lifetime is spent. A pull point that refused the
connection on the port the device announced, and answered on the port of the
client, is reached on that port by the clients that follow.

Some devices give each message to one of their live subscriptions only. In the
meantime they close the pulls of the others at once, or accept them and never
answer. Another client then takes a part of the detections, starts and ends
alike. A run of refused pulls, or a pull never answered, is a sign of it when
it follows a pull the device let wait. Many signs within a quarter of an hour
are reported once, by a warning and a repair issue, which is deleted once far
fewer come. One or two refusals in a row, those of a device that never holds a
pull, and the few pulls a network loses are not taken for another client. Nor
are the signs met until a subscription the entry itself left behind has
expired. While the client is reported, no pull needs to wait before a sign,
since none does while a detection lasts. The sensors stay available meanwhile:
a part of the detections still reaches them, and since every client meets the
same signs, giving up would leave all of them without any detection.

The end of a detection that went to another client is lost, and some devices
give it back at no request. A device that repeats a detection at every pull
while it lasts tells it another way, by no longer repeating it. Once a device
repeated a detection at several pulls in a row, that detection ends when,
after a pull the device refused or never answered, several pulls are held
without a word about it. A device that only reports changes repeats nothing,
and one that serves every pull loses no message: their detections last until
they end them.

The device dates the tokens it accepts by its own clock, which moves when
Home Assistant or its own time server sets it: the tokens of a client that
read the clock before are then refused. A device also loses the subscription
when it restarts, or, on some firmware, when another client cancels its own.
The first refusal or loss since a subscription served for a while, or since
the integration set that clock, is therefore not reported, and a new client,
which reads the clock again, subscribes at once.

The detections are only known while the subscription works, which the manager
tells its listeners once a pull succeeded on it. The messages of that pull are
handed over first, so that the state the device resends at the synchronization
point of each subscription reaches the entities before they become available
again, instead of looking like a new detection. A failure is logged as a
warning when the events were working, then at debug level while it lasts. When
the attempts keep failing, a repair issue tells the user why in plain words:
refused camera account, no event service, device out of reach, or anything
else the device answered. An outage of the whole device does not raise it,
since the device has a repair issue of its own. The issue is deleted as soon
as a pull succeeds again. Both issues are deleted when no detection sensor
listens any more, when the entry no longer has a camera account, and when the
entry is removed. An entry that is only reloaded keeps the issue of the
failures, which the user may have ignored, and loses the one of the other
client.

Each detection is handed over as an update that names the property it
belongs to, the topic and the source items of the message, so that the
lenses and rules of one device stay apart, whether the device reports the
detection or its end, and whether the message only repeats a state the
device sends again. The device marks such a message Initialized, but some
firmware marks a new detection Initialized as well: a message so marked
only repeats a state when it is dated no later than a few seconds after
the last creation, renewal or synchronization point of the subscription,
or not dated at all. After a renewal, it must also be the first message since
about a detection that was going on: the device sends each state again once,
and a device that repeats a detection goes on telling it. When a held pull
brings it, it must be dated no later than the renewal itself: the network
delayed it, while a detection that starts during the pull is dated later.
"""

import asyncio
from collections import Counter, deque
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial
import logging
from math import inf
from time import monotonic
from typing import Any, Final, Never, Protocol

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_HOST
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util

from .client import (
    PULL_TIMEOUT,
    SUBSCRIPTION_LIFETIME,
    TapoKasaAuthError,
    TapoKasaConnectionError,
    TapoKasaCredentials,
    TapoKasaDeviceInfo,
    TapoKasaError,
    TapoKasaOnvifClient,
    TapoKasaOnvifDetection,
    TapoKasaOnvifEvent,
    TapoKasaOnvifSubscriptionError,
    TapoKasaTimeoutError,
    TapoKasaUnsupportedError,
)
from .const import CONF_STREAM_PASSWORD, CONF_STREAM_USERNAME, DOMAIN
from .retry import TapoKasaRetry

_LOGGER = logging.getLogger(__name__)

# Prefix of the identifier of the repair issue of an entry whose events keep
# failing, completed by the entry id.
_ISSUE_PREFIX: Final = "onvif_unavailable"

# Translation key of the repair issue of an entry whose device shares its
# detections out with another client, and prefix of its identifier.
_SHARED_ISSUE: Final = "onvif_shared"

# Translation key of the repair issue of an entry whose device closes every pull,
# which takes the identifier of the failures.
_CLOSED_ISSUE: Final = "onvif_closed"

# Seconds for which the events keep failing, apart from an outage of the whole
# device, before the repair issue is raised: a camera whose events start within two
# minutes of the rest of it does not raise it.
_REPAIR_AFTER: Final = 120

# Seconds to wait before a new attempt, by number of failures in a row since the
# device last came back; the last delay repeats while the failures last.
_RETRY_DELAYS: Final = (10, 20, 40, 80, 160, 320, 600)

# Seconds left to a subscription under which it is renewed: half its
# lifetime, which leaves time to renew it after a pull that times out.
_RENEW_MARGIN: Final = SUBSCRIPTION_LIFETIME / 2

# Largest part of the lifetime granted that this margin takes. A device that
# grants less than asked would otherwise get a renewal before every pull, and
# whatever it tells would look like a state sent again after a renewal. The
# margin never gets shorter than a pull that brings nothing and its pause, at
# the end of which the subscription would be over.
_RENEW_PART: Final = 0.75

# Seconds to wait after a pull that neither started nor ended a detection, so
# that a device that answers at once, or closes the pull at once, instead of
# holding it is not asked continuously. The device keeps what happens during
# the pause for the next pull.
_IDLE_PAUSE: Final = 1.0

# Seconds from which a pull counts as held by the device, whatever ends it. A
# refused pull is closed, and a pending message is answered, well before.
_HELD: Final = 2.0

# Pulls that tell the same detection again, without one held or lost in
# between, after which the device is known to repeat it while it lasts. Once or
# twice shows nothing: some firmware sends the start of a detection twice.
_REPEATS: Final = 3

# Pulls held without a word about a detection the device repeats, since a pull
# was refused or lost, from which that detection is over. A single one shows
# nothing: the device may have told the detection to another client meanwhile.
_SILENT_PULLS: Final = 5

# Longest wait in seconds of these pulls, so that their number does not delay
# the end for long; still long enough for each to count as held, and as one the
# device let wait.
_SILENT_TIMEOUT: Final = 5.0

# Seconds from which a pull that brought no message shows that the device holds
# the pulls it does not refuse, under the shortest wait asked. A shorter one may
# be an answer the network delayed, from a device that closes every idle pull at
# once.
_WAITED: Final = 4.0

# Refusals in a row that tell another client: the network may cut one or two
# pulls short, while a device that shares its messages out often refuses more.
_REFUSALS: Final = 3

# Signs of another client that are reported once they come within that many
# seconds, and number of them under which the client is gone. A network that
# loses one pull out of ten brings four within as long, and a camera seen leaving
# one without an answer every two or three minutes, for a reason not known, brings
# six. A client that waits for a minute brings eleven or twelve.
_SIGNS: Final = 10
_FEW_SIGNS: Final = 8
_SIGNS_PERIOD: Final = 900.0

# Seconds the connection may keep failing, without a renewal or a pull the
# device answered in between, before a subscription is given up, and seconds
# to wait before each new try. Some firmware refuses every connection for a
# minute while several clients pull, then serves their subscriptions again.
_CONNECTION_DELAY: Final = 75.0
_CONNECTION_PAUSE: Final = 5.0

# Failures since the device last ended a pull, answered or closed, those without
# a renewal in between counted once, from which a subscription is given up
# although the device renews it: no detection comes through it. Beside another
# client, only the one that waits longer was seen missing as many in a row.
_UNSERVED_PULLS: Final = 10

# Seconds a subscription has to serve for the next loss of one, or the next
# refusal of the camera account, to be followed by a new subscription at once. A
# device that drops each of them after its first answer would otherwise be asked
# for new ones without a pause, and nothing would tell it.
_SETTLED: Final = 30.0

# Seconds a subscription lives without any pull answered before the closed ones are
# reported. One the entry left behind has the pulls refused for up to two minutes,
# and so did another client in the longest run measured: this exceeds both together.
_CLOSED_DELAY: Final = 300.0

# Time after the last creation, renewal or synchronization point of the
# subscription within which a message marked Initialized repeats a state:
# the device dates such a message by the second, and the time of the
# synchronization point is estimated from the clock offset.
_RESENT_MARGIN: Final = timedelta(seconds=5)

# Seconds left to the device to cancel the subscription when the manager
# stops, so that neither the unload of the entry nor the stop of Home
# Assistant waits longer for a device that does not answer.
_STOP_TIMEOUT: Final = 3.0

# Topics reported as ignored, and properties followed at once: both come from
# the device, so that their number is bounded here.
_NAMES_LIMIT: Final = 32

# Property operations of a message: the state resent at each subscription
# and renewal, and a property the device no longer has.
_INITIALIZED: Final = "Initialized"
_DELETED: Final = "Deleted"


# Property of a detection: the topic of its messages and their source items,
# which tell apart the lenses and the rules of a device.
type TapoKasaDetectionSource = tuple[str, frozenset[tuple[str, str]]]

# Property as the manager follows it: one topic may carry several detections.
type _Property = tuple[TapoKasaOnvifDetection, TapoKasaDetectionSource]


@dataclass(frozen=True, slots=True, kw_only=True)
class TapoKasaDetectionUpdate:
    """State of one detection property, as one message of the device tells it."""

    # Property the message is about.
    source: TapoKasaDetectionSource
    # Whether the property is detecting; a deleted property is not.
    detected: bool
    # Whether the message only repeats a state the device sends again at a
    # subscription, a renewal or a synchronization point, which is no new
    # detection.
    resent: bool
    # Whether the device had already told the property as detecting on the
    # subscription, without its end since.
    known: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class TapoKasaEventState:
    """How the events of an entry fare, as its diagnostics tell it."""

    # Whether a pull succeeded on the subscription, and failures in a row.
    available: bool
    failures: int
    # Pulls answered, messages received, pulls refused, and pulls and renewals
    # never answered since the setup of the entry.
    answered: int
    messages: int
    refusals: int
    unanswered: int
    # Signs of another client met lately, up to the number that is reported, and
    # whether that client is reported.
    signs: int
    shared: bool
    # Detections the device is known to repeat while they last, and number of
    # those ended because it no longer repeated them.
    repeated: tuple[TapoKasaOnvifDetection, ...]
    silent_ends: int


@dataclass(slots=True, kw_only=True)
class _Contention:
    """Signs of another client met since the events work."""

    # Time from which signs count, the end of the lifetime granted: until then, a
    # subscription the entry left behind may be alive and bring the same signs.
    since: float = 0
    # Times of the latest signs met since.
    signs: deque[float] = field(default_factory=lambda: deque(maxlen=_SIGNS))
    # Refusals in a row since the device let a pull wait, None until it does
    # and once a sign was counted. The refusals of a device that closes every
    # idle pull at once, or never answers one, thus tell nothing.
    row: int | None = None

    @property
    def recent(self) -> int:
        """Return the number of signs met lately."""
        return sum(monotonic() - sign < _SIGNS_PERIOD for sign in self.signs)


# Function called with each update of the detection it listens for.
type TapoKasaDetectionListener = Callable[[TapoKasaDetectionUpdate], None]


class TapoKasaOnvifFactory(Protocol):
    """Create an ONVIF client of the device reached by an entry."""

    def __call__(self, *, announced_ports: bool = True) -> TapoKasaOnvifClient:
        """Return a new client, told whether pull points use their own ports."""


class TapoKasaEventRoot(Protocol):
    """Coordinator of the device reached directly, as the events follow it."""

    @property
    def config_entry(self) -> ConfigEntry:
        """Return the entry of the device."""

    @property
    def displaced(self) -> bool:
        """Tell whether another device answers at the address of the entry."""

    @property
    def last_update_success(self) -> bool:
        """Tell whether the device answers, apart from its events."""

    def async_listen_recovery(self, listener: CALLBACK_TYPE, /) -> CALLBACK_TYPE:
        """Call a listener each time the device answers again; return its removal."""

    def async_add_listener(self, update_callback: CALLBACK_TYPE, /) -> CALLBACK_TYPE:
        """Call a listener after each refresh of the device; return its removal."""


def _issue_id(prefix: str, entry_id: str) -> str:
    """Return the identifier of a repair issue of an entry."""
    return f"{prefix}_{entry_id}"


def _issue_key(err: TapoKasaError) -> str:
    """Return the translation key of the repair issue that explains a failure."""
    match err:
        case TapoKasaAuthError():
            return "onvif_auth"
        case TapoKasaUnsupportedError():
            return "onvif_unsupported"
        case TapoKasaConnectionError():
            return "onvif_unreachable"
    return "onvif_failed"


def _renewal_margin(granted: float) -> float:
    """Return the seconds left under which a subscription is renewed.

    They depend on the lifetime in seconds the device granted to it.
    """
    return min(
        _RENEW_MARGIN, max(granted * _RENEW_PART, PULL_TIMEOUT + 2 * _IDLE_PAUSE)
    )


@callback
def async_delete_issues(hass: HomeAssistant, entry_id: str) -> None:
    """Delete the repair issues of the events of an entry, if there are any."""
    for prefix in (_ISSUE_PREFIX, _SHARED_ISSUE):
        ir.async_delete_issue(hass, DOMAIN, _issue_id(prefix, entry_id))


def _resent(
    event: TapoKasaOnvifEvent,
    synchronized: datetime | None,
    margin: timedelta = _RESENT_MARGIN,
) -> bool:
    """Tell whether an event only repeats a state the device sends again.

    The event must be marked Initialized, and either not be dated or be
    dated no later than the margin after a synchronization of the
    subscription. Without any synchronization known, every event marked
    Initialized repeats a state.
    """
    return event.operation == _INITIALIZED and (
        event.time is None
        or synchronized is None
        or event.time <= synchronized + margin
    )


async def _async_unsubscribe(client: TapoKasaOnvifClient) -> None:
    """Cancel the subscription of a client, within a short time limit."""
    with suppress(TimeoutError):
        async with asyncio.timeout(_STOP_TIMEOUT):
            await client.async_unsubscribe()


def stream_credentials(data: Mapping[str, Any]) -> TapoKasaCredentials | None:
    """Return the camera account of an entry, None without one.

    The account serves the RTSP streams and ONVIF, which take nothing else.
    """
    if not (username := data.get(CONF_STREAM_USERNAME)) or not (
        password := data.get(CONF_STREAM_PASSWORD)
    ):
        return None
    return TapoKasaCredentials(username=username, password=password)


def onvif_factory(
    hass: HomeAssistant,
    data: Mapping[str, Any],
    info: TapoKasaDeviceInfo,
) -> TapoKasaOnvifFactory | None:
    """Return what creates an ONVIF client of the device reached by an entry.

    The data are those of the entry. The result is None unless the device is a
    mains powered camera or doorbell and the entry has its camera account. Each
    call of the factory returns a new client.
    """
    if not info.streams or (account := stream_credentials(data)) is None:
        return None
    return partial(
        TapoKasaOnvifClient,
        async_get_clientsession(hass),
        data[CONF_HOST],
        account,
    )


class TapoKasaEventManager:
    """Keep the ONVIF subscription of an entry and dispatch its detections."""

    def __init__(
        self,
        hass: HomeAssistant,
        root: TapoKasaEventRoot,
        client_factory: TapoKasaOnvifFactory,
    ) -> None:
        """Prepare the manager of an entry; nothing is sent before it starts.

        The root is the coordinator of the device reached directly.
        """
        self.hass = hass
        self.root = root
        self.entry = root.config_entry
        self._client_factory = client_factory
        # Whether the entry setup added the entities, after which the
        # subscription is held while a detection is listened for.
        self._started = False
        # Task that holds the subscription, None while none is held.
        self._task: asyncio.Task[None] | None = None
        # Whether a pull succeeded on the subscription, which stays so while
        # another one is created at once.
        self._available = False
        self._failures = 0
        # Time of the first failure in a row that an outage of the whole device does
        # not explain, None without any.
        self._failing: float | None = None
        # Waits between the attempts of the task, which sets its own as it starts.
        self._retry: TapoKasaRetry
        # Whether another subscription was created at once since one served for
        # a while, or since the clock of the device was set.
        self._retried = False
        # Held while the clock of the device is set or a subscription created: one
        # created under a clock that moves meanwhile would be refused.
        self._clock = asyncio.Lock()
        self._listeners: dict[
            TapoKasaOnvifDetection, set[TapoKasaDetectionListener]
        ] = {}
        self._availability_listeners: set[CALLBACK_TYPE] = set()
        # Topics already reported as ignored, each reported once, up to a limit.
        self._ignored: set[str] = set()
        # Detections going on, each with the pulls that told it again since one
        # was held or lost.
        self._repeats: dict[_Property, int] = {}
        # Detections the device showed to repeat while they last, for good.
        self._repeated: set[_Property] = set()
        # Detections whose end may have been lost with a pull refused or never
        # answered, each with the pulls held since without a word about it.
        self._silent: dict[_Property, int] = {}
        self._contention = _Contention()
        # Whether another client is reported.
        self._shared = False
        # Counts of the diagnostics.
        self._counts = Counter[str]()

    @property
    def available(self) -> bool:
        """Tell whether the subscription works, a pull having succeeded on it."""
        return self._available

    @property
    def state(self) -> TapoKasaEventState:
        """Return how the events fare, for the diagnostics."""
        return TapoKasaEventState(
            available=self._available,
            failures=self._failures,
            answered=self._counts["answered"],
            messages=self._counts["messages"],
            refusals=self._counts["refusals"],
            unanswered=self._counts["unanswered"],
            signs=self._contention.recent,
            shared=self._shared,
            repeated=tuple(sorted({detection for detection, _ in self._repeated})),
            silent_ends=self._counts["silent_ends"],
        )

    @callback
    def async_start(self) -> None:
        """Hold the subscription from now on, while a detection is listened for."""
        self._started = True
        self._async_update()

    @callback
    def async_listen(
        self, detection: TapoKasaOnvifDetection, listener: TapoKasaDetectionListener
    ) -> CALLBACK_TYPE:
        """Call a listener with each update of a detection; return its removal.

        The subscription follows the device meanwhile, whose refreshes tell
        when another one answers in its place.
        """
        listeners = self._listeners.setdefault(detection, set())
        listeners.add(listener)
        unfollow = self.root.async_add_listener(self._async_update)
        self._async_update()

        @callback
        def async_remove() -> None:
            """Remove the listener, and the subscription with the last one."""
            unfollow()
            listeners.discard(listener)
            self._async_update()

        return async_remove

    async def async_set_clock(self, set_clock: Callable[[], Awaitable[bool]]) -> bool:
        """Set the clock of the device, expecting it to refuse the subscription then.

        The tokens of the client are dated by the former clock, which the device may
        leave before it answers the setting. The refusal is then followed by a new
        subscription as soon as the clock is set, without being reported. A clock
        left alone explains no refusal. Both set_clock and this tell whether the
        clock was set.
        """
        async with self._clock:
            if was_set := await set_clock():
                self._retried = False
        return was_set

    @callback
    def async_listen_availability(self, listener: CALLBACK_TYPE) -> CALLBACK_TYPE:
        """Call a listener when the subscription starts or stops working."""
        self._availability_listeners.add(listener)
        return partial(self._availability_listeners.discard, listener)

    @callback
    def _async_update(self) -> None:
        """Hold the subscription while a detection is listened for, and only then.

        Without any listener, or while another device answers in place of the
        device, no subscription is held, and the failures and the other client
        it met are forgotten with the repair issues they raised. The issue of the
        failures outlives the unload of the entry, which an outage may reload: the
        entry set up again deletes it or raises it again, and the user who ignored
        it is not told twice.
        """
        if any(self._listeners.values()) and not self.root.displaced:
            if self._started and self._task is None:
                self._task = self.entry.async_create_background_task(
                    self.hass,
                    self._async_run(),
                    f"{DOMAIN} events of {self.entry.title}",
                )
            return
        if self._task is not None:
            self._task.cancel()
            self._task = None
        self._failures = 0
        self._failing = None
        self._retried = False
        self._shared = False
        if self.entry.state is ConfigEntryState.UNLOAD_IN_PROGRESS:
            ir.async_delete_issue(
                self.hass, DOMAIN, _issue_id(_SHARED_ISSUE, self.entry.entry_id)
            )
        else:
            async_delete_issues(self.hass, self.entry.entry_id)

    async def _async_run(self) -> None:
        """Keep a subscription and dispatch its events until cancelled.

        A failure leaves the subscription to a new client after the delay it
        calls for, or once the device is back from an outage, without
        cancelling the one given up. Each client reaches the pull points on
        the ports the previous one used. The subscription held when the task
        ends is cancelled, unless another device answers in place of the
        device, which is sent nothing. A task of the entry cancels it: this one
        is cancelled again when the unload of the entry goes on after the
        sensors are removed, and would give the request up.
        """
        client: TapoKasaOnvifClient | None = None
        try:
            with TapoKasaRetry(
                self.root.async_listen_recovery, _RETRY_DELAYS
            ) as self._retry:
                while True:
                    client = self._client_factory(
                        announced_ports=client is None or client.announced_ports
                    )
                    try:
                        await self._async_serve(client)
                    except TapoKasaError as err:
                        delay = self._async_handle_failure(err)
                    await self._retry.async_wait(delay)
        finally:
            self._async_set_available(False)
            if client is not None and not self.root.displaced:
                await asyncio.shield(
                    self.entry.async_create_task(
                        self.hass, _async_unsubscribe(client), "end of events of"
                    )
                )

    async def _async_serve(self, client: TapoKasaOnvifClient) -> Never:
        """Subscribe, then pull and renew until a failure raises.

        A subscription whose lifetime is spent raises at once. A failure of the
        connection is followed by a pause then a renewal, for a little more than a
        minute, and up to ten times while the device renews the subscription. A pull
        closed without an answer is sent again, and reported once if none was answered
        for long. The messages of a pull are handed over before the events are told to
        work again. A pull that starts or ends no detection is followed by a pause. The
        lifetime granted sets when to renew, and when the signs of another client count.
        """
        async with self._clock:
            await client.async_subscribe()
        created = client.synchronized
        now = dt_util.utcnow()
        granted = ((client.expires or now) - now).total_seconds()
        margin = _renewal_margin(granted)
        subscribed = monotonic()
        # Time from which a closed pull is reported, none once it was.
        deadline = subscribed + _CLOSED_DELAY
        self._contention = _Contention(
            since=subscribed + granted, signs=self._contention.signs
        )
        # Detections going on at the last renewal and not told since, which the
        # device may send again.
        renewed: set[_Property] = set()
        # Time from which the connection keeps failing, None while the device
        # answers, and number of such times since it last ended a pull.
        failing: float | None = None
        unserved = 0
        while True:
            now = dt_util.utcnow()
            if (expires := client.expires) is None or expires <= now:
                raise TapoKasaOnvifSubscriptionError
            try:
                if failing is not None or (expires - now).total_seconds() <= margin:
                    await client.async_renew()
                    renewed = set(self._repeats)
                    failing = None
                timeout = (
                    _SILENT_TIMEOUT
                    if self._repeated & self._silent.keys()
                    else PULL_TIMEOUT
                )
                sent = monotonic()
                events = await client.async_pull(timeout=timeout)
            except TapoKasaConnectionError as err:
                self._async_lose(err)
                if failing is None:
                    failing = monotonic()
                    unserved += 1
                if monotonic() - failing >= _CONNECTION_DELAY:
                    raise
                if unserved >= _UNSERVED_PULLS:
                    raise TapoKasaOnvifSubscriptionError from err
                _LOGGER.debug(
                    "Events of %s not pulled, trying again on the same subscription:"
                    " %s",
                    self.entry.title,
                    err,
                )
                await asyncio.sleep(_CONNECTION_PAUSE)
                continue
            unserved = 0
            detecting = set(self._repeats)
            lasted = monotonic() - sent
            held = lasted >= _HELD
            self._async_follow(
                refused=events is None and not held,
                held=held,
                waited=lasted >= _WAITED and not events,
            )
            if events is not None:
                self._counts["answered"] += 1
                self._retried &= monotonic() - subscribed < _SETTLED
                self._async_dispatch(
                    events,
                    created=created,
                    synchronized=client.synchronized,
                    renewed=renewed,
                    held=held,
                )
                self._async_set_working()
            elif not self._available and monotonic() >= deadline:
                deadline = inf
                self._async_report_closed()
            self._async_end_silent()
            if self._repeats.keys() == detecting:
                await asyncio.sleep(_IDLE_PAUSE)

    @callback
    def _async_lose(self, err: TapoKasaConnectionError) -> None:
        """Record a pull or a renewal that failed, which may have lost messages."""
        self._repeats = dict.fromkeys(self._repeats, 0)
        self._async_doubt()
        if isinstance(err, TapoKasaTimeoutError):
            self._counts["unanswered"] += 1
            self._async_follow(unanswered=True)

    @callback
    def _async_doubt(self) -> None:
        """Count the pulls held from now on against the detections going on.

        Their end may have been lost with a pull refused, whose message went to
        another client, with one never answered, or with a subscription that was
        lost or whose camera account was refused.
        """
        self._silent = dict.fromkeys(self._repeats, 0) | self._silent

    @callback
    def _async_follow(
        self,
        *,
        refused: bool = False,
        unanswered: bool = False,
        held: bool = False,
        waited: bool = False,
    ) -> None:
        """Record how the device served a pull, before its messages.

        A held pull tells that the device repeats no detection at the moment.
        Refusals in a row, or a request never answered, are a sign of another
        client, once for each pull the device let wait before them. The client
        is reported once there are many, until there are few. No pull needs to
        wait any more meanwhile, since none does while a detection lasts. A new
        subscription only tells that the client is gone once it lived long
        enough to meet as many signs.
        """
        now = monotonic()
        contention = self._contention
        if held:
            self._repeats = dict.fromkeys(self._repeats, 0)
            self._silent = {key: pulls + 1 for key, pulls in self._silent.items()}
        if waited:
            contention.row = 0
        elif self._shared or contention.row is not None:
            contention.row = (
                _REFUSALS if unanswered else (contention.row or 0) + 1 if refused else 0
            )
        if refused:
            self._counts["refusals"] += 1
            self._async_doubt()
        if (contention.row or 0) >= _REFUSALS:
            contention.row = None
            if now >= contention.since:
                contention.signs.append(now)
        if contention.recent >= _SIGNS:
            self._async_set_shared(True)
        elif contention.recent < _FEW_SIGNS and now - contention.since >= _SIGNS_PERIOD:
            self._async_set_shared(False)

    @callback
    def _async_end_silent(self) -> None:
        """End the repeated detections the device no longer tells."""
        for detection, source in [
            key
            for key, pulls in self._silent.items()
            if pulls >= _SILENT_PULLS and key in self._repeated
        ]:
            _LOGGER.debug(
                "%s no longer repeats detection %s, whose end was not received",
                self.entry.title,
                detection,
            )
            self._counts["silent_ends"] += 1
            self._async_hand(
                detection,
                TapoKasaDetectionUpdate(
                    source=source, detected=False, resent=False, known=True
                ),
            )

    @callback
    def _async_dispatch(
        self,
        events: list[TapoKasaOnvifEvent],
        *,
        created: datetime | None,
        synchronized: datetime | None,
        renewed: set[_Property],
        held: bool,
    ) -> None:
        """Hand each detection event to the listeners of its detection.

        An event of a topic or a data item the topic table does not know, or
        whose value is not a boolean, is ignored. The first topics ignored
        are each logged once. The device times of the creation and of the last
        synchronization of the subscription tell the states the device only
        sends again, the latter for the detections left in the set of those going
        on at the renewal, which leave it once told, and without any margin when
        a held pull brings them. A detection going on that comes at once counts
        as repeated otherwise, once per pull.
        """
        self._counts["messages"] += len(events)
        told: set[_Property] = set()
        for event in events:
            if event.key is None or event.state is None:
                if (
                    event.topic not in self._ignored
                    and len(self._ignored) < _NAMES_LIMIT
                ):
                    self._ignored.add(event.topic)
                    _LOGGER.debug("Ignoring events of topic %s", event.topic)
                continue
            source = (event.topic, frozenset(event.source.items()))
            key = (event.key, source)
            known = key in self._repeats
            update = TapoKasaDetectionUpdate(
                source=source,
                detected=event.state and event.operation != _DELETED,
                resent=_resent(event, created)
                or (
                    known
                    and key in renewed
                    and _resent(
                        event, synchronized, timedelta() if held else _RESENT_MARGIN
                    )
                ),
                known=known,
            )
            self._async_hand(event.key, update)
            if update.detected and (known or len(self._repeats) < _NAMES_LIMIT):
                self._silent.pop(key, None)
                self._repeats[key] = self._repeats.get(key, 0) + (
                    known and not held and not update.resent and key not in told
                )
                if (
                    self._repeats[key] >= _REPEATS
                    and len(self._repeated) < _NAMES_LIMIT
                ):
                    self._repeated.add(key)
                told.add(key)
        renewed.difference_update(told)

    @callback
    def _async_hand(
        self, detection: TapoKasaOnvifDetection, update: TapoKasaDetectionUpdate
    ) -> None:
        """Hand an update to the listeners of its detection, forgotten at its end."""
        if not update.detected:
            self._repeats.pop((detection, update.source), None)
            self._silent.pop((detection, update.source), None)
        for listener in tuple(self._listeners.get(detection, ())):
            listener(update)

    @callback
    def _async_set_available(self, available: bool) -> None:
        """Record whether the subscription works and tell the listeners of a change.

        What was met on a subscription that no longer works is forgotten, as the
        sensors forget their detections.
        """
        if not available:
            self._repeats.clear()
            self._silent.clear()
            self._contention = _Contention()
        if self._available is available:
            return
        self._available = available
        for listener in tuple(self._availability_listeners):
            listener()

    @callback
    def _async_set_working(self) -> None:
        """Clear what the previous failures left, once the events flow again."""
        self._retry.async_succeeded()
        if self._available:
            return
        if self._failures:
            _LOGGER.info("Events of %s are received again", self.entry.title)
        self._failures = 0
        self._failing = None
        ir.async_delete_issue(
            self.hass, DOMAIN, _issue_id(_ISSUE_PREFIX, self.entry.entry_id)
        )
        self._async_set_available(True)

    @callback
    def _async_set_shared(self, shared: bool) -> None:
        """Report another client once, and once more when it is gone."""
        if self._shared is shared:
            return
        self._shared = shared
        if shared:
            _LOGGER.warning(
                "Events of %s are shared with another client: some detections"
                " arrive late or never",
                self.entry.title,
            )
            self._async_create_issue(_SHARED_ISSUE, _SHARED_ISSUE)
        else:
            _LOGGER.info("Events of %s are no longer shared", self.entry.title)
            ir.async_delete_issue(
                self.hass, DOMAIN, _issue_id(_SHARED_ISSUE, self.entry.entry_id)
            )

    @callback
    def _async_create_issue(self, prefix: str, translation_key: str) -> None:
        """Raise a repair issue of the entry, or change what it explains."""
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            _issue_id(prefix, self.entry.entry_id),
            config_entry_id=self.entry.entry_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=translation_key,
            translation_placeholders={"name": self.entry.title},
        )

    @callback
    def _async_report(self, reason: TapoKasaError | str) -> None:
        """Count a failure of the events and log its reason, as a warning once."""
        self._failures += 1
        _LOGGER.log(
            logging.WARNING if self._failures == 1 else logging.DEBUG,
            "Events of %s are not received: %s",
            self.entry.title,
            reason,
        )

    @callback
    def _async_report_closed(self) -> None:
        """Report a device that closes every pull, and explain it in the repair issue.

        What the subscription fails with afterwards has to last anew before it takes
        the place of this explanation.
        """
        self._async_report("the device closes every request without an answer")
        self._failing = None
        self._async_create_issue(_ISSUE_PREFIX, _CLOSED_ISSUE)

    @callback
    def _async_handle_failure(self, err: TapoKasaError) -> float:
        """Report a failure of the subscription; return the delay before a new one.

        The first refusal of the camera account, or first loss of the subscription,
        since one served for a while or the clock was set is followed by a new
        subscription at once without being reported: it most often comes from a
        clock the device no longer has, from its restart, or from another client
        that left. So is one met while the clock is set, once it is. The detections
        are kept, and in doubt.

        Other failures are counted, and raise the repair issue when they last. A
        connection that fails while the device answers nothing else tells nothing of
        its events: it leaves the issue as it is, and what the events fail with
        afterwards has to last anew.
        """
        if (self._clock.locked() or not self._retried) and isinstance(
            err, (TapoKasaAuthError, TapoKasaOnvifSubscriptionError)
        ):
            self._retried = True
            self._async_doubt()
            _LOGGER.debug(
                "Subscribing to the events of %s again at once: %s",
                self.entry.title,
                err,
            )
            return 0
        self._async_set_available(False)
        self._async_report(err)
        if not self.root.last_update_success and isinstance(
            err, TapoKasaConnectionError
        ):
            self._failing = None
        elif self._failing is None:
            self._failing = monotonic()
        elif monotonic() - self._failing >= _REPAIR_AFTER:
            self._async_create_issue(_ISSUE_PREFIX, _issue_key(err))
        return self._retry.async_failed()
