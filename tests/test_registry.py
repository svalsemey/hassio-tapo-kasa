"""Tests of the stability of the unique ids and of the registries.

The unique id of an entity joins the key of its product, the key of its
description and, for an entity of a member, the member. Every entry that
provides an entity of a product builds it on the same key: the unique id of
its own entry, its MAC address, for a device reached directly, the MAC address
the hub lists it with for a camera or a doorbell a hub lists, and for any
other device a hub lists, such as a sub-GHz one, the MAC address of the hub
followed by the identifier the hub lists it under. A camera or doorbell whose
address tells nothing apart is known like those. The ledger of every fixture,
its entities and devices as the registries hold them, is kept in a snapshot,
so that a unique id that moves fails a test. It holds every unique id a
fixture can create: the entry has the camera account, which brings the streams
and the detections of a camera, and every device of it is read until no new
entity comes, since a device paired with a hub or on battery sends some reads
only from its first scheduled refresh on and their answers bring entities of
their own. The ledger must not move when the device answers in another order,
speaks another language, is renamed, updated, reached at another address or
written with another MAC form, when a paired device goes out of reach and
back, or when the entry reloads; after the key of its product, no unique id
may carry an address, a name, a network or a MAC address, but the MAC address
of a doorbell paired with a chime. A camera hub that lists cameras apart from
its child list is among the fixtures that go through every change, its list of
those cameras reordered, renamed and written with another MAC form like the
child list. Several entries live side by side: two hubs of one model, two
chimes that share a doorbell, a hub without paired devices.
"""

from base64 import b64decode, b64encode
from collections import Counter
from collections.abc import Callable, Iterator
import copy
from functools import partial
import json
import re
from typing import Any, Final, Protocol

from custom_components.tapo_kasa.client.models import JsonObject
from custom_components.tapo_kasa.const import DOMAIN
from custom_components.tapo_kasa.coordinator import entry_key
from custom_components.tapo_kasa.identity import mac_identifier
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, flush_store
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from syrupy.assertion import SnapshotAssertion

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.device_registry import format_mac
from homeassistant.util import slugify

from .conftest import (
    ENTRY_ID,
    GARDEN_APART,
    GENERAL_HUB,
    STREAM_ACCOUNT,
    advance,
    async_add_own_entry,
    async_set_up_entities,
    encryption_of,
    entry_data,
    fixtures_to_set_up,
    identity,
    product_keys,
    unexpected_warnings,
    wire_of,
)
from .fake_device import (
    CHILD_LIST,
    GENERAL_FIXTURES,
    HUB_FIXTURES,
    FakeDevice,
    fixture_content,
    general_entries,
)
from .wire_passthrough import HOST

# Row of the ledger of an entity: platform, unique id, identifier of its
# device, translation key, device class, category and whether it is enabled
# by default. Row of a device: identifier, identifier of the device it is
# reached through, and whether a MAC address connection identifies it.
type EntityRow = tuple[str, str, str | None, str | None, str | None, str | None, bool]
type DeviceRow = tuple[str, str | None, bool]
type Ledger = tuple[list[EntityRow], list[DeviceRow]]

# Second address and entry of the tests that set up two devices side by side.
OTHER_HOST: Final = "192.0.2.20"
OTHER_ENTRY_ID: Final = "01KTAPOKASATESTENTRY000002"

# Fixtures whose ledger is checked against every change of the device: a
# hub of each dialect, a camera hub that lists cameras apart from its child
# list, a camera with two lenses, a doorbell and a chime.
INVARIANT_FIXTURES: Final = (
    "hub_h100",
    "hub_h200",
    "hub_h500_cameras",
    "camera_c246d",
    "doorbell_d225",
    "chime_d100c",
)

# Members of an identity that hold a name, a firmware version and a MAC
# address.
NAME_MEMBERS: Final = frozenset({"nickname", "device_alias", "alias"})
FIRMWARE_MEMBERS: Final = frozenset({"fw_ver", "sw_ver", "sw_version"})
MAC_MEMBER: Final = "mac"

# Members whose value is encoded in Base64 by the SMART dialect.
ENCODED_MEMBERS: Final = frozenset({"nickname", "ssid"})

# Members of the lists a device answers in an order of its own, the list of
# the cameras a hub lists apart from its child list among them.
ORDERED_LISTS: Final = frozenset(
    {
        "child_device_list",
        "child_component_list",
        "component_list",
        "app_component_list",
        "paired_general_device_list",
    }
)

