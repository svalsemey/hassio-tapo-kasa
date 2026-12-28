"""Search of the network for the cameras a hub lists.

A camera hub lists the cameras and doorbells it pairs apart from its child
list with their MAC address but without any network address. Through the hub
a camera only has the entities the hub provides; an entry of its own reaches
it directly, with its video streams, its events and every setting. The entry
of a hub therefore searches the networks Home Assistant reaches for those of
its cameras that have no entry, and offers each one it finds for setup on its
own.

The cameras searched for are the cameras and doorbells the hub lists apart
whose listed MAC address tells them apart and is their key, that no other
entry of the integration claims, an ignored one included: an entry claims a
camera when its unique id is that address, when its device reported the
identifier the hub lists the camera under, or when the registry device of the
camera carries the root identifier of the entry. A camera whose every claiming
entry is in setup retry under an IP address is searched for all the same,
since its address may have changed, while a host name follows its device by
itself: Home Assistant moves such an entry to setup in progress at each
attempt and back, through not loaded when it reloads it, which counts as setup
retry while the latest look counted it so. Of those listed cameras, the ones
no flow of the integration is setting up and not offered in this setup of the
hub entry are the ones a search looks for, its unlocated cameras.

A search runs at the setup of the hub entry, at each gain, a camera that
becomes unlocated while the latest look did not list it, or listed it with an
entry that is gone (the hub lists a new one or one again, its entry fails into
setup retry, its entry or an ignored offer of it is removed), and every 15
minutes while a camera is unlocated, each time looking at the cameras again
first. One search runs at a time and a gain during a search queues another.
The search stops once no camera is unlocated, the listeners still following
the hub and the entries; the entry of the hub stops it at its unload, and Home
Assistant as it stops.

A search sends one datagram to each broadcast address the network
integration gives, on the port of its turn, which alternates from one search
to the next: an even turn reaches the port most devices answer on, an odd
one the only port a battery camera or doorbell answers on while it sleeps.
A hub on a private network none of the adapters of Home Assistant is on,
such as a routed VLAN, also has the 253 other hosts of its /24 network
swept, one datagram per host, 20 per second, each sweep on the port of its
own turn. A gain starts both turns again, so that a camera that became
unlocated is first searched for on the port most devices answer on. A search
sweeps when 15 minutes passed since the latest sweep and no sweep followed the
latest gain, or else when 6 hours passed. A search whose datagrams could not
be sent takes no turn, and a sweep none of whose datagrams left counts as
none: the next search does both again.

Each camera that answers with its key, as a camera or a doorbell and, when
both are known, under the model the hub lists, is offered through a discovery
flow of the integration under the name it has in Home Assistant, and the
answers of the same search offer every other camera, doorbell, chime or hub
without entry and without a flow in progress under the model it announced,
with the steps of DHCP discovery: plugs, bulbs and the other families are left
to DHCP discovery alone. Any host of the network may answer a search with
forged devices, so what one search keeps of these others and the offers one
setup of the hub entry makes of them are bounded, by numbers no home reaches;
the cameras the hub lists and the devices of the entries are never counted, so
that forged answers cannot push them out. An answer under a MAC address the
hub lists that matches no unlocated camera is dropped. Home Assistant queues
the flows until it has started and starts no second flow with the same data,
and the flows bind the MAC address with any other discovery of the same
device, so that DHCP discovery and the search of another hub meet one flow. An
offer is made once per setup of the hub entry: a camera whose offer ended
without an entry is not searched for again until the hub stops listing it and
lists it again, while a device offered before the hub lists it is searched for
once it does. An entry in setup retry under an IP address whose device answers
from another one is given that address, which reloads it: the flow that gives
it lets the attempt under way end first, and leaves alone an entry that is set
up by then. An entry that fails again at the address it was given stays in
setup retry, which is no gain: a host that answers from one address after
another in the name of its device moves it once per search, and starts none.

The diagnostics of the hub tell how many cameras the search waits for, how
many cameras and other devices it offered, when it last ran, whether it
swept, and which listed cameras it offered, never an address.
"""

