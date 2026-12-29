"""Tests of the helpers of the Tapo / Kasa tests about devices of their own.

A camera or doorbell a hub lists can have an entry of its own, which no
fixture file describes: own_device builds the device it answers as when it
is reached directly, async_add_own_entry adds its entry, identifier_of gives
the key and the link its registry device is known by, and
async_set_up_entities finds the root device of an entry under either of the
identifiers it may carry. The scenarios of the ownership of a product rest
on these helpers, so that each is checked here against the fixtures and the
registries it reads.

Every Home Assistant test runs against the discovery fake, which answers
the search of the network the client makes. Its search stays silent unless
a test places devices around, records its datagrams and its waits apart
from the probe of a host, routes each datagram as a network does, and
answers the probe of the host of a device around. The secret hunt searches
the log for the hosts and the addresses of those devices, but for the hosts
config entries hold.
"""

import asyncio
from collections.abc import Callable
from ipaddress import IPv4Address, IPv4Network
from json import dumps
import logging
from pathlib import Path
from typing import Final
from unittest.mock import patch

from custom_components.tapo_kasa.client import (
    JsonObject,
    TapoKasaConnection,
    TapoKasaConnectionError,
    TapoKasaDeviceKind,
    TapoKasaDialect,
    TapoKasaEncryption,
    TapoKasaSearchResult,
    async_announcements,
    async_connect,
    probe,
)
from custom_components.tapo_kasa.const import CONF_CONNECTION, CONF_KIND, DOMAIN
from custom_components.tapo_kasa.identity import link_identifier, mac_identifier
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_DEVICE_ID, CONF_HOST, Platform
from homeassistant.core import Event, HomeAssistant
from homeassistant.helpers import device_registry as dr

from . import fake_device as fake_device_module
from .conftest import (
    GARDEN_APART,
    GENERAL_HUB,
    HUB_CAMERA_ID,
    HUB_FIXTURE,
    HUB_SENSOR_ID,
    INTEGRATION_LOGGER,
    OWN_TEMPLATES,
    PORCH_APART,
    SHED_APART,
    TURNS,
    TapoKasaOwnEntry,
    async_add_own_entry,
    async_set_up_entities,
    config_entry_of,
    credentials_of,
    entry_data,
    hunted_leaks,
    identifier_of,
    identity,
    lensed_entries,
    listed_children,
    log_leaks,
    own_device,
    own_id,
    own_mac,
    sensitive_forms,
)
from .fake_device import ALL_FIXTURES, FIXTURES, FakeDevice, fixture_content
from .wire_discovery import (
    CAMERA,
    DISCOVERY_PORTS,
    LIMITED_BROADCAST,
    LOCAL_NETWORK,
    DiscoveryNeighbour,
    DiscoveryWire,
    answer,
    description,
)
from .wire_ring import RingWire

# Every camera and doorbell a hub of the fixtures lists, with its hub.
LISTED: Final = [
    (name, entry["device_id"])
    for name in ALL_FIXTURES
    for entry in lensed_entries(FakeDevice.load(name))
]

# Text of every fixture file, in lower case, where no identifier a helper
# derives may stand.
FIXTURE_TEXTS: Final = [
    (FIXTURES / f"{name}.json").read_text(encoding="utf-8").lower()
    for name in ALL_FIXTURES
]

# Hub of the fixtures that lists a doorbell, and the identifier of the
# doorbell.
DOORBELL_HUB: Final = "hub_h200_doorbell"
HUB_DOORBELL_ID: Final = "0DE9DAC255BD0E7D85BA4B2A927A9BF44EA71843"

# Devices around the test machine: one on the network of its adapter, two on
# a network beyond it, and their announced addresses.
LOCAL_HOST: Final = "10.10.10.21"
REMOTE_NETWORK: Final = IPv4Network("192.0.2.0/24")
REMOTE_HOST: Final = "192.0.2.77"
OTHER_REMOTE_HOST: Final = "192.0.2.78"
LOCAL_MAC: Final = "00-00-5E-00-53-21"
REMOTE_MAC: Final = "00-00-5E-00-53-22"
OTHER_REMOTE_MAC: Final = "00-00-5E-00-53-23"

# Host no device answers the probe of.
SILENT_HOST: Final = "192.0.2.99"

