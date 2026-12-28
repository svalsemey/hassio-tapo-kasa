"""Tests for the identity of the Tapo / Kasa products in the registries.

The module is pure: every rule of the accepted address and of the key of a
product a hub lists is checked on its own, and properties check the
addresses that tell products apart on any mapping of addresses.
"""

from typing import Final

from custom_components.tapo_kasa.identity import (
    accepted_mac,
    built_on,
    link_identifier,
    linked_device_id,
    links,
    mac_identifier,
    product_key,
    unique_macs,
)
from hypothesis import given, strategies as st
import pytest

from .strategies import MAC_OCTETS, MAC_SEPARATORS

# Synthetic addresses of a product, of another product and of a hub, in the
# form Home Assistant identifies devices by.
MAC: Final = "00:00:5e:00:53:01"
OTHER_MAC: Final = "00:00:5e:00:53:02"
HUB_MAC: Final = "00:00:5e:00:53:a0"

# Link identifier of the product under the hub, made up.
LINK: Final = f"{HUB_MAC}_{'1A' * 20}"

# Arguments of product_key for a camera no record or registry device knows,
# whose address no other identifier of the hub claims.
UNKNOWN: Final = {
    "link": LINK,
    "mac": MAC,
    "recorded": None,
    "found": (),
    "taken": (HUB_MAC,),
    "superseded": (),
}

# Texts of MAC addresses in any writing, among which some are no address and
# some are refused, so that a mapping often gives one address twice.
ADDRESS_TEXTS: Final = st.sampled_from(
    [
        MAC,
        MAC.upper(),
        MAC.replace(":", "-").upper(),
        MAC.replace(":", ""),
        OTHER_MAC,
        HUB_MAC,
        "00:00:00:00:00:00",
        "FF-FF-FF-FF-FF-FF",
        "garbage",
        "",
    ]
) | st.builds(
    lambda octets, separator: separator.join(f"{octet:02X}" for octet in octets),
    MAC_OCTETS,
    MAC_SEPARATORS,
)


@pytest.mark.parametrize(
    "written",
    [
        pytest.param("00:00:5E:00:53:01", id="upper_case"),
        pytest.param("00-00-5E-00-53-01", id="dashes"),
        pytest.param("00005E005301", id="no_separator"),
        pytest.param("00005e005301", id="no_separator_lower_case"),
        pytest.param(MAC, id="identifier"),
    ],
)
def test_accepted_mac_normalised(written: str) -> None:
    """Test that every writing of an address gives its identifier."""
    assert accepted_mac(written, taken=()) == MAC


@pytest.mark.parametrize(
    "written",
    [
        pytest.param("00:00:00:00:00:00", id="all_zero"),
        pytest.param("000000000000", id="all_zero_bare"),
        pytest.param("FF:FF:FF:FF:FF:FF", id="broadcast"),
        pytest.param("ff-ff-ff-ff-ff-ff", id="broadcast_dashes"),
        pytest.param("00005E00530", id="eleven_digits"),
        pytest.param("00005E0053011", id="thirteen_digits"),
        pytest.param("zz:zz:zz:zz:zz:zz", id="not_hexadecimal"),
        pytest.param("zzzzzzzzzzzz", id="not_hexadecimal_bare"),
        pytest.param("00:00:5e:00:53", id="five_octets"),
        pytest.param("garbage", id="garbage"),
        pytest.param("", id="empty"),
    ],
)
def test_accepted_mac_refused(written: str) -> None:
    """Test that a text that tells no product apart gives nothing."""
    assert accepted_mac(written, taken=()) == ""


def test_accepted_mac_taken() -> None:
    """Test that an address taken gives nothing, in whatever writing it comes."""
    assert accepted_mac(HUB_MAC.upper(), taken={HUB_MAC}) == ""
    assert accepted_mac(MAC, taken={HUB_MAC}) == MAC


