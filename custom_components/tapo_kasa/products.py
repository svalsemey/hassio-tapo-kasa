"""Config entries and registry devices that stand for a product.

A product is one device in Home Assistant, however it is reached. A product
with an entry of its own is known by its MAC address; a camera or a doorbell a
hub lists is known by the address the hub lists it with when that address tells
it apart from any other, and any other product a hub lists, and a camera whose
address tells nothing apart, by the hub and the identifier the hub lists it
under.

The entry of the product itself takes the device once it has connected and
keeps it while it is enabled, whether it reaches the product or not; before
that, and while the entry is disabled, the device belongs to the hub that lists
it. A camera or a doorbell that a hub relays in its child list is the one
exception: it goes to the hub while the setup of its own entry cannot reach it,
and back once that entry connects.

The functions of this module find these entries and devices, and write nothing.
They read the config entries and the device registry of Home Assistant alone,
never what a connected entry holds in memory.
"""

from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from typing import Final

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_DEVICE_ID
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr

from .client import HUB_KINDS, TapoKasaDevice
from .const import CONF_KIND, DOMAIN
from .coordinator import TapoKasaConfigEntry
from .identity import link_identifier, linked_device_id, links

# Name the logs give a registry device that has none.
_UNNAMED: Final = "a device without a name"

# States of an entry that cannot reach its device, whose camera or doorbell a
# hub that relays for it shows in its place.
UNABLE: Final = frozenset({ConfigEntryState.SETUP_RETRY, ConfigEntryState.SETUP_ERROR})

# States of an entry that has not connected in its current setup: being set
# up, or not loaded, as before its setup starts.
STARTING: Final = frozenset(
    {ConfigEntryState.SETUP_IN_PROGRESS, ConfigEntryState.NOT_LOADED}
)


def shown_name(device_entry: dr.AnyDeviceEntry | None, default: str = _UNNAMED) -> str:
    """Return the name a registry device shows, the default without any.

    A name the user gave the device comes first, as on its page, then the
    name the registry keeps for it.
    """
    return (
        default
        if device_entry is None
        else device_entry.name_by_user or device_entry.name or default
    )


def linked_ids(hub_key: str, device: dr.DeviceEntry) -> set[str]:
    """Return the identifiers a hub lists the products of a registry device under.

    They are read from the link identifiers under that hub the device
    carries.
    """
    return {
        device_id
        for domain, value in device.identifiers
        if domain == DOMAIN
        and (device_id := linked_device_id(hub_key, value)) is not None
    }


def listed_under(device: dr.DeviceEntry, device_id: str) -> bool:
    """Tell whether a hub lists the product of a registry device under an identifier.

    The device carries the link identifier that hub gave it, known to Home
    Assistant or not: the identifier is the one of the product, whichever hub
    lists it.
    """
    return any(
        domain == DOMAIN and links(value, device_id)
        for domain, value in device.identifiers
    )


@callback
def async_product_devices(
    hass: HomeAssistant,
    entry_id: str,
    identifiers: AbstractSet[tuple[str, str]],
    lookup: AbstractSet[tuple[str, str]] = frozenset(),
) -> list[dr.DeviceEntry]:
    """Return the registry devices of any entry known by one of some identifiers.

    The device the entry owns comes first, then the one that carries the root
    identifier of the entry, on which its entities are built, then one that
    carries an identifier of the product before one that only the lookup finds,
    then the oldest. Home Assistant refuses the identifiers of a device to
    another one of its entry, and nothing else tells apart two devices created
    at the same instant. Connections are never looked at: a device of another
    integration, a router or the TP-Link Smart Home integration, may share the
    MAC address.
    """
    entry = hass.config_entries.async_get_entry(entry_id)
    root = (DOMAIN, None if entry is None else entry.unique_id)
    return sorted(
        dr.async_get(hass).async_get_devices(identifiers={*identifiers, *lookup}),
        key=lambda device: (
            device.config_entry_id != entry_id,
            root not in device.identifiers,
            device.identifiers.isdisjoint(identifiers),
            device.created_at,
        ),
    )


@callback
def async_product_device(
    hass: HomeAssistant,
    entry_id: str,
    identifiers: AbstractSet[tuple[str, str]],
    lookup: AbstractSet[tuple[str, str]] = frozenset(),
) -> dr.DeviceEntry | None:
    """Return the registry device a placement for an entry takes, None for none."""
    return next(iter(async_product_devices(hass, entry_id, identifiers, lookup)), None)