import asyncio
from collections.abc import Mapping
from datetime import datetime, timedelta
from ipaddress import IPv4Network
import logging
import re
from typing import Any, Final

from homeassistant.components import network
from homeassistant.config_entries import (
    SIGNAL_CONFIG_ENTRY_CHANGED,
    SOURCE_INTEGRATION_DISCOVERY,
    ConfigEntry,
    ConfigEntryChange,
    ConfigEntryState,
)
from homeassistant.const import CONF_HOST, CONF_MAC, CONF_NAME
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import discovery_flow
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util
from homeassistant.util.network import is_ip_address

from .client import (
    CAMERA_FAMILIES,
    OFFERED_FAMILIES,
    TapoKasaAnnouncement,
    TapoKasaConnectionError,
    TapoKasaDevice,
    TapoKasaSearchResult,
    async_announcements,
    sweep_hosts,
)
from .const import DOMAIN, SIGNAL_NEW_DEVICE
from .coordinator import TapoKasaConfigEntry, TapoKasaCoordinator
from .identity import accepted_mac, link_identifier, unique_macs
from .products import STARTING, async_claiming_entries

_LOGGER = logging.getLogger(__name__)

# Time between two searches while a camera the hub lists is not found, as the
# core TP-Link integration searches its own devices, and the least time
# between two sweeps when a camera became unlocated since the latest one. It
# is named apart from the spacing of the sendings of one probe of the client.
_SEARCH_INTERVAL: Final = timedelta(minutes=15)

# Least time between two sweeps of the /24 network of the hub while no other
# camera becomes unlocated, 24 times fewer than the broadcasts: about 13 s of
# 253 datagrams four times a day, so that a camera off when the hub was set
# up is still offered the same day.
_SWEEP_INTERVAL: Final = timedelta(hours=6)

# Most devices the hub does not list that one setup of its entry offers. Each
# offer starts a flow the user sees, which reaches the host that answered:
# the bound leaves room for every camera, doorbell, chime and hub of a home
# that begins with the integration, and none for the thousands of devices one
# host can announce. DHCP discovery offers the devices left out as well.
_OTHER_OFFERS: Final = 32

# What ends the part of a model that is compared, once upper-cased: the first
# character that is neither a letter nor a digit, which starts the region or
# the version of the model, as in C260(EU).
_MODEL_END: Final = re.compile(r"[^0-9A-Z]")


def _short_model(model: str | None) -> str:
    """Return the part of a model that is compared, empty for none.

    The model is upper-cased and cut at its first character that is neither
    a letter nor a digit, so that the model a hub lists and the one the
    camera announces compare whatever region either of them names.
    """
    return _MODEL_END.split((model or "").upper(), maxsplit=1)[0]


def _matches(child: TapoKasaDevice, announcement: TapoKasaAnnouncement) -> bool:
    """Tell whether an answer may come from a camera the hub lists under its address.

    It announces the family of a camera or a doorbell, the only devices a
    hub lists that are on the network themselves: a host that announces
    another one would be asked about in the name of the hub, then be sent
    the account in the way the login of that family takes it. The models are
    compared only when both are known.
    """
    return announcement.device_type in CAMERA_FAMILIES and (
        not (listed := _short_model(child.info.model))
        or not (announced := _short_model(announcement.model))
        or listed == announced
    )


