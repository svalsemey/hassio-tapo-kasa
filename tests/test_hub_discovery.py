"""End-to-end tests of the cameras a hub lists, found on the network and set up on their own.

The hub is the camera hub of the fixtures that lists two cameras apart from
its child list, set up for real against its wire fake with the platforms
whose entities a hub list and a camera provide, its stream included. The
cameras answer the search of the hub through the discovery fake as they do
when reached directly, with the MAC address the hub lists them with, and
each one is served on the HTTP mock at the address it answers from, so that
the config flow the search starts identifies it, logs in to it with the
Tapo account and checks the camera account against it, and creates the
entry of its own that is then set up for real.

Home Assistant is on the network of the hub and its cameras, which the
limited broadcast reaches. Time moves with the freezer.

Each camera ends on one registry device, found by its key as identifier
and as MAC address, that the entry of its own owns: the entities that entry
adds, its stream among them, are next to those only the list of the hub
provides, which the hub keeps adding, each unique id once and starting with
the key of the camera, and the device stays linked to the hub. The search of the hub stops once
every camera it lists has an entry.
"""

from collections.abc import Generator
from ipaddress import IPv4Address
from typing import Final, NamedTuple
from unittest.mock import AsyncMock, patch

from custom_components.tapo_kasa.client import TapoKasaEncryption
from custom_components.tapo_kasa.const import DOMAIN
from custom_components.tapo_kasa.coordinator import entry_key
from custom_components.tapo_kasa.discovery import TapoKasaCameraSearch
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.components import network
from homeassistant.config_entries import (
    SOURCE_DHCP,
    SOURCE_INTEGRATION_DISCOVERY,
    ConfigEntryState,
)
from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo

from .conftest import (
    ENTRY_ID,
    GARDEN_APART,
    GENERAL_HUB,
    PORCH_APART,
    SHED_APART,
    advance,
    logged_messages,
    own_device,
    product_keys,
    setup_integration,
    wire_of,
)
from .fake_device import FakeDevice
from .test_discovery import (
    GARDEN_HOST,
    HUB_NETWORK,
    HUB_TITLE,
    PORCH_HOST,
    REFRESH,
    SEARCH_INTERVAL,
    SHED_ENTRY,
    SHED_HOST,
    _adapter,
    _async_confirm,
    _camera,
    _flow_id,
    _relist,
    _with_shed,
)
from .test_ownership import HANDED_TO_OWN, HUB_ONLY, PLATFORMS
from .wire_discovery import LIMITED_BROADCAST, DiscoveryWire

# Name each camera the hub lists has in Home Assistant, as its entry in the
# list of the hub names it.
NAMES: Final = {
    GARDEN_APART: "Garden camera",
    PORCH_APART: "Porch camera",
    SHED_APART: SHED_ENTRY["alias"],
}

# Keys of the camera entities an entry of its own adds for the streams of a
# camera, which no hub list provides.
STREAMS: Final = frozenset({"camera"})

# Address each camera the hub lists answers from at the setup of the hub.
HOSTS: Final = {GARDEN_APART: GARDEN_HOST, PORCH_APART: PORCH_HOST}


class Shown(NamedTuple):
    """What the registries hold of a camera: its one device and its entities.

    The entities are given by the config entry that provides them, each by
    the key of its description, the unique id without the key of the
    camera, and the entity ids by unique id, for every registry entity of
    the camera.
    """

    device: dr.DeviceEntry
    provided: dict[str | None, frozenset[str]]
    entity_ids: dict[str, str]


@pytest.fixture(name="fixture_name")
def fixture_name_fixture() -> str:
    """Set up the camera hub that lists two cameras apart."""
    return GENERAL_HUB


@pytest.fixture(name="platforms")
def platforms_fixture() -> list[Platform]:
    """Set up the platforms of the entities a hub list and a camera provide, with its stream."""
    return [*PLATFORMS, Platform.CAMERA]


@pytest.fixture(autouse=True)
def adapters_fixture(discovery: DiscoveryWire) -> Generator[None]:
    """Put the one adapter of Home Assistant on the network of the hub and its cameras.

    The limited broadcast reaches the cameras, and the network integration
    reports that broadcast address alone, as it does for a single default
    interface.
    """
    discovery.local_network = HUB_NETWORK
    with (
        patch.object(
            network,
            "async_get_adapters",
            AsyncMock(return_value=[_adapter(HUB_NETWORK)]),
        ),
        patch.object(
            network,
            "async_get_ipv4_broadcast_addresses",
            AsyncMock(return_value={IPv4Address(LIMITED_BROADCAST)}),
        ),
    ):
        yield


def _answering(
    aioclient_mock: AiohttpClientMocker,
    discovery: DiscoveryWire,
    wires: list[object],
    fake: FakeDevice,
    hosts: dict[str, str],
) -> None:
    """Make cameras the hub lists answer the search and serve them at their address."""
    for device_id, host in hosts.items():
        discovery.neighbours.append(_camera(fake, device_id, host))
        wires.append(
            wire_of(
                aioclient_mock,
                own_device(fake, device_id, by_id=False),
                TapoKasaEncryption.PASSTHROUGH,
                host,
            )
        )


def _offered(hass: HomeAssistant) -> dict[str, tuple[str, str, dict[str, str]]]:
    """Return the source, the step and the title of each flow in progress, by unique id."""
    return {
        flow["context"]["unique_id"]: (
            flow["context"]["source"],
            flow["step_id"],
            flow["context"]["title_placeholders"],
        )
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    }