# Version number of the firmware every device runs after the update.
UPDATED_VERSION: Final = "9.9.9"
VERSION_NUMBER: Final = re.compile(r"^[0-9]+(?:\.[0-9]+)*")

# Groups of fixtures of one model on several firmware or login schemes.
VARIANTS: Final = (
    ("hub_h100", "hub_h100_klap", "hub_h100_tpap", "hub_h100_legacy"),
    ("hub_kh100", "hub_kh100_klap", "hub_kh100_tpap"),
)

# Hubs that pair nothing.
EMPTY_HUBS: Final = ("hub_h100_empty", "hub_h200_empty")

# Chimes that share a paired doorbell, and the doorbell they share.
SHARED_CHIMES: Final = ("chime_d100c", "chime_d100c_shared")
SHARED_DOORBELL: Final = "02-00-00-00-D2-25"


def _objects(value: object) -> Iterator[JsonObject]:
    """Yield every object a JSON value holds, itself included."""
    if isinstance(value, dict):
        yield value
        for item in value.values():
            yield from _objects(item)
    elif isinstance(value, list):
        for item in value:
            yield from _objects(item)


def _decoded(member: str, value: str) -> str:
    """Return the text of a member, decoded when the SMART dialect encodes it."""
    return b64decode(value).decode() if member in ENCODED_MEMBERS else value


def _encoded(member: str, text: str) -> str:
    """Return the value of a member, encoded when the SMART dialect encodes it."""
    return b64encode(text.encode()).decode() if member in ENCODED_MEMBERS else text


def _members(content: JsonObject, members: frozenset[str]) -> set[str]:
    """Return the texts of some members wherever a content holds them."""
    return {
        _decoded(member, value)
        for item in _objects(content)
        for member in members
        if isinstance(value := item.get(member), str) and value
    }


def _rewritten(
    content: JsonObject, members: frozenset[str], change: Callable[[str], str]
) -> JsonObject:
    """Return a content whose members hold changed texts wherever they appear."""
    content = copy.deepcopy(content)
    for item in _objects(content):
        for member in members & item.keys():
            if isinstance(value := item[member], str) and value:
                item[member] = _encoded(member, change(_decoded(member, value)))
    return content


def _replaced(content: JsonObject, changes: dict[str, str]) -> JsonObject:
    """Return a content in which some texts are replaced wherever they appear."""
    text = json.dumps(content)
    for old, new in changes.items():
        text = text.replace(json.dumps(old), json.dumps(new))
    replaced: JsonObject = json.loads(text)
    return replaced


def _paired(content: JsonObject) -> set[str]:
    """Return the MAC addresses of the doorbells a chime of a fixture rings for."""
    return {
        mac
        for item in _objects(content)
        for mac in item.get("mac_list", ())
        if isinstance(mac, str)
    }


def _macs(content: JsonObject) -> set[str]:
    """Return the MAC addresses of the devices of a fixture, as written."""
    return _members(content, frozenset({MAC_MEMBER})) - _paired(content)


def _mac_form(
    separator: str, case: Callable[[str], str]
) -> Callable[[JsonObject], JsonObject]:
    """Return the change that writes the MAC addresses of a fixture in another form."""

    def change(content: JsonObject) -> JsonObject:
        """Write every MAC address of the identities in the form."""
        return _replaced(
            content,
            {
                mac: case(separator.join(re.findall("[0-9A-Fa-f]{2}", mac)))
                for mac in _macs(content)
            },
        )

    return change


def _reordered(content: JsonObject) -> JsonObject:
    """Return a content whose lists of devices and components are in reverse order."""
    content = copy.deepcopy(content)
    for item in _objects(content):
        for member in ORDERED_LISTS & item.keys():
            if isinstance(item[member], list):
                item[member].reverse()
    return content


def _renamed(content: JsonObject) -> JsonObject:
    """Return a content whose devices bear other names."""
    return _rewritten(content, NAME_MEMBERS, lambda name: f"Renamed {name}")


def _updated(content: JsonObject) -> JsonObject:
    """Return a content whose devices run a later firmware."""
    return _rewritten(
        content,
        FIRMWARE_MEMBERS,
        lambda version: VERSION_NUMBER.sub(UPDATED_VERSION, version, count=1),
    )


