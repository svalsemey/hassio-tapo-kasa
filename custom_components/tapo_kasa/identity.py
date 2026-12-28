"""Identity of the products of Tapo / Kasa in the registries.

A product keeps one identity, whichever config entry reaches it: the entry of
the product itself, or the entry of a hub that lists it. That identity is the
identifier of its registry device and the base of the unique id of each of
its entities. A product with an entry of its own is known by the unique id
of that entry, its MAC address. A camera or a doorbell a hub lists is known
by the MAC address of the list entry the hub lists it with when that address
tells it apart; any other product a hub lists, and a camera whose address
tells nothing apart, is known by the MAC address of the hub followed by the
identifier the hub lists it under, its link identifier, which is distinct for
each pair of a hub and a product.

The address is the one of the list entry, never the one an identity read of
the product reports. A hub relays the identity reads of a camera of its child
list, and the identity they bring replaces the one the list gave: should the
two ever differ, a key read from the renewed identity would change under the
entities of the product, while the list entry stays what the hub recorded
when it paired the product.

Some addresses tell nothing apart, and are refused: the all-zero and the
broadcast addresses, which firmware reports for a device whose address it
does not know, the address of the hub itself, which a firmware may report for
a camera it lists, and an address two products a hub lists at once share.
Each of them would merge two products into one device, or give a product the
identity of its hub. A product whose address is refused keeps its link
identifier.

The functions are pure and import nothing from Home Assistant beyond the
formatting of a MAC address, so that they are tested alone.
"""

from collections import Counter
from collections.abc import Collection, Mapping
import re
from typing import Final

from homeassistant.helpers.device_registry import format_mac

# Form of a MAC address identifier that names a network interface: six pairs
# of lower case hexadecimal digits separated by colons.
_MAC: Final = re.compile(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}")

# Addresses some firmware reports for a device whose address it does not know.
_NO_MAC: Final = frozenset({"00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff"})


def mac_identifier(mac: str) -> str:
    """Return a MAC address in the form Home Assistant identifies devices by.

    Devices write an address with dashes, with colons or without separator,
    in either case, depending on the answer it appears in. Every identifier
    built from an address takes it in lower case with colons, so that one
    address always gives one identifier: the unique id of an entry, the
    connection of a registry device and the unique id of an entity whose
    member is a device known by its address. A text that is no address is
    returned as it is.
    """
    return format_mac(mac)


def accepted_mac(mac: str, *, taken: Collection[str]) -> str:
    """Return the identifier of a MAC address that tells a product apart, else empty.

    The address is refused when it is no address once formatted, when it is
    the all-zero or the broadcast address, and when it is one of the
    identifiers taken, such as the address of the hub that lists the product.
    """
    return (
        identifier
        if _MAC.fullmatch(identifier := mac_identifier(mac))
        and identifier not in _NO_MAC
        and identifier not in taken
        else ""
    )


def link_identifier(hub_key: str, device_id: str) -> str:
    """Return the identifier of a product under the hub that lists it.

    It is the key of the hub followed by the identifier the hub lists the
    product under, distinct for each pair of a hub and a product.
    """
    return f"{hub_key}_{device_id}"


def linked_device_id(hub_key: str, identifier: str) -> str | None:
    """Return the identifier a hub lists a product under, from its link identifier.

    None stands for an identifier that is no link identifier under the hub.
    """
    prefix = f"{hub_key}_"
    return identifier.removeprefix(prefix) if identifier.startswith(prefix) else None


def links(identifier: str, device_id: str) -> bool:
    """Tell whether an identifier is the one some hub links a product by.

    The product is given by the identifier that hub lists it under. The hub may
    be one nothing knows any more.
    """
    return identifier.endswith(f"_{device_id}")


def built_on(unique_id: str, value: str) -> bool:
    """Tell whether a unique id is an identifier, or starts with it and a key."""
    return unique_id == value or unique_id.startswith(f"{value}_")


def unique_macs(macs: Mapping[str, str], *, taken: Collection[str]) -> dict[str, str]:
    """Return the addresses that tell one product apart among those a hub lists.

    The mapping gives the MAC address, in any form, of each identifier a hub
    lists. An identifier is kept with its accepted address when no other
    identifier of the mapping gives the same one, in whatever form: an
    address two identifiers share tells neither apart.
    """
    counts = Counter(
        (
            accepted := {
                device_id: accepted_mac(mac, taken=taken)
                for device_id, mac in macs.items()
            }
        ).values()
    )
    return {
        device_id: mac
        for device_id, mac in accepted.items()
        if mac and counts[mac] == 1
    }


def product_key(
    *,
    link: str,
    mac: str,
    recorded: str | None,
    found: Collection[str],
    taken: Collection[str],
    superseded: Collection[str],
) -> str | None:
    """Return the key of a camera or doorbell a hub lists, None while it waits.

    The first rule that applies gives the key. A key recorded for the
    product stays. Without a record, the identifiers of the registry devices that
    carry the link identifier give the key back: the accepted address when
    it is one of them, the link identifier otherwise. Then the accepted
    address, else the link identifier.

    The keys other identifiers of the hub claim decide what the address is
    worth. A key claimed by an identifier the hub still lists is taken: the
    two identifiers are twins, and the product keeps its link identifier,
    unless the registry device that carries this one carries the key taken as
    well: the two identifiers are then one product, shown under the other one,
    and this one waits until the other leaves. A key claimed by an identifier
    the client keeps, but that the latest list misses or that no list read in
    full tells of, is superseded: the same
    product may be listed again under a new identifier, which waits, without
    a key, until the earlier identifier is gone or listed beside it. It
    waits as well when the registry gives that key back, as for a product
    listed again under an identifier it had before: two identifiers of a hub
    never hold one key at once. A key claimed only by an identifier that is
    gone is free, and the product inherits it.
    """
    if recorded is not None:
        return recorded
    if not set(found).isdisjoint(taken):
        return None
    accepted = accepted_mac(mac, taken=taken)
    key = accepted if accepted and (not found or accepted in found) else link
    return None if key in superseded else key
