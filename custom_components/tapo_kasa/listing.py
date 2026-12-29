"""What the hubs list, and which of them shows a product or relays for it.

The listing of a hub is what the entries read of it: the devices its client
keeps with the key each one is known by, those the hub showed at its latest
relay, and those it leaves to another hub or holds back until an earlier
listing of the same product goes. The coordinator of the hub creates it and
writes it at each relay.

The functions of this module ask it of every hub connected in this run, which
makes its listing known from its setup to its unload, never of the runtime data
of an entry, which Home Assistant gives an entry only once it connected and
leaves in place after a failed setup. Two hubs that list one product link it
one at a time, to the one that shows it: a hub shows a camera or a doorbell
while its latest list, read in full, holds it, whether it is within reach or
not, and a hub that has not relayed yet in its setup keeps what it links. A hub
relays for the devices of its child list alone, and only names the cameras it
lists apart.
"""

from collections.abc import Collection, Mapping
from operator import attrgetter
from typing import Final

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_DEVICE_ID
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.util.hass_dict import HassKey

from .client import LENSED_KINDS, TapoKasaDevice, catalog
from .const import APART_MEMBERS, DOMAIN
from .coordinator import (
    TapoKasaConfigEntry,
    async_make_known,
    entry_key,
    listed_in_full,
)
from .identity import link_identifier, mac_identifier, product_key
from .products import STARTING
from .record import TapoKasaRecord


def product_names(device: dr.DeviceEntry | None, *keys: str) -> set[str]:
    """Return the names the unique ids of the entities of a product start with.

    They are the given keys and every name its registry device carries: an own
    entry gives the hub what it told of the product under a name of its own.
    """
    return {
        *keys,
        *(
            name
            for domain, name in (() if device is None else device.identifiers)
            if domain == DOMAIN
        ),
    }


def apart_unique_ids(names: Collection[str]) -> set[str]:
    """Return the unique ids of what only a list apart from the child list feeds.

    They are those of a product, given by the names its unique ids start with.
    """
    return {f"{name}_{value}" for name in names for value in APART_MEMBERS}


