"""Registry entities of a product as the product changes hands.

No entity leaves the registry as its device changes hands, since the helpers of
the user that follow one, such as a switch shown as a light, delete themselves
with it: the new owner takes over the entities it provides as it adds them,
whatever name of the product their unique ids start with, those only the own
entry of a camera provides stay with that entry, unavailable, or disabled with
it, while the hub relays for the camera, and those nothing provides any more
are removed by a sweep once the new owner was read.

Home Assistant would remove the entities of the entry a device leaves, and
reload the entries of those a disabled device keeps so once it is enabled. It
leaves alone an entity of no entry, so the entities it would touch are parked
while their device is written: each stands for no entry until the next turn of
the event loop, then goes back to its own, or to the one that was given it
meanwhile. An entity a write parks still counts among those of its entry.
"""

from collections.abc import Collection
from typing import Final

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN, SIGNAL_INHERITED, UNPAIR
from .coordinator import TapoKasaConfigEntry, TapoKasaCoordinator
from .identity import built_on
from .listing import apart_unique_ids, product_names
from .products import listed_under
from .record import TapoKasaRecord, async_inherited

# Key in the data of Home Assistant of the entities that stand for no entry
# while their device is written, by entity id, with the id of the entry each of
# them goes back to at the next turn of the event loop.
_PARKED: Final = HassKey[dict[str, str]](f"{DOMAIN}_parked")


@callback
def _async_give_back(hass: HomeAssistant, entity_id: str, owner: str) -> None:
    """Give an entity of no entry to its own one, with which it goes once removed."""
    entities = er.async_get(hass)
    if hass.config_entries.async_get_entry(owner) is None:
        entities.async_remove(entity_id)
    else:
        entities.async_update_entity(entity_id, config_entry_id=owner)


@callback
def async_free_entities(hass: HomeAssistant, device: dr.DeviceEntry) -> None:
    """Take the entities a disabled device keeps so for other entries off it.

    Home Assistant removes the entities of the entry with a device it
    deletes, and enables those of any other entry the device kept disabled,
    which it takes off it: it would then reload that entry, a hub with every
    device paired with it, for entities the hub sorts out by itself. It
    reloads nothing for an entity of no entry, so each one stands for none
    while it leaves the device.
    """
    entities = er.async_get(hass)
    for entity in er.async_entries_for_device(
        entities, device.id, include_disabled_entities=True
    ):
        if (
            entity.platform == DOMAIN
            and entity.disabled_by is er.RegistryEntryDisabler.DEVICE
            and (owner := entity.config_entry_id) not in (None, device.config_entry_id)
        ):
            entities.async_update_entity(
                entity.entity_id, config_entry_id=None, device_id=None
            )
            _async_give_back(hass, entity.entity_id, owner)


@callback
def async_entry_entities(hass: HomeAssistant, entry_id: str) -> list[er.RegistryEntry]:
    """Return the registry entities of an entry, those a placement parks included."""
    entities = er.async_get(hass)
    return [
        *er.async_entries_for_config_entry(entities, entry_id),
        *(
            entity
            for entity_id, owner in hass.data.get(_PARKED, {}).items()
            if owner == entry_id
            and (entity := entities.async_get(entity_id)) is not None
            and entity.config_entry_id is None
        ),
    ]


@callback
def async_unpairable(hass: HomeAssistant, device: dr.DeviceEntry) -> bool:
    """Tell a sub-GHz device from a camera or a doorbell, by its unpair button.

    The hub gives that button to every sub-GHz device it lists as it adds the
    device, and the registry keeps it, enabled or not, without the record of
    the hub and before the hub is connected.
    """
    return any(
        er.async_get(hass).async_get_entity_id(
            Platform.BUTTON, DOMAIN, f"{name}_{UNPAIR}"
        )
        for name in product_names(device)
    )


@callback
def async_park_entities(
    hass: HomeAssistant, device: dr.DeviceEntry, *, moving: bool, enabling: bool
) -> None:
    """Park the entities of a device about to move to another entry or be enabled.

    Home Assistant removes from the registry the entities of the entry a device
    leaves, which has the helpers of the user that follow one, such as a switch
    shown as a light, delete themselves. It also reloads the entry of every
    entity the device kept disabled once the device is enabled. It does neither
    to an entity of no entry: those of the integration stand for none until the
    next turn of the event loop, and stay with their own entry on the device,
    whether the write succeeds or not, unless they are given to another one
    meanwhile. Those of an entry being removed go with it, whether Home
    Assistant knows it no more as the device is written or as they are given
    back.
    """
    entities, owners = er.async_get(hass), hass.data.setdefault(_PARKED, {})
    parked = {
        entity.entity_id: entity.config_entry_id
        for entity in er.async_entries_for_device(
            entities, device.id, include_disabled_entities=True
        )
        if (moving or enabling)
        and entity.platform == DOMAIN
        and entity.config_entry_id is not None
        and hass.config_entries.async_get_entry(entity.config_entry_id) is not None
        and (
            entity.disabled_by is er.RegistryEntryDisabler.DEVICE
            or (moving and entity.config_entry_id == device.config_entry_id)
        )
    }
    owners.update(parked)
    for entity_id in parked:
        entities.async_update_entity(entity_id, config_entry_id=None)

    @callback
    def give_back() -> None:
        """Give the entities to the entries they go to, unless another has them."""
        for entity_id in parked:
            if (
                (owner := owners.pop(entity_id, None)) is not None
                and (current := entities.async_get(entity_id)) is not None
                and current.config_entry_id is None
            ):
                _async_give_back(hass, entity_id, owner)

    # Home Assistant tells of a write made while it tells of another event once
    # it is done with that event, but always before the next turn of the event
    # loop.
    hass.loop.call_soon(give_back)


