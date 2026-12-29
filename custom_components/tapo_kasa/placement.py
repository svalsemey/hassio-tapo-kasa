"""Registry devices of the products, each placed for the entry that owns it.

A single helper places every device: it looks the product up in every entry by
the identifiers it knows, then creates it, moves it to its owner or links it to
its hub, writing only what differs, so that a steady state writes nothing. The
device moves between the entries with everything the user set on it: its id,
area, name, labels and the entity ids of its entities.

The setup of an entry places the device reached directly, and the relay of a
hub places those the hub lists, for the hub or for the entry that holds the
product, under the key of the product and the identifier the hub lists it with.
Only the hub writes the link of a device to it. The placement gives a device
its identity as it creates it, and the coordinator of its owner keeps that
identity in step from then on.
"""

from collections.abc import Set as AbstractSet
from contextlib import suppress
from dataclasses import replace
import logging
from typing import Final, TypedDict, Unpack

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.util.hass_dict import HassKey

from .client import TapoKasaDevice, TapoKasaDeviceInfo
from .const import DOMAIN, MANUFACTURER
from .coordinator import TapoKasaConfigEntry, entry_key
from .handover import async_park_entities
from .issues import TapoKasaIssue, async_clear_issue, entry_scope
from .products import async_product_devices, linked_ids, root_aliases, shown_name
from .roots import async_drop_device

_LOGGER = logging.getLogger(__name__)

# Key in the data of Home Assistant of the device ids of a product found more
# than once in the registry, and of a device that could not be moved, each
# warned about once per run.
_DUPLICATES: Final = HassKey[set[frozenset[str]]](f"{DOMAIN}_duplicates")


class TapoKasaLink(TypedDict, total=False):
    """Link of a device to the hub that lists it, which only that hub writes."""

    via_device_id: str | None


class _TapoKasaDeviceChanges(TypedDict, total=False):
    """What a placement writes to a registry device."""

    disabled_by: dr.DeviceEntryDisabler | None
    new_config_entry_id: str
    new_identifiers: set[tuple[str, str]]
    new_connections: set[tuple[str, str]]
    via_device_id: str | None


def build_device_info(
    identifiers: AbstractSet[tuple[str, str]],
    connections: AbstractSet[tuple[str, str]],
    *,
    name: str,
    info: TapoKasaDeviceInfo | None = None,
    **link: Unpack[TapoKasaLink],
) -> DeviceInfo:
    """Return the device information of a product created in the registry.

    The model and versions of the device come only with its identity, when
    it is known: a hub that creates the device of a product for the entry of
    that product names it after the entry, and leaves the rest to the entry.
    The link to a hub comes only when it is given, which leaves the link of a
    device already registered as it is.
    """
    device_info = DeviceInfo(
        identifiers=set(identifiers),
        connections=set(connections),
        manufacturer=MANUFACTURER,
        name=name,
        **link,
    )
    return (
        device_info
        if info is None
        else replace(
            device_info,
            model=info.model,
            hw_version=info.hw_version,
            sw_version=info.sw_version,
        )
    )


@callback
def _async_warn_once(
    hass: HomeAssistant, device_ids: frozenset[str], message: str, *args: object
) -> None:
    """Log a warning about some registry devices, once per run."""
    if device_ids not in (warned := hass.data.setdefault(_DUPLICATES, set())):
        warned.add(device_ids)
        _LOGGER.warning(message, *args)


@callback
def _async_stays(
    hass: HomeAssistant, device: dr.DeviceEntry, lookup: AbstractSet[tuple[str, str]]
) -> bool:
    """Tell whether a device stays with the enabled entry it stands for.

    The device carries the root identifier of its entry, which a placement
    gave it once the entry held the product. Only the lookup of a hub that
    weighed that entry, and gave the product to the hub, takes it out.
    """
    return (
        (owner := hass.config_entries.async_get_entry(device.config_entry_id))
        is not None
        and owner.domain == DOMAIN
        and owner.disabled_by is None
        and owner.unique_id is not None
        and (identifier := (DOMAIN, owner.unique_id)) in device.identifiers
        and identifier not in lookup
    )


@callback
def async_apply_placement(
    hass: HomeAssistant, device: dr.DeviceEntry, changes: _TapoKasaDeviceChanges
) -> dr.DeviceEntry:
    """Write what a placement changes on a registry device, and return the device.

    The entities on the device are parked meanwhile and stay in the registry,
    so that the new owner takes over those it provides as it adds them. The
    coordinator of the entry the device leaves drops its entities first, whose
    entity ids Home Assistant would otherwise refuse to the new owner.

    The repair issue of the memory card, which the coordinator of the owner
    alone raises, goes with a move: the entry the device leaves may have no
    coordinator to clear it, and the new owner raises its own. A collision
    with another device of the target entry is left to the caller.
    """
    if moving := "new_config_entry_id" in changes:
        async_drop_device(hass, device)
    async_park_entities(hass, device, moving=moving, enabling="disabled_by" in changes)
    placed = dr.async_get(hass).async_update_device(device.id, **changes)
    # Only the removal of a device from its entry gives no device back.
    assert placed is not None
    if (
        moving
        and (left := hass.config_entries.async_get_entry(device.config_entry_id))
        is not None
        and (key := left.unique_id) is not None
    ):
        for device_id in (
            *([None] if (DOMAIN, key) in device.identifiers else []),
            *linked_ids(key, device),
        ):
            async_clear_issue(
                hass, TapoKasaIssue.SD_CARD, entry_scope(left.entry_id, device_id)
            )
    return placed