# Waits of a search: between two datagrams, and for the answers after the
# last one.
SPACING: Final = 0.05
WINDOW: Final = 2.0

# Seconds a test that waits for nothing for real takes at most.
NO_WAIT: Final = 1.0


def _neighbour(
    host: str,
    mac: str,
    network: IPv4Network | None = None,
    **options: object,
) -> DiscoveryNeighbour:
    """Return a camera around the test machine that announces an address."""
    return DiscoveryNeighbour(
        host=host,
        network=network,
        description=description("SMART.IPCAMERA", "C260(EU)", ip=host, mac=mac),
        **options,
    )


def _remote(host: str = REMOTE_HOST, mac: str = REMOTE_MAC) -> DiscoveryNeighbour:
    """Return a camera on the network beyond the adapter of the test machine."""
    return _neighbour(host, mac, REMOTE_NETWORK)


def _record(message: str, *args: object) -> logging.LogRecord:
    """Return a record of the integration, as a call to its logger makes it."""
    return logging.LogRecord(
        f"{INTEGRATION_LOGGER}.discovery",
        logging.DEBUG,
        __file__,
        0,
        message,
        args or None,
        None,
    )


def _basic_info(device: FakeDevice) -> JsonObject:
    """Return what a device of the camera dialect answers about itself."""
    return identity(device)


def _connection(own: TapoKasaOwnEntry) -> TapoKasaConnection:
    """Return the connection parameters the entry of its own of a device keeps."""
    return TapoKasaConnection.from_dict(
        {**own.entry.data[CONF_CONNECTION], CONF_HOST: own.entry.data[CONF_HOST]}
    )


@pytest.mark.parametrize("by_id", [True, False], ids=["by_id", "by_mac"])
@pytest.mark.parametrize(("fixture", "device_id"), LISTED)
def test_own_device_of_every_listed_camera(
    fixture: str, device_id: str, by_id: bool
) -> None:
    """Test the device a camera or doorbell a hub lists answers as on its own."""
    hub = FakeDevice.load(fixture)
    (listed,) = (
        entry for entry in lensed_entries(hub) if entry["device_id"] == device_id
    )
    kind = (
        TapoKasaDeviceKind.DOORBELL
        if listed["device_type"] == "SMART.TAPODOORBELL"
        else TapoKasaDeviceKind.CAMERA
    )
    template = FakeDevice.load(OWN_TEMPLATES[kind])

    device = own_device(hub, device_id, by_id=by_id)
    info = _basic_info(device)

    assert device.dialect is TapoKasaDialect.CAMERA
    assert device.responses.keys() == template.responses.keys()
    assert info["device_type"] == listed["device_type"]
    assert info["device_model"] == listed["device_model"]
    assert info["device_name"] == info["device_alias"] == listed["alias"]
    listed_macs = {mac_identifier(entry["mac"]) for entry in listed_children(hub)} | {
        mac_identifier(identity(hub)["mac"])
    }
    if by_id:
        assert info["dev_id"] == device_id
        assert info["mac"] == own_mac(device_id)
        assert mac_identifier(info["mac"]) not in listed_macs
        assert not any(
            form in text
            for form in sensitive_forms(info["mac"])
            for text in FIXTURE_TEXTS
        )
    else:
        assert info["dev_id"] == own_id(device_id)
        assert mac_identifier(info["mac"]) == mac_identifier(listed["mac"])
        assert info["mac"] == info["mac"].upper()
        assert "-" in info["mac"]
        assert not any(info["dev_id"].lower() in text for text in FIXTURE_TEXTS)
    derived = [info[member] for member in ("oem_id", "hw_id", "hw_desc")]
    assert all(len(value) == 32 for value in derived)
    assert len(set(derived)) == len(derived)
    assert not any(value in text for value in derived for text in FIXTURE_TEXTS)


@pytest.mark.parametrize("own", [own_id, own_mac])
def test_own_devices_answer_as_distinct_devices(own: Callable[[str], str]) -> None:
    """Test that the devices a hub lists answer with identities of their own."""
    device_ids = [device_id for _, device_id in LISTED] + [SHED_APART]

    assert len({own(device_id) for device_id in device_ids}) == len(device_ids)


