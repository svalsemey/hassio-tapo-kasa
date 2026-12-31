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

A pull the device closes without answering, which some firmware does to a
pull held for long, is sent again after a short pause: it is no failure, and
it does not tell that the events work. A pull or a renewal that times out or
loses its connection is tried again on the same subscription after a pause,
a few times, so that a short outage keeps it. Any other failure, or one more
such failure, gives the subscription up: a new one is created, with a client
whose clock offset is read again, after a delay that grows with each failure
in a row, up to ten minutes. The subscription given up is not cancelled,
since some cameras then cancel the subscriptions of every client, the
webhook of another integration included: the device drops it once its
lifetime is spent. A pull point that refused the connection on the port the
device announced, and answered on the port of the client, is reached on that
port by the clients that follow.

Some devices give each message to one of their live subscriptions only, and
close the pulls of the others at once in the meantime. Another client then
takes a part of the detections, starts and ends alike. Runs of refused pulls
between held ones tell it, once they keep coming for ten minutes: a warning
and a repair issue then report it once, and the issue is deleted once ten
minutes passed without any refusal. One or two refusals in a row, those of a
device that never holds a pull, and those a subscription the entry itself
left behind brings, which expires before the report, are not taken for
another client. The sensors stay available meanwhile: a part of the
detections still reaches them, and since every client meets the same
refusals, giving up would leave all of them without any detection.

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
read the clock before are then refused. The first refusal since the events
last flowed is therefore not reported, and a new client, which reads the
clock again, subscribes at once.

The detections are only known while the subscription works, which the
manager tells its listeners once a pull succeeded on it. The messages of
that pull are handed over first, so that the state the device resends at the
synchronization point of each subscription reaches the entities before they
become available again, instead of looking like a new detection. A failure
is logged as a warning when the events were working, then at debug level
while it lasts. When the attempts keep failing, a repair issue tells the
user why in plain words: refused camera account, no event service, device
out of reach, or anything else the device answered. The issue is deleted as
soon as a pull succeeds again. Both issues are deleted when no detection
sensor listens any more, when the entry no longer has a camera account, and
when the entry is removed.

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
from collections import Counter
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
import logging
from time import monotonic
from typing import Any, Final, Never, Protocol

from homeassistant.config_entries import ConfigEntry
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
    TapoKasaUnsupportedError,
)
from .const import CONF_STREAM_PASSWORD, CONF_STREAM_USERNAME, DOMAIN

_LOGGER = logging.getLogger(__name__)

# Prefix of the identifier of the repair issue of an entry whose events keep
# failing, completed by the entry id.
_ISSUE_PREFIX: Final = "onvif_unavailable"

# Translation key of the repair issue of an entry whose device shares its
# detections out with another client, and prefix of its identifier.
_SHARED_ISSUE: Final = "onvif_shared"

# Failed attempts in a row after which the repair issue is raised: a camera
# that restarts or drops off the network for a moment does not raise it.
_REPAIR_AFTER: Final = 5

# Seconds to wait before a new attempt, by number of failures in a row; the
# last delay repeats while the failures last.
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
# the end for long; still long enough for each to count as held.
_SILENT_TIMEOUT: Final = 5.0

# Seconds from which a held pull shows that the device holds the pulls it does
# not refuse, under the shortest wait asked. A shorter one may be an answer the
# network delayed, from a device that closes every idle pull at once.
_WAITED: Final = 4.0

# Refusals in a row that tell another client: some firmware turns one or two
# pulls away after each answer.
_REFUSALS: Final = 3

# Seconds the refusals must keep coming for another client to be reported,
# unless the device grants a longer lifetime, and seconds without any refusal
# after which it is gone. A subscription the entry left behind lives for a
# fifth of that on a device that grants what is asked.
_SHARED_DELAY: Final = 600.0

