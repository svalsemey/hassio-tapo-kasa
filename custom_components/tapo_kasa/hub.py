"""Coordinator of a hub, which brings the devices the hub lists in line.

The coordinator of a hub refreshes the hub like that of any device, and follows
the children the client keeps for it: a device newly paired gets its
coordinator, its registry device and its entities without a reload, and one the
client removed, after enough complete child lists without it, loses its
coordinator and its entities. A sub-GHz device then leaves the registry, while
a camera or a doorbell keeps its registry device, without its link to the hub,
since it may still live on the network: it can be deleted from its page, or is
taken up by an entry of its own or by a hub that lists it again. Its entities
leave too, except those its own entry, disabled or out of reach, may take over
once it connects.

One method, the relay, brings the coordinators and the registry devices of the
children in line, from what the modules below this one know: the listing gives
each child its key and tells what the other hubs show, the products module
finds the entry that owns the product, the placement writes the registry
device, the hand-over module gives the entities to their new entry, and the
sweep removes those nothing provides any more. It runs within each refresh of
the hub, and follows the changes Home Assistant signals for every config entry
as well, so that a device changes hands as soon as its own entry connects,
fails, is disabled or is removed, without a reload of the hub. The hub keeps a
coordinator that sends nothing for a product another entry owns: it feeds the
entities that only the lists of the hub provide, on the device of that entry,
and links that device to the hub while the hub lists it.

The registry devices linked to the hub that the client no longer keeps, such as
a device the hub stopped listing while Home Assistant was stopped, are let go
the same way after as many complete child lists as the client waits for before
it removes a child, so that a device the first list of a hub misses for a
moment keeps its link, its entities and what the user set on it until it is
listed again. A camera or a doorbell the hub listed apart from the child list,
as its record tells, or what that list alone feeds when the record was lost, is
let go after as many complete lists of these cameras, whatever the child list,
which some hubs never answer in full, while any other device waits for the
child list.

A child the user removes is let go at once, and comes back with a new
coordinator and entities only once a list read in full after the removal holds
it again, before the client removes it: the user may remove it while the latest
complete list misses it, and while the latest read of the list did not get the
list in full, as from a camera hub that answers without any list once its last
device is unpaired, since the list read in full before, which the client keeps,
may still hold it.

Home Assistant keeps a record of every device it removes from its registry for
as long as the entry exists, so a hub whose list keeps naming new devices would
grow it without bound: the devices without a registry device get one at a
bounded pace per entry, at setup as later and whatever the reloads in between,
and the others wait for their turn, with a warning in the log. A camera a hub
listed apart that its child list adopts gets another coordinator, under the
same key, for the device the hub now relays to, whose entities replace those of
the list it left.
"""

import asyncio
from collections import deque
from collections.abc import Collection, Mapping
from datetime import datetime, timedelta
from itertools import repeat
import logging
from typing import Final, override

from homeassistant.config_entries import ConfigEntry, ConfigEntryChange
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from .client import LENSED_KINDS, TapoKasaDevice, catalog
from .const import (
    CHILD_ADOPTION_WINDOW,
    CHILD_ADOPTIONS,
    CHILD_REMOVAL_LISTS,
    DOMAIN,
    SIGNAL_INHERITED,
    SIGNAL_NEW_DEVICE,
)
from .coordinator import TapoKasaConfigEntry, TapoKasaCoordinator, read_in_full
from .handover import async_entry_entities, async_give_entities, async_unpairable
from .identity import built_on, link_identifier, unique_macs
from .issues import async_clear_device_issues, entry_scope
from .listing import (
    TapoKasaHubListing,
    apart_unique_ids,
    async_register_listing,
    async_shows,
    product_names,
)
from .placement import async_place_child
from .products import (
    NO_ENTRIES,
    TapoKasaHeldProducts,
    TapoKasaProductEntries,
    async_held_products,
    async_linking_entry,
    async_product_device,
    async_product_entries,
    keyed_entries,
    linked_ids,
    shown_name,
)
from .record import TapoKasaProductRecord, TapoKasaRecord, async_remove_record
from .roots import async_keeps_coordinator
from .sweep import async_sweep

_LOGGER = logging.getLogger(__name__)

# Key in the data of Home Assistant of when each device paired with a hub got
# a registry entry it did not have, by config entry id, within the latest
# CHILD_ADOPTION_WINDOW. They are kept apart from the runtime data, so that a
# reload does not start the count over.
_ADOPTIONS: Final = HassKey[dict[str, deque[datetime]]](f"{DOMAIN}_adoptions")


async def async_forget_children(
    hass: HomeAssistant, entry: TapoKasaConfigEntry
) -> None:
    """Forget what an entry keeps of the devices paired with its hub.

    That is when they got their registry device and the keys of the products
    whose entities it still has to sort out, which outlive reloads, and the
    record of the cameras and doorbells the hub lists, which outlives
    restarts, so all go only once the entry is removed.
    """
    hass.data.get(_ADOPTIONS, {}).pop(entry.entry_id, None)
    await async_remove_record(hass, entry.entry_id)