class TapoKasaHubListing:
    """What a hub tells of the devices it lists, as the other entries follow it."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: TapoKasaConfigEntry,
        device: TapoKasaDevice,
        *,
        key: str,
        record: TapoKasaRecord,
    ) -> None:
        """Start before the first relay of a setup of the entry of the hub."""
        self.hass = hass
        self.entry = entry
        self.device = device
        self.key = key
        self.record = record
        # The registry devices of the children the hub leaves to another hub
        # that already shows them, by device id.
        self.elsewhere: dict[str, str] = {}
        # The device ids of the children that wait until the hub drops an
        # earlier listing of the same product: each one is a product the hub
        # lists again under a new identifier, while the client still keeps the
        # earlier one.
        self.waiting: frozenset[str] = frozenset()
        # The device ids of the children without coordinator whose product
        # another listing of the hub shows, with the device id of that one.
        self.doubles: dict[str, str] = {}
        # The registry devices of the cameras and doorbells the hub showed at
        # its latest relay, by device id: those whose list that relay read in
        # full and that the list holds, whether the hub gives them a
        # coordinator or not. None before the first relay of this setup.
        self.shown: dict[str, str] | None = None

    def linked(self, device_id: str) -> tuple[str, str]:
        """Return the identifier the registry device of a child has under the hub."""
        return DOMAIN, link_identifier(self.key, device_id)

    def shows(self, child: TapoKasaDevice) -> bool:
        """Tell whether the latest list of a child was read in full and holds it."""
        return listed_in_full(self.device, child)

    def takes_up(self, child: TapoKasaDevice) -> bool:
        """Tell whether the hub shows a child as soon as another hub lets it go.

        The latest relay left the child to that hub, and no list the hub read
        in full since misses the child: the one it has may date from before a
        read that failed, or be gone after several.
        """
        return child.info.device_id in self.elsewhere and (
            (listed := catalog.child_ids(self.device.snapshot, general=child.general))
            is None
            or child.info.device_id in listed
        )

    def lists(self, registry_id: str) -> bool:
        """Tell whether the hub can tell that it lists a camera or a doorbell.

        The latest relay showed it with this registry device, and the latest
        read of its list, which may have come since, got the list in full,
        which holds it.
        """
        return any(
            self.shows(child)
            for child in self.device.children
            if (self.shown or {}).get(child.info.device_id) == registry_id
        )

    def takes(self, registry_id: str) -> bool:
        """Tell whether the hub takes a registry device once another hub lets it go.

        The latest relay left this very device to that hub. The MAC address of
        a child tells less: a hub may list another camera with the one a device
        is known by.
        """
        return any(
            self.takes_up(child)
            for child in self.device.children
            if self.elsewhere.get(child.info.device_id) == registry_id
        )

    @callback
    def async_keys(
        self, kept: Mapping[str, str]
    ) -> tuple[dict[str, str], frozenset[str]]:
        """Return the key of each child of the client, and the children that wait.

        The keys the coordinators of this entry hold are given, by device id.
        The children are taken in list order, the child list first, so that
        among the cameras first seen in one pass that share an address, the
        first one keeps it. A key is claimed for a child by another device id
        of the hub when a coordinator of this entry holds it under that id,
        when the record holds it for that id, when this pass chose it for that
        id before, or when the registry device that carries the link of that
        id, and not that of the child, carries the key too: it may be the
        address the hub lists beside the one that names the product, or that of
        a product this entry has no record of, since its own entry kept the
        device. A key claimed by an id the hub still lists is taken, since the
        two ids are twins, unless the registry device that carries the link of
        the child carries that key too: they are one product then, and the
        child waits. One claimed by an id the client keeps but the latest
        complete list misses, or that only a coordinator still keeps, is the
        same product listed again under a new id, which waits, and so does one
        claimed by an id whose list just came incomplete, was given up after
        refusals in a row or was refused for good, since nothing tells then
        whether the hub still lists that id. A child without a key whose own
        list is in such a state waits likewise for the id that claims its key,
        listed or not: it may be the earlier one of the two. One claimed by an
        id that is gone is free, and the child takes it over. The registry
        gives the key of a child back only for a camera or doorbell the record
        does not hold, whose record was lost.
        """
        registry, children = dr.async_get(self.hass), self.device.children
        clients = {child.info.device_id for child in children}
        listed = {child.info.device_id for child in children if self.shows(child)}
        claims = [
            *(
                (device_id, product["key"])
                for device_id, product in self.record.products.items()
            ),
            *kept.items(),
        ]
        carried = {
            device_id: {
                value
                for device in registry.async_get_devices(
                    identifiers={self.linked(device_id)}
                )
                for domain, value in device.identifiers
                if domain == DOMAIN
            }
            for device_id in clients | self.record.products.keys()
        }
        keys: dict[str, str] = {}
        waiting: set[str] = set()
        for child in sorted(children, key=attrgetter("general")):
            device_id = child.info.device_id
            link = link_identifier(self.key, device_id)
            if child.info.kind not in LENSED_KINDS:
                keys[device_id] = link
                continue
            recorded = (
                kept[device_id]
                if device_id in kept
                else None
                if (product := self.record.products.get(device_id)) is None
                else product["key"]
            )
            others = [
                (other, key, {other, device_id} <= listed)
                for other, key in (
                    *claims,
                    *keys.items(),
                    *(
                        (other, name)
                        for other, names in carried.items()
                        if link not in names
                        for name in names
                    ),
                )
                if other != device_id
            ]
            if (
                key := product_key(
                    link=link,
                    mac=child.listed_mac,
                    recorded=recorded,
                    found=() if recorded is not None else carried[device_id],
                    taken={
                        self.key,
                        *(key for _, key, twins in others if twins),
                    },
                    superseded={
                        key
                        for other, key, twins in others
                        if not twins and (other in clients or other in kept)
                    },
                )
            ) is None:
                waiting.add(device_id)
            else:
                keys[device_id] = key
        return keys, frozenset(waiting)


# Key in the data of Home Assistant of what the hubs connected in this run
# list, by config entry id, through which the entries tell what another hub
# lists and shows. Home Assistant gives an entry no runtime data while it
# connects and leaves that of a failed setup in place, so the listings stand
# for the hubs that hold runtime data of their current setup.
_LISTINGS: Final = HassKey[dict[str, TapoKasaHubListing]](f"{DOMAIN}_listings")


@callback
def async_register_listing(listing: TapoKasaHubListing) -> None:
    """Make what a hub lists known to the other entries of the integration."""
    async_make_known(listing.hass, listing.entry, _LISTINGS, listing)


@callback
def async_listing(hass: HomeAssistant, entry_id: str) -> TapoKasaHubListing | None:
    """Return what the hub of an entry lists, None while it is not connected."""
    return hass.data.get(_LISTINGS, {}).get(entry_id)


@callback
def _async_listings(hass: HomeAssistant) -> Collection[TapoKasaHubListing]:
    """Return what each hub connected in this run lists."""
    return hass.data.get(_LISTINGS, {}).values()


@callback
def async_records(hass: HomeAssistant) -> dict[str, TapoKasaRecord]:
    """Return the record of each hub connected in this run, by config entry id."""
    return {listing.entry.entry_id: listing.record for listing in _async_listings(hass)}


@callback
def async_shows(
    hass: HomeAssistant, hub_entry: TapoKasaConfigEntry, device_id: str
) -> bool:
    """Tell whether a hub shows a camera or doorbell whose device it links.

    This is decided from the lists the hub read in full at its latest relay,
    which keep their state through an outage of the hub, never from the
    reach of the moment nor from its coordinators. A hub that has not
    relayed in its current setup shows what it links while that setup, an
    unload or a reload runs, so that the link survives restarts and
    reloads, and nothing once its setup failed or its entry is disabled,
    which Home Assistant tells before it leaves the setup lock, nor while it
    is not loaded.
    """
    if (
        listing := async_listing(hass, hub_entry.entry_id)
    ) is None or listing.shown is None:
        return (
            hub_entry.disabled_by is None
            and hub_entry.setup_lock.locked()
            and hub_entry.state
            in STARTING | {ConfigEntryState.LOADED, ConfigEntryState.UNLOAD_IN_PROGRESS}
        )
    return device_id in listing.shown.values()


@callback
def async_showing_hub(
    hass: HomeAssistant, hub_entry: TapoKasaConfigEntry, names: Collection[str]
) -> TapoKasaConfigEntry | None:
    """Return another hub that shows the camera or doorbell of some names, or None.

    Its latest list, read in full, holds a device whose MAC address is one of
    the names of the product, or the hub left such a device to another hub,
    which it takes up once that one lets it go: it stands for the product from
    its next relay on.
    """
    return next(
        (
            listing.entry
            for listing in _async_listings(hass)
            if listing.entry.entry_id != hub_entry.entry_id
            and any(
                listing.shows(child) or listing.takes_up(child)
                for child in listing.device.children
                if mac_identifier(child.listed_mac) in names
            )
        ),
        None,
    )


@callback
def async_other_lister(
    hass: HomeAssistant,
    entry_id: str,
    device: dr.DeviceEntry,
    *,
    taking: bool = False,
) -> TapoKasaConfigEntry | None:
    """Return the hub of another entry that lists the product of a device, or None.

    This is decided from the latest lists that hub read in full: out of
    reach, it takes the device over once it answers. With taking, a hub that
    left the device to another one counts as well while its latest list was
    not read in full, as long as nothing tells that it misses the product.
    """
    return next(
        (
            listing.entry
            for listing in _async_listings(hass)
            if listing.entry.entry_id != entry_id
            and (listing.lists(device.id) or (taking and listing.takes(device.id)))
        ),
        None,
    )


@callback
def async_listing_hub(
    hass: HomeAssistant,
    *,
    device_id: str | None = None,
    mac: str | None = None,
    relayed: bool = False,
) -> TapoKasaConfigEntry | None:
    """Return the hub through which a device is also reached, None for none.

    The hub lists the device under its identifier or with its MAC address,
    in its child list or apart from it; with relayed, only in its child
    list, within reach or already owned by the hub, as a hub that relays for
    it. It may also list the device under an identifier the registry device
    of that MAC address is linked by, as one paired again whose own MAC
    address is not the listed one. A hub that connects or failed is not
    known, so it lists nothing, and neither does a hub before its first read
    of its lists.
    """
    registry = dr.async_get(hass)
    carried = {
        identifier
        for device in registry.async_get_devices(
            identifiers=set() if mac is None else {(DOMAIN, mac)}
        )
        for identifier in device.identifiers
    }

    def relays(listing: TapoKasaHubListing, child: TapoKasaDevice) -> bool:
        """Tell whether a hub relays for a child it lists."""
        return not child.general and (
            child.online
            or any(
                device.config_entry_id == listing.entry.entry_id
                for device in registry.async_get_devices(
                    identifiers={listing.linked(child.info.device_id)}
                )
            )
        )

    return next(
        (
            listing.entry
            for listing in _async_listings(hass)
            if any(
                (
                    child.info.device_id == device_id
                    or mac_identifier(child.listed_mac) == mac
                    or listing.linked(child.info.device_id) in carried
                )
                and (not relayed or relays(listing, child))
                for child in listing.device.children
            )
        ),
        None,
    )


@callback
def async_relayed(hass: HomeAssistant, entry: TapoKasaConfigEntry) -> bool:
    """Tell whether a hub relays for the device an entry reaches directly."""
    return (
        async_listing_hub(
            hass,
            device_id=entry.data[CONF_DEVICE_ID],
            mac=entry_key(entry),
            relayed=True,
        )
        is not None
    )