@callback
def _other_entries(
    hass: HomeAssistant, entry_id: str, *, include_ignore: bool = False
) -> list[TapoKasaConfigEntry]:
    """Return the other entries of the integration, ignored ones only when asked."""
    return [
        other
        for other in hass.config_entries.async_entries(
            DOMAIN, include_ignore=include_ignore
        )
        if other.entry_id != entry_id
    ]


@callback
def keyed_entries(
    hass: HomeAssistant, entry_id: str, *, include_ignore: bool = False
) -> dict[str, TapoKasaConfigEntry]:
    """Return the other entries of the integration by unique id.

    Ignored entries are left out unless asked for. An entry without unique
    id, which only storage edited by hand gives, stands for no device.
    """
    return {
        other.unique_id: other
        for other in _other_entries(hass, entry_id, include_ignore=include_ignore)
        if other.unique_id is not None
    }


@callback
def root_aliases(
    hass: HomeAssistant, entry: TapoKasaConfigEntry
) -> frozenset[tuple[str, str]]:
    """Return the link identifiers under which a hub may know the device of an entry.

    Each one is the key of another entry followed by the identifier the
    device of the entry reported at its login, which a hub lists it under
    when it lists a camera under the identifier the camera reports itself.
    """
    return frozenset(
        (DOMAIN, link_identifier(key, entry.data[CONF_DEVICE_ID]))
        for key in keyed_entries(hass, entry.entry_id)
    )


@callback
def async_linking_entry(
    hass: HomeAssistant, device: dr.DeviceEntry
) -> tuple[dr.DeviceEntry, TapoKasaConfigEntry] | None:
    """Return the device of the integration a device is linked to, and its entry.

    None stands for a device linked to no device, to a device gone, or to a
    device of an entry gone or of another integration.
    """
    if (
        device.via_device_id is None
        or (
            via := dr.async_get(hass).async_get(
                device.via_device_id, include_child_devices=False
            )
        )
        is None
        or (linker := hass.config_entries.async_get_entry(via.config_entry_id)) is None
        or linker.domain != DOMAIN
    ):
        return None
    return via, linker