# Failures of the connection in a row that a subscription is kept through,
# and seconds to wait before each new try. A camera that restarts refuses
# the connection for longer, and once back no longer serves the
# subscription, so that a new one is then created.
_CONNECTION_RETRIES: Final = 2
_CONNECTION_PAUSE: Final = 5.0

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
    # Messages received and pulls refused since the setup of the entry.
    messages: int
    refusals: int
    # Whether refusals in a row are going on, and whether they are reported as
    # another client.
    refusing: bool
    shared: bool
    # Detections the device is known to repeat while they last, and number of
    # those ended because it no longer repeated them.
    repeated: tuple[TapoKasaOnvifDetection, ...]
    silent_ends: int


@dataclass(slots=True, kw_only=True)
class _Refusals:
    """Refusals met on one subscription, forgotten with it."""

    # Time of the last refusal that tells another client, or of the creation
    # of the subscription.
    last: float
    # Seconds they must keep coming for another client to be reported: no less
    # than the lifetime granted, which a subscription the entry left behind may
    # still have ahead of it.
    delay: float = _SHARED_DELAY
    # Time of the first one, None while there is none.
    since: float | None = None
    # Refusals in a row since the device let a pull wait, None until it does
    # and once they told another client. The refusals of a device that closes
    # every idle pull at once thus tell nothing.
    row: int | None = None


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
        # Whether a pull succeeded on the subscription, which stays so while a
        # refusal of the camera account is retried at once.
        self._available = False
        self._failures = 0
        # Whether a refusal of the camera account was retried at once since
        # the last pull that succeeded.
        self._retried = False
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
        self._refusals = _Refusals(last=monotonic())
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
            messages=self._counts["messages"],
            refusals=self._counts["refusals"],
            refusing=self._refusals.since is not None,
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
        it met are forgotten with the repair issues they raised.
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
        self._retried = False
        self._shared = False
        async_delete_issues(self.hass, self.entry.entry_id)

    async def _async_run(self) -> None:
        """Keep a subscription and dispatch its events until cancelled.

        A failure leaves the subscription to a new client after the delay it
        calls for, without cancelling the one given up. Each client reaches
        the pull points on the ports the previous one used. The subscription
        held when the task ends is cancelled, unless another device answers in
        place of the device, which is sent nothing. A task of the entry cancels
        it: this one is cancelled again when the unload of the entry goes on
        after the sensors are removed, and would give the request up.
        """
        client: TapoKasaOnvifClient | None = None
        try:
            while True:
                client = self._client_factory(
                    announced_ports=client is None or client.announced_ports
                )
                try:
                    await self._async_serve(client)
                except TapoKasaError as err:
                    delay = self._async_handle_failure(err)
                await asyncio.sleep(delay)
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

        A subscription whose lifetime is spent raises at once. A failure of
        the connection is tried again after a pause, up to a few times in a
        row, and a pull closed without an answer is sent again. The
        messages of a pull are handed over before the events are told to work
        again. A pull that neither starts nor ends a detection is followed by
        a pause. The lifetime granted sets when the subscription is renewed, and
        how long refusals must last to tell another client.
        """
        await client.async_subscribe()
        created = client.synchronized
        now = dt_util.utcnow()
        granted = ((client.expires or now) - now).total_seconds()
        margin = min(
            _RENEW_MARGIN,
            max(granted * _RENEW_PART, PULL_TIMEOUT + 2 * _IDLE_PAUSE),
        )
        self._refusals = _Refusals(last=monotonic(), delay=max(_SHARED_DELAY, granted))
        # Detections going on at the last renewal and not told since, which the
        # device may send again.
        renewed: set[_Property] = set()
        failures = 0
        while True:
            now = dt_util.utcnow()
            if (expires := client.expires) is None or expires <= now:
                raise TapoKasaOnvifSubscriptionError
            try:
                if (expires - now).total_seconds() <= margin:
                    await client.async_renew()
                    renewed = set(self._repeats)
                timeout = (
                    _SILENT_TIMEOUT
                    if self._repeated & self._silent.keys()
                    else PULL_TIMEOUT
                )
                sent = monotonic()
                events = await client.async_pull(timeout=timeout)
            except TapoKasaConnectionError as err:
                self._repeats = dict.fromkeys(self._repeats, 0)
                self._async_doubt()
                if (failures := failures + 1) > _CONNECTION_RETRIES:
                    raise
                _LOGGER.debug(
                    "Events of %s not pulled, trying again on the same subscription:"
                    " %s",
                    self.entry.title,
                    err,
                )
                await asyncio.sleep(_CONNECTION_PAUSE)
                continue
            failures = 0
            detecting = set(self._repeats)
            lasted = monotonic() - sent
            held = lasted >= _HELD
            self._async_follow(
                refused=events is None and not held,
                held=held,
                waited=lasted >= _WAITED,
            )
            if events is not None:
                self._retried = False
                self._async_dispatch(
                    events,
                    created=created,
                    synchronized=client.synchronized,
                    renewed=renewed,
                    held=held,
                )
                self._async_set_working()
            self._async_end_silent()
            if self._repeats.keys() == detecting:
                await asyncio.sleep(_IDLE_PAUSE)

    @callback
    def _async_doubt(self) -> None:
        """Count the pulls held from now on against the detections going on.

        Their end may have been lost with a pull refused, whose message went to
        another client, with one never answered, or with one whose camera account
        was refused.
        """
        self._silent = dict.fromkeys(self._repeats, 0) | self._silent

    @callback
    def _async_follow(self, *, refused: bool, held: bool, waited: bool) -> None:
        """Record how the device served a pull, before its messages.

        A held pull tells that the device repeats no detection at the moment.
        Refusals in a row tell another client, once for each pull the device
        let wait before them, and the client is reported once they keep coming;
        any refusal then counts, since their number depends on the turns that
        client takes.
        """
        now = monotonic()
        refusals = self._refusals
        if held:
            self._repeats = dict.fromkeys(self._repeats, 0)
            self._silent = {key: pulls + 1 for key, pulls in self._silent.items()}
        if waited:
            refusals.row = 0
        elif refusals.row is not None:
            refusals.row = refusals.row + 1 if refused else 0
        if refused:
            self._counts["refusals"] += 1
            self._async_doubt()
        if refused and (self._shared or (refusals.row or 0) >= _REFUSALS):
            refusals.last = now
            refusals.row = None
            if refusals.since is None:
                refusals.since = now
            if now - refusals.since >= refusals.delay:
                self._async_set_shared(True)
        elif now - refusals.last >= _SHARED_DELAY:
            refusals.since = None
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
            self._refusals = _Refusals(last=monotonic())
        if self._available is available:
            return
        self._available = available
        for listener in tuple(self._availability_listeners):
            listener()

    @callback
    def _async_set_working(self) -> None:
        """Clear what the previous failures left, once the events flow again."""
        if self._available:
            return
        if self._failures:
            _LOGGER.info("Events of %s are received again", self.entry.title)
        self._failures = 0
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
    def _async_handle_failure(self, err: TapoKasaError) -> float:
        """Report a failure of the subscription; return the delay before a new one.

        The first refusal of the camera account since the last pull that
        succeeded is retried at once without being reported, since it most
        often comes from a clock the device no longer has. The detections are
        kept, and in doubt. Other failures are counted, and raise the repair
        issue when they last.
        """
        if isinstance(err, TapoKasaAuthError) and not self._retried:
            self._retried = True
            self._async_doubt()
            _LOGGER.debug(
                "Camera account refused by %s, subscribing again at once",
                self.entry.title,
            )
            return 0
        self._async_set_available(False)
        self._failures += 1
        _LOGGER.log(
            logging.WARNING if self._failures == 1 else logging.DEBUG,
            "Events of %s are not received: %s",
            self.entry.title,
            err,
        )
        if self._failures >= _REPAIR_AFTER:
            self._async_create_issue(_ISSUE_PREFIX, _issue_key(err))
        return _RETRY_DELAYS[min(self._failures, len(_RETRY_DELAYS)) - 1]
