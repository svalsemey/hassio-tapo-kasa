"""Removal of the entities of a product that nothing provides any more.

The registry entities of a product stay as it changes hands, or as the hub
lists it another way, for its next provider to take over. A sweep of the hub
removes those left once that provider was read. A read the device refused may
still bring its value: the entities that wait for it stay until the client
gives that read up.

A sweep keeps no state of its own: it works from the keys of the products left
to sort out, which the record of the hub holds, and tells what provides each of
them from the coordinators of the moment. The hub plans one after everything
that may change its result: a relay, a change of a config entry, a device let
go, or entities another entry gives it. It runs at the next turn of the event
loop, once the changes made together are complete.
"""

from collections.abc import Collection

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr

from .const import DOMAIN
from .coordinator import TapoKasaCoordinator
from .handover import async_entry_entities, async_give_entities, async_remove_entities
from .identity import built_on, mac_identifier
from .listing import (
    TapoKasaHubListing,
    apart_unique_ids,
    async_showing_hub,
    product_names,
)
from .products import async_product_device, async_standing_entry, linked_ids
from .roots import async_root, async_standing_coordinator


@callback
def _async_has_let_go(
    root: TapoKasaCoordinator,
    listing: TapoKasaHubListing,
    key: str,
    device: dr.DeviceEntry | None,
    device_ids: Collection[str],
) -> bool:
    """Tell whether the hub neither stands for a product nor will any more.

    The product is given by its key, its registry device and the identifiers
    the hub lists it under. One the hub still lists without a coordinator gets
    one from a relay: its MAC address tells it too, under any name of its
    device, as neither the record nor the device names a camera another hub
    gave this one, or one paired again under another identifier, before that
    relay. One whose device is still linked to the hub, which stopped listing
    it while its entry was not loaded, is let go later: another hub that lists
    it takes its entities over first.
    """
    names = product_names(device, key)
    return not (
        any(device_id in root.coordinators for device_id in device_ids)
        or (device is not None and device.via_device_id == root.device_id)
        or any(
            child.info.device_id in device_ids
            or (
                child.info.device_id not in root.coordinators
                and mac_identifier(child.listed_mac) in names
            )
            for child in listing.device.children
        )
    )


@callback
def _async_providers(
    root: TapoKasaCoordinator,
    device: dr.DeviceEntry | None,
    device_ids: Collection[str],
    *,
    let_go: bool,
) -> tuple[TapoKasaCoordinator, ...] | None:
    """Return the coordinators that provide a product, None while it waits for one.

    The product is given by its registry device, the identifiers the hub lists
    it under, and whether the hub let it go. The entry that owns the device
    provides it, this one or the own entry of the product, once it was read,
    together with what the lists of the hub tell. The own entry, disabled or
    out of reach, is waited for when the hub let the product go or lists it
    apart from its child list, since that entry may take over what the hub
    relayed for it until then. So is one whose refreshes fail while the hub has
    the product in its child list: the hub takes the device over as soon as it
    relays it, and provides again what it alone did.
    """
    coordinator = next(
        filter(None, map(root.coordinators.get, sorted(device_ids))), None
    )
    own = (
        None
        if device is None
        else async_standing_entry(root.hass, root.config_entry.entry_id, device)
    )
    if coordinator is None and not let_go:
        return None
    if coordinator is not None and (own is None or not coordinator.device.general):
        provider = (
            None
            if (standing := coordinator.async_device_entry()) is None
            else async_standing_coordinator(root.hass, standing)
        )
        if provider is not None and coordinator.held and provider.failures:
            return None
    elif own is None:
        return ()
    else:
        provider = async_root(root.hass, own.entry_id)
    return (
        None
        if provider is None or not provider.settled
        else (provider,)
        if coordinator is None
        else (provider, coordinator)
    )


@callback
def async_sweep(root: TapoKasaCoordinator, listing: TapoKasaHubListing) -> None:
    """Remove the entities of a product that nothing provides any more.

    The registry entities of a coordinator replaced or let go stay for the next
    one, or for the own entry of the product, to take over. Those left once
    that one was read are values that only the earlier coordinator had, and
    leave, except the ones a read it has not answered yet may still bring: the
    device may refuse a read once. A product the hub let go while another hub
    shows it goes to that one with its entities. What the list of the hub alone
    feeds, which the own entry never provides, leaves with any other product
    the hub let go, whatever that entry does. Nothing leaves before the entry
    is loaded, whose platforms tell what it provides, but what is left to sort
    out is recorded at once: the setup may still fail, and Home Assistant
    restart before the next one.

    Only the entities built on the key itself are looked at: those another
    entry gave under another name of the product are swept under that name.
    """
    hass, entry, record = root.hass, root.config_entry, listing.record
    for key in [*record.inherited] if entry.state is ConfigEntryState.LOADED else ():
        device = async_product_device(hass, entry.entry_id, {(DOMAIN, key)})
        device_ids = {
            device_id
            for device_id, product in record.products.items()
            if product["key"] == key
        } | (set() if device is None else linked_ids(listing.key, device))
        device_ids |= {
            stand_in
            for device_id in device_ids
            if (stand_in := listing.doubles.get(device_id)) is not None
        }
        if let_go := _async_has_let_go(root, listing, key, device, device_ids):
            if (
                taker := async_showing_hub(hass, entry, product_names(device, key))
            ) is not None:
                async_give_entities(hass, key, entry.entry_id, taker)
                record.async_done(key)
                continue
            async_remove_entities(hass, entry, apart_unique_ids({key}))
        providers = _async_providers(root, device, device_ids, let_go=let_go)
        if providers is None:
            continue
        awaited = {
            f"{key}_{value}"
            for provider in providers
            for awaited_by in provider.awaited
            for value in awaited_by()
        }
        provided = {
            unique_id for provider in providers for unique_id in provider.provided
        }
        if not (
            waiting := {
                entity.unique_id
                for entity in async_entry_entities(hass, entry.entry_id)
                if entity.unique_id not in provided
                and any(built_on(entity.unique_id, value) for value in awaited)
            }
        ):
            record.async_done(key)
        async_remove_entities(hass, entry, {key}, spared=provided | waiting)
    if not record.swept:
        # No relay may follow for a while, and a later setup goes on with what
        # the record tells is left to sweep: what another entry gave since the
        # latest relay, and nothing the hub was done with long enough ago.
        entry.async_create_background_task(
            hass, record.async_save(), f"{DOMAIN} record of {root.name}"
        )