# Changes of the content of a fixture that write its MAC addresses in
# another form.
MAC_CHANGES: Final = {
    "mac_colons_lower": _mac_form(":", str.lower),
    "mac_bare_upper": _mac_form("", str.upper),
    "mac_dashes_lower": _mac_form("-", str.lower),
}

# Changes of the content of a fixture that must leave its ledger as it is.
CONTENT_CHANGES: Final = {
    "reordered": _reordered,
    "renamed": _renamed,
    "updated": _updated,
    **MAC_CHANGES,
}


class SetUp(Protocol):
    """Sets up the entry of a simulated device at an address, every device read."""

    async def __call__(
        self, device: FakeDevice, *, entry_id: str = ENTRY_ID, host: str = HOST
    ) -> MockConfigEntry:
        """Serve a device, set its entry up and read it until no entity comes."""


def _entry(
    device: FakeDevice, *, entry_id: str = ENTRY_ID, host: str = HOST
) -> MockConfigEntry:
    """Return a config entry of a simulated device at an address, with the camera account."""
    return MockConfigEntry(
        domain=DOMAIN,
        entry_id=entry_id,
        unique_id=format_mac(identity(device)["mac"]),
        title=entry_id,
        data=entry_data(
            device, encryption_of(device), **STREAM_ACCOUNT | {CONF_HOST: host}
        ),
    )