class TapoKasaHubCoordinator(TapoKasaCoordinator):
    """Publish the snapshots of a hub, and bring the devices it lists in line."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: TapoKasaConfigEntry,
        device: TapoKasaDevice,
        *,
        key: str,
    ) -> None:
        """Initialize the coordinator of a hub, which an entry reaches directly."""
        super().__init__(hass, config_entry, device, key=key)
        # The record of the cameras and doorbells the hub lists.
        self.record = TapoKasaRecord(hass, config_entry, self.name)
        # What the hub tells of the devices it lists.
        self.listing = TapoKasaHubListing(
            hass, config_entry, device, key=key, record=self.record
        )
        # The complete child lists still to read before the registry devices
        # the hub no longer lists are let go, 0 once they are, the complete
        # lists of the cameras the hub lists apart still to read before those
        # of them it no longer lists are let go, 0 once they are, and whether
        # devices the hub lists wait for their registry entry. A camera or a
        # doorbell let go keeps its registry device, any other device leaves
        # the registry.
        self._unpruned_lists = CHILD_REMOVAL_LISTS
        self._unpruned_apart = CHILD_REMOVAL_LISTS
        self._deferring = False
        # The products other entries held when the children were last brought
        # in line.
        self._holders = TapoKasaHeldProducts()
        # The device ids of the children the client kept at the latest relay.
        self._known: frozenset[str] = frozenset()

    @override
    async def _async_setup(self) -> None:
        """Make what the hub lists known to the other entries, and read its record.

        An earlier run of the entry may have written the record. One that
        cannot be read fails the setup, which Home Assistant tries again. What
        another entry gave the hub before the record was read is written in it
        at once, since the setup may fail before its first relay.
        """
        async_register_listing(self.listing)
        self.config_entry.async_on_unload(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_INHERITED.format(self.config_entry.entry_id),
                self._async_plan_sweep,
            )
        )
        await self.record.async_load()
        await self.record.async_save()

    @override
    async def async_shutdown(self) -> None:
        """Stop the refreshes of the hub, and those of every device paired with it.

        The entry shuts down only the coordinator of the hub as it unloads,
        which shuts down the coordinators of the children it still holds.
        """
        await super().async_shutdown()
        await asyncio.gather(
            *(
                coordinator.async_shutdown()
                for coordinator in self.coordinators.values()
                if coordinator is not self
            )
        )

    @override
    async def _async_follow_children(self) -> None:
        """Follow the children the client keeps, then the registry devices gone.

        The registry devices linked to the hub that the client no longer
        keeps are let go once, at the complete child list after which the
        client would have removed a child missing from every one of them: a
        list cut short says nothing about the devices it misses. Such a list
        only counts while the list of the cameras the hub lists apart, when
        it reads one, is complete as well, or failed and held back, since a
        firmware may keep refusing it, or refused for good by a hub that does
        not have it.

        The cameras the hub listed apart, in this run or an earlier one, are
        let go once, after as many complete lists of these cameras, whatever
        the child list, which some hubs never answer in full: a device that
        only the child list may hold stays until that list tells it is gone.
        The child list spares them until then, whether the hub answered a few
        of their lists, failed every read of them or refused the list for good,
        after which they wait for a new connection, for another entry to hold
        them or for the user to delete them; only a hub that reads no such list
        leaves them to the child list.
        """
        await self._async_relay()
        lists, apart = self.device.list_state, self.device.general_state
        if self._unpruned_apart and apart is not None and apart.complete:
            self._unpruned_apart -= 1
            if not self._unpruned_apart:
                self._async_prune_devices(apart=True)
        if (
            self._unpruned_lists
            and lists is not None
            and lists.complete
            and (
                apart is None
                or apart.complete
                or catalog.GENERAL_CAMERAS.key in self.device.backoff
                or self.device.general_refused
            )
        ):
            self._unpruned_lists -= 1
            if not self._unpruned_lists:
                self._async_prune_devices(
                    apart=False if apart is not None and self._unpruned_apart else None
                )

    @property
    def _placing(self) -> bool:
        """Tell whether the hub places the registry devices of its children.

        It places none while its entry is disabled, which unloads it, nor
        once its entry is removed, which a refresh asked for by an action
        outlives, nor while its own device has no registry device to link them
        to, as for an entry disabled while its setup runs.
        """
        return (
            self.config_entry.disabled_by is None
            and self.device_id is not None
            and not self.record.removed
        )

    @callback
    def _record_products(self, relayed: dict[str, TapoKasaProductRecord]) -> None:
        """Bring the record of the cameras and doorbells the hub lists in line.

        Each one with a coordinator is recorded with its key and whether the
        hub lists it apart. So is each one the relay gave a key without a
        coordinator, given here, while a registry device of any entry carries
        its link identifier: one taken over from another hub, which a later
        setup lets go when the hub no longer lists it, and one left to
        another hub, which a record that was lost no longer holds. Any other
        one recorded stays while a registry device carries its link
        identifier and none of those above holds its key: a device let go
        keeps its key for when the hub lists it again, while one deleted,
        removed with its entry, or whose key the device id the product is
        listed under now took over, leaves the record with its repair issues,
        and the next sweep sorts out the entities under its key, which Home
        Assistant left without a device while the entry was not loaded. It
        runs before anything awaits, so that a relay that overlaps the end of
        another sees every key chosen before it.
        """
        registry = dr.async_get(self.hass)

        def carried(device_id: str) -> bool:
            """Tell whether a registry device carries the link of a device id."""
            return bool(
                registry.async_get_devices(identifiers={self.listing.linked(device_id)})
            )

        products = {
            device_id: TapoKasaProductRecord(
                key=coordinator.identifier, apart=coordinator.device.general
            )
            for device_id, coordinator in self.coordinators.items()
            if coordinator.hub is self and coordinator.device.info.kind in LENSED_KINDS
        } | {
            device_id: product
            for device_id, product in relayed.items()
            if carried(device_id)
        }
        kept = products | {
            device_id: product
            for device_id, product in self.record.products.items()
            if device_id not in products
            and all(other["key"] != product["key"] for other in products.values())
            and carried(device_id)
        }
        if gone := self.record.products.keys() - kept.keys():
            for device_id in gone:
                async_clear_device_issues(
                    self.hass, entry_scope(self.config_entry.entry_id, device_id)
                )
            self.record.inherited.update(
                self.record.products[device_id]["key"] for device_id in gone
            )
        self.record.products = kept

    @callback
    def async_follow_entries(self, _: ConfigEntryChange, entry: ConfigEntry) -> None:
        """Bring the children in line once the products of other entries change.

        Home Assistant signals every change of an entry of the integration:
        one added, enabled, disabled or removed, or one that fails its setup
        or recovers, whose camera or doorbell a hub may relay in its place.
        The comparison of those products tells what changed. An entry that
        the latest relay found not connected yet, and that has connected
        since, holds its camera or doorbell by then. The relay brings the record
        of the cameras and doorbells in line as well, without waiting for the
        next successful refresh of the hub. What an entry that took a camera
        while the hub was not loaded does not provide goes as soon as the
        hub is loaded again.

        It signals those of every other integration as well, which hold no
        product. A helper that follows an entity removes its own entry with
        it, in the middle of the removal of the entry of another hub: a relay
        would then take the devices of that hub before Home Assistant is done
        with them, and give them back without their area nor their entity ids.
        """
        if entry.domain != DOMAIN:
            return
        self._async_plan_sweep()
        held = async_held_products(self.hass, self.config_entry)
        if held != self._holders or self._holders.starting - held.starting:
            self.config_entry.async_create_background_task(
                self.hass, self._async_relay(), f"{DOMAIN} relay of {self.name}"
            )

    async def _async_relay(self) -> None:
        """Bring the coordinators and registry devices of the children in line.

        Each child the client keeps gets its key, then the entries that stand
        for it: the hub owns its device unless another entry holds the
        product, and keeps a coordinator for it either way, which only feeds
        what the lists of the hub tell when another entry owns it. A device
        the client added gets its coordinator and is read at once, unless the
        first relay of a setup adds it, which the setup reads itself; so does
        a device the user removed while the client still kept it, once the
        latest read of the list it comes from got the list in full and the
        list holds it again. A camera or doorbell that another hub already
        shows is left to that hub, and one whose link that hub no longer
        shows is taken over at once, before its coordinator exists. One
        listed again under a new identifier waits until the client drops the
        earlier one, and a device another hub keeps a coordinator for, under
        whichever name of the product, waits until that coordinator is gone, as
        does one whose registry device another coordinator of the hub still
        stands for: no value of a product is ever provided twice.

        A coordinator goes when the client removed its device, which is let
        go with its entities, when its owner changed, whose device moves to
        the new owner at once, when the hub now leaves the device to another
        hub, which gets its entities, when the client replaced the device
        under the same identifier, as a camera a hub listed apart that
        its child list adopts, or when its registry device went to another
        entry or left the registry meanwhile: the device is placed again at
        once. Its replacement comes from another relay that follows this one,
        once its entities, which share their unique ids, left Home Assistant.
        Every coordinator left is placed again, which repairs a link changed
        meanwhile and writes nothing otherwise. A device id the client dropped
        since the previous relay that had no coordinator has its devices let
        go too.

        Every change of the registries, of the sets of the hub and of its
        record is made before the coordinators let go are shut down, so that
        the relays the refreshes and the config entries start never meet one
        half made. The record is written then, whichever started the relay,
        so that a camera given back to the hub is recorded at once.
        """
        if not self._placing:
            # The entry is about to unload and its device has no registry
            # device to link a child to, so placing children would clear
            # their link: the relay places, detaches and adds nothing.
            return
        hass, entry, coordinators = self.hass, self.config_entry, self.coordinators
        self._holders = async_held_products(hass, entry)
        self.forgotten.intersection_update(
            child.info.device_id
            for child in self.device.children
            if not read_in_full(self.device, general=child.general)
        )
        clients = {child.info.device_id: child for child in self.device.children}
        keys, waiting = self.listing.async_keys(
            {
                device_id: coordinator.identifier
                for device_id, coordinator in coordinators.items()
                if coordinator.hub is self
            }
        )
        for device_id in sorted(waiting - self.listing.waiting):
            _LOGGER.info(
                "Showing %s again once %s drops its earlier listing",
                clients[device_id].info.name,
                self.name,
            )
        self.listing.waiting = waiting
        entries = {
            device_id: async_product_entries(
                hass,
                entry,
                child,
                key=key,
                link=link_identifier(self.identifier, device_id),
            )
            if (child := clients[device_id]).info.kind in LENSED_KINDS
            else NO_ENTRIES
            for device_id, key in keys.items()
        }
        placed: dict[str, str] = {}
        showing: set[str] = set()
        elsewhere: dict[str, TapoKasaConfigEntry] = {}
        names: dict[str, set[str]] = {}
        takers: set[str] = set()
        for device_id, key in keys.items():
            if (child := clients[device_id]).info.kind not in LENSED_KINDS:
                continue
            if self.listing.shows(child):
                showing.add(device_id)
            if (
                device := async_product_device(
                    hass,
                    entry.entry_id
                    if (owner := entries[device_id].owner) is None
                    else owner,
                    {(DOMAIN, key), self.listing.linked(device_id)},
                    entries[device_id].aliases,
                )
            ) is None:
                continue
            placed[device_id] = device.id
            names[device_id] = product_names(device, key)
            if (linker := self._async_linker(device)) is None:
                continue
            if self._async_stand_back(
                child, device, linker, shows=device_id in showing
            ):
                elsewhere[device_id] = linker
            else:
                takers.add(device_id)
        for device_id in sorted(elsewhere.keys() - self.listing.elsewhere.keys()):
            _LOGGER.info(
                "Leaving %s to another hub, which already shows it",
                clients[device_id].info.name,
            )
            if device_id not in coordinators:
                # That hub took it while this entry was not loaded, and may not
                # have taken over yet what an earlier setup of the entry added.
                for name in names[device_id]:
                    async_give_entities(
                        hass, name, entry.entry_id, elsewhere[device_id]
                    )
        # A product the hub stood back for whose device left with the other
        # hub has no device to locate: the hub creates it, and shows it too.
        for device_id in sorted(
            takers
            | (
                (self.listing.elsewhere.keys() & keys.keys())
                - elsewhere.keys()
                - placed.keys()
            )
        ):
            _LOGGER.info(
                "Showing %s, which no other hub shows any more",
                clients[device_id].info.name,
            )
        self.listing.elsewhere = {
            device_id: placed[device_id] for device_id in elsewhere
        }
        children = {
            device_id: clients[device_id]
            for device_id in keys
            if device_id not in elsewhere
        }
        lists = {
            general: catalog.child_ids(self.device.snapshot, general=general)
            for general in (False, True)
        }
        standing = {coordinator.device_id for coordinator in coordinators.values()}
        pending = {
            device_id: child
            for device_id, child in children.items()
            if device_id not in coordinators
            and device_id not in self.forgotten
            and ((listed := lists[child.general]) is None or device_id in listed)
            and placed.get(device_id, "") not in standing
            and not (
                child.info.kind in LENSED_KINDS
                and async_keeps_coordinator(
                    hass, entry, names.get(device_id, {keys[device_id]})
                )
            )
        }
        pending = self._async_one_each(pending, placed, keys, entries)
        deferred = self._async_deferred(pending, keys, entries)
        added = [
            self._async_adopt(
                child,
                keys[device_id],
                entries[device_id].owner,
                names.get(device_id, {keys[device_id]}),
            )
            for device_id, child in pending.items()
            if device_id not in deferred
        ]
        before = coordinators.keys() - {self.device.info.device_id}
        lost = {
            device_id
            for device_id, coordinator in coordinators.items()
            if coordinator.hub is self
            and (coordinator.dropped or coordinator.async_device_entry() is None)
        }
        gone = [
            coordinator
            for device_id, coordinator in coordinators.items()
            if coordinator.hub is self
            and (
                children.get(device_id) is not coordinator.device
                or coordinator.owner != entries[device_id].owner
                or device_id in lost
            )
        ]
        for coordinator in gone:
            del coordinators[coordinator.device.info.device_id]
        coordinators.update(
            (coordinator.device.info.device_id, coordinator) for coordinator in added
        )
        for coordinator in gone:
            self._async_let_go_gone(coordinator, clients, elsewhere, entries)
        self._async_let_go_dropped(sorted(self._known - clients.keys() - before))
        changed = self._known != clients.keys()
        self._known = frozenset(clients)
        for device_id, coordinator in coordinators.items():
            if coordinator.hub is self:
                placed[device_id] = self._async_place(coordinator, entries[device_id])
        self._async_name_by_address()
        self._async_attach()
        for device_id in sorted(
            (takers | (lost & children.keys())) - coordinators.keys()
        ):
            placed[device_id] = async_place_child(
                hass,
                entry,
                clients[device_id],
                key=keys[device_id],
                link=link_identifier(self.identifier, device_id),
                holder=entries[device_id].holder,
                lookup=entries[device_id].aliases,
                via_device_id=self.device_id,
            ).id
        standing_ids = {
            coordinator.device_id: device_id
            for device_id, coordinator in coordinators.items()
            if coordinator.hub is self
        }
        doubles = {
            device_id: standing_ids[placed_id]
            for device_id in children.keys() - coordinators.keys()
            if (placed_id := placed.get(device_id)) in standing_ids
        }
        self.record.inherited.update(
            keys[device_id]
            for device_id in doubles.keys() - self.listing.doubles.keys()
            if self._async_holds(keys[device_id])
        )
        self.listing.doubles = doubles
        relayed, self.listing.shown = (
            self.listing.shown is not None,
            {
                device_id: placed_id
                for device_id in showing
                if (placed_id := placed.get(device_id))
            },
        )
        for coordinator in added:
            if coordinator.owner is None and relayed:
                # Home Assistant logs the name of a task that does not end in
                # time, so the task is named after the name of the device,
                # which the logs already show, rather than after its
                # identifier, which stays out of them.
                entry.async_create_background_task(
                    hass,
                    coordinator.async_refresh(),
                    f"{DOMAIN} first refresh of {coordinator.name}",
                )
        # A device deleted in Home Assistant loses its coordinator before the
        # client drops it, which changes how many doorbells the hub pairs.
        if added or gone or changed:
            async_dispatcher_send(hass, SIGNAL_NEW_DEVICE.format(entry.entry_id))
        self._async_plan_sweep()
        self._record_products(
            {
                device_id: TapoKasaProductRecord(
                    key=keys[device_id], apart=clients[device_id].general
                )
                for device_id in (elsewhere.keys() | takers) - coordinators.keys()
            }
        )
        await asyncio.gather(*(coordinator.async_shutdown() for coordinator in gone))
        await self.record.async_save()
        if any(coordinator.device.info.device_id in children for coordinator in gone):
            # An entity being added as its coordinator was let go leaves at the
            # next turn of the event loop, where Home Assistant also tells of
            # the moves made while it told of another event.
            for _ in range(2):
                await asyncio.sleep(0)
            await self._async_relay()

    @callback
    def _async_place(
        self, coordinator: TapoKasaCoordinator, entries: TapoKasaProductEntries
    ) -> str:
        """Place the registry device of a child for its owner, and return its id.

        The device is placed for the entry that holds its product among the
        entries given, else for the hub, and linked to the hub.
        """
        device = async_place_child(
            self.hass,
            self.config_entry,
            coordinator.device,
            key=coordinator.identifier,
            link=link_identifier(self.identifier, coordinator.device.info.device_id),
            holder=entries.holder,
            lookup=entries.aliases,
            via_device_id=self.device_id,
        )
        coordinator.async_placed(device)
        return device.id

    @callback
    def _async_name_by_address(self) -> None:
        """Have the cameras and doorbells known by the address the hub lists too.

        A hub may start to list another MAC address for a camera it already
        recorded, which keeps the key it was recorded with. Its device carries
        the address listed as well then, by which it is found once the camera is
        paired again, under an identifier nothing knows and with that address.
        The address of the hub, of another device or of another entry names
        none, nor does one that two devices of the hub share. A product known by
        its link identifier alone keeps that only name.
        """
        registry = dr.async_get(self.hass)
        for device_id, mac in unique_macs(
            {child.info.device_id: child.listed_mac for child in self.device.children},
            taken=keyed_entries(
                self.hass, self.config_entry.entry_id, include_ignore=True
            ),
        ).items():
            if (
                (coordinator := self.coordinators.get(device_id)) is not None
                and coordinator.identifier != coordinator.link
                and (device := coordinator.async_device_entry()) is not None
                and not registry.async_get_devices(identifiers={(DOMAIN, mac)})
            ):
                registry.async_update_device(
                    device.id, new_identifiers=device.identifiers | {(DOMAIN, mac)}
                )

    @callback
    def _async_attach(self) -> None:
        """Put the entities the hub left without a device on that of their product.

        The device may have left the registry with another entry while this
        one was not loaded. An entity a coordinator provides joins the new
        device as it is added; one the hub still waits for joins it here. The
        link identifiers start with the key of the hub, which is no product.
        """
        entities = er.async_get(self.hass)
        for entity in async_entry_entities(self.hass, self.config_entry.entry_id):
            if entity.device_id is None and (
                device_id := next(
                    (
                        coordinator.device_id
                        for coordinator in self.coordinators.values()
                        if coordinator.hub is self
                        and built_on(entity.unique_id, coordinator.identifier)
                    ),
                    None,
                )
            ):
                entities.async_update_entity(entity.entity_id, device_id=device_id)

    @callback
    def _async_one_each(
        self,
        pending: Mapping[str, TapoKasaDevice],
        placed: Mapping[str, str],
        keys: Mapping[str, str],
        entries: Mapping[str, TapoKasaProductEntries],
    ) -> dict[str, TapoKasaDevice]:
        """Return the children to add, one for each product.

        Two device ids name one product when the hub lists it once by its MAC
        address and once under the identifier its own entry knows, as after it
        was paired again: they share a registry device, or the entries that
        claim them before there is any. The first one with the address stands
        for the product, so that no value of it is provided twice, and the
        other one gets its coordinator once the client drops the first. What
        an earlier coordinator provided for the other one leaves at the sweep.
        """
        chosen: dict[str | frozenset[tuple[str, str]], str] = {}
        for device_id in sorted(
            pending,
            key=lambda device_id: (
                (DOMAIN, keys[device_id]) == self.listing.linked(device_id)
            ),
        ):
            chosen.setdefault(
                placed.get(device_id) or entries[device_id].aliases or device_id,
                device_id,
            )
        return {
            device_id: child
            for device_id, child in pending.items()
            if device_id in chosen.values()
        }

    @callback
    def _async_adopt(
        self,
        child: TapoKasaDevice,
        key: str,
        owner: str | None,
        names: Collection[str],
    ) -> TapoKasaCoordinator:
        """Return a new coordinator for a child of the hub.

        The client starts the reads of a child the hub relays for over: what
        it holds of a child whose own entry read it until then dates from
        before that, down to the latest ring, which would ring again.

        An earlier coordinator of a camera or a doorbell, of this setup or of
        another one, may have provided other entities than this one: the hub
        listed it in its other list then, as it may have when no record tells
        how it did, or relayed for it before its own entry took it back. So may
        another hub that gave this one its entities while it failed to connect:
        a restart forgets that gift, which the entities only the other list of
        this hub feeds still tell. The sweep removes those nothing provides any
        more, under each of the names of the product given, as what its own
        entry left when the record of it was lost, and the repair issues of the
        other list go at once.
        """
        if owner is None:
            child.start_over()
        coordinator = TapoKasaCoordinator(
            self.hass, self.config_entry, child, key=key, hub=self, owner=owner
        )
        if moved := child.info.kind in LENSED_KINDS and not any(
            product["key"] == key and product["apart"] is child.general
            for product in self.record.products.values()
        ):
            async_clear_device_issues(self.hass, coordinator.scope)
        self.record.inherited.update(
            name
            for name in names
            if self._async_holds(
                name,
                apart=None
                if moved or (coordinator.held and not child.general)
                else child.general,
            )
        )
        return coordinator

    @callback
    def _async_holds(self, key: str, *, apart: bool | None = None) -> bool:
        """Tell whether the entry holds registry entities built on a product key.

        Told whether the hub lists the product apart from its child list, only
        those its other list feeds count: the two lists feed none in common.
        """
        fed = apart_unique_ids({key})
        return any(
            built_on(entity.unique_id, key) and (entity.unique_id in fed) is not apart
            for entity in async_entry_entities(self.hass, self.config_entry.entry_id)
        )

    @callback
    def _async_plan_sweep(self) -> None:
        """Sweep the entities nothing provides at the next turn of the event loop."""
        self.hass.loop.call_soon(async_sweep, self, self.listing)

    @callback
    def _async_let_go_gone(
        self,
        coordinator: TapoKasaCoordinator,
        clients: Mapping[str, TapoKasaDevice],
        elsewhere: Mapping[str, TapoKasaConfigEntry],
        entries: Mapping[str, TapoKasaProductEntries],
    ) -> None:
        """Let a coordinator the relay replaces go, for the first reason that applies.

        A hub that now leaves the device to another hub only gives that hub
        its entities, whatever else changed, so that the device goes to its
        owner through the hub that shows it or its own entry. A device the
        client no longer keeps is let go with the coordinator and its
        entities, which the sweep sorts out. No other coordinator of the hub
        stands for its registry device: a relay adds none for a device one
        stands for already.

        Any other device gets another coordinator, which takes the entities
        over: one whose owner changed goes to its new owner at once, with the
        entries weighed for it, one the client lists another way keeps its
        owner, and one that lost its registry device meanwhile gets it back
        from the relay.
        """
        async_clear_device_issues(self.hass, coordinator.scope)
        coordinator.async_drop()
        device_id = coordinator.device.info.device_id
        if (taker := elsewhere.get(device_id)) is not None:
            for name in product_names(
                coordinator.async_device_entry(), coordinator.identifier
            ):
                async_give_entities(self.hass, name, self.config_entry.entry_id, taker)
            return
        if device_id not in clients:
            _LOGGER.info(
                "Letting %s go, which %s no longer lists", coordinator.name, self.name
            )
            self.record.inherited.add(coordinator.identifier)
            if (device := coordinator.async_device_entry()) is not None:
                self._async_let_go_device(
                    device, lensed=coordinator.device.info.kind in LENSED_KINDS
                )
            return
        if (owner := entries[device_id].owner) == coordinator.owner:
            _LOGGER.info(
                "Setting %s up again, whose device left %s meanwhile"
                if clients[device_id] is coordinator.device
                else "Setting %s up again, which %s now lists another way",
                coordinator.name,
                self.name,
            )
            return
        _LOGGER.info(
            "Taking %s back from its own entry, %s lists it"
            if owner is None
            else "Handing %s to its own entry, %s keeps adding what it lists of it",
            coordinator.name,
            self.name,
        )
        async_place_child(
            self.hass,
            self.config_entry,
            coordinator.device,
            key=coordinator.identifier,
            link=link_identifier(self.identifier, device_id),
            holder=entries[device_id].holder,
            lookup=entries[device_id].aliases,
        )

    @callback
    def _async_let_go_dropped(self, dropped: Collection[str]) -> None:
        """Let go the devices of the ids the client dropped without a coordinator.

        Within one connection the drop of the client is the last word: it
        covers a device placed for this entry while its child was leaving,
        and a link taken without a coordinator. Only the devices linked to
        the hub are let go, and not one another coordinator of the hub stands
        for, as that of a product listed under another identifier since. The
        repair issues of each device id go.
        """
        registry = dr.async_get(self.hass)
        for device_id in dropped:
            for device in registry.async_get_devices(
                identifiers={self.listing.linked(device_id)}
            ):
                if (
                    device.via_device_id == self.device_id
                    and not self._async_stands_for(device)
                ):
                    self._async_let_go_unlisted(device)
            async_clear_device_issues(
                self.hass, entry_scope(self.config_entry.entry_id, device_id)
            )

    @callback
    def _async_let_go_unlisted(self, device: dr.DeviceEntry) -> None:
        """Let go a registry device of the hub that no coordinator stands for.

        The registry tells whether it is one of a sub-GHz device, since the
        record of the hub, which holds its cameras and doorbells, may be lost.
        """
        _LOGGER.info(
            "Letting %s go, which %s no longer lists",
            shown_name(device),
            self.name,
        )
        self._async_let_go_device(
            device, lensed=not async_unpairable(self.hass, device)
        )

    @callback
    def _async_listed_apart(self, device: dr.DeviceEntry) -> bool:
        """Tell whether the hub last listed the product of a device apart.

        The record tells it. One that was lost holds only what the hub listed
        since: the entities of this entry that the list apart alone feeds tell
        it of any other device, disabled or not.
        """
        products = self.record.products
        if recorded := linked_ids(self.identifier, device) & products.keys():
            return any(products[device_id]["apart"] for device_id in recorded)
        fed = apart_unique_ids(product_names(device))
        return any(
            entity.config_entry_id == self.config_entry.entry_id
            and entity.unique_id in fed
            for entity in er.async_entries_for_device(
                er.async_get(self.hass), device.id, include_disabled_entities=True
            )
        )

    @callback
    def _async_let_go_device(self, device: dr.DeviceEntry, *, lensed: bool) -> None:
        """Detach a registry device from the hub, which no longer lists its product.

        The entities of this entry built on the product, found by every name of
        it the device carries, go at the next sweep: to another hub that shows
        the product, else away, except those the own entry of the product may
        take over. A device the hub owns is kept when it is a camera or a
        doorbell, which may live on the network, with its id, area, name,
        labels, identifiers and MAC address, which DHCP discovery offers again;
        any other device the hub owns leaves the registry, with the entities of
        this entry on it. The link to the hub goes from a device kept, and a
        device another entry owns is never removed.
        """
        self.record.inherited |= product_names(device)
        self._async_plan_sweep()
        registry = dr.async_get(self.hass)
        if device.config_entry_id == self.config_entry.entry_id and not lensed:
            registry.async_remove_device(device.id)
        elif device.via_device_id == self.device_id:
            registry.async_update_device(device.id, via_device_id=None)

    @callback
    def _async_stands_for(self, device: dr.DeviceEntry) -> bool:
        """Tell whether a coordinator of the hub stands for a registry device.

        One that has not placed its device yet is known by its key.
        """
        return any(
            coordinator.device_id == device.id
            or (DOMAIN, coordinator.identifier) in device.identifiers
            for coordinator in self.coordinators.values()
        )

    @callback
    def _async_linker(self, device: dr.DeviceEntry) -> TapoKasaConfigEntry | None:
        """Return the other entry of the integration whose root a device is linked to.

        None stands for a device linked to the root of this entry, to no
        device, or to a device that is the root of no entry of the
        integration, which is the hub's to link: a root belongs to its entry
        and carries its key.
        """
        if (
            (linked := async_linking_entry(self.hass, device)) is None
            or (linker := linked[1]).entry_id == self.config_entry.entry_id
            or (DOMAIN, linker.unique_id) not in linked[0].identifiers
        ):
            return None
        return linker

    @callback
    def _async_stand_back(
        self,
        child: TapoKasaDevice,
        device: dr.DeviceEntry,
        linker: TapoKasaConfigEntry,
        *,
        shows: bool,
    ) -> bool:
        """Tell whether the hub leaves a camera or doorbell to the hub it is linked to.

        The device is left to that hub at once while this one keeps a
        coordinator for it: that hub took the link. Without a coordinator,
        this hub takes the link only when it shows the device itself and the
        other hub does not: among the hubs that show a device, the one that
        links it keeps it.
        """
        return (
            child.info.device_id in self.coordinators
            or not shows
            or async_shows(self.hass, linker, device.id)
        )

    @callback
    def _async_deferred(
        self,
        pending: Mapping[str, TapoKasaDevice],
        keys: Mapping[str, str],
        entries: Mapping[str, TapoKasaProductEntries],
    ) -> frozenset[str]:
        """Return the devices to add whose registry device has to wait.

        Only a device that no registry device of any entry stands for counts,
        looked up as its placement does: one that has a registry device, as
        each device a reload sets up again and a camera whose own entry has
        one, grows nothing. At most CHILD_ADOPTIONS of them get one within
        CHILD_ADOPTION_WINDOW, at setup as later, in the order of the child
        list; the others wait until earlier ones leave the window. The wait
        is logged as a warning when it starts and at info level when it ends.
        """
        entry_id, registry = self.config_entry.entry_id, dr.async_get(self.hass)
        new = [
            device_id
            for device_id in pending
            if not registry.async_get_devices(
                identifiers={
                    (DOMAIN, keys[device_id]),
                    self.listing.linked(device_id),
                    *entries[device_id].aliases,
                }
            )
        ]
        deferred: frozenset[str] = frozenset()
        if new:
            adoptions = self.hass.data.setdefault(_ADOPTIONS, {}).setdefault(
                entry_id, deque(maxlen=CHILD_ADOPTIONS)
            )
            now = dt_util.utcnow()
            # The record holds the latest CHILD_ADOPTIONS registrations only,
            # which include every one within the window, since no more are let
            # in.
            room = CHILD_ADOPTIONS - sum(
                when > now - CHILD_ADOPTION_WINDOW for when in adoptions
            )
            adoptions.extend(repeat(now, min(room, len(new))))
            deferred = frozenset(new[room:])
        if deferred and not self._deferring:
            _LOGGER.warning(
                "Devices %s lists wait to be added, since at most %s devices new "
                "to Home Assistant are added within %s hours: they are added as "
                "earlier ones get older",
                self.name,
                CHILD_ADOPTIONS,
                CHILD_ADOPTION_WINDOW // timedelta(hours=1),
            )
        elif self._deferring and not deferred:
            _LOGGER.info("No device %s lists waits to be added any more", self.name)
        self._deferring = bool(deferred)
        return deferred

    @override
    @callback
    def _async_refresh_finished(self) -> None:
        """Let the coordinators of the children follow the refresh of their hub."""
        for coordinator in self.coordinators.values():
            if coordinator.hub is self:
                coordinator.async_follow(self)

    @callback
    def _async_prune_devices(self, *, apart: bool | None) -> None:
        """Let go the registry devices of the hub that it no longer stands for.

        These are the devices of any entry that no coordinator of this entry
        stands for and that carry the link identifier of no device id the
        client keeps: a device whose child the client keeps is left to the
        relay. They are linked to the root of the hub, or still have entities
        a coordinator of this entry provided, as one another hub took while
        this one was not loaded. Told True, only the cameras the hub listed
        apart are let go, and told False, only the others. The repair issues of
        each device let go are deleted. Nothing is let go while the hub places
        nothing.
        """
        if not self._placing:
            return
        entities, registry = er.async_get(self.hass), dr.async_get(self.hass)
        standing = {coordinator.device_id for coordinator in self.coordinators.values()}
        keeping = {
            self.listing.linked(child.info.device_id) for child in self.device.children
        }
        for device in [
            device
            for device in registry.devices
            if device.id not in standing
            and keeping.isdisjoint(device.identifiers)
            and (
                device.via_device_id == self.device_id
                or any(
                    entity.config_entry_id == self.config_entry.entry_id
                    for entity in er.async_entries_for_device(
                        entities, device.id, include_disabled_entities=True
                    )
                )
            )
            and (apart is None or self._async_listed_apart(device) is apart)
        ]:
            self._async_let_go_unlisted(device)
            for device_id in linked_ids(self.identifier, device):
                async_clear_device_issues(
                    self.hass, entry_scope(self.config_entry.entry_id, device_id)
                )