@callback
def async_standing_entry(
    hass: HomeAssistant, entry_id: str, device: dr.DeviceEntry
) -> TapoKasaConfigEntry | None:
    """Return the other entry a device stands for, an enabled one first, None for none.

    The device carries the key of that entry, or an identifier under which a
    hub lists the device of that entry. The entry whose id is given, which
    Home Assistant may know no more, is left out, and so is that of a hub:
    no hub lists another one, so the device of a hub stands for the entry that
    owns it alone, even once the hub was removed and added again.
    """
    return min(
        (
            other
            for key, other in keyed_entries(hass, entry_id).items()
            if other.data[CONF_KIND] not in HUB_KINDS
            and (
                (DOMAIN, key) in device.identifiers
                or listed_under(device, other.data[CONF_DEVICE_ID])
            )
        ),
        key=lambda other: other.disabled_by is not None,
        default=None,
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class TapoKasaProductEntries:
    """Entries of the integration that stand for a product a hub lists."""

    # Entry that owns the device of the product in place of the hub, None
    # while the hub owns it.
    holder: TapoKasaConfigEntry | None = None
    # Other identifiers under which the device of the product may be known: the
    # root ones of every entry that stands for the product, disabled ones
    # included.
    aliases: frozenset[tuple[str, str]] = frozenset()

    @property
    def owner(self) -> str | None:
        """Return the id of the entry owning the device, None while the hub owns it."""
        return None if self.holder is None else self.holder.entry_id


# Entries of a product no other entry stands for.
NO_ENTRIES: Final = TapoKasaProductEntries()


@callback
def async_claiming_entries(
    hass: HomeAssistant,
    hub_entry: TapoKasaConfigEntry,
    *,
    device_id: str,
    key: str,
    link: str,
    include_ignore: bool = False,
) -> dict[str, TapoKasaConfigEntry]:
    """Return the other entries that stand for a product a hub lists, by unique id.

    An entry is linked to the product when the registry device of the
    product carries the root identifier of the entry, which a placement
    gave it once the entry held the product: the link outlives a change of
    the data of the entry or of the key of the product, so the hub and the
    entry always agree on the owner. Then come the entries whose device
    reported the identifier the hub lists the product under, then the one
    whose unique id is the key of the product. Ignored entries, which have
    no data, stand for the product by their unique id alone, and only when
    asked for.
    """
    keyed = keyed_entries(hass, hub_entry.entry_id, include_ignore=include_ignore)
    carried = {
        identifier
        for device in dr.async_get(hass).async_get_devices(
            identifiers={(DOMAIN, key), (DOMAIN, link)}
        )
        for identifier in device.identifiers
    }
    return {
        unique_id: keyed[unique_id]
        for unique_id in dict.fromkeys(
            (
                *(unique_id for unique_id in keyed if (DOMAIN, unique_id) in carried),
                *(
                    unique_id
                    for unique_id, other in keyed.items()
                    if other.data.get(CONF_DEVICE_ID) == device_id
                ),
                *(keyed.keys() & {key}),
            )
        )
    }


@callback
def async_product_entries(
    hass: HomeAssistant,
    hub_entry: TapoKasaConfigEntry,
    child: TapoKasaDevice,
    *,
    key: str,
    link: str,
) -> TapoKasaProductEntries:
    """Return the entries that stand for a camera or a doorbell a hub lists.

    The entries that claim the product, in their order, name its device, and
    the first of them that is not disabled may hold it. That entry takes the
    device once it has connected and keeps it from then on, whatever its
    state: while it owns none, it holds the product only once it is loaded,
    as when its device left the registry meanwhile.

    A camera of the child list goes back to the hub, which relays for it
    within reach, while the entry that owns its device cannot reach it, in
    setup retry or setup error. The hub then keeps it, out of reach as well,
    until that entry connects. No other entry is tried when the first one
    does not hold the product.
    """
    candidates = async_claiming_entries(
        hass, hub_entry, device_id=child.info.device_id, key=key, link=link
    )
    aliases = frozenset((DOMAIN, value) for value in candidates)
    holder = next(
        (other for other in candidates.values() if other.disabled_by is None), None
    )
    if holder is not None and (
        not child.general and child.online and holder.state in UNABLE
        if dr.async_get(hass).async_get_devices(
            identifiers={(DOMAIN, key), (DOMAIN, link), *aliases},
            config_entry_id=holder.entry_id,
        )
        else holder.state is not ConfigEntryState.LOADED
    ):
        holder = None
    return TapoKasaProductEntries(holder=holder, aliases=aliases)


@dataclass(frozen=True, slots=True, kw_only=True)
class TapoKasaHeldProducts:
    """Products the other entries of the integration stand for, as a hub may list them.

    Each entry stands for its product by the MAC address identifier that is
    its unique id, and by the identifier its device reported at login, which
    the entry keeps in its data.
    """

    macs: frozenset[str] = frozenset()
    device_ids: frozenset[str] = frozenset()
    # Entry ids of the enabled entries in setup retry or setup error, whose
    # camera or doorbell a hub may relay instead.
    unable: frozenset[str] = frozenset()
    # Entry ids of the enabled entries not connected yet in their current
    # setup, which take the camera or doorbell a hub lists once they are.
    # They are left out of the comparison: an entry that starts or unloads
    # changes nothing for a hub, only one that ends its setup does.
    starting: frozenset[str] = field(default=frozenset(), compare=False)


@callback
def async_held_products(
    hass: HomeAssistant, entry: TapoKasaConfigEntry
) -> TapoKasaHeldProducts:
    """Return the products other entries stand for.

    An entry of the integration stands for the product it was created for,
    whatever its state: set up, waiting for its setup or failed. A disabled
    entry and an ignored one stand for nothing here. The entries that failed
    their setup are told apart, since a hub relays for their camera or
    doorbell in their place, and so are those that did not connect yet, which
    take it once they do.
    """
    others = [
        other
        for other in _other_entries(hass, entry.entry_id)
        if other.disabled_by is None
    ]
    return TapoKasaHeldProducts(
        # The config flow gives every entry it creates a unique id: the
        # filter only narrows the type Home Assistant gives the member.
        macs=frozenset(filter(None, (other.unique_id for other in others))),
        device_ids=frozenset(other.data[CONF_DEVICE_ID] for other in others),
        unable=frozenset(other.entry_id for other in others if other.state in UNABLE),
        starting=frozenset(
            other.entry_id for other in others if other.state in STARTING
        ),
    )