@pytest.fixture(name="set_up")
def set_up_fixture(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> SetUp:
    """Return what sets up the entry of a simulated device, every device read."""

    async def set_up(
        device: FakeDevice, *, entry_id: str = ENTRY_ID, host: str = HOST
    ) -> MockConfigEntry:
        """Serve a device at an address, set its entry up and read it in full.

        The devices of the entry are read again at their pace, with the
        checks every platform test makes on the way, then refreshed in turn
        until no entity comes: a hub lets one device at a time send its
        slow reads, so that the paired devices of a hub that pairs many may
        wait several rounds for theirs, while in turn each sends them all.
        """
        wire_of(aioclient_mock, device, encryption_of(device), host)
        entry = _entry(device, entry_id=entry_id, host=host)
        await async_set_up_entities(hass, freezer, caplog, entry)
        entities = partial(
            er.async_entries_for_config_entry, er.async_get(hass), entry_id
        )
        while True:
            count = len(entities())
            for coordinator in [*entry.runtime_data.coordinators.values()]:
                await coordinator.async_refresh()
            await hass.async_block_till_done()
            if len(entities()) == count:
                break
        assert not unexpected_warnings(caplog)
        assert entry.state is ConfigEntryState.LOADED
        return entry

    return set_up


def _identifier(device: dr.DeviceEntry | None) -> str | None:
    """Return the key of a device of the integration, None without device.

    It is the MAC address the device carries as identifier, and its link
    identifier, which holds the device id after an underscore, for a device
    known by no MAC address.
    """
    return (
        None
        if device is None
        else min(
            (value for domain, value in device.identifiers if domain == DOMAIN),
            key=lambda value: ("_" in value, value),
        )
    )


def _root(hass: HomeAssistant, entry_id: str) -> str:
    """Return the key of the device of an entry, its unique id."""
    return entry_key(hass.config_entries.async_get_known_entry(entry_id))


def _ledger(hass: HomeAssistant, entry_id: str = ENTRY_ID) -> Ledger:
    """Return the entities and the devices the registries hold for an entry."""
    entities = er.async_get(hass)
    devices = dr.async_get(hass)
    return (
        sorted(
            (
                entity.domain,
                entity.unique_id,
                _identifier(devices.async_get(entity.device_id or "")),
                entity.translation_key,
                entity.original_device_class,
                entity.entity_category,
                entity.disabled_by is None,
            )
            for entity in er.async_entries_for_config_entry(entities, entry_id)
        ),
        sorted(
            (
                _identifier(device),
                _identifier(devices.async_get(device.via_device_id or "")),
                any(
                    kind == dr.CONNECTION_NETWORK_MAC for kind, _ in device.connections
                ),
            )
            for device in dr.async_entries_for_config_entry(devices, entry_id)
        ),
    )


def _line(row: EntityRow | DeviceRow) -> str:
    """Return a row of a ledger on one line, its fields apart."""
    return " | ".join(map(str, row))


def _unique_ids(ledger: Ledger) -> list[str]:
    """Return the unique ids of the entities of a ledger."""
    return [row[1] for row in ledger[0]]


def _mac_forms(mac: str) -> set[str]:
    """Return a MAC address in every form a unique id could hold it."""
    pairs = re.findall("[0-9A-Fa-f]{2}", mac)
    return {separator.join(pairs) for separator in ("", ":", "-", "_")}


def _forbidden(content: JsonObject) -> set[str]:
    """Return the texts no unique id may hold after the key of its product, lower case.

    They are the address of the device, the names of the devices, the
    networks they join and their MAC addresses in every form, but for the
    MAC address of a doorbell paired with a chime.
    """
    names = _members(content, NAME_MEMBERS)
    return {
        text.lower()
        for text in (
            HOST,
            *(form for mac in _macs(content) for form in _mac_forms(mac)),
            *names,
            *map(slugify, names),
            *_members(content, frozenset({"ssid"})),
        )
    }


@pytest.mark.parametrize("fixture_name", fixtures_to_set_up())
async def test_unique_id_ledger(
    hass: HomeAssistant,
    set_up: SetUp,
    snapshot: SnapshotAssertion,
    fixture_name: str,
) -> None:
    """Test the ledger of a fixture, its unique ids unique and free of personal data.

    No two entities of the entry share a unique id, whatever their platform:
    Home Assistant only refuses a unique id twice within one platform. Each
    unique id starts with the key of its device, a MAC address or the link
    identifier that holds the MAC address of the hub, and holds no other
    personal data.
    """
    await set_up(FakeDevice.load(fixture_name))
    ledger = _ledger(hass)
    unique_ids = _unique_ids(ledger)
    assert [
        unique_id for unique_id, count in Counter(unique_ids).items() if count > 1
    ] == []
    assert all(
        unique_id.startswith(f"{identifier}_")
        for _, unique_id, identifier, *_ in ledger[0]
    )
    forbidden = _forbidden(fixture_content(fixture_name))
    assert [
        unique_id
        for _, unique_id, identifier, *_ in ledger[0]
        if any(
            text in unique_id.removeprefix(f"{identifier}_").lower()
            for text in forbidden
        )
    ] == []
    assert [_line(row) for rows in ledger for row in rows] == snapshot


@pytest.mark.parametrize(
    ("fixture_name", "change"),
    [
        (name, change)
        for name in INVARIANT_FIXTURES
        for change, apply in CONTENT_CHANGES.items()
        if apply(fixture_content(name)) != fixture_content(name)
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_ledger_unchanged_by_the_device(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    set_up: SetUp,
    fixture_name: str,
    change: str,
) -> None:
    """Test that the ledger stays when the device answers otherwise."""
    await set_up(FakeDevice.load(fixture_name))
    baseline = _ledger(hass)
    assert await hass.config_entries.async_remove(ENTRY_ID)
    aioclient_mock.clear_requests()
    changed = CONTENT_CHANGES[change](fixture_content(fixture_name))
    await set_up(FakeDevice.from_content(changed))
    assert _ledger(hass) == baseline


@pytest.mark.parametrize("fixture_name", INVARIANT_FIXTURES)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_ledger_unchanged_by_the_session(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    set_up: SetUp,
    fixture_name: str,
) -> None:
    """Test that the ledger stays across a language, a batch order and an address.

    The entry is set up again in French with the answers of a batch in
    reverse order, then reached at another address and reloaded three times.
    """
    await set_up(FakeDevice.load(fixture_name))
    baseline = _ledger(hass)
    assert await hass.config_entries.async_remove(ENTRY_ID)
    aioclient_mock.clear_requests()
    hass.config.language = "fr"
    device = FakeDevice.load(fixture_name)
    device.reverse = True
    entry = await set_up(device)
    assert _ledger(hass) == baseline

    wire_of(aioclient_mock, device, encryption_of(device), OTHER_HOST)
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, CONF_HOST: OTHER_HOST}
    )
    for _ in range(3):
        assert await hass.config_entries.async_reload(ENTRY_ID)
        await hass.async_block_till_done()
        await advance(hass, freezer)
        assert entry.state is ConfigEntryState.LOADED
        assert _ledger(hass) == baseline


@pytest.mark.parametrize("fixture_name", HUB_FIXTURES)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_ledger_unchanged_by_reach(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    set_up: SetUp,
    fixture_name: str,
) -> None:
    """Test that the ledger stays while every paired device goes out of reach and back.

    A hub that lists its devices in full only once is held at that list, so
    that it can list them out of reach at all. Each phase checks that the
    hub reported every paired device out of reach, then within reach again.
    A camera a hub lists apart from its child list stays within reach
    while it is listed.
    """
    device = FakeDevice.load(fixture_name)
    method = CHILD_LIST[device.dialect]
    if isinstance(listed := device.responses[method], list):
        device.responses[method] = listed[0]
    entry = await set_up(device)
    baseline = _ledger(hass)
    for reach, online in ((device.offline, False), (device.online, True)):
        for child_id in device.children:
            reach(child_id)
        await advance(hass, freezer)
        assert {
            device_id: coordinator.online
            for device_id, coordinator in entry.runtime_data.coordinators.items()
            if coordinator.hub is not None and not coordinator.device.general
        } == dict.fromkeys(device.children, online)
        assert _ledger(hass) == baseline


def _suffixes(ledger: Ledger, models: dict[str, str]) -> dict[str, set[str]]:
    """Return the unique ids of a ledger without their device identifier, by model."""
    suffixes: dict[str, set[str]] = {}
    for _, unique_id, identifier, *_ in ledger[0]:
        assert identifier is not None
        suffixes.setdefault(models[identifier], set()).add(
            unique_id.removeprefix(identifier)
        )
    return suffixes


def _models(content: JsonObject) -> dict[str, str]:
    """Return the model of each device identifier of an entry of a fixture."""
    device = FakeDevice.from_content(content)
    keys = product_keys(device)
    return {
        mac_identifier(identity(device)["mac"]): str(
            identity(device).get("model") or identity(device)["device_model"]
        ),
        **{
            keys[device_id]: str(identity(child).get("model"))
            for device_id, child in device.children.items()
        },
    }


@pytest.mark.parametrize("variants", VARIANTS, ids="-".join)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_variants_share_their_unique_ids(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    set_up: SetUp,
    variants: tuple[str, ...],
) -> None:
    """Test that a firmware or a login scheme of a model only adds unique ids.

    The unique ids are compared without the identifier of their device,
    model by model: those of one variant hold those of the other, or the
    reverse.
    """
    suffixes: list[dict[str, set[str]]] = []
    for name in variants:
        await set_up(FakeDevice.load(name))
        ledger = _ledger(hass)
        suffixes.append(_suffixes(ledger, _models(fixture_content(name))))
        assert await hass.config_entries.async_remove(ENTRY_ID)
        aioclient_mock.clear_requests()
    assert [
        (variants[index], model)
        for index, found in enumerate(suffixes[1:], 1)
        for model in found.keys() & suffixes[0].keys()
        if not (
            found[model] <= suffixes[0][model] or suffixes[0][model] <= found[model]
        )
    ] == []


def _other_mac(mac: str) -> str:
    """Return a MAC address as written, its fourth byte written 0F in its case."""
    pair = list(re.finditer("[0-9A-Fa-f]{2}", mac))[3]
    return (
        f"{mac[: pair.start()]}{'0F' if pair[0].isupper() else '0f'}{mac[pair.end() :]}"
    )


def _second_hub(content: JsonObject) -> JsonObject:
    """Return another hub of the model of a fixture, with devices of its own.

    Its MAC address, the identifiers of its paired devices and their MAC
    addresses differ.
    """
    device = FakeDevice.from_content(content)
    return _replaced(
        content,
        {
            **{mac: _other_mac(mac) for mac in _macs(content)},
            identity(device)["mac"]: "02-00-00-00-0F-0F",
            **{device_id: f"{device_id[:-4]}FFFF" for device_id in device.children},
        },
    )


@pytest.mark.parametrize("fixture_name", HUB_FIXTURES)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_two_hubs_of_one_model(
    hass: HomeAssistant, set_up: SetUp, fixture_name: str
) -> None:
    """Test that two hubs of one model keep their devices and unique ids apart.

    No device belongs to both entries, and no identifier of a device of one
    entry is carried by a device of the other.
    """
    await set_up(FakeDevice.load(fixture_name))
    await set_up(
        FakeDevice.from_content(_second_hub(fixture_content(fixture_name))),
        entry_id=OTHER_ENTRY_ID,
        host=OTHER_HOST,
    )
    first, second = _ledger(hass), _ledger(hass, OTHER_ENTRY_ID)
    assert len(first[0]) == len(second[0])
    assert not set(_unique_ids(first)) & set(_unique_ids(second))
    devices = dr.async_get(hass)
    first_devices, second_devices = (
        dr.async_entries_for_config_entry(devices, entry_id)
        for entry_id in (ENTRY_ID, OTHER_ENTRY_ID)
    )
    assert not {device.id for device in first_devices} & {
        device.id for device in second_devices
    }
    assert not {
        identifier for device in first_devices for identifier in device.identifiers
    } & {identifier for device in second_devices for identifier in device.identifiers}
    assert len(first[1]) == len(second[1])
    for ledger, entry_id in ((first, ENTRY_ID), (second, OTHER_ENTRY_ID)):
        root = _root(hass, entry_id)
        assert [row for row in ledger[1] if row[1] not in (None, root)] == []
        assert [row for row in ledger[1] if row[0] != root and row[1] != root] == []


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_camera_set_up_next_to_its_hub(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, set_up: SetUp
) -> None:
    """Test that a camera set up on its own next to its hub has one device for both.

    The device holds the entities of the entry of the camera and those only
    the hub provides, from the refresh of the hub that follows the setup of
    the camera, each unique id once and starting with the key of the camera,
    which is the unique id of its entry; no entity of either entry is left
    on another device for the camera.
    """
    hub = await set_up(FakeDevice.load(GENERAL_HUB))
    own = await async_add_own_entry(
        hass,
        aioclient_mock,
        FakeDevice.load(GENERAL_HUB),
        GARDEN_APART,
        reachable=True,
        by_id=False,
    )
    assert await hass.config_entries.async_setup(own.entry.entry_id)
    await hass.async_block_till_done()
    for coordinator in [*hub.runtime_data.coordinators.values()]:
        await coordinator.async_refresh()
    await hass.async_block_till_done()
    key = entry_key(own.entry)
    (device,) = dr.async_get(hass).async_get_devices(identifiers={(DOMAIN, key)})
    assert device.config_entry_id == own.entry.entry_id
    entities = er.async_get(hass)
    provided = {
        entry_id: {
            entity.unique_id
            for entity in er.async_entries_for_device(entities, device.id)
            if entity.config_entry_id == entry_id
        }
        for entry_id in (hub.entry_id, own.entry.entry_id)
    }
    assert (
        provided[own.entry.entry_id]
        == {
            entity.unique_id
            for entity in er.async_entries_for_config_entry(
                entities, own.entry.entry_id
            )
            if entity.device_id == device.id
        }
        == set(_unique_ids(_ledger(hass, own.entry.entry_id)))
    )
    assert provided[hub.entry_id] == {
        unique_id
        for unique_id in _unique_ids(_ledger(hass))
        if unique_id.startswith(f"{key}_")
    }
    assert all(provided.values())
    assert not provided[hub.entry_id] & provided[own.entry.entry_id]
    assert all(
        unique_id.startswith(f"{key}_")
        for unique_ids in provided.values()
        for unique_id in unique_ids
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_two_chimes_of_one_doorbell(hass: HomeAssistant, set_up: SetUp) -> None:
    """Test that two chimes that ring for one doorbell keep their entities apart.

    Each chime has entities for the shared doorbell, under unique ids of its
    own entry.
    """
    first, second = SHARED_CHIMES
    await set_up(FakeDevice.load(first))
    await set_up(
        FakeDevice.load(second),
        entry_id=OTHER_ENTRY_ID,
        host=OTHER_HOST,
    )
    ledgers = _ledger(hass), _ledger(hass, OTHER_ENTRY_ID)
    assert not set(_unique_ids(ledgers[0])) & set(_unique_ids(ledgers[1]))
    for ledger in ledgers:
        assert any(
            unique_id.endswith(f"_{format_mac(SHARED_DOORBELL)}")
            for unique_id in _unique_ids(ledger)
        )
    assert {row[0] for row in ledgers[0][1]} == {_root(hass, ENTRY_ID)}
    assert {row[0] for row in ledgers[1][1]} == {_root(hass, OTHER_ENTRY_ID)}


@pytest.mark.parametrize("fixture_name", EMPTY_HUBS)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_empty_hub(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    set_up: SetUp,
    fixture_name: str,
) -> None:
    """Test that a hub without paired devices is a single device that stays."""
    await set_up(FakeDevice.load(fixture_name))
    baseline = _ledger(hass)
    root = _root(hass, ENTRY_ID)
    assert baseline[1] == [(root, None, True)]
    assert {row[2] for row in baseline[0]} == {root}
    await advance(hass, freezer)
    assert _ledger(hass) == baseline


async def test_registry_saved_with_a_name_cut_in_a_character(
    hass: HomeAssistant, hass_storage: dict[str, Any], set_up: SetUp
) -> None:
    """Test that a camera whose name ends with half a character leaves the registry writable.

    A firmware that cuts a name in the middle of an emoji leaves half of it,
    which no file can hold: a device under such a name would keep the
    devices of every integration from being saved.
    """
    content = fixture_content(GENERAL_HUB)
    (camera, *_) = _general(content)
    camera["alias"] = "Garden \ud83d"

    await set_up(FakeDevice.from_content(content))
    await flush_store(dr.async_get(hass)._store)

    assert "Garden \ufffd" in {
        device["name"] for device in hass_storage[dr.STORAGE_KEY]["data"]["devices"]
    }


@pytest.mark.parametrize(
    "number",
    [2**64, -(2**63) - 1, 10**400],
    ids=["largest", "smallest", "beyond_float"],
)
async def test_registries_saved_with_numbers_beyond_64_bits(
    hass: HomeAssistant, hass_storage: dict[str, Any], set_up: SetUp, number: int
) -> None:
    """Test that a paired device whose numbers are beyond 64 bits leaves the registries writable.

    The bounds of the temperature a valve takes are among what the entity
    registry keeps of its entity, and Home Assistant writes no larger integer:
    the entities of every integration would no longer be saved.
    """
    content = fixture_content("hub_h100")
    valves = [
        entry
        for entry in _objects(content)
        if {"min_control_temp", "max_control_temp"} <= entry.keys()
    ]
    assert valves
    for valve in valves:
        valve["max_control_temp"] = number

    await set_up(FakeDevice.from_content(content))
    await flush_store(er.async_get(hass)._store)
    await flush_store(dr.async_get(hass)._store)

    assert {
        entry["unique_id"] for entry in hass_storage[er.STORAGE_KEY]["data"]["entities"]
    } == set(_unique_ids(_ledger(hass)))
    assert hass_storage[dr.STORAGE_KEY]["data"]["devices"]


def test_changes_change_the_content() -> None:
    """Test that every change of the content reaches the members it is about."""
    content = fixture_content("hub_h100")
    assert _members(_renamed(content), NAME_MEMBERS) == {
        f"Renamed {name}" for name in _members(content, NAME_MEMBERS)
    }
    assert {
        version.split(" ")[0]
        for version in _members(_updated(content), FIRMWARE_MEMBERS)
    } == {UPDATED_VERSION}
    assert all(":" in mac for mac in _macs(MAC_CHANGES["mac_colons_lower"](content)))
    odd = {"responses": {"get": {"nickname": "", "alias": 1, "component_list": None}}}
    assert _renamed(odd) == odd
    assert _reordered(odd) == odd
    assert _forbidden(
        {"responses": {"get": {"alias": "Hall", "mac": "02-00", "mac_list": ["02-00"]}}}
    ) == {"hall", HOST}


def _general(content: JsonObject) -> list[JsonObject]:
    """Return the entries of the cameras a fixture lists apart from its child list."""
    return [*general_entries(content["responses"])]


@pytest.mark.parametrize("fixture_name", GENERAL_FIXTURES)
def test_changes_reach_the_cameras_listed_apart(fixture_name: str) -> None:
    """Test that the changes of the content reach the cameras a hub lists apart.

    The fixture is among those checked against every change, and its list of
    those cameras comes back in reverse order, renamed and with every MAC
    address in another form of the same address.
    """
    assert fixture_name in INVARIANT_FIXTURES
    content = fixture_content(fixture_name)
    cameras = _general(content)
    assert len(cameras) > 1
    assert _general(_reordered(content)) == cameras[::-1]
    assert [camera["alias"] for camera in _general(_renamed(content))] == [
        f"Renamed {camera['alias']}" for camera in cameras
    ]
    for change in MAC_CHANGES.values():
        changed = _general(change(content))
        assert [format_mac(camera["mac"]) for camera in changed] == [
            format_mac(camera["mac"]) for camera in cameras
        ]
        assert all(
            new["mac"] != old["mac"] for new, old in zip(changed, cameras, strict=True)
        )