def test_own_device_of_a_device_the_hub_does_not_list() -> None:
    """Test that a device the hub does not list has no device of its own."""
    with pytest.raises(ValueError):
        own_device(FakeDevice.load(GENERAL_HUB), SHED_APART, by_id=True)
    with pytest.raises(ValueError):
        own_device(FakeDevice.load(HUB_FIXTURE), HUB_SENSOR_ID, by_id=True)


def test_identifier_of_a_root_device() -> None:
    """Test that a root device is known by the unique id of its entry, without link."""
    hub = FakeDevice.load(HUB_FIXTURE)

    assert identifier_of(HUB_FIXTURE) == (
        config_entry_of(hub, TapoKasaEncryption.PASSTHROUGH).unique_id,
        None,
    )


@pytest.mark.parametrize(
    ("fixture", "child", "keyed_by_mac"),
    [
        (HUB_FIXTURE, HUB_CAMERA_ID, "02:00:00:00:c4:20"),
        (HUB_FIXTURE, HUB_SENSOR_ID, None),
        (GENERAL_HUB, GARDEN_APART, "02:00:00:00:c2:60"),
        (GENERAL_HUB, PORCH_APART, "02:00:00:00:c2:61"),
        (DOORBELL_HUB, HUB_DOORBELL_ID, "02:00:00:00:d2:32"),
    ],
)
def test_identifier_of_a_listed_device(
    fixture: str, child: str, keyed_by_mac: str | None
) -> None:
    """Test the key and the link of a device a hub lists.

    A camera or doorbell is keyed by the address it is listed with, a
    device of the sub-GHz radio by its link.
    """
    hub_key, _ = identifier_of(fixture)
    link = link_identifier(hub_key, child)

    assert identifier_of(fixture, child) == (keyed_by_mac or link, link)


def test_identifier_of_twins_and_of_the_address_of_the_hub(tmp_path: Path) -> None:
    """Test that only the first of two cameras listed with one address is keyed by it.

    A camera listed with the address of its hub is keyed by its link.
    """
    content = fixture_content(HUB_FIXTURE)
    hub_mac = identity(FakeDevice.from_content(content))["mac"]
    (camera,) = (
        entry
        for entry in content["responses"]["getChildDeviceList"]["child_device_list"]
        if entry["category"] == "camera"
    )
    twin, hub_twin = (camera | {"device_id": f"{index}A" * 20} for index in (1, 2))
    content["responses"]["getChildDeviceList"]["child_device_list"] += [
        twin,
        hub_twin | {"mac": hub_mac},
    ]
    (tmp_path / "twins.json").write_text(dumps(content), encoding="utf-8")

    with patch.object(fake_device_module, "FIXTURES", tmp_path):
        hub_key, _ = identifier_of("twins")
        first = identifier_of("twins", HUB_CAMERA_ID)
        second = identifier_of("twins", twin["device_id"])
        third = identifier_of("twins", hub_twin["device_id"])

    assert first == ("02:00:00:00:c4:20", link_identifier(hub_key, HUB_CAMERA_ID))
    assert second == (link := link_identifier(hub_key, twin["device_id"]), link)
    assert third == (link := link_identifier(hub_key, hub_twin["device_id"]), link)


def test_identifier_of_a_device_the_hub_does_not_list() -> None:
    """Test that asking for a device a hub does not list fails the test."""
    with pytest.raises(pytest.fail.Exception, match="lists no device"):
        identifier_of(HUB_FIXTURE, SHED_APART)


@pytest.mark.parametrize("by_id", [True, False], ids=["by_id", "by_mac"])
async def test_own_entry_data(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, by_id: bool
) -> None:
    """Test that an entry of its own keeps what the config flow stores for its device."""
    own = await async_add_own_entry(
        hass,
        aioclient_mock,
        FakeDevice.load(GENERAL_HUB),
        GARDEN_APART,
        reachable=True,
        by_id=by_id,
    )

    assert isinstance(own, TapoKasaOwnEntry)
    assert hass.config_entries.async_entries(DOMAIN) == [own.entry]
    assert own.entry.state is ConfigEntryState.NOT_LOADED
    assert own.entry.unique_id == (
        mac_identifier(own_mac(GARDEN_APART)) if by_id else "02:00:00:00:c2:60"
    )
    assert own.entry.title == "Garden camera"
    assert own.entry.data == entry_data(
        own.device, TapoKasaEncryption.PASSTHROUGH, **{CONF_HOST: "192.0.2.50"}
    )
    assert own.entry.data[CONF_KIND] == TapoKasaDeviceKind.CAMERA
    assert own.entry.data[CONF_DEVICE_ID] == (
        GARDEN_APART if by_id else own_id(GARDEN_APART)
    )
    assert _basic_info(own.device)["dev_id"] == own.entry.data[CONF_DEVICE_ID]