class TapoKasaCameraSearch:
    """Search of the network for the cameras a hub lists without entry.

    One search lives for one setup of the entry of a hub, in the runtime
    data of the entry, and everything it counts starts again at the next
    one.
    """

    def __init__(
        self, hass: HomeAssistant, entry: TapoKasaConfigEntry, root: TapoKasaCoordinator
    ) -> None:
        """Initialize the search of the cameras the hub of an entry lists."""
        self.hass = hass
        self._entry = entry
        # Coordinator of the hub, whose lists the search follows.
        self.root = root
        # Unlocated cameras at the latest look, offers of unlocated cameras
        # and offers of other devices started in this setup.
        self.waiting = 0
        self.found = 0
        self.others = 0
        # When the latest search started, and whether it sweeps, which is no
        # longer told once none of the datagrams of its sweep could be sent.
        self.last_search: datetime | None = None
        self.swept = False
        # MAC address -> each listed camera at the latest look, and the MAC
        # addresses of those that were unlocated then.
        self._listed: dict[str, TapoKasaDevice] = {}
        self._unlocated: frozenset[str] = frozenset()
        # MAC addresses of those that had an entry then, in setup retry.
        self._claimed: frozenset[str] = frozenset()
        # MAC addresses whose offer, of a camera or of another device, is
        # open or ended without an entry in this setup.
        self._offered: set[str] = set()
        # Ids of the entries of the integration that counted as in setup
        # retry, under an IP address, at the latest look.
        self._retrying: frozenset[str] = frozenset()
        # Turns of the next broadcasts and of the next sweep, the number of
        # each since the latest gain, and when the search of the latest sweep
        # started.
        self._broadcasts = 0
        self._sweeps = 0
        self._last_sweep: datetime | None = None
        # Search running, whether another one waits for it to end, and the
        # timer of the periodic searches.
        self._running: asyncio.Task[Any] | None = None
        self._queued = False
        self._cancel_timer: CALLBACK_TYPE | None = None
        # Whether a search that could not reach the network was warned about,
        # and whether an offer the bound refused was logged.
        self._warned = False
        self._capped = False

    @property
    def offered(self) -> frozenset[str]:
        """Return the MAC addresses offered in this setup of the hub entry.

        Each one is the address of a device whose offer is open or ended
        without an entry, which the diagnostics read.
        """
        return frozenset(self._offered)

    def _link(self, child: TapoKasaDevice) -> str:
        """Return the link identifier of a camera the hub lists."""
        return link_identifier(self.root.identifier, child.info.device_id)

    @callback
    def _async_claims(
        self, child: TapoKasaDevice, mac: str
    ) -> list[TapoKasaConfigEntry]:
        """Return the other entries of the integration that claim a listed camera.

        They are the entries the hub weighs for the camera, keyed by the
        address the hub lists it with, and the ignored entries as well, so
        that an ignored offer is not made again.
        """
        return list(
            async_claiming_entries(
                self.hass,
                self._entry,
                device_id=child.info.device_id,
                key=mac,
                link=self._link(child),
                include_ignore=True,
            ).values()
        )

    @callback
    def _async_flows(self) -> set[str | None]:
        """Return the unique ids of the flows of the integration in progress.

        A flow not initialized yet counts, so that a flow just started for a
        device keeps it from another offer.
        """
        return {
            flow["context"].get("unique_id")
            for flow in self.hass.config_entries.flow.async_progress_by_handler(
                DOMAIN, include_uninitialized=True
            )
        }

    def _retries(self, entry: ConfigEntry) -> bool:
        """Tell whether an entry counts as in setup retry, its address to be found.

        Home Assistant moves an entry in setup retry to setup in progress at
        each attempt, and back when the attempt fails: an attempt of an entry
        the latest look counted in setup retry counts so as well, and so does
        its reload, which unloads it first, such as the one that follows a new
        address. A disabled entry, which stays unloaded, never counts, and
        neither does an entry stored under a host name: the name follows the
        device by itself, and no other address is to take its place.
        """
        return (
            entry.disabled_by is None
            and (
                entry.state is ConfigEntryState.SETUP_RETRY
                or (entry.state in STARTING and entry.entry_id in self._retrying)
            )
            and is_ip_address(entry.data[CONF_HOST])
        )

    @callback
    def _async_look(self) -> frozenset[str]:
        """Look at the cameras the hub lists again; return the gains.

        The listed cameras are the cameras and doorbells the hub lists apart
        whose listed address tells them apart and is their key, which the
        coordinator of the camera tells while the hub keeps one, and that no
        other entry claims, unless every claiming entry counts as in setup
        retry. An offer leaves the offered set once an entry of the
        integration has its address, once the hub no longer lists the
        camera, or once the hub lists a device offered as one it did not.
        The gains are the unlocated cameras the latest look did not list, or
        listed with an entry that is gone, so that an entry that stays in
        setup retry through its attempts makes none, at a new address either,
        and neither does a camera whose offer ended without an entry. They
        start the turns of the ports again. The timer of the periodic
        searches runs while a camera is unlocated.
        """
        root = self.root
        entries = self.hass.config_entries.async_entries(DOMAIN)
        apart = [child for child in root.device.children if child.general]
        macs = unique_macs(
            {child.info.device_id: child.listed_mac for child in apart},
            taken={root.identifier},
        )
        listed: dict[str, TapoKasaDevice] = {}
        claimed: set[str] = set()
        for child in apart:
            if (mac := macs.get(device_id := child.info.device_id)) is None or (
                (coordinator := root.coordinators.get(device_id)) is not None
                and coordinator.identifier != mac
            ):
                continue
            if all(map(self._retries, claims := self._async_claims(child, mac))):
                listed[mac] = child
                if claims:
                    claimed.add(mac)
        self._offered.difference_update(
            {other.unique_id for other in entries}, self._listed.keys() ^ listed.keys()
        )
        unlocated = frozenset(listed.keys() - self._offered - self._async_flows())
        if gains := unlocated - (self._listed.keys() - (self._claimed - claimed)):
            self._broadcasts = self._sweeps = 0
        self._listed, self._claimed, self._retrying = (
            listed,
            frozenset(claimed),
            frozenset(other.entry_id for other in entries if self._retries(other)),
        )
        self._unlocated, self.waiting = unlocated, len(unlocated)
        if not unlocated:
            self._async_cancel_timer()
        elif self._cancel_timer is None:
            self._cancel_timer = async_track_time_interval(
                self.hass,
                self._async_tick,
                _SEARCH_INTERVAL,
                name=f"Search of the cameras {self._entry.title} lists",
                cancel_on_shutdown=True,
            )
        return gains

    @callback
    def _async_cancel_timer(self) -> None:
        """Cancel the timer of the periodic searches, if it runs."""
        if self._cancel_timer is not None:
            self._cancel_timer()
            self._cancel_timer = None

    def _sweep_due(self) -> bool:
        """Tell whether a search sweeps, when the network of the hub is one to sweep.

        The first sweep since the latest gain only waits for the time
        between two searches, so that a camera that became unlocated just
        after a sweep is reached by one of the next searches, and not hours
        later.
        """
        return self._last_sweep is None or dt_util.utcnow() - self._last_sweep >= (
            _SWEEP_INTERVAL if self._sweeps else _SEARCH_INTERVAL
        )

    @callback
    def async_follow(self) -> None:
        """Search at once for the gains.

        The coordinator of the hub calls it as its listener, as the hub
        lists other cameras, and so do a change of the entries, a search
        once its answers came, before the listeners of a refresh that has
        read another list, and the signal the hub entry sends as its
        coordinators come and go: the listeners of the hub do not run when
        the client drops a child that the latest lists already missed, since
        the data of the hub stay the same.
        """
        if self._async_look():
            self._async_start()

    @callback
    def async_entries_changed(
        self, change: ConfigEntryChange, entry: ConfigEntry
    ) -> None:
        """Look at the cameras again as an entry of the integration changes.

        An entry added, removed, ignored or changing state changes which
        cameras have an entry, which no refresh of the hub reports, since
        the listeners of the hub run only when its data changes. Home
        Assistant signals the changes of the entries of every integration,
        and only those of this one, ignored offers included, tell which
        cameras have an entry.
        """
        if entry.domain == DOMAIN:
            self.async_follow()

    @callback
    def _async_tick(self, now: datetime) -> None:
        """Search again while a camera is unlocated.

        The cameras are looked at first, so that one that got an entry or
        left the list meanwhile is no longer searched for, and the timer
        stops once none is left. A search that runs makes the tick skip,
        unless the look brought a gain, which then waits for it.
        """
        if self._async_look() or (self._unlocated and self._running is None):
            self._async_start()

    @callback
    def _async_start(self) -> None:
        """Start a search, or queue one while another runs.

        No search starts while Home Assistant stops.
        """
        if self.hass.is_stopping:
            return
        if self._running is not None:
            self._queued = True
            return
        self._entry.async_create_background_task(
            self.hass,
            self._async_search(),
            f"Search of the cameras {self._entry.title} lists",
            eager_start=True,
        )

    async def _async_search(self) -> None:
        """Search the network once, then offer what answered.

        The cameras are looked at again once the answers came, since the
        entries and the flows may have changed meanwhile, and a gain that look
        finds queues another search like any other. A queued search starts
        once this one ends.
        """
        self._running = asyncio.current_task()
        try:
            if (announcements := await self._async_announcements()) is not None:
                self.async_follow()
                self._async_offer(announcements)
        finally:
            self._running, queued, self._queued = None, self._queued, False
            if queued:
                self._async_start()

    async def _async_announcements(self) -> Mapping[str, TapoKasaAnnouncement] | None:
        """Send the datagrams of a search and return the answers, None on failure.

        The broadcasts go to the broadcast addresses of the network
        integration, and a sweep, when it is due, to the hosts of the /24
        network of the hub, which is swept only when Home Assistant is on
        none of its networks. The answers of the devices the hub lists and of
        those of the entries of the integration are kept whatever else
        answers. A network that cannot be reached is warned about once per
        setup of the hub entry, and its cause, whose words the system chooses,
        is only logged for debugging.

        The turns are taken as the datagrams are sent and given back when
        none left, unless a gain started them again meanwhile, so that the
        next search asks the same port again.
        """
        title = self._entry.title
        started = dt_util.utcnow()
        broadcasts = await network.async_get_ipv4_broadcast_addresses(self.hass)
        networks = [
            IPv4Network(f"{ip['address']}/{ip['network_prefix']}", strict=False)
            for adapter in await network.async_get_adapters(self.hass)
            if adapter["enabled"]
            for ip in adapter["ipv4"]
        ]
        hosts = (
            sweep_hosts(self._entry.data[CONF_HOST], networks)
            if self._sweep_due()
            else ()
        )
        self.last_search, self.swept = started, bool(hosts)
        turn, self._broadcasts = self._broadcasts, self._broadcasts + 1
        sweep_turn, self._sweeps = self._sweeps, self._sweeps + bool(hosts)
        _LOGGER.debug(
            "Searching the network for %s cameras %s lists", len(self._unlocated), title
        )
        result: TapoKasaSearchResult | None = None
        try:
            result = await async_announcements(
                broadcasts,
                turn=turn,
                hosts=hosts,
                sweep_turn=sweep_turn,
                networks=networks,
                wanted={
                    *(child.listed_mac for child in self.root.device.children),
                    *(
                        other.unique_id
                        for other in self.hass.config_entries.async_entries(DOMAIN)
                        if other.unique_id is not None
                    ),
                },
            )
        except TapoKasaConnectionError as err:
            (_LOGGER.debug if self._warned else _LOGGER.warning)(
                "Could not search the network for the cameras %s lists", title
            )
            _LOGGER.debug("The search was not sent: %r", err.__cause__)
            self._warned = True
            self._broadcasts = min(self._broadcasts, turn)
        self.swept = result is not None and result.swept
        if self.swept:
            self._last_sweep = started
        else:
            self._sweeps = min(self._sweeps, sweep_turn)
        if result is None:
            return None
        _LOGGER.debug(
            "%s devices answered the search of the cameras %s lists",
            len(result.announcements),
            title,
        )
        return result.announcements

    @callback
    def _async_offer(self, announcements: Mapping[str, TapoKasaAnnouncement]) -> None:
        """Offer for setup the devices that answered a search.

        An entry in setup retry under the MAC address of an answer, an attempt
        of it under way included, is given the address the device answered
        from, when it differs, by a flow that updates it and reloads it if it
        still waits for one by then, which is no offer. An unlocated camera
        that answers is offered under the name the hub gives it, which the flow
        replaces with the one it has in Home Assistant; an answer under an
        address the hub lists is otherwise dropped. Any other
        camera, doorbell, chime or hub without entry and without a flow in
        progress is offered under the model it announced, once per setup of the
        hub entry and up to a number of offers no home reaches.
        """
        title = self._entry.title
        entries = {
            other.unique_id: other
            for other in self.hass.config_entries.async_entries(DOMAIN)
        }
        listed = {child.listed_mac for child in self.root.device.children}
        flows = self._async_flows()
        for mac, announcement in announcements.items():
            if (
                (own := entries.get(mac)) is not None
                and self._retries(own)
                and own.data[CONF_HOST] != announcement.host
            ):
                _LOGGER.debug("Giving %s the address it answered from", own.title)
                self._async_create_flow(announcement)
            elif (
                mac in self._unlocated
                and not self._async_claims(child := self._listed[mac], mac)
                and _matches(child, announcement)
            ):
                _LOGGER.debug(
                    "Offering to set up %s, which %s lists, on its own",
                    child.info.name,
                    title,
                )
                self._offered.add(mac)
                self.found += 1
                self._async_create_flow(announcement, child.info.name)
            elif mac in listed:
                _LOGGER.debug(
                    "Ignoring an answer for a device %s lists, which does not match it"
                    if (known := self._listed.get(mac)) is not None
                    and not _matches(known, announcement)
                    else "Nothing to offer for an answer of a device %s lists",
                    title,
                )
            elif (
                announcement.device_type in OFFERED_FAMILIES
                and accepted_mac(mac, taken=())
                and mac not in entries
                and mac not in self._offered
                and mac not in flows
            ):
                if self.others >= _OTHER_OFFERS:
                    if not self._capped:
                        self._capped = True
                        _LOGGER.debug(
                            "Offering no other device found on the network, since"
                            " %s were offered since %s was set up",
                            _OTHER_OFFERS,
                            title,
                        )
                    continue
                _LOGGER.debug(
                    "Offering to set up a %s found on the network",
                    announcement.model or "device",
                )
                self._offered.add(mac)
                self.others += 1
                self._async_create_flow(announcement, announcement.model)

    @callback
    def _async_create_flow(
        self, announcement: TapoKasaAnnouncement, name: str | None = None
    ) -> None:
        """Start the discovery flow of a device that answered, under a name if any."""
        discovery_flow.async_create_flow(
            self.hass,
            DOMAIN,
            context={"source": SOURCE_INTEGRATION_DISCOVERY},
            data={CONF_HOST: announcement.host, CONF_MAC: announcement.mac}
            | ({} if name is None else {CONF_NAME: name}),
        )

    @callback
    def async_stop(self) -> None:
        """Stop the timer and the search that runs, and forget a queued one."""
        self._queued = False
        self._async_cancel_timer()
        if self._running is not None:
            self._running.cancel()


@callback
def async_setup_discovery(
    hass: HomeAssistant, entry: TapoKasaConfigEntry, search: TapoKasaCameraSearch
) -> None:
    """Start the search of the network for the cameras the hub of an entry lists.

    The search, which the runtime data of the entry holds, follows the hub,
    the coordinators of its entry and the entries of the integration until
    the entry unloads, and looks at the cameras at once.
    """
    entry.async_on_unload(search.root.async_add_listener(search.async_follow))
    entry.async_on_unload(
        async_dispatcher_connect(
            hass, SIGNAL_NEW_DEVICE.format(entry.entry_id), search.async_follow
        )
    )
    entry.async_on_unload(
        async_dispatcher_connect(
            hass, SIGNAL_CONFIG_ENTRY_CHANGED, search.async_entries_changed
        )
    )
    entry.async_on_unload(search.async_stop)
    search.async_follow()