@callback
def async_remove_entities(
    hass: HomeAssistant,
    entry: TapoKasaConfigEntry,
    keys: Collection[str],
    *,
    spared: Collection[str] = (),
) -> None:
    """Remove the registry entities of an entry built on some product keys.

    They are found by the key their unique id starts with, wherever they are
    attached, since Home Assistant detaches the entities of other entries from
    a device it removes. Those whose unique ids are spared stay.
    """
    entities = er.async_get(hass)
    for entity in async_entry_entities(hass, entry.entry_id):
        if (
            any(built_on(entity.unique_id, key) for key in keys)
            and entity.unique_id not in spared
        ):
            entities.async_remove(entity.entity_id)


@callback
def async_claim(coordinator: TapoKasaCoordinator, domain: str, unique_id: str) -> None:
    """Give an entity about to be added the registry entry it had until then.

    A value of a product keeps its registry entry whichever entry provides it.
    Its unique id starts with the key of the product in that entry, though, and
    the names of a product may differ: a hub knows a camera whose listed
    address tells nothing apart by its link identifier, which the own entry of
    the camera knows by its address. The registry entry found under another
    name the registry device carries takes the unique id then.

    The one in use comes first, under the unique id itself, then under another
    name: it holds what the user set last. A removed one comes back with its
    settings when there is none, as after the hub let the product go or left
    with its entry, under the unique id first as well. The entity id of a
    removed one has to be free: Home Assistant would otherwise give the entity
    another one, for good.
    """
    hass = coordinator.hass
    entities = er.async_get(hass)
    removed = entities.deleted_entities

    def live(known: str) -> str | None:
        """Return the entity id of the entity in use under a unique id."""
        return entities.async_get_entity_id(domain, DOMAIN, known)

    def restorable(known: str) -> bool:
        """Tell whether a removed entity comes back under its entity id."""
        return (
            (gone := removed.get((domain, DOMAIN, known))) is not None
            and not entities.async_is_registered(gone.entity_id)
            and hass.states.async_available(gone.entity_id)
        )

    def restored(known: str) -> str | None:
        """Put a removed entity back, and return its entity id if it comes back."""
        return (
            entities.async_get_or_create(
                domain, DOMAIN, known, config_entry=coordinator.config_entry
            ).entity_id
            if restorable(known)
            else None
        )

    if (device := coordinator.async_device_entry()) is None or live(unique_id):
        return
    value = unique_id.removeprefix(coordinator.identifier)
    names = [f"{name}{value}" for name in sorted(product_names(device))]
    if (entity_id := next(filter(None, map(live, names)), None)) is None and (
        restorable(unique_id)
        or (entity_id := next(filter(None, map(restored, names)), None)) is None
    ):
        return
    entities.async_update_entity(entity_id, new_unique_id=unique_id)


@callback
def async_give_entities(
    hass: HomeAssistant,
    key: str,
    entry_id: str,
    hub_entry: TapoKasaConfigEntry,
) -> None:
    """Give a hub the registry entities of an entry built on the key of a product.

    The hub takes those it provides over as it adds them, and removes the
    others once it read the device, in its next setup when it is not
    connected or never gets that far in this one.
    """
    given = [
        entity
        for entity in async_entry_entities(hass, entry_id)
        if built_on(entity.unique_id, key)
    ]
    if given:
        async_inherited(hass, hub_entry.entry_id).add(key)
        # The sweep records the key, for Home Assistant may restart before the
        # next relay of the hub.
        async_dispatcher_send(hass, SIGNAL_INHERITED.format(hub_entry.entry_id))
    for entity in given:
        if entity.config_entry_id is None:
            hass.data[_PARKED][entity.entity_id] = hub_entry.entry_id
        else:
            er.async_get(hass).async_update_entity(
                entity.entity_id, config_entry_id=hub_entry.entry_id
            )


@callback
def async_inherit(
    hass: HomeAssistant, device: dr.DeviceEntry, entry_id: str, record: TapoKasaRecord
) -> None:
    """Give a hub the entities a removed entry provided for a device it relays for.

    Home Assistant removes the entities of an entry with the entry, and the
    helpers of the user that follow one delete themselves then. The hub
    provides many of them itself. For a product it lists apart from its child
    list, it only provides what that list feeds, which the own entry of the
    product never does: the entities of an entry that has none of these go
    with the entry, while those of another hub that lists the product apart as
    well are given. The record of the hub tells how it lists the product, since
    the hub has no coordinator for it while a relay replaces the one it had: a
    product the record does not hold, as one that was lost, may be one the hub
    relays for.
    """
    names = product_names(device)
    apart = [
        product["apart"]
        for device_id, product in record.products.items()
        if listed_under(device, device_id)
    ]
    if (
        apart
        and all(apart)
        and apart_unique_ids(names).isdisjoint(
            entity.unique_id for entity in async_entry_entities(hass, entry_id)
        )
    ):
        return
    for name in names:
        async_give_entities(hass, name, entry_id, record.entry)