async def test_own_entries_at_addresses_of_their_own(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test that each entry of its own of a test has the next address and entry id."""
    owns = [
        await async_add_own_entry(
            hass, aioclient_mock, FakeDevice.load(hub), device_id, reachable=True
        )
        for hub, device_id in (
            (GENERAL_HUB, GARDEN_APART),
            (GENERAL_HUB, PORCH_APART),
            (DOORBELL_HUB, HUB_DOORBELL_ID),
        )
    ]

    assert [own.entry.data[CONF_HOST] for own in owns] == [
        "192.0.2.50",
        "192.0.2.51",
        "192.0.2.52",
    ]
    assert len({own.entry.entry_id for own in owns}) == len(owns)
    assert [own.entry.data[CONF_KIND] for own in owns] == [
        TapoKasaDeviceKind.CAMERA,
        TapoKasaDeviceKind.CAMERA,
        TapoKasaDeviceKind.DOORBELL,
    ]


async def test_own_entry_reached_and_dropped(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test that the device of an entry of its own answers only while it is reachable.

    Every connection to it is dropped otherwise, before it reaches the
    device.
    """
    own = await async_add_own_entry(
        hass,
        aioclient_mock,
        FakeDevice.load(GENERAL_HUB),
        PORCH_APART,
        reachable=False,
    )
    session = aioclient_mock.create_session(asyncio.get_running_loop())
    credentials = credentials_of(TapoKasaEncryption.PASSTHROUGH, TapoKasaDialect.CAMERA)

    with pytest.raises(TapoKasaConnectionError):
        await async_connect(session, _connection(own), credentials, retries=0)
    assert own.device.calls == []
    assert aioclient_mock.call_count

    own.reach(True)
    device = await async_connect(session, _connection(own), credentials, retries=0)
    assert device.info.device_id == own.entry.data[CONF_DEVICE_ID]
    assert mac_identifier(device.info.mac) == own.entry.unique_id
    assert (handled := len(own.device.calls))

    own.reach(False)
    with pytest.raises(TapoKasaConnectionError):
        await async_connect(session, _connection(own), credentials, retries=0)
    assert len(own.device.calls) == handled
    await session.close()


async def test_own_entry_set_up(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test that an entry of its own sets up while its device is reachable, and only then."""
    own = await async_add_own_entry(
        hass,
        aioclient_mock,
        FakeDevice.load(HUB_FIXTURE),
        HUB_CAMERA_ID,
        reachable=True,
    )

    with patch(f"custom_components.{DOMAIN}._PLATFORMS", []):
        await hass.config_entries.async_setup(own.entry.entry_id)
        await hass.async_block_till_done()
        assert own.entry.state is ConfigEntryState.LOADED

        own.reach(False)
        await hass.config_entries.async_reload(own.entry.entry_id)
        await hass.async_block_till_done()
        assert own.entry.state is ConfigEntryState.SETUP_RETRY

        own.reach(True)
        await hass.config_entries.async_reload(own.entry.entry_id)
        await hass.async_block_till_done()
        assert own.entry.state is ConfigEntryState.LOADED


async def test_own_entry_answers_held(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test that the device of an entry of its own holds its answers until the event is set."""
    held = asyncio.Event()
    own = await async_add_own_entry(
        hass,
        aioclient_mock,
        FakeDevice.load(GENERAL_HUB),
        GARDEN_APART,
        reachable=True,
        held=held,
    )
    session = aioclient_mock.create_session(asyncio.get_running_loop())
    connecting = asyncio.create_task(
        async_connect(
            session,
            _connection(own),
            credentials_of(TapoKasaEncryption.PASSTHROUGH, TapoKasaDialect.CAMERA),
            retries=0,
        )
    )
    for _ in range(TURNS):
        if aioclient_mock.call_count:
            break
        await asyncio.sleep(0)
    for _ in range(TURNS):
        await asyncio.sleep(0)

    assert aioclient_mock.call_count == 1
    assert not connecting.done()
    assert own.device.calls == []

    held.set()
    device = await connecting
    assert device.info.device_id == GARDEN_APART
    assert own.device.calls
    await session.close()


async def test_registry_events(
    hass: HomeAssistant,
    registry_events: list[Event[dr.EventDeviceRegistryUpdatedData]],
) -> None:
    """Test that the updates of the device registry are counted from the start."""
    entry = MockConfigEntry(
        domain=DOMAIN,
    )
    entry.add_to_hass(hass)
    registry = dr.async_get(hass)

    device = registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "synthetic")}
    )
    registry.async_update_device(device.id, name_by_user="Synthetic")
    await hass.async_block_till_done()

    assert [event.data["action"] for event in registry_events] == ["create", "update"]
    assert {event.data["device_id"] for event in registry_events} == {device.id}