@given(MAC_OCTETS, MAC_SEPARATORS, st.booleans())
def test_accepted_mac_is_the_identifier(
    octets: list[int], separator: str, upper: bool
) -> None:
    """Test that an accepted address is the identifier Home Assistant gives it."""
    written = separator.join(f"{octet:02x}" for octet in octets)
    identifier = ":".join(f"{octet:02x}" for octet in octets)

    accepted = accepted_mac(written.upper() if upper else written, taken=())

    assert accepted == (
        "" if len(set(octets)) == 1 and octets[0] in (0, 255) else identifier
    )
    assert accepted in ("", mac_identifier(written))


def test_link_identifier() -> None:
    """Test that a link identifier is the hub key and the listed identifier."""
    assert link_identifier(HUB_MAC, "1A" * 20) == LINK


@pytest.mark.parametrize(
    ("identifier", "device_id"),
    [
        pytest.param(LINK, "1A" * 20, id="link_of_the_hub"),
        pytest.param(f"{OTHER_MAC}_{'1A' * 20}", None, id="link_of_another_hub"),
        pytest.param(HUB_MAC, None, id="key_of_the_hub"),
        pytest.param(MAC, None, id="mac_of_a_product"),
    ],
)
def test_linked_device_id(identifier: str, device_id: str | None) -> None:
    """Test that only a link identifier under the hub names a listed identifier."""
    assert linked_device_id(HUB_MAC, identifier) == device_id


@pytest.mark.parametrize(
    ("identifier", "linked"),
    [
        pytest.param(LINK, True, id="link_of_a_hub"),
        pytest.param(f"{OTHER_MAC}_{'1A' * 20}", True, id="link_of_another_hub"),
        pytest.param(f"{HUB_MAC}_{'1B' * 20}", False, id="link_of_another_product"),
        pytest.param(f"{HUB_MAC}_0{'1A' * 20}", False, id="longer_identifier"),
        pytest.param(MAC, False, id="mac_of_a_product"),
    ],
)
def test_links(identifier: str, linked: bool) -> None:
    """Test that the link identifier under any hub names a listed identifier."""
    assert links(identifier, "1A" * 20) is linked


@pytest.mark.parametrize(
    ("unique_id", "value", "built"),
    [
        pytest.param(MAC, MAC, True, id="alone"),
        pytest.param(f"{MAC}_battery", MAC, True, id="with_a_key"),
        pytest.param(f"{LINK}_battery", LINK, True, id="with_a_key_of_a_link"),
        pytest.param(
            f"{LINK}_battery", f"{HUB_MAC}_{'1B' * 20}", False, id="other_link"
        ),
        pytest.param(f"{LINK}0_battery", LINK, False, id="longer_link"),
        pytest.param(f"{OTHER_MAC}_battery", MAC, False, id="other_mac"),
        pytest.param(MAC, f"{MAC}_battery", False, id="shorter"),
    ],
)
def test_built_on(unique_id: str, value: str, built: bool) -> None:
    """Test that a unique id is built on an identifier only when a key follows it."""
    assert built_on(unique_id, value) is built