@callback
def async_place_device(
    hass: HomeAssistant,
    entry_id: str,
    *,
    identifiers: AbstractSet[tuple[str, str]],
    connections: AbstractSet[tuple[str, str]],
    name: str,
    info: TapoKasaDeviceInfo | None = None,
    lookup: AbstractSet[tuple[str, str]] = frozenset(),
    **link: Unpack[TapoKasaLink],
) -> dr.DeviceEntry:
    """Return the registry device of a product, owned by an entry.

    The product is looked up in every entry by its identifiers and those of
    the lookup, the device the entry owns first. Found nowhere, it is created
    in the entry, which Home Assistant matches first with a device of the
    entry known the same way, a device the entry deleted or an orphan of the
    integration. Found, it is moved to the entry and given the identifiers,
    connections and link it misses, in a single write of what differs: a
    placement that changes nothing writes nothing and fires no event. The
    name, model and versions of a device found are left to the coordinator of
    its owner. A product found more than once is warned about once.

    A device that stands for another enabled entry of the integration stays
    with it unless the lookup holds the root identifier of that entry: the
    hub then weighed that entry, and gave the product to itself. A move Home
    Assistant refuses, since the entry holds another device known the same
    way, is warned about once and gives the device of the entry, or the
    device found as it is when the entry cannot give one either. Neither
    error is logged, since both carry identifiers.
    """
    registry = dr.async_get(hass)
    device_info = build_device_info(
        identifiers, connections, name=name, info=info, **link
    )
    if not (found := async_product_devices(hass, entry_id, identifiers, lookup)):
        return registry.async_get_or_create_from_info(
            config_entry_id=entry_id, device_info=device_info
        )
    device, target = found[0], hass.config_entries.async_get_known_entry(entry_id)
    if len(found) > 1:
        _async_warn_once(
            hass,
            frozenset(one.id for one in found),
            "%s has %s devices in Home Assistant, %s keeps the one it owns: the "
            "others can be deleted",
            shown_name(device, name),
            len(found),
            target.title,
        )
    changes = _TapoKasaDeviceChanges()
    try:
        if device.config_entry_id != entry_id and not _async_stays(
            hass, device, lookup
        ):
            changes["new_config_entry_id"] = entry_id
        if not identifiers <= device.identifiers:
            changes["new_identifiers"] = device.identifiers | identifiers
        if not connections <= device.connections:
            changes["new_connections"] = device.connections | connections
        if (
            "via_device_id" in link
            and (via := link["via_device_id"]) != device.via_device_id
        ):
            changes["via_device_id"] = via
        return async_apply_placement(hass, device, changes) if changes else device
    except dr.DeviceCollisionError:
        _async_warn_once(
            hass,
            frozenset({device.id}),
            "Could not move %s to %s, which already has a device known the same "
            "way: delete the one no longer used",
            shown_name(device, name),
            target.title,
        )
    with suppress(dr.DeviceInfoError):
        return registry.async_get_or_create_from_info(
            config_entry_id=entry_id, device_info=device_info
        )
    return device


@callback
def async_place_root(
    hass: HomeAssistant,
    entry: TapoKasaConfigEntry,
    info: TapoKasaDeviceInfo,
) -> dr.DeviceEntry:
    """Return the registry device of the device an entry reaches directly.

    It is looked up by the key of the entry and the identifiers under which
    a hub may know it, then created, restored, adopted or moved into the
    entry, with the connection of its MAC address. Its link to a hub is
    never written here, since only that hub writes it. A device created is
    named after the entry, with the identity the device reports.
    """
    key = entry_key(entry)
    return async_place_device(
        hass,
        entry.entry_id,
        identifiers={(DOMAIN, key)},
        connections={(CONNECTION_NETWORK_MAC, key)},
        name=entry.title,
        info=info,
        lookup=root_aliases(hass, entry),
    )


@callback
def async_place_child(
    hass: HomeAssistant,
    hub_entry: TapoKasaConfigEntry,
    child: TapoKasaDevice,
    *,
    key: str,
    link: str,
    holder: TapoKasaConfigEntry | None,
    lookup: AbstractSet[tuple[str, str]],
    **via: Unpack[TapoKasaLink],
) -> dr.DeviceEntry:
    """Return the registry device of a device a hub lists, placed for its owner.

    The device carries the key of the product and its link identifier, and
    the connection of its MAC address when the key is that address. The hub
    owns it, with the identity the hub lists, unless another entry holds the
    product: the device then carries the root identifier of that entry as
    well, and a device created for it is named after it, its identity left
    to that entry.
    """
    identifiers = {(DOMAIN, key), (DOMAIN, link)}
    connections: set[tuple[str, str]] = (
        set() if key == link else {(CONNECTION_NETWORK_MAC, key)}
    )
    if holder is None:
        return async_place_device(
            hass,
            hub_entry.entry_id,
            identifiers=identifiers,
            connections=connections,
            name=child.info.name,
            info=child.info,
            lookup=lookup,
            **via,
        )
    return async_place_device(
        hass,
        holder.entry_id,
        identifiers={*identifiers, (DOMAIN, entry_key(holder))},
        connections=connections,
        name=holder.title,
        lookup=lookup,
        **via,
    )