def _shown(hass: HomeAssistant, key: str) -> Shown:
    """Return what the registries hold of a camera, by its key.

    The camera has one registry device, found by its key as identifier and
    as MAC address, and every registry entity of the domain whose unique id
    starts with the key is on it.
    """
    (device,) = dr.async_get(hass).async_get_devices(
        identifiers={(DOMAIN, key)}, connections={(dr.CONNECTION_NETWORK_MAC, key)}
    )
    entities = [
        entity
        for entity in er.async_get(hass).entities.values()
        if entity.platform == DOMAIN and entity.unique_id.startswith(f"{key}_")
    ]
    assert {entity.device_id for entity in entities} == {device.id}
    return Shown(
        device=device,
        provided={
            entry_id: frozenset(
                entity.unique_id.removeprefix(f"{key}_")
                for entity in entities
                if entity.config_entry_id == entry_id
            )
            for entry_id in {entity.config_entry_id for entity in entities}
        },
        entity_ids={entity.unique_id: entity.entity_id for entity in entities},
    )


@pytest.mark.parametrize(
    "listed_later",
    [pytest.param(False, id="listed_at_setup"), pytest.param(True, id="listed_later")],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "log_hunt")
async def test_offered_cameras_set_up_on_one_device_each(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry: MockConfigEntry,
    fake_device: FakeDevice,
    discovery: DiscoveryWire,
    wires: list[object],
    listed_later: bool,
) -> None:
    """Test cameras a hub lists offered, confirmed and set up on their own.

    The search at the setup of the hub offers the cameras that answer, each
    under its name in Home Assistant and with the name of the hub; a camera
    the hub lists later is searched for at once and offered the same way.
    DHCP discovery of a camera offered meanwhile meets the offer and aborts.
    Each offer confirmed with the Tapo account and the camera account creates
    an entry of its own at the address the camera answered from, which is
    set up at once and takes the device of the camera over: the device and
    the entity ids the hub gave it are kept, the entities of the entry are
    added next to those only the list of the hub provides, and the device
    stays linked to the hub. The search stops once every camera has its
    entry: no camera is left to search for, the timer is cancelled and no
    search runs any more.
    """
    hosts = dict(HOSTS)
    _answering(aioclient_mock, discovery, wires, fake_device, hosts)
    await setup_integration(hass, mock_config_entry)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert isinstance(
        search := mock_config_entry.runtime_data.search, TapoKasaCameraSearch
    )
    if listed_later:
        searches = len(discovery.search_endpoints)
        _relist(fake_device, _with_shed)
        _answering(
            aioclient_mock,
            discovery,
            wires,
            fake_device,
            {SHED_APART: SHED_HOST},
        )
        await advance(hass, freezer, REFRESH)
        assert len(discovery.search_endpoints) == searches + 1
        hosts[SHED_APART] = SHED_HOST
    keys = product_keys(fake_device)
    assert _offered(hass) == {
        keys[device_id]: (
            SOURCE_INTEGRATION_DISCOVERY,
            "discovery_confirm_hub",
            {"name": NAMES[device_id], "host": host},
        )
        for device_id, host in hosts.items()
    }
    assert search.offered == {keys[device_id] for device_id in hosts}
    dhcp = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_DHCP},
        data=DhcpServiceInfo(
            ip=GARDEN_HOST,
            hostname="c260_005361",
            macaddress=keys[GARDEN_APART].replace(":", ""),
        ),
    )
    assert dhcp["type"] is FlowResultType.ABORT
    assert dhcp["reason"] == "already_in_progress"
    before = {device_id: _shown(hass, keys[device_id]) for device_id in hosts}
    assert all(
        shown.device.config_entry_id == ENTRY_ID
        and shown.provided == {ENTRY_ID: HUB_ONLY}
        for shown in before.values()
    )

    entries = {
        device_id: (
            await _async_confirm(
                hass, _flow_id(hass, keys[device_id]), "cloud_password", "stream"
            )
        )["result"]
        for device_id in hosts
    }
    await advance(hass, freezer, REFRESH)

    (hub,) = dr.async_get(hass).async_get_devices(
        identifiers={(DOMAIN, entry_key(mock_config_entry))}
    )
    for device_id, entry in entries.items():
        assert entry.unique_id == entry_key(entry) == keys[device_id]
        assert (entry.title, entry.data[CONF_HOST], entry.state) == (
            NAMES[device_id],
            hosts[device_id],
            ConfigEntryState.LOADED,
        )
        after = _shown(hass, keys[device_id])
        assert after.device.id == before[device_id].device.id
        assert after.device.config_entry_id == entry.entry_id
        assert after.device.via_device_id == hub.id
        assert after.provided.keys() == {ENTRY_ID, entry.entry_id}
        assert after.provided[ENTRY_ID] == HUB_ONLY
        assert after.provided[entry.entry_id] >= STREAMS
        assert not after.provided[entry.entry_id] & HUB_ONLY
        assert before[device_id].entity_ids.items() <= after.entity_ids.items()
        assert not [
            entity_id
            for entity_id in after.entity_ids.values()
            if entity_id.endswith("_2")
        ]
    assert [
        message for message in logged_messages(caplog) if message.startswith("Handing")
    ] == [
        HANDED_TO_OWN.format(product=NAMES[device_id], hub=HUB_TITLE)
        for device_id in hosts
    ]
    assert (search.waiting, search.offered) == (0, set())
    assert search._cancel_timer is None
    assert not _offered(hass)
    searches = len(discovery.search_endpoints)

    await advance(hass, freezer, SEARCH_INTERVAL)

    assert len(discovery.search_endpoints) == searches
    assert not _offered(hass)