@pytest.mark.parametrize(
    ("changes", "key"),
    [
        pytest.param({"recorded": OTHER_MAC}, OTHER_MAC, id="recorded"),
        pytest.param(
            {
                "recorded": LINK,
                "found": (MAC,),
                "taken": (HUB_MAC,),
                "superseded": (MAC,),
            },
            LINK,
            id="recorded_wins_over_everything",
        ),
        pytest.param({"recorded": ""}, "", id="recorded_empty_stays"),
        pytest.param({"found": (LINK, MAC)}, MAC, id="found_with_address"),
        pytest.param({"found": (LINK,)}, LINK, id="found_without_address"),
        pytest.param(
            {"mac": "00:00:00:00:00:00", "found": (LINK, "00:00:00:00:00:00")},
            LINK,
            id="found_with_address_not_accepted",
        ),
        pytest.param(
            {"found": (LINK, MAC), "taken": (HUB_MAC, MAC)},
            None,
            id="found_with_address_taken",
        ),
        pytest.param(
            {"found": (LINK, MAC), "superseded": (MAC,)},
            None,
            id="found_with_address_superseded_waits",
        ),
        pytest.param(
            {"found": (LINK,), "superseded": (MAC,)},
            LINK,
            id="found_without_address_superseded",
        ),
        pytest.param({}, MAC, id="nothing_found_accepted"),
        pytest.param(
            {"mac": MAC.replace(":", "-").upper()}, MAC, id="nothing_found_any_writing"
        ),
        pytest.param({"mac": ""}, LINK, id="nothing_found_no_address"),
        pytest.param({"mac": HUB_MAC}, LINK, id="nothing_found_hub_address"),
        pytest.param(
            {"mac": "FF:FF:FF:FF:FF:FF"}, LINK, id="nothing_found_not_accepted"
        ),
        pytest.param({"taken": (HUB_MAC, MAC)}, LINK, id="twins"),
        pytest.param({"superseded": (MAC,)}, None, id="superseded_waits"),
        pytest.param(
            {"taken": (HUB_MAC, MAC), "superseded": (MAC,)},
            LINK,
            id="taken_and_superseded",
        ),
        pytest.param(
            {"taken": (HUB_MAC,), "superseded": (OTHER_MAC,)},
            MAC,
            id="inherited",
        ),
    ],
)
def test_product_key(changes: dict[str, object], key: str | None) -> None:
    """Test that the first rule that applies gives the key of a product."""
    assert product_key(**(UNKNOWN | changes)) == key


@pytest.mark.parametrize(
    ("macs", "taken", "unique"),
    [
        pytest.param({}, (), {}, id="empty"),
        pytest.param(
            {"a": MAC, "b": OTHER_MAC}, (), {"a": MAC, "b": OTHER_MAC}, id="distinct"
        ),
        pytest.param(
            {"a": MAC.upper(), "b": MAC.replace(":", "-"), "c": OTHER_MAC},
            (),
            {"c": OTHER_MAC},
            id="forms_merged_before_counting",
        ),
        pytest.param({"a": MAC, "b": MAC}, (), {}, id="shared_drops_both"),
        pytest.param(
            {"a": HUB_MAC, "b": MAC}, (HUB_MAC,), {"b": MAC}, id="taken_dropped"
        ),
        pytest.param(
            {"a": "00:00:00:00:00:00", "b": "ff:ff:ff:ff:ff:ff", "c": MAC},
            (),
            {"c": MAC},
            id="no_address_dropped",
        ),
        pytest.param(
            {"a": "garbage", "b": "", "c": "00005E00530", "d": MAC},
            (),
            {"d": MAC},
            id="garbage_dropped",
        ),
        pytest.param(
            {"a": "garbage", "b": "garbage"}, (), {}, id="garbage_shared_dropped"
        ),
    ],
)
def test_unique_macs(
    macs: dict[str, str], taken: tuple[str, ...], unique: dict[str, str]
) -> None:
    """Test that only the addresses that tell one product apart are kept."""
    assert unique_macs(macs, taken=taken) == unique


@given(
    st.dictionaries(st.text(max_size=4), ADDRESS_TEXTS, max_size=8),
    st.sets(st.sampled_from([MAC, OTHER_MAC, HUB_MAC]), max_size=2),
)
def test_unique_macs_tell_products_apart(macs: dict[str, str], taken: set[str]) -> None:
    """Test that no two identifiers share an address kept, and none is refused."""
    unique = unique_macs(macs, taken=taken)

    assert unique.keys() <= macs.keys()
    assert len(set(unique.values())) == len(unique)
    assert all(
        mac and accepted_mac(macs[device_id], taken=taken) == mac
        for device_id, mac in unique.items()
    )
    assert all(
        sum(accepted_mac(other, taken=taken) == mac for other in macs.values()) == 1
        for mac in unique.values()
    )
