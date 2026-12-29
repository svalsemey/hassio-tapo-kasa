"""Coordinators of the devices the connected entries reach directly.

An entry learns what another one keeps through the roots, the coordinators of
the devices reached directly that the entries connected in this run make known,
never through the runtime data of that entry, which Home Assistant gives an
entry only once it connected and leaves in place after a failed setup.

A root leads to the coordinators of the devices paired with it, and so to the
one that stands for a registry device in the entry that owns it: that one drops
its entities as the device goes to another entry, and a hub gives a product no
coordinator while another hub still keeps one for it, so that no value of a
product is provided twice.
"""

from collections.abc import Collection
from typing import Final

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN
from .coordinator import TapoKasaConfigEntry, TapoKasaCoordinator, async_make_known
from .products import shown_name

# Key in the data of Home Assistant of the roots, by config entry id: the
# coordinator of the device reached directly of every entry of the
# integration connected in this run, through which an entry finds the
# coordinators another one keeps. Home Assistant gives an entry no runtime
# data while it connects and leaves that of a failed setup in place, so the
# roots stand for the entries that hold runtime data of their current setup.
_ROOTS: Final = HassKey[dict[str, TapoKasaCoordinator]](f"{DOMAIN}_roots")


@callback
def async_register_root(root: TapoKasaCoordinator) -> None:
    """Make the coordinator of a root known to the other entries of the integration."""
    async_make_known(root.hass, root.config_entry, _ROOTS, root)


@callback
def async_root(hass: HomeAssistant, entry_id: str) -> TapoKasaCoordinator | None:
    """Return the root coordinator of an entry, None while it is not connected."""
    return hass.data.get(_ROOTS, {}).get(entry_id)


@callback
def async_standing_coordinator(
    hass: HomeAssistant, device: dr.DeviceEntry
) -> TapoKasaCoordinator | None:
    """Return the coordinator that stands for a device in the entry that owns it."""
    return next(
        (
            coordinator
            for root in filter(None, [async_root(hass, device.config_entry_id)])
            for coordinator in root.coordinators.values()
            if coordinator.device_id == device.id
        ),
        None,
    )


@callback
def async_drop_device(hass: HomeAssistant, device: dr.DeviceEntry) -> None:
    """Have the entry that owns a device drop the entities it provides on it."""
    if (coordinator := async_standing_coordinator(hass, device)) is not None:
        coordinator.async_drop()


@callback
def async_keeps_coordinator(
    hass: HomeAssistant, hub_entry: TapoKasaConfigEntry, names: Collection[str]
) -> bool:
    """Tell whether another hub keeps the coordinator of a product of some names.

    An entry that connects has no coordinator to keep, and one that failed
    or unloaded keeps none: a root is known from its connection to the end
    of the unload of its entry, which removed its entities.
    """
    return any(
        coordinator.hub is not None and coordinator.identifier in names
        for entry_id, root in hass.data.get(_ROOTS, {}).items()
        if entry_id != hub_entry.entry_id
        for coordinator in root.coordinators.values()
    )


@callback
def hub_name(hass: HomeAssistant, hub_entry: TapoKasaConfigEntry) -> str:
    """Return the name a hub shows, for the texts that name it."""
    return shown_name(
        None
        if (root := async_root(hass, hub_entry.entry_id)) is None
        else root.async_device_entry(),
        hub_entry.title,
    )