@pytest.mark.parametrize("fixture_name", [HUB_FIXTURE])
@pytest.mark.parametrize("platforms", [[Platform.SENSOR]])
async def test_set_up_entities_finds_the_root_by_its_key(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the root of an entry is found by its key, the unique id of the entry.

    The entities of a device the hub pairs are matched to the device of the
    longest identifier their unique id starts with, the key of the device.
    """
    entities = await async_set_up_entities(hass, freezer, caplog, mock_config_entry)

    registry = dr.async_get(hass)
    devices = {
        identifier: device
        for device in registry.devices
        for _, identifier in device.identifiers
    }
    key, link = identifier_of(HUB_FIXTURE, HUB_CAMERA_ID)
    assert link is not None
    child = devices[key]
    assert devices[link] is child
    root = devices[mock_config_entry.unique_id or ""]
    assert child.via_device_id == root.id
    assert {entity.device_id for entity in entities} >= {root.id, child.id}
    assert all(
        entity.unique_id.startswith(f"{key}_")
        for entity in entities
        if entity.device_id == child.id
    )


async def test_search_silent_by_default(
    hass: HomeAssistant, discovery: DiscoveryWire
) -> None:
    """Test that a search in a Home Assistant test gets no answer and waits for nothing.

    Its datagrams and its waits are recorded apart from the probe of a
    host, which it leaves untouched.
    """
    loop = asyncio.get_running_loop()
    started = loop.time()

    found = await async_announcements(
        [IPv4Address(LIMITED_BROADCAST), LOCAL_NETWORK.broadcast_address],
        turn=0,
        hosts=(REMOTE_HOST, OTHER_REMOTE_HOST),
        sweep_turn=1,
    )

    assert found == TapoKasaSearchResult(announcements={}, swept=True)
    assert loop.time() - started < NO_WAIT
    assert discovery.probes == []
    assert discovery.endpoints == []
    assert discovery.closed
    assert [(sent.host, sent.port) for sent in discovery.searches] == [
        (str(LOCAL_NETWORK.broadcast_address), DISCOVERY_PORTS[0]),
        (LIMITED_BROADCAST, DISCOVERY_PORTS[0]),
        (REMOTE_HOST, DISCOVERY_PORTS[1]),
        (OTHER_REMOTE_HOST, DISCOVERY_PORTS[1]),
    ]
    assert discovery.pauses == [SPACING, SPACING, SPACING, WINDOW]
    assert [endpoint.closed for endpoint in discovery.search_endpoints] == [True]


async def test_search_answered_by_the_devices_around(
    hass: HomeAssistant, discovery: DiscoveryWire, ring_port: RingWire
) -> None:
    """Test that the devices around answer a search from their hosts on their ports.

    The endpoint of the search goes through the ring socket fake, which
    hands every endpoint off the ring port to the discovery fake.
    """
    discovery.neighbours += [
        _neighbour(LOCAL_HOST, LOCAL_MAC),
        _neighbour(REMOTE_HOST, REMOTE_MAC, REMOTE_NETWORK, ports=DISCOVERY_PORTS[1:]),
    ]
    assert asyncio.BaseEventLoop.create_datagram_endpoint == ring_port.create

    found = await async_announcements(
        [IPv4Address(LIMITED_BROADCAST)], turn=0, hosts=(REMOTE_HOST,), sweep_turn=1
    )
    assert {
        mac: (each.host, each.model) for mac, each in found.announcements.items()
    } == {
        mac_identifier(LOCAL_MAC): (LOCAL_HOST, "C260"),
        mac_identifier(REMOTE_MAC): (REMOTE_HOST, "C260"),
    }

    found = await async_announcements(
        [IPv4Address(LIMITED_BROADCAST)], turn=0, hosts=(REMOTE_HOST,), sweep_turn=0
    )
    assert set(found.announcements) == {mac_identifier(LOCAL_MAC)}
    assert discovery.probes == []
    assert len(discovery.search_endpoints) == 2


@pytest.mark.parametrize(
    ("broadcasts", "hosts", "answered"),
    [
        ([LIMITED_BROADCAST], (), {LOCAL_MAC}),
        ([str(REMOTE_NETWORK.broadcast_address)], (), {REMOTE_MAC, OTHER_REMOTE_MAC}),
        ([], (REMOTE_HOST,), {REMOTE_MAC}),
        ([], (LOCAL_HOST, OTHER_REMOTE_HOST), {LOCAL_MAC, OTHER_REMOTE_MAC}),
        (["198.51.100.255"], ("198.51.100.7",), set()),
    ],
    ids=["limited", "directed", "host", "hosts", "elsewhere"],
)
async def test_search_routed_as_a_network_does(
    hass: HomeAssistant,
    discovery: DiscoveryWire,
    broadcasts: list[str],
    hosts: tuple[str, ...],
    answered: set[str],
) -> None:
    """Test which devices around a datagram of a search reaches.

    The limited broadcast reaches the devices on the network of the adapter
    alone, a directed broadcast those of its network, and a datagram to a
    host the device at that host.
    """
    discovery.neighbours += [
        _neighbour(LOCAL_HOST, LOCAL_MAC),
        _remote(),
        _remote(OTHER_REMOTE_HOST, OTHER_REMOTE_MAC),
    ]

    found = await async_announcements(
        [IPv4Address(address) for address in broadcasts], turn=0, hosts=hosts
    )

    assert set(found.announcements) == {mac_identifier(mac) for mac in answered}


async def test_search_never_answered_by_the_device_of_the_probe(
    hass: HomeAssistant, discovery: DiscoveryWire
) -> None:
    """Test that the device the probe of a host reaches stays silent to a search."""
    discovery.result = CAMERA

    found = await async_announcements(
        [IPv4Address(LIMITED_BROADCAST)], turn=0, hosts=(discovery.host,)
    )

    assert found.announcements == {}
    assert discovery.probes == []


async def test_device_around_answers_the_probe_of_its_host(
    hass: HomeAssistant, discovery: DiscoveryWire
) -> None:
    """Test that a device around answers the probe of its host on its ports.

    It answers with its description alone, as a connected socket receives
    nothing from another host.
    """
    neighbour = _neighbour(
        LOCAL_HOST,
        LOCAL_MAC,
        extra=((REMOTE_HOST, answer({"error_code": 0, "result": CAMERA})),),
    )
    discovery.neighbours.append(neighbour)

    assert discovery.answers(LOCAL_HOST)
    assert await probe._async_discover(LOCAL_HOST) == neighbour.description
    assert {(sent.host, sent.port) for sent in discovery.probes} >= {
        (LOCAL_HOST, port) for port in DISCOVERY_PORTS
    }
    assert discovery.closed
    assert discovery.searches == []


@pytest.mark.usefixtures("freezer")
async def test_concurrent_probes_leave_the_window_alone(
    hass: HomeAssistant, discovery: DiscoveryWire
) -> None:
    """Test that two probes at once, one answered and one silent, change no global.

    The host the fake answers is given the window of a real probe, the
    silent one no wait once it was asked, even while the time is frozen, and
    the window of the module stays what it is.
    """
    discovery.result = CAMERA
    loop = asyncio.get_running_loop()
    started = loop.time()

    described, silent = await asyncio.gather(
        probe._async_discover(discovery.host), probe._async_discover(SILENT_HOST)
    )

    assert described == CAMERA
    assert silent is None
    assert loop.time() == started
    assert {(sent.host, sent.port) for sent in discovery.probes} >= {
        (SILENT_HOST, port) for port in DISCOVERY_PORTS
    }
    assert probe._DISCOVERY_WINDOW == WINDOW
    assert discovery.answers(discovery.host)
    assert not discovery.answers(SILENT_HOST)


def _hunted(neighbour: DiscoveryNeighbour) -> DiscoveryWire:
    """Return a discovery fake with a device around."""
    wire = DiscoveryWire()
    wire.neighbours.append(neighbour)
    return wire


@pytest.mark.parametrize(
    "text",
    [
        *sorted(sensitive_forms(REMOTE_HOST)),
        *sorted(sensitive_forms(REMOTE_MAC)),
        REMOTE_MAC,
    ],
)
def test_hunt_finds_the_hosts_and_addresses_of_the_devices_around(text: str) -> None:
    """Test that the hunt fails on a record with the host or the address of a device around."""
    wire = _hunted(_remote())

    assert len(log_leaks([_record("Found %s", text)], wire=wire)) == 1
    assert log_leaks([_record("Found %s", text)]) == []


@pytest.mark.parametrize(
    "text", [*sorted(sensitive_forms(OTHER_REMOTE_MAC)), OTHER_REMOTE_HOST]
)
def test_hunt_finds_what_the_other_datagrams_carry(text: str) -> None:
    """Test that the hunt reads the other datagrams of a device around, and their hosts."""
    forged = description("SMART.IPCAMERA", "C260(EU)", mac=OTHER_REMOTE_MAC)
    wire = _hunted(
        _neighbour(
            REMOTE_HOST,
            REMOTE_MAC,
            REMOTE_NETWORK,
            extra=(
                (OTHER_REMOTE_HOST, answer({"error_code": 0, "result": forged})),
                (OTHER_REMOTE_HOST, b"\x02\x00\x00\x01 not JSON"),
            ),
        )
    )

    assert len(log_leaks([_record("Found %s", text)], wire=wire)) == 1


def test_hunt_allows_the_hosts_of_config_entries() -> None:
    """Test that a host a config entry holds may be logged, even of a device around."""
    wire = _hunted(_remote())

    assert (
        log_leaks([_record("Found %s", REMOTE_HOST)], wire=wire, hosts=[REMOTE_HOST])
        == []
    )
    assert (
        len(
            log_leaks([_record("Found %s", REMOTE_MAC)], wire=wire, hosts=[REMOTE_HOST])
        )
        == 1
    )


@pytest.mark.parametrize(("domain", "leaks"), [(DOMAIN, 0), ("other", 1)])
async def test_hunted_leaks_allow_the_host_of_an_entry(
    hass: HomeAssistant,
    request: pytest.FixtureRequest,
    caplog: pytest.LogCaptureFixture,
    wires: list[object],
    discovery: DiscoveryWire,
    domain: str,
    leaks: int,
) -> None:
    """Test that the hunt of a test allows a host once a config entry of the domain holds it."""
    discovery.neighbours.append(_remote())
    caplog.set_level(logging.DEBUG, logger=INTEGRATION_LOGGER)
    logging.getLogger(f"{INTEGRATION_LOGGER}.discovery").debug("Found %s", REMOTE_HOST)

    assert len(hunted_leaks(request, caplog, wires)) == 1

    MockConfigEntry(
        domain=domain,
        data={CONF_HOST: REMOTE_HOST},
    ).add_to_hass(hass)
    assert len(hunted_leaks(request, caplog, wires)) == leaks


async def test_hunted_leaks_search_the_devices_of_their_own(
    hass: HomeAssistant,
    request: pytest.FixtureRequest,
    caplog: pytest.LogCaptureFixture,
    aioclient_mock: AiohttpClientMocker,
    wires: list[object],
) -> None:
    """Test that the hunt of a test searches the log for the devices of their own."""
    own = await async_add_own_entry(
        hass, aioclient_mock, FakeDevice.load(GENERAL_HUB), GARDEN_APART, reachable=True
    )
    caplog.set_level(logging.DEBUG, logger=INTEGRATION_LOGGER)
    logging.getLogger(INTEGRATION_LOGGER).debug(
        "Hardware %s", _basic_info(own.device)["hw_id"]
    )

    assert len(hunted_leaks(request, caplog, wires)) == 1
